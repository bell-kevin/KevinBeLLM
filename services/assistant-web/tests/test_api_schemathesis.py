# SPDX-License-Identifier: AGPL-3.0-or-later
"""Send generated requests to every route and require that none of them crash it.

Schemathesis reads the OpenAPI description that FastAPI builds from the routes and
invents valid, invalid, and awkward requests from it. The deployed app publishes no
such description (``openapi_url=None``); it is built here, in memory, for the test.

Nothing leaves the process. The app is called directly instead of through a port, its
database is a temporary file, a stand-in answers for the model, and any attempt to open
a network connection fails the run.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import socket
import sqlite3
import tempfile
import time
from contextlib import closing
from functools import partial
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import pytest
import schemathesis
from argon2 import PasswordHasher
from fastapi import FastAPI
from hypothesis import HealthCheck, settings
from schemathesis.checks import not_a_server_error
from schemathesis.specs.openapi.checks import ignored_auth

from app.answers import Answer
from app.config import Settings
from app.database import Database
from app.main import create_app
from app.security import (
    API_TOKEN_PREFIX,
    SESSION_COOKIE,
    BoundedRateLimiter,
    csrf_token,
    session_digest,
)


EMAIL = "owner@example.test"
PASSWORD = "a-secure-test-password"
MODEL = "kevinbellm-27b"
MODEL_ORIGIN = "http://127.0.0.1:8080"
SESSION_TOKEN = "s" * 43
# Assembled here so the public-tree check never sees a complete credential.
API_TOKEN = API_TOKEN_PREFIX + "t" * 43
API_TOKEN_ID = 1
ANSWER_ID = "a" * 32

# Argon2 is slow on purpose. The cheapest setting keeps thousands of sign-ins quick.
CHEAP_HASHER = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)
PASSWORD_HASH = CHEAP_HASHER.hash(PASSWORD)

# The only routes that answer someone who is not signed in. A new route under /api or
# /v1 counts as protected until it is added here, so a forgotten sign-in check fails.
PUBLIC_API_ROUTES = {"/api/auth/login", "/api/auth/session"}

# The same requests every time, so a pull request never fails by chance.
REPEATABLE = settings(
    max_examples=100,
    derandomize=True,
    deadline=None,
    database=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.filter_too_much],
)


def _create_test_app(data_dir: Path) -> FastAPI:
    def generous_limiter(_requests: int, window_seconds: int) -> BoundedRateLimiter:
        return BoundedRateLimiter(1_000_000, window_seconds)

    # With the real limits, nearly every generated request would be answered 429.
    with patch("app.main.BoundedRateLimiter", generous_limiter):
        return create_app(
            Settings(
                data_dir=data_dir,
                public_url="http://testserver",
                public_origin="http://testserver",
                secure_cookie=False,
                source_url="https://example.org/source",
                inference_base_url=MODEL_ORIGIN,
                searxng_url="http://127.0.0.1:8888",
                live_tools_url="http://127.0.0.1:8090",
                default_model=MODEL,
                preferred_models=(),
                session_ttl_seconds=3600,
                fetch_max_bytes=65_536,
                tool_result_max_chars=4_000,
                # One slot and no queue: a chat that fails to give its slot back
                # turns the next one into a 503, which fails the run.
                chat_concurrency=1,
                chat_pending=0,
                chat_queue_timeout_seconds=1,
                chat_deadline_seconds=60,
                fetch_deadline_seconds=5,
                database_concurrency=2,
                zoo_api_base_url="https://api.example.test/v1",
            )
        )


# /v1/chat/completions checks its own JSON, so FastAPI's description says nothing about
# the body. This is the shape app/openai_gateway.py accepts.
_SHORT_TEXT = {"type": "string", "maxLength": 200}
_TOOL_NAME = {"type": "string", "pattern": "^[A-Za-z0-9_-]{1,128}$"}
_COMPLETION_BODY: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["model", "messages"],
    "properties": {
        "model": {**_SHORT_TEXT, "minLength": 1, "examples": [MODEL]},
        "messages": {
            "type": "array",
            "minItems": 1,
            "maxItems": 4,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["role", "content"],
                "properties": {
                    "role": {"enum": ["system", "developer", "user", "assistant", "tool"]},
                    "content": {
                        "anyOf": [
                            {"type": "string"},
                            {"type": "null"},
                            {
                                "type": "array",
                                "items": {
                                    "type": "object",
                                    "additionalProperties": False,
                                    "required": ["type", "text"],
                                    "properties": {
                                        "type": {"const": "text"},
                                        "text": {"type": "string"},
                                    },
                                },
                            },
                        ]
                    },
                    "name": _SHORT_TEXT,
                    "tool_call_id": _SHORT_TEXT,
                },
            },
        },
        "stream": {"type": "boolean"},
        "max_tokens": {"type": "integer", "minimum": 1, "maximum": 16_384},
        "temperature": {"type": "number", "minimum": 0, "maximum": 2},
        "top_p": {"type": "number", "minimum": 0, "maximum": 1},
        "top_k": {"type": "integer", "minimum": 0, "maximum": 262_144},
        "seed": {"type": "integer", "minimum": -(2**31), "maximum": 2**31 - 1},
        "stop": {"anyOf": [_SHORT_TEXT, {"type": "array", "maxItems": 8, "items": _SHORT_TEXT}]},
        "reasoning_effort": {"enum": ["none", "low", "medium", "high", "xhigh", "max"]},
        "response_format": {
            "type": "object",
            "required": ["type"],
            "properties": {"type": {"enum": ["text", "json_object"]}},
        },
        "tools": {
            "type": "array",
            "minItems": 1,
            "maxItems": 3,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["type", "function"],
                "properties": {
                    "type": {"const": "function"},
                    "function": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["name", "parameters"],
                        "properties": {
                            "name": _TOOL_NAME,
                            "description": {"type": "string"},
                            "parameters": {"type": "object"},
                        },
                    },
                },
            },
        },
        "tool_choice": {"enum": ["auto", "none", "required"]},
        "user": {"type": "string"},
    },
}


_PARAMETERS: dict[str, Any] = {
    "token_id": {"anyOf": [{"const": API_TOKEN_ID}, {"type": "integer"}]},
    "answer_id": {"anyOf": [{"const": ANSWER_ID}, {"type": "string", "minLength": 1}]},
    # A real page, any name up to the length Linux allows, and control characters.
    "asset_path": {
        "anyOf": [
            {"const": "index.html"},
            {"type": "string", "minLength": 1, "maxLength": 255},
            {"type": "string", "pattern": "^[\\x00-\\x1f]{1,8}$"},
        ]
    },
}


def _describe(application: FastAPI) -> dict[str, Any]:
    """FastAPI's description, plus what the code checks but FastAPI cannot see."""
    description = application.openapi()
    description["components"]["securitySchemes"] = {
        "session": {"type": "apiKey", "in": "cookie", "name": SESSION_COOKIE},
        "api_token": {"type": "http", "scheme": "bearer"},
    }
    for path, methods in description["paths"].items():
        for operation in methods.values():
            if path.startswith("/v1/"):
                operation["security"] = [{"api_token": []}]
            elif path.startswith("/api/") and path not in PUBLIC_API_ROUTES:
                operation["security"] = [{"session": []}]
    description["paths"]["/v1/chat/completions"]["post"]["requestBody"] = {
        "required": True,
        "content": {"application/json": {"schema": _COMPLETION_BODY}},
    }

    # Random text is never the right password or an installed model. With the right value
    # as an example, part of the requests get past the first check.
    bodies = description["components"]["schemas"]
    for body, field, value in (
        ("LoginBody", "email", EMAIL),
        ("LoginBody", "password", PASSWORD),
        ("ChangePasswordBody", "current_password", PASSWORD),
        ("ApiTokenCreateBody", "current_password", PASSWORD),
        ("ChatBody", "model", MODEL),
    ):
        bodies[body]["properties"][field]["examples"] = [value]
    for methods in description["paths"].values():
        for operation in methods.values():
            for parameter in operation.get("parameters", []):
                if parameter["name"] in _PARAMETERS:
                    parameter["schema"] = _PARAMETERS[parameter["name"]]
    return description


