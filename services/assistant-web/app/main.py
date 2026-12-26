# SPDX-License-Identifier: AGPL-3.0-or-later
"""Authenticated FastAPI entry point for the self-hosted browser assistant."""

import asyncio
import hashlib
import json
import re
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any, AsyncIterator, Awaitable, Callable, Literal
from uuid import uuid4

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi import Path as PathParameter
from fastapi.exceptions import RequestValidationError
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    StreamingResponse,
)
from pydantic import BaseModel, ConfigDict, Field, model_validator
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .answers import Answer, AnswerStore
from .assistant import (
    DEFAULT_REASONING,
    AssistantError,
    installed_models,
    run_chat,
)
from .config import STATIC_DIR, Settings, load_settings
from .database import SQLITE_MAX_INTEGER, Database, User
from .openai_gateway import (
    OPENAI_MAX_REQUEST_BYTES,
    OPENAI_MAX_RESPONSE_BYTES,
    GatewayRequestError,
    bearer_token,
    open_upstream_chat,
    read_upstream_json,
    validate_chat_body,
)
from .searches import Searches
from .security import (
    SESSION_COOKIE,
    BoundedRateLimiter,
    check_csrf,
    check_request_origin,
    csrf_token,
    hash_password,
    normalize_email,
    session_digest,
    valid_session_token,
    verify_password,
)


MAX_REQUEST_BYTES = 128 * 1024
UPSTREAM_CLOSE_TIMEOUT_SECONDS = 5
# The page picks a random id for each answer, so it can ask for that answer again even if
# the connection drops before the server's first word.
ANSWER_ID_PATTERN = "^[0-9a-f]{32}$"


class OpenAIHTTPException(Exception):
    def __init__(
        self,
        status_code: int,
        message: str,
        *,
        error_type: str,
        code: str,
        param: str | None = None,
        headers: dict[str, str] | None = None,
    ):
        self.status_code = status_code
        self.message = message
        self.error_type = error_type
        self.code = code
        self.param = param
        self.headers = headers or {}


class ManagedStreamingResponse(StreamingResponse):
    """Run cleanup around the response's full ASGI lifetime, including headers."""

    def __init__(
        self,
        *args: Any,
        cleanup: Callable[[], Awaitable[None]],
        **kwargs: Any,
    ):
        super().__init__(*args, **kwargs)
        self._cleanup = cleanup

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            await self._cleanup()


class RequestBodyLimitMiddleware:
    """Authenticate and bound bodies before framework parsers buffer them."""

    def __init__(
        self,
        application: ASGIApp,
        maximum: int,
        openai_maximum: int = OPENAI_MAX_REQUEST_BYTES,
        api_database: Database | None = None,
        api_client_limiter: BoundedRateLimiter | None = None,
        api_credential_limiter: BoundedRateLimiter | None = None,
        api_body_slots: asyncio.Semaphore | None = None,
    ):
        self.application = application
        self.maximum = maximum
        self.openai_maximum = openai_maximum
        self.api_database = api_database
        self.api_client_limiter = api_client_limiter
        self.api_credential_limiter = api_credential_limiter
        self.api_body_slots = api_body_slots

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("method") not in {"POST", "PUT", "PATCH"}:
            await self.application(scope, receive, send)
            return
        is_openai_chat = scope.get("path") == "/v1/chat/completions"
        if is_openai_chat and self.api_database is not None:
            request = Request(scope)
            token = bearer_token(request)
            client_key = request.client.host if request.client else "unknown"
            client_rate = (
                await self.api_client_limiter.check(f"client:{client_key}")
                if self.api_client_limiter is not None
                else None
            )
            credential_rate = (
                await self.api_credential_limiter.check(
                    f"token:{hashlib.sha256(token.encode('utf-8')).hexdigest()}"
                )
                if token and self.api_credential_limiter is not None
                else None
            )
            limited_rate = (
                client_rate
                if client_rate is not None and not client_rate.allowed
                else credential_rate
                if credential_rate is not None and not credential_rate.allowed
                else None
            )
            if limited_rate is not None:
                await self._error(
                    scope,
                    send,
                    429,
                    "Too many API requests; try again shortly",
                    error_type="rate_limit_error",
                    code="rate_limit_exceeded",
                    headers={"Retry-After": str(limited_rate.retry_after)},
                )
                return
            user = await self.api_database.user_for_api_token(token or "", touch=False)
            if user is None or token is None:
                await self._error(
                    scope,
                    send,
                    401,
                    "Invalid or expired API key",
                    error_type="authentication_error",
                    code="invalid_api_key",
                    headers={"WWW-Authenticate": 'Bearer realm="KevinBeLLM"'},
                )
                return
            state = scope.setdefault("state", {})
            state["preauthenticated_api_token"] = token
            state["preauthenticated_api_user"] = user

        maximum = (
            self.openai_maximum
            if is_openai_chat
            else self.maximum
        )
        declared: int | None = None
        for name, value in scope.get("headers", []):
            if name.lower() == b"content-length":
                try:
                    declared = int(value)
                except ValueError:
                    await self._error(scope, send, 400, "Invalid Content-Length")
                    return
                if declared < 0:
                    await self._error(scope, send, 400, "Invalid Content-Length")
                    return
                if declared > maximum:
                    await self._error(scope, send, 413, "Request body is too large")
                    return
                break

        body_slot_acquired = False
        if is_openai_chat and self.api_body_slots is not None:
            if self.api_body_slots.locked():
                await self._error(
                    scope,
                    send,
                    503,
                    "The local model queue is full; try again shortly",
                    error_type="server_error",
                    code="queue_full",
                    headers={"Retry-After": "10"},
                )
                return
            await self.api_body_slots.acquire()
            body_slot_acquired = True

        body_complete = False
        try:
            body = bytearray()
            async with asyncio.timeout(30):
                while True:
                    message = await receive()
                    if message["type"] == "http.disconnect":
                        return
                    if message["type"] != "http.request":
                        continue
                    chunk = message.get("body", b"")
                    if len(body) + len(chunk) > maximum:
                        await self._error(scope, send, 413, "Request body is too large")
                        return
                    body.extend(chunk)
                    if not message.get("more_body", False):
                        break
            body_complete = True
        except TimeoutError:
            await self._error(scope, send, 408, "Request body timed out")
            return
        finally:
            if body_slot_acquired and not body_complete:
                self.api_body_slots.release()

        delivered = False

        async def bounded_receive() -> Message:
            nonlocal delivered
            if delivered:
                # StreamingResponse polls for a later disconnect; delegate after
                # the single replayed body instead of fabricating one immediately.
                return await receive()
            delivered = True
            return {"type": "http.request", "body": bytes(body), "more_body": False}

        try:
            await self.application(scope, bounded_receive, send)
        finally:
            if body_slot_acquired:
                self.api_body_slots.release()

    @staticmethod
    async def _error(
        scope: Scope,
        send: Send,
        status: int,
        detail: str,
        *,
        error_type: str | None = None,
        code: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        state = scope.setdefault("state", {})
        request_id = state.setdefault("request_id", uuid4().hex)
        content = (
            {
                "error": {
                    "message": detail,
                    "type": error_type or "invalid_request_error",
                    "param": None,
                    "code": code or "invalid_request",
                },
                "request_id": request_id,
            }
            if scope.get("path", "").startswith("/v1/")
            else {"detail": detail, "request_id": request_id}
        )
        body = json.dumps(content).encode("utf-8")
        response_headers = [
            (b"content-type", b"application/json"),
            (b"cache-control", b"no-store"),
            (b"content-length", str(len(body)).encode("ascii")),
            (b"x-content-type-options", b"nosniff"),
            (b"x-request-id", request_id.encode("ascii")),
        ]
        if headers:
            response_headers.extend(
                (name.lower().encode("ascii"), value.encode("latin-1"))
                for name, value in headers.items()
            )
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": response_headers,
            }
        )
        await send({"type": "http.response.body", "body": body})


