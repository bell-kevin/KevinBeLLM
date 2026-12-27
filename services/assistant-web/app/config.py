# SPDX-License-Identifier: AGPL-3.0-or-later
"""Configuration with conservative, self-hosted defaults."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit


def _bounded_int(name: str, default: int, minimum: int, maximum: int) -> int:
    raw = os.getenv(name, str(default))
    try:
        value = int(raw)
    except ValueError as exc:
        raise RuntimeError(f"{name} must be an integer") from exc
    if not minimum <= value <= maximum:
        raise RuntimeError(f"{name} must be between {minimum} and {maximum}")
    return value


def _bool_env(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    value = raw.strip().casefold()
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off"}:
        return False
    raise RuntimeError(f"{name} must be a boolean")


def _http_url(name: str, default: str, *, loopback_only: bool = False) -> str:
    value = os.getenv(name, default).strip().rstrip("/")
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise RuntimeError(f"{name} must be an http(s) URL")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise RuntimeError(f"{name} must not contain credentials, a query, or a fragment")
    if loopback_only and parsed.hostname.lower() not in {"localhost", "127.0.0.1", "::1"}:
        raise RuntimeError(f"{name} must use a loopback host")
    return value


def _bounded_float(name: str, default: float, minimum: float, maximum: float) -> float:
    raw = os.getenv(name, str(default))
    try:
        value = float(raw)
    except ValueError as exc:
        raise RuntimeError(f"{name} must be a number") from exc
    if not minimum <= value <= maximum:
        raise RuntimeError(f"{name} must be between {minimum} and {maximum}")
    return value


def _inference_url() -> str:
    return _http_url(
        "INFERENCE_BASE_URL", "http://127.0.0.1:8080", loopback_only=True
    )


# llama.cpp injects this into the thinking block when a request's reasoning
# budget runs out, then closes the block so the model writes an answer with the
# remaining output allowance instead of returning empty content at max_tokens.
# Measured 2026-09-02 on the deployed Q5_K_S xhigh model: a 4,096-token budget
# cut an enumeration mid-way and the model still returned the correct answer.
DEFAULT_REASONING_BUDGET_MESSAGE = (
    "Thinking time is up. I will stop reasoning here and write the complete "
    "final answer now, using my best conclusions so far."
)
MAX_REASONING_BUDGET_MESSAGE_CHARS = 500


def _reasoning_budget_message() -> str:
    value = os.getenv("REASONING_BUDGET_MESSAGE", "").strip()
    if not value:
        return DEFAULT_REASONING_BUDGET_MESSAGE
    if len(value) > MAX_REASONING_BUDGET_MESSAGE_CHARS:
        raise RuntimeError(
            "REASONING_BUDGET_MESSAGE must be at most "
            f"{MAX_REASONING_BUDGET_MESSAGE_CHARS} characters"
        )
    return value


def _preferred_models() -> tuple[str, ...]:
    raw = (
        os.getenv("PREFERRED_MODELS")
        or os.getenv("MODEL_ORDER_LIST")
        or os.getenv("PINNED_MODELS")
        or ""
    ).strip()
    if not raw:
        return ()
    if raw.startswith("["):
        try:
            values = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise RuntimeError("MODEL_ORDER_LIST must be a JSON array") from exc
        if not isinstance(values, list) or not all(isinstance(item, str) for item in values):
            raise RuntimeError("MODEL_ORDER_LIST must contain only strings")
    else:
        values = raw.split(",")
    cleaned: list[str] = []
    for value in values:
        model = value.strip()
        if model and model not in cleaned:
            cleaned.append(model)
    return tuple(cleaned[:50])


@dataclass(frozen=True, slots=True)
class Settings:
    data_dir: Path
    public_url: str
    public_origin: str
    secure_cookie: bool
    source_url: str
    inference_base_url: str
    searxng_url: str
    live_tools_url: str
    default_model: str
    preferred_models: tuple[str, ...]
    session_ttl_seconds: int
    fetch_max_bytes: int
    tool_result_max_chars: int
    chat_concurrency: int
    chat_pending: int
    chat_queue_timeout_seconds: int
    chat_deadline_seconds: int
    fetch_deadline_seconds: int
    database_concurrency: int
    zoo_api_base_url: str = ""
    api_token_ttl_seconds: int = 30 * 24 * 3600
    zoo_max_output_tokens: int = 16_384
    zoo_context_window: int = 45_056
    zoo_enable_thinking: bool = True
    reasoning_budget_message: str = DEFAULT_REASONING_BUDGET_MESSAGE

    def __post_init__(self) -> None:
        if self.zoo_max_output_tokens >= self.zoo_context_window:
            raise RuntimeError(
                "ZOO_MAX_OUTPUT_TOKENS must be smaller than ZOO_CONTEXT_WINDOW"
            )


def load_settings() -> Settings:
    public_url = _http_url("PUBLIC_URL", "http://localhost:3000")
    parsed_public = urlsplit(public_url)
    public_origin = f"{parsed_public.scheme}://{parsed_public.netloc}".lower()
    inference_base_url = _inference_url()
    default_model = os.getenv("DEFAULT_MODEL", "kevinbellm-27b").strip()
    if not default_model or len(default_model) > 200:
        raise RuntimeError("DEFAULT_MODEL must be between 1 and 200 characters")
    default_zoo_api_base_url = f"{public_url.rstrip('/')}/v1"
    if parsed_public.hostname in {"localhost", "127.0.0.1", "::1"}:
        try:
            public_port = parsed_public.port
        except ValueError as exc:
            raise RuntimeError("PUBLIC_URL contains an invalid port") from exc
        port_suffix = f":{public_port}" if public_port is not None else ""
        public_path = parsed_public.path.rstrip("/")
        default_zoo_api_base_url = (
            f"{parsed_public.scheme}://127.0.0.1{port_suffix}{public_path}/v1"
        )
    zoo_api_base_url = _http_url("ZOO_API_BASE_URL", default_zoo_api_base_url)
    parsed_zoo = urlsplit(zoo_api_base_url)
    if not parsed_zoo.path.rstrip("/").endswith("/v1"):
        raise RuntimeError("ZOO_API_BASE_URL must end in /v1")
    if parsed_zoo.scheme != "https" and parsed_zoo.hostname not in {
        "localhost",
        "127.0.0.1",
        "::1",
    }:
        raise RuntimeError("ZOO_API_BASE_URL must use HTTPS unless it is loopback")
    return Settings(
        data_dir=Path(os.getenv("DATA_DIR", "/data")).expanduser().resolve(),
        public_url=public_url,
        public_origin=public_origin,
        secure_cookie=parsed_public.scheme == "https",
        source_url=_http_url(
            "SOURCE_URL", "https://github.com/bell-kevin/private-home-llm"
        ),
        inference_base_url=inference_base_url,
        searxng_url=_http_url(
            "SEARXNG_URL", "http://127.0.0.1:8888", loopback_only=True
        ),
        live_tools_url=_http_url(
            "LIVE_TOOLS_URL", "http://127.0.0.1:8090", loopback_only=True
        ),
        default_model=default_model,
        preferred_models=_preferred_models(),
        session_ttl_seconds=_bounded_int("SESSION_TTL_HOURS", 24 * 30, 1, 24 * 30) * 3600,
        fetch_max_bytes=_bounded_int("FETCH_MAX_BYTES", 2_097_152, 65_536, 4_194_304),
        tool_result_max_chars=_bounded_int("TOOL_RESULT_MAX_CHARS", 12_000, 2_000, 30_000),
        chat_concurrency=_bounded_int("CHAT_CONCURRENCY", 1, 1, 8),
        chat_pending=_bounded_int("CHAT_PENDING", 2, 0, 16),
        chat_queue_timeout_seconds=_bounded_int("CHAT_QUEUE_TIMEOUT_SECONDS", 30, 1, 120),
        chat_deadline_seconds=_bounded_int("CHAT_DEADLINE_SECONDS", 1_200, 60, 3_600),
        fetch_deadline_seconds=_bounded_int("FETCH_DEADLINE_SECONDS", 30, 5, 120),
        database_concurrency=_bounded_int("DATABASE_CONCURRENCY", 8, 1, 32),
        zoo_api_base_url=zoo_api_base_url,
        api_token_ttl_seconds=(
            _bounded_int("ZOO_TOKEN_TTL_DAYS", 30, 1, 365) * 24 * 3600
        ),
        zoo_max_output_tokens=_bounded_int(
            "ZOO_MAX_OUTPUT_TOKENS", 16_384, 256, 16_384
        ),
        zoo_context_window=_bounded_int(
            "ZOO_CONTEXT_WINDOW", 45_056, 4_096, 262_144
        ),
        zoo_enable_thinking=_bool_env("ZOO_ENABLE_THINKING", True),
        reasoning_budget_message=_reasoning_budget_message(),
    )


STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