DATA_DIR = Path(tempfile.mkdtemp(prefix="kevinbellm-schemathesis-"))
application = _create_test_app(DATA_DIR)
description = _describe(application)
schema = schemathesis.openapi.from_dict(
    description,
    # Every credential here is made up, so a failure may show the whole request.
    config=schemathesis.Config.from_dict({"output": {"sanitization": {"enabled": False}}}),
)
schema.app = application

ROUTES_WITH_CSRF = [
    f"{method.upper()} {path}"
    for path, methods in description["paths"].items()
    for method, operation in methods.items()
    if any(item["name"] == "X-CSRF-Token" for item in operation.get("parameters", []))
]


# Every status each route answered with, to notice a route that only ever refuses.
answers: dict[str, set[int]] = {}


def _stand_in_model(request: httpx.Request) -> httpx.Response:
    """Answer like llama.cpp, and refuse anything the app should not be asking for."""
    if (request.method, str(request.url)) == ("GET", f"{MODEL_ORIGIN}/v1/models"):
        return httpx.Response(200, json={"data": [{"id": MODEL}]})
    assert (request.method, str(request.url)) == (
        "POST",
        f"{MODEL_ORIGIN}/v1/chat/completions",
    )
    if json.loads(request.content)["stream"]:
        chunk = {"choices": [{"delta": {"content": "Test answer"}, "finish_reason": "stop"}]}
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            text=f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n",
        )
    return httpx.Response(200, json={"choices": [{"message": {"content": "Test answer"}}]})


