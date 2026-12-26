# SPDX-License-Identifier: AGPL-3.0-or-later
"""Bounded, read-only JSON requests to the fixed public data providers."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC
from email.utils import parsedate_to_datetime
from typing import Any

import httpx
from fastapi import HTTPException


MAX_UPSTREAM_BYTES = 2 * 1024 * 1024
MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_FILE_REDIRECTS = 3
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


def _is_github_file(url: httpx.URL) -> bool:
    """GitHub hands out a release's files from another host of its own."""
    return url.scheme == "https" and (
        url.host == "github.com" or url.host.endswith(".githubusercontent.com")
    )


async def _read_file(client: httpx.AsyncClient, url: str) -> tuple[bytes, str | None]:
    address = httpx.URL(url)
    for _ in range(MAX_FILE_REDIRECTS + 1):
        if not _is_github_file(address):
            raise ValueError("the file moved to another site")
        async with client.stream("GET", address, headers={"Accept": "*/*"}) as response:
            if response.is_redirect:
                address = address.join(response.headers["location"])
                continue
            response.raise_for_status()
            body = bytearray()
            async for chunk in response.aiter_bytes():
                body.extend(chunk)
                if len(body) > MAX_FILE_BYTES:
                    raise ValueError("the file exceeds the safe size limit")
            try:
                updated = parsedate_to_datetime(response.headers.get("last-modified", ""))
            except (TypeError, ValueError):
                return bytes(body), None
            return bytes(body), updated.astimezone(UTC).isoformat()
    raise ValueError("the file moved too often")


async def get_file(
    client: httpx.AsyncClient, url: str, *, provider: str, timeout: float = 15.0
) -> tuple[bytes, str | None]:
    """One published file of a GitHub release as it is, and when it was last changed."""
    try:
        async with asyncio.timeout(timeout):
            return await _read_file(client, url)
    except httpx.HTTPStatusError as exc:
        missing = exc.response.status_code == 404
        raise HTTPException(
            status_code=404 if missing else 502,
            detail=f"{provider} has no such table"
            if missing
            else f"{provider} refused or failed the request",
        ) from exc
    except (httpx.HTTPError, TimeoutError) as exc:
        raise HTTPException(
            status_code=502, detail=f"{provider} could not be reached just now"
        ) from exc
    except (KeyError, ValueError) as exc:
        raise HTTPException(
            status_code=502, detail=f"{provider} returned data that could not be read"
        ) from exc