class LoginBody(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)

    email: str = Field(min_length=1, max_length=254)
    password: str = Field(min_length=1, max_length=1_024)


class ChatMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=12_000)
    # Qwen3.8 can reuse prior reasoning to keep a multi-turn plan coherent.  The
    # browser retains this only in its in-memory transcript; it is never written
    # to the account database.
    reasoning_content: str | None = Field(default=None, max_length=12_000)

    @model_validator(mode="after")
    def reasoning_belongs_to_assistant(self) -> "ChatMessage":
        if self.reasoning_content and self.role != "assistant":
            raise ValueError("Only assistant messages may include reasoning")
        return self


class ChangePasswordBody(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)

    current_password: str = Field(min_length=1, max_length=1_024)
    new_password: str = Field(min_length=14, max_length=256)

    @model_validator(mode="after")
    def passwords_must_differ(self) -> "ChangePasswordBody":
        if self.current_password == self.new_password:
            raise ValueError("The new password must be different")
        return self


class ApiTokenCreateBody(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)

    name: str = Field(min_length=1, max_length=80)
    current_password: str = Field(min_length=1, max_length=1_024)

    @model_validator(mode="after")
    def normalize_name(self) -> "ApiTokenCreateBody":
        cleaned = " ".join(self.name.strip().split())
        if not cleaned:
            raise ValueError("The token name is required")
        self.name = cleaned
        return self


class ChatBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: str = Field(min_length=1, max_length=200)
    messages: list[ChatMessage] = Field(min_length=1, max_length=32)
    # On by default, and still overridable per request. Thinking measurably raises
    # answer quality but costs hundreds to thousands of extra tokens before any
    # visible text appears, so the page always says which one its user chose, and
    # DEFAULT_REASONING is for a request that does not say.
    reasoning: bool = DEFAULT_REASONING
    # Fast mode asks for lookups in the prompt instead of with a tool schema. Without
    # llama.cpp's tool grammar, sampling stays on the GPUs.
    fast: bool = False
    # Without an id the answer stops with the connection, as it does for a page that was
    # loaded before ids existed.
    answer_id: str | None = Field(default=None, pattern=ANSWER_ID_PATTERN)
    # The device's time zone, so "today" is the user's day and "Aurora" the one near
    # them. It stays on this server. One that the server does not know is ignored.
    time_zone: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_+\-/]{1,64}$")
    # Addresses from the whole conversation, whose older messages may be left out: what
    # the user typed, and the sources of the answers. Only these, and what a lookup for
    # this answer returns, can be opened as a page.
    links: list[Annotated[str, Field(max_length=2_048)]] = Field(
        default_factory=list, max_length=60
    )

    @model_validator(mode="after")
    def validate_history(self) -> "ChatBody":
        if self.messages[-1].role != "user":
            raise ValueError("The final message must be from the user")
        if (
            sum(
                len(message.content) + len(message.reasoning_content or "")
                for message in self.messages
            )
            > 48_000
        ):
            raise ValueError("The message history is too large")
        return self