@pytest.fixture(scope="module", autouse=True)
def _isolated_app():
    connections: list[Any] = []

    def refuse(*address: Any, **_options: Any) -> None:
        connections.append(address)
        raise OSError("this test may not use the network")

    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr("app.security.PASSWORD_HASHER", CHEAP_HASHER)
        monkeypatch.setattr("app.security.DUMMY_PASSWORD_HASH", CHEAP_HASHER.hash("unused"))
        # Schemathesis starts the app again for each test, so replace what it starts with.
        monkeypatch.setattr(
            httpx,
            "AsyncClient",
            partial(httpx.AsyncClient, transport=httpx.MockTransport(_stand_in_model)),
        )
        monkeypatch.setattr(socket.socket, "connect", refuse)
        monkeypatch.setattr(socket.socket, "connect_ex", refuse)
        monkeypatch.setattr(socket, "getaddrinfo", refuse)

        async def create_account() -> None:
            database = Database(DATA_DIR, 3600)
            await database.initialize()
            await database.bootstrap_user(EMAIL, "Local Owner", PASSWORD_HASH)

        asyncio.run(create_account())
        yield
    shutil.rmtree(DATA_DIR, ignore_errors=True)
    assert not connections, f"the app tried to reach {connections[:3]}"
    refused = [route for route, statuses in answers.items() if min(statuses) >= 400]
    assert not refused, f"no request got through to {refused}, so they were not tested"


def _reset_account() -> None:
    """Undo what the previous request did, such as signing out or changing the password."""
    now = int(time.time())
    with closing(sqlite3.connect(DATA_DIR / "assistant.sqlite3")) as database, database:
        database.execute("UPDATE users SET password_hash = ?", (PASSWORD_HASH,))
        database.execute("DELETE FROM sessions")
        database.execute("DELETE FROM api_tokens")
        database.execute(
            "INSERT INTO sessions(token_hash, user_id, created_at, expires_at)"
            " SELECT ?, id, ?, ? FROM users",
            (session_digest(SESSION_TOKEN), now, now + 3600),
        )
        database.execute(
            "INSERT INTO api_tokens(id, token_hash, user_id, name, created_at, expires_at)"
            " SELECT ?, ?, id, 'Test token', ?, ? FROM users",
            (API_TOKEN_ID, session_digest(API_TOKEN), now, now + 3600),
        )
    asyncio.run(_leave_a_finished_answer())


async def _leave_a_finished_answer() -> None:
    answer = Answer(1, model=MODEL, question="Test question")
    application.state.answers.add(session_digest(SESSION_TOKEN), ANSWER_ID, answer)
    await answer.emit("done", {"model": MODEL, "sources": [], "content": "Test answer"})
    answer.finish()


def _credentials(case) -> dict[str, str]:
    """The one credential this route takes, so that ignored_auth can also leave it out."""
    if case.path.startswith("/v1/"):
        return {"Authorization": f"Bearer {API_TOKEN}"}
    return {"Cookie": f"{SESSION_COOKIE}={SESSION_TOKEN}"}


# The checks that compare answers with the documented ones are left out: the description
# is not published, so they would only report that FastAPI's defaults are incomplete.
@schema.parametrize()
@REPEATABLE
def test_generated_requests_never_crash_or_skip_the_sign_in(case) -> None:
    _reset_account()
    response = case.call_and_validate(
        checks=[not_a_server_error, ignored_auth],
        headers={**_credentials(case), "X-CSRF-Token": csrf_token(SESSION_TOKEN)},
        allow_redirects=False,
    )
    answers.setdefault(case.operation.label, set()).add(response.status_code)
    # A browser chat answers 200 before the model runs, so a later crash is in the stream.
    assert b"The chat request failed safely" not in response.content


@schema.include(name=ROUTES_WITH_CSRF).parametrize()
@settings(REPEATABLE, max_examples=20)
def test_wrong_csrf_tokens_are_refused(case) -> None:
    """The test above always sends the right token. This one never does."""
    # Nothing may get as far as the password or the model. Only a body that is too large
    # or is not even JSON is refused before the token.
    refusals = {
        400: "There was an error parsing the body",
        403: "CSRF validation failed",
        413: "Request body is too large",
        422: "Invalid request",
    }
    _reset_account()
    # Schemathesis rarely puts accents in a header, but anyone can send them.
    for token in ({}, {"X-CSRF-Token": "0" * 64}, {"X-CSRF-Token": "\u00e9" * 64}):
        response = case.call_and_validate(
            checks=[not_a_server_error],
            headers={**_credentials(case), **token},
            allow_redirects=False,
        )
        # Schemathesis also tries methods the route does not have.
        if case.method == case.operation.method.upper():
            assert response.json()["detail"] == refusals.get(response.status_code)
