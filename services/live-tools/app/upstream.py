# SPDX-License-Identifier: AGPL-3.0-or-later
"""Bounded, read-only JSON requests to the fixed public data providers."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
from fastapi import HTTPException


MAX_UPSTREAM_BYTES = 2 * 1024 * 1024
RETRY_DELAY_SECONDS = 0.3


async def _read_json(
    client: httpx.AsyncClient, url: str, params: dict[str, Any] | None
) -> Any:
    async with client.stream("GET", url, params=params) as response:
        response.raise_for_status()
        content_length = response.headers.get("content-length")
        if (
            content_length
            and content_length.isdigit()
            and int(content_length) > MAX_UPSTREAM_BYTES
        ):
            raise ValueError("upstream response exceeds the safe size limit")
        body = bytearray()
        async for chunk in response.aiter_bytes():
            body.extend(chunk)
            if len(body) > MAX_UPSTREAM_BYTES:
                raise ValueError("upstream response exceeds the safe size limit")
    return json.loads(body)


async def get_json(
    client: httpx.AsyncClient,
    url: str,
    params: dict[str, Any] | None = None,
    *,
    provider: str,
    timeout: float = 8.0,
    attempts: int = 2,
    missing: bool = False,
) -> Any:
    """Read one JSON document, or fail with a sentence that names the provider.

    The assistant passes that sentence to the model, so an answer can say which
    source did not respond instead of guessing. A dropped connection or a server
    error gets one more try. ``missing=True`` returns None for a 404, which is how
    several providers say that they have no such entry.
    """
    for attempt in range(1, attempts + 1):
        try:
            async with asyncio.timeout(timeout):
                return await _read_json(client, url, params)
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            if status == 404 and missing:
                return None
            if status == 429:
                raise HTTPException(
                    status_code=502,
                    detail=f"{provider} is refusing requests for now because its limit was reached",
                ) from exc
            if status < 500 or attempt == attempts:
                raise HTTPException(
                    status_code=502, detail=f"{provider} refused or failed the request"
                ) from exc
        except (httpx.HTTPError, TimeoutError) as exc:
            if attempt == attempts:
                raise HTTPException(
                    status_code=502, detail=f"{provider} could not be reached just now"
                ) from exc
        except ValueError as exc:
            # Undecodable or invalid JSON, and responses over the size limit.
            raise HTTPException(
                status_code=502, detail=f"{provider} returned data that could not be read"
            ) from exc
        await asyncio.sleep(RETRY_DELAY_SECONDS)
    raise AssertionError("unreachable")