def _request_id(request: Request) -> str:
    return getattr(request.state, "request_id", "unknown")


def _json_error(request: Request, status: int, detail: str) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"detail": detail, "request_id": _request_id(request)},
    )


def _openai_error_response(
    request: Request,
    status: int,
    message: str,
    *,
    error_type: str,
    code: str,
    param: str | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    response = JSONResponse(
        status_code=status,
        content={
            "error": {
                "message": message,
                "type": error_type,
                "param": param,
                "code": code,
            },
            "request_id": _request_id(request),
        },
    )
    if headers:
        response.headers.update(headers)
    return response


def _zoo_setup(settings: Settings) -> dict[str, Any]:
    base_url = settings.zoo_api_base_url or f"{settings.public_url.rstrip('/')}/v1"
    return {
        "base_url": base_url,
        "model": settings.default_model,
        "context_window": settings.zoo_context_window,
        "max_output_tokens": settings.zoo_max_output_tokens,
        "token_ttl_days": settings.api_token_ttl_seconds // (24 * 3600),
    }


def _api_token_metadata(token: Any) -> dict[str, Any]:
    return {
        "id": token.id,
        "name": token.name,
        "created_at": token.created_at,
        "expires_at": token.expires_at,
        "last_used_at": token.last_used_at,
    }


def _delete_session_cookie(response: Response, settings: Settings) -> None:
    response.delete_cookie(
        SESSION_COOKIE,
        path="/",
        secure=settings.secure_cookie,
        httponly=True,
        samesite="lax",
    )


def _safe_static_file(path: Path, static_dir: Path) -> Path | None:
    try:
        resolved = path.resolve()
        root = static_dir.resolve()
        if resolved != root and root not in resolved.parents:
            return None
        return resolved if resolved.is_file() else None
    except (OSError, ValueError):
        # A name longer than Linux allows, or one with a null character, is no file.
        return None


_ASSET_LINK = re.compile(
    r'(<(?:link|script)\b[^>]*?\s(?:href|src)=")([^":?#]+\.(?:css|js))(?:\?[^"]*)?(?=")'
)


def _versioned_pages(static_dir: Path) -> dict[Path, str]:
    """Read every page, naming each script and stylesheet by what is in it.

    A changed file gets a new address, so a browser or a cache in between cannot go on
    using its old copy after an update, whatever it makes of the Cache-Control header.
    The files ship inside the container image, so once per start is enough.
    """

    def add_version(link: re.Match[str]) -> str:
        asset = _safe_static_file(static_dir / link[2], static_dir)
        if asset is None:
            return link[0]
        return f"{link[1]}{link[2]}?v={hashlib.sha256(asset.read_bytes()).hexdigest()[:16]}"

    return {
        page.resolve(): _ASSET_LINK.sub(add_version, page.read_text(encoding="utf-8"))
        for page in static_dir.glob("*.html")
    }


async def _close_upstream_response(response: httpx.Response) -> None:
    """Best-effort bounded close; queue release must never depend on its success."""
    try:
        async with asyncio.timeout(UPSTREAM_CLOSE_TIMEOUT_SECONDS):
            await response.aclose()
    except (Exception, asyncio.CancelledError):
        pass


def create_app(settings: Settings | None = None) -> FastAPI:
    configured = settings or load_settings()
    database = Database(
        configured.data_dir,
        configured.session_ttl_seconds,
        configured.database_concurrency,
    )
    login_limiter = BoundedRateLimiter(8, 15 * 60)
    password_limiter = BoundedRateLimiter(5, 15 * 60)
    chat_limiter = BoundedRateLimiter(20, 60)
    session_limiter = BoundedRateLimiter(120, 60)
    api_client_limiter = BoundedRateLimiter(240, 60)
    api_credential_limiter = BoundedRateLimiter(120, 60)
    api_body_slots = asyncio.Semaphore(
        max(1, configured.chat_concurrency + configured.chat_pending)
    )
    answers = AnswerStore()
    pages = _versioned_pages(STATIC_DIR)

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        await database.initialize()
        if await database.user_count() == 0:
            raise RuntimeError(
                "No administrator exists; run `python -m app.bootstrap` once before starting"
            )
        application.state.database = database
        application.state.http = httpx.AsyncClient(
            trust_env=False,
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
        )
        application.state.searches = Searches()
        application.state.chat_slots = asyncio.Semaphore(configured.chat_concurrency)
        application.state.chat_admission = asyncio.Semaphore(
            configured.chat_concurrency + configured.chat_pending
        )
        application.state.active_chats: dict[int, set[asyncio.Task[None]]] = {}
        try:
            yield
        finally:
            await answers.close()
            await application.state.http.aclose()

    application = FastAPI(
        title="KevinBeLLM",
        description="A private, self-hosted, read-only-tool local model assistant.",
        version="1.0.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    application.state.settings = configured
    application.state.api_body_slots = api_body_slots
    application.state.answers = answers
    application.add_middleware(
        RequestBodyLimitMiddleware,
        maximum=MAX_REQUEST_BYTES,
        api_database=database,
        api_client_limiter=api_client_limiter,
        api_credential_limiter=api_credential_limiter,
        api_body_slots=api_body_slots,
    )

    @application.middleware("http")
    async def security_middleware(request: Request, call_next: Any) -> Response:
        request.state.request_id = uuid4().hex
        response = await call_next(request)
        response.headers["X-Request-ID"] = request.state.request_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Permissions-Policy"] = (
            "camera=(), microphone=(), geolocation=(), payment=(), usb=()"
        )
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; connect-src 'self'; font-src 'self'; object-src 'none'; "
            "base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
        )
        if request.url.path.startswith(("/api/", "/v1/")):
            response.headers["Cache-Control"] = "no-store"
        else:
            # Pages ship inside the container image and change in place under
            # the same URL on every redeploy, so browsers and the Cloudflare
            # edge must revalidate them instead of trusting heuristic freshness
            # derived from Last-Modified. Cloudflare can replace this header on
            # scripts and stylesheets, so _versioned_pages also gives those a
            # new address whenever they change.
            response.headers["Cache-Control"] = "no-cache"
        if configured.secure_cookie:
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        return response

    @application.exception_handler(RequestValidationError)
    async def validation_error(request: Request, _exc: RequestValidationError) -> JSONResponse:
        # Pydantic's normal error body can echo rejected input, including passwords.
        return _json_error(request, 422, "Invalid request")

    @application.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException) -> JSONResponse:
        detail = exc.detail if isinstance(exc.detail, str) else "Request failed"
        response = _json_error(request, exc.status_code, detail)
        if exc.headers:
            response.headers.update(exc.headers)
        return response

    @application.exception_handler(OpenAIHTTPException)
    async def openai_http_error(
        request: Request, exc: OpenAIHTTPException
    ) -> JSONResponse:
        return _openai_error_response(
            request,
            exc.status_code,
            exc.message,
            error_type=exc.error_type,
            code=exc.code,
            param=exc.param,
            headers=exc.headers,
        )

    @application.exception_handler(Exception)
    async def unexpected_error(request: Request, _exc: Exception) -> JSONResponse:
        return _json_error(request, 500, "Internal server error")

    async def optional_user(request: Request) -> tuple[User | None, str | None]:
        token = request.cookies.get(SESSION_COOKIE)
        if not valid_session_token(token):
            return None, None
        client_key = request.client.host if request.client else "unknown"
        probe_limit = await session_limiter.check(f"ip:{client_key}")
        if not probe_limit.allowed:
            raise HTTPException(
                status_code=429,
                detail="Too many session checks; try again shortly",
                headers={"Retry-After": str(probe_limit.retry_after)},
            )
        user = await database.user_for_session(token)
        return user, token if user else None

    async def live_session_user(token: str, expected_user_id: int) -> User | None:
        user = await database.user_for_session(token)
        return user if user and user.id == expected_user_id else None

    async def require_user(request: Request) -> User:
        user, token = await optional_user(request)
        if user is None or token is None:
            raise HTTPException(status_code=401, detail="Authentication required")
        request.state.session_token = token
        request.state.user = user
        return user

    async def require_api_user(request: Request) -> User:
        token = bearer_token(request)
        preauthenticated_user = getattr(
            request.state, "preauthenticated_api_user", None
        )
        preauthenticated_token = getattr(
            request.state, "preauthenticated_api_token", None
        )
        if preauthenticated_user is not None:
            live_user = (
                await database.user_for_api_token(token or "")
                if token is not None and token == preauthenticated_token
                else None
            )
            if live_user is None or live_user.id != preauthenticated_user.id:
                raise OpenAIHTTPException(
                    401,
                    "Invalid or expired API key",
                    error_type="authentication_error",
                    code="invalid_api_key",
                    headers={"WWW-Authenticate": 'Bearer realm="KevinBeLLM"'},
                )
            request.state.api_token = token
            request.state.user = live_user
            return live_user

        client_key = request.client.host if request.client else "unknown"
        client_rate = await api_client_limiter.check(f"client:{client_key}")
        credential_rate = (
            await api_credential_limiter.check(
                f"token:{hashlib.sha256(token.encode('utf-8')).hexdigest()}"
            )
            if token
            else None
        )
        limited_rate = (
            client_rate
            if not client_rate.allowed
            else credential_rate
            if credential_rate is not None and not credential_rate.allowed
            else None
        )
        if limited_rate is not None:
            raise OpenAIHTTPException(
                429,
                "Too many API requests; try again shortly",
                error_type="rate_limit_error",
                code="rate_limit_exceeded",
                headers={"Retry-After": str(limited_rate.retry_after)},
            )
        user = await database.user_for_api_token(token or "")
        if user is None or token is None:
            raise OpenAIHTTPException(
                401,
                "Invalid or expired API key",
                error_type="authentication_error",
                code="invalid_api_key",
                headers={"WWW-Authenticate": 'Bearer realm="KevinBeLLM"'},
            )
        request.state.api_token = token
        request.state.user = user
        return user

    async def require_csrf(
        request: Request,
        _user: Annotated[User, Depends(require_user)],
        supplied: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> None:
        check_request_origin(request, configured.public_origin)
        check_csrf(request.state.session_token, supplied)

    @application.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "service": "assistant-web"}

    @application.get("/source")
    async def source() -> RedirectResponse:
        return RedirectResponse(configured.source_url, status_code=302)

    @application.post("/api/auth/login")
    async def login(request: Request, body: LoginBody) -> JSONResponse:
        check_request_origin(request, configured.public_origin)
        client_key = request.client.host if request.client else "unknown"
        try:
            email = normalize_email(body.email)
        except ValueError:
            email = "invalid@invalid.local"
        email_key = hashlib.sha256(email.encode("utf-8")).hexdigest()
        for key in (f"ip:{client_key}", f"email:{email_key}"):
            limit = await login_limiter.check(key)
            if not limit.allowed:
                raise HTTPException(
                    status_code=429,
                    detail="Too many login attempts; try again later",
                    headers={"Retry-After": str(limit.retry_after)},
                )

        user = await database.user_for_login(email)
        if not await verify_password(user.password_hash if user else None, body.password):
            raise HTTPException(status_code=401, detail="Invalid email or password")
        assert user is not None
        token = await database.create_session(user.id)
        response = JSONResponse(
            {
                "authenticated": True,
                "user": {"name": user.name, "email": user.email},
                "csrf_token": csrf_token(token),
            }
        )
        response.set_cookie(
            SESSION_COOKIE,
            token,
            max_age=configured.session_ttl_seconds,
            path="/",
            secure=configured.secure_cookie,
            httponly=True,
            samesite="lax",
        )
        return response

    @application.get("/api/auth/session")
    async def session(request: Request) -> JSONResponse:
        user, token = await optional_user(request)
        if user is None or token is None:
            response = JSONResponse({"authenticated": False})
            if request.cookies.get(SESSION_COOKIE):
                _delete_session_cookie(response, configured)
            return response
        return JSONResponse(
            {
                "authenticated": True,
                "user": {"name": user.name, "email": user.email},
                "csrf_token": csrf_token(token),
            }
        )

    @application.get("/api/auth/api-tokens")
    async def list_api_tokens(
        user: Annotated[User, Depends(require_user)],
    ) -> dict[str, Any]:
        tokens = await database.api_tokens_for_user(user.id)
        return {
            "tokens": [_api_token_metadata(token) for token in tokens],
            "setup": _zoo_setup(configured),
        }

    @application.post("/api/auth/api-tokens", status_code=201)
    async def create_api_token(
        request: Request,
        body: ApiTokenCreateBody,
        user: Annotated[User, Depends(require_user)],
        _csrf: Annotated[None, Depends(require_csrf)],
    ) -> dict[str, Any]:
        rate = await password_limiter.check(f"user:{user.id}")
        if not rate.allowed:
            raise HTTPException(
                status_code=429,
                detail="Too many password attempts; try again later",
                headers={"Retry-After": str(rate.retry_after)},
            )
        login_user = await database.user_for_login(user.email)
        if not await verify_password(
            login_user.password_hash if login_user else None, body.current_password
        ):
            raise HTTPException(status_code=401, detail="Current password is incorrect")
        assert login_user is not None and login_user.password_hash is not None
        try:
            secret, credential = await database.create_api_token(
                user.id,
                body.name,
                configured.api_token_ttl_seconds,
                expected_password_hash=login_user.password_hash,
                session_token=request.state.session_token,
            )
        except PermissionError as exc:
            raise HTTPException(
                status_code=401, detail="Authentication changed; sign in again"
            ) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {
            "token": secret,
            "credential": _api_token_metadata(credential),
            "setup": _zoo_setup(configured),
        }

    @application.delete("/api/auth/api-tokens/{token_id}", status_code=204)
    async def revoke_api_token(
        request: Request,
        token_id: int,
        user: Annotated[User, Depends(require_user)],
        _csrf: Annotated[None, Depends(require_csrf)],
    ) -> Response:
        if not 1 <= token_id <= SQLITE_MAX_INTEGER or not await database.delete_api_token(
            user.id, token_id
        ):
            raise HTTPException(status_code=404, detail="API token not found")
        for task in tuple(request.app.state.active_chats.get(user.id, ())):
            task.cancel()
        return Response(status_code=204)

    @application.post("/api/auth/logout", status_code=204)
    async def logout(
        request: Request,
        _csrf: Annotated[None, Depends(require_csrf)],
    ) -> Response:
        await database.delete_session(request.state.session_token)
        for task in tuple(
            request.app.state.active_chats.get(request.state.user.id, ())
        ):
            task.cancel()
        answers.stop_user(request.state.user.id)
        response = Response(status_code=204)
        _delete_session_cookie(response, configured)
        return response

    @application.post("/api/auth/change-password", status_code=204)
    async def change_password(
        request: Request,
        body: ChangePasswordBody,
        user: Annotated[User, Depends(require_user)],
        _csrf: Annotated[None, Depends(require_csrf)],
    ) -> Response:
        rate = await password_limiter.check(f"user:{user.id}")
        if not rate.allowed:
            raise HTTPException(
                status_code=429,
                detail="Too many password attempts; try again later",
                headers={"Retry-After": str(rate.retry_after)},
            )
        login_user = await database.user_for_login(user.email)
        if not await verify_password(
            login_user.password_hash if login_user else None, body.current_password
        ):
            raise HTTPException(status_code=400, detail="Current password is incorrect")
        password_hash = await hash_password(body.new_password)
        await database.change_password(user.id, password_hash)
        for task in tuple(request.app.state.active_chats.get(user.id, ())):
            task.cancel()
        answers.stop_user(user.id)
        response = Response(status_code=204)
        _delete_session_cookie(response, configured)
        return response

    @application.get("/api/models")
    async def models(
        request: Request,
        _user: Annotated[User, Depends(require_user)],
    ) -> dict[str, Any]:
        try:
            return await installed_models(request.app.state.http, configured)
        except AssistantError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    def answer_response(
        request: Request, answer: Answer, *, from_start: bool
    ) -> StreamingResponse:
        request_id = _request_id(request)
        answer.attach()

        async def leave() -> None:
            answer.detach()

        return ManagedStreamingResponse(
            answer.read(from_start=from_start, heartbeat=request_id),
            cleanup=leave,
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-store",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
                "X-Request-ID": request_id,
            },
        )

    @application.post("/api/chat")
    async def chat(
        request: Request,
        body: ChatBody,
        user: Annotated[User, Depends(require_user)],
        _csrf: Annotated[None, Depends(require_csrf)],
    ) -> StreamingResponse:
        rate = await chat_limiter.check(f"user:{user.id}")
        if not rate.allowed:
            raise HTTPException(
                status_code=429,
                detail="Too many chat requests; try again shortly",
                headers={"Retry-After": str(rate.retry_after)},
            )
        request_id = _request_id(request)
        session_token = request.state.session_token
        session = session_digest(session_token)
        answer_id = body.answer_id or uuid4().hex
        # A page that never heard back sends its question again. If the first one did
        # arrive, that is the same answer and not a second one.
        existing = answers.get(session, answer_id)
        if existing is not None:
            return answer_response(request, existing, from_start=True)
        await answers.make_room(session)
        # Admission includes both executing and queued work, so streams cannot build
        # an unbounded waiter list behind the expensive local-model semaphore.
        # locked() is public API and true exactly when acquire() would block, and
        # the event loop cannot be interrupted between this check and acquire(),
        # making it a non-blocking bounded admission operation.
        admission = request.app.state.chat_admission
        if admission.locked():
            raise HTTPException(
                status_code=503,
                detail="The local model queue is full; try again shortly",
                headers={"Retry-After": "10"},
            )
        await admission.acquire()
        try:
            available = await installed_models(request.app.state.http, configured)
            installed_ids = {item["id"] for item in available["models"]}
            if body.model not in installed_ids:
                raise HTTPException(
                    status_code=400, detail="The selected model is not installed"
                )
        except BaseException as exc:
            admission.release()
            if isinstance(exc, AssistantError):
                raise HTTPException(status_code=502, detail=str(exc)) from exc
            raise
        existing = answers.get(session, answer_id)
        if existing is not None:
            admission.release()
            return answer_response(request, existing, from_start=True)

        answer = Answer(
            user.id,
            model=body.model,
            question=body.messages[-1].content,
            resumable=body.answer_id is not None,
        )
        emit = answer.emit

        async def worker() -> None:
            try:
                try:
                    await asyncio.wait_for(
                        request.app.state.chat_slots.acquire(),
                        timeout=configured.chat_queue_timeout_seconds,
                    )
                except TimeoutError:
                    await emit(
                        "error",
                        {
                            "message": "The local model remained busy; try again shortly",
                            "request_id": request_id,
                        },
                    )
                    return
                try:
                    # A password change or logout while queued must revoke this work.
                    if not await live_session_user(session_token, user.id):
                        await emit(
                            "error",
                            {"message": "The session expired before this chat started"},
                        )
                        return
                    async with asyncio.timeout(configured.chat_deadline_seconds):
                        content, sources = await run_chat(
                            request.app.state.http,
                            configured,
                            body.model,
                            [
                                message.model_dump(exclude_none=True)
                                for message in body.messages
                            ],
                            emit,
                            body.reasoning,
                            fast=body.fast,
                            time_zone=body.time_zone,
                            links=body.links,
                            searches=request.app.state.searches,
                        )
                finally:
                    request.app.state.chat_slots.release()
                # The visible answer already streamed token by token while the
                # model generated it. "done" carries the authoritative text so the
                # client can reconcile its plain live preview against the final
                # capped answer and render it as Markdown.
                await emit(
                    "done",
                    {"model": body.model, "sources": sources, "content": content},
                )
            except AssistantError as exc:
                await emit("error", {"message": str(exc), "request_id": request_id})
            except TimeoutError:
                await emit(
                    "error",
                    {"message": "The chat reached its safety deadline", "request_id": request_id},
                )
            except Exception:
                await emit(
                    "error",
                    {"message": "The chat request failed safely", "request_id": request_id},
                )

        active_chats = request.app.state.active_chats
        active = active_chats.setdefault(user.id, set())

        def ended() -> None:
            admission.release()
            active.discard(task)
            if not active and active_chats.get(user.id) is active:
                del active_chats[user.id]

        # The work belongs to the answer, not to this connection: a phone that locks or
        # changes networks drops the connection, and its page comes back for the rest.
        answers.add(session, answer_id, answer)
        task = answer.run(worker(), ended)
        active.add(task)
        return answer_response(request, answer, from_start=False)

    @application.get("/api/chat/{answer_id}")
    async def resume_chat(
        request: Request,
        answer_id: Annotated[str, PathParameter(pattern=ANSWER_ID_PATTERN)],
        _user: Annotated[User, Depends(require_user)],
    ) -> StreamingResponse:
        answer = answers.get(session_digest(request.state.session_token), answer_id)
        if answer is None:
            raise HTTPException(status_code=404, detail="That answer is no longer here")
        return answer_response(request, answer, from_start=True)

    @application.delete("/api/chat/{answer_id}", status_code=204)
    async def stop_chat(
        request: Request,
        answer_id: Annotated[str, PathParameter(pattern=ANSWER_ID_PATTERN)],
        _csrf: Annotated[None, Depends(require_csrf)],
    ) -> Response:
        # Also how the page says it has the whole answer. An unknown id is not an error:
        # the answer may have run out of time first.
        answers.release(session_digest(request.state.session_token), answer_id)
        return Response(status_code=204)

    @application.get("/v1/models")
    async def openai_models(
        request: Request,
        _user: Annotated[User, Depends(require_api_user)],
    ) -> dict[str, Any]:
        try:
            catalog = await installed_models(request.app.state.http, configured)
        except AssistantError as exc:
            raise OpenAIHTTPException(
                502,
                "The local model service is unavailable",
                error_type="server_error",
                code="upstream_unavailable",
            ) from exc
        return {
            "object": "list",
            "data": [
                {
                    "id": model["id"],
                    "object": "model",
                    "created": 0,
                    "owned_by": "kevinbellm",
                }
                for model in catalog["models"]
            ],
        }

    @application.post("/v1/chat/completions")
    async def openai_chat_completions(
        request: Request,
        user: Annotated[User, Depends(require_api_user)],
    ) -> Response:
        try:
            payload = await request.json()
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise OpenAIHTTPException(
                400,
                "The request body is not valid JSON",
                error_type="invalid_request_error",
                code="invalid_json",
            ) from exc
        try:
            body = validate_chat_body(payload, configured)
        except GatewayRequestError as exc:
            raise OpenAIHTTPException(
                400,
                exc.message,
                error_type="invalid_request_error",
                code="invalid_request",
                param=exc.param,
            ) from exc
        loop = asyncio.get_running_loop()
        inference_deadline = loop.time() + configured.chat_deadline_seconds

        rate = await chat_limiter.check(f"user:{user.id}")
        if not rate.allowed:
            raise OpenAIHTTPException(
                429,
                "Too many chat requests; try again shortly",
                error_type="rate_limit_error",
                code="rate_limit_exceeded",
                headers={"Retry-After": str(rate.retry_after)},
            )
        await answers.make_room()
        if request.app.state.chat_admission.locked():
            raise OpenAIHTTPException(
                503,
                "The local model queue is full; try again shortly",
                error_type="server_error",
                code="queue_full",
                headers={"Retry-After": "10"},
            )

        async with asyncio.timeout_at(inference_deadline):
            await request.app.state.chat_admission.acquire()
        slot_acquired = False
        handed_off = False
        released = False
        upstream: httpx.Response | None = None
        task = asyncio.current_task()
        active = request.app.state.active_chats.setdefault(user.id, set())
        if task is not None:
            active.add(task)

        def release_resources() -> None:
            nonlocal released
            if released:
                return
            released = True
            if slot_acquired:
                request.app.state.chat_slots.release()
            request.app.state.chat_admission.release()
            if task is not None:
                active.discard(task)
            if not active:
                request.app.state.active_chats.pop(user.id, None)

        try:
            try:
                async with asyncio.timeout_at(inference_deadline):
                    catalog = await installed_models(
                        request.app.state.http, configured
                    )
            except AssistantError as exc:
                raise OpenAIHTTPException(
                    502,
                    "The local model service is unavailable",
                    error_type="server_error",
                    code="upstream_unavailable",
                ) from exc
            installed_ids = {model["id"] for model in catalog["models"]}
            if body["model"] not in installed_ids:
                raise OpenAIHTTPException(
                    404,
                    "The requested model is not installed",
                    error_type="invalid_request_error",
                    code="model_not_found",
                    param="model",
                )

            try:
                queue_timeout_deadline = (
                    loop.time() + configured.chat_queue_timeout_seconds
                )
                queue_deadline = min(
                    inference_deadline,
                    queue_timeout_deadline,
                )
                async with asyncio.timeout_at(queue_deadline):
                    await request.app.state.chat_slots.acquire()
                slot_acquired = True
            except TimeoutError as exc:
                if inference_deadline <= queue_timeout_deadline:
                    raise
                raise OpenAIHTTPException(
                    503,
                    "The local model remained busy; try again shortly",
                    error_type="server_error",
                    code="queue_timeout",
                    headers={"Retry-After": "10"},
                ) from exc

            # A revoked or expired token must not start work after waiting in queue.
            async with asyncio.timeout_at(inference_deadline):
                live_user = await database.user_for_api_token(
                    request.state.api_token, touch=False
                )
            if live_user is None or live_user.id != user.id:
                raise OpenAIHTTPException(
                    401,
                    "Invalid or expired API key",
                    error_type="authentication_error",
                    code="invalid_api_key",
                    headers={"WWW-Authenticate": 'Bearer realm="KevinBeLLM"'},
                )

            try:
                async with asyncio.timeout_at(inference_deadline):
                    upstream = await open_upstream_chat(
                        request.app.state.http, configured, body
                    )
            except httpx.HTTPError as exc:
                raise OpenAIHTTPException(
                    502,
                    "The local model service is unavailable",
                    error_type="server_error",
                    code="upstream_unavailable",
                ) from exc

            if not 200 <= upstream.status_code < 300:
                response_to_close = upstream
                upstream = None
                await _close_upstream_response(response_to_close)
                raise OpenAIHTTPException(
                    502,
                    "The local model service rejected the request",
                    error_type="server_error",
                    code="upstream_rejected",
                )

            content_type = upstream.headers.get("content-type", "").split(";", 1)[0].lower()
            if body["stream"]:
                if content_type != "text/event-stream":
                    response_to_close = upstream
                    upstream = None
                    await _close_upstream_response(response_to_close)
                    raise OpenAIHTTPException(
                        502,
                        "The local model returned an invalid streaming response",
                        error_type="server_error",
                        code="invalid_upstream_response",
                    )
                stream_response = upstream
                stream_cleaned = False

                async def event_stream() -> AsyncIterator[bytes]:
                    received = 0
                    try:
                        async with asyncio.timeout_at(inference_deadline):
                            async for chunk in stream_response.aiter_bytes():
                                received += len(chunk)
                                if received > OPENAI_MAX_RESPONSE_BYTES:
                                    return
                                yield chunk
                    except Exception:
                        return

                async def cleanup_stream() -> None:
                    nonlocal stream_cleaned
                    if stream_cleaned:
                        return
                    stream_cleaned = True
                    # Return scarce capacity even if the transport cannot close.
                    release_resources()
                    await _close_upstream_response(stream_response)

                managed_response = ManagedStreamingResponse(
                    event_stream(),
                    cleanup=cleanup_stream,
                    media_type="text/event-stream",
                    headers={
                        "Cache-Control": "no-store",
                        "Connection": "keep-alive",
                        "X-Accel-Buffering": "no",
                        "X-Request-ID": _request_id(request),
                    },
                )
                handed_off = True
                return managed_response

            if content_type != "application/json":
                response_to_close = upstream
                upstream = None
                await _close_upstream_response(response_to_close)
                raise OpenAIHTTPException(
                    502,
                    "The local model returned an invalid response",
                    error_type="server_error",
                    code="invalid_upstream_response",
                )
            try:
                async with asyncio.timeout_at(inference_deadline):
                    content = await read_upstream_json(upstream)
            except (GatewayRequestError, httpx.HTTPError) as exc:
                raise OpenAIHTTPException(
                    502,
                    "The local model returned an invalid response",
                    error_type="server_error",
                    code="invalid_upstream_response",
                ) from exc
            finally:
                response_to_close = upstream
                upstream = None
                await _close_upstream_response(response_to_close)
            return Response(content=content, media_type="application/json")
        except TimeoutError as exc:
            raise OpenAIHTTPException(
                504,
                "The chat request reached its safety deadline",
                error_type="server_error",
                code="request_timeout",
            ) from exc
        finally:
            if not handed_off:
                response_to_close = upstream
                upstream = None
                release_resources()
                if response_to_close is not None:
                    await _close_upstream_response(response_to_close)

    @application.get("/")
    async def root(request: Request) -> Response:
        user, _token = await optional_user(request)
        if user is None:
            return RedirectResponse("/login", status_code=302)
        index = _safe_static_file(STATIC_DIR / "index.html", STATIC_DIR)
        if index:
            return HTMLResponse(pages[index])
        return JSONResponse({"authenticated": True, "service": "assistant-web"})

    @application.get("/login")
    async def login_page(request: Request) -> Response:
        user, _token = await optional_user(request)
        if user is not None:
            return RedirectResponse("/", status_code=302)
        page = _safe_static_file(STATIC_DIR / "login.html", STATIC_DIR)
        if page:
            return HTMLResponse(pages[page])
        return JSONResponse({"authenticated": False, "message": "Sign in to continue"})

    @application.get("/{asset_path:path}")
    async def static_asset(request: Request, asset_path: str) -> Response:
        if asset_path.startswith(("api/", "v1/")):
            raise HTTPException(status_code=404, detail="Not found")
        candidate = _safe_static_file(STATIC_DIR / asset_path, STATIC_DIR)
        if candidate:
            if candidate.suffix.lower() == ".html" and candidate.name != "login.html":
                user, _token = await optional_user(request)
                if user is None:
                    return RedirectResponse("/login", status_code=302)
            if candidate in pages:
                return HTMLResponse(pages[candidate])
            return FileResponse(candidate)
        raise HTTPException(status_code=404, detail="Not found")

    return application


app = create_app()
