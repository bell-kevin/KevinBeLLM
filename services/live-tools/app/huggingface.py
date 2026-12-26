# SPDX-License-Identifier: AGPL-3.0-or-later
"""What people use on Hugging Face right now, with release dates.

The Hub's own lists are not directly usable for that. A search only matches words in a
repository's name, so "best open-weight LLM" finds nothing and "instruct" finds the models
of two years ago. Most new general models are filed under image-text-to-text rather than
text-generation, and half of either list is the same model again, repacked by others.
"""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime
from typing import Any

import httpx
from fastapi import HTTPException

from .upstream import get_json


API_URL = "https://huggingface.co/api/models"
_CHAT_TASKS = ("text-generation", "image-text-to-text")
_FIELDS = (
    "author",
    "createdAt",
    "downloads",
    "gated",
    "gguf",
    "lastModified",
    "likes",
    "pipeline_tag",
    "safetensors",
    "tags",
    "trendingScore",
)
_SORT_KEYS = {
    "trending": "trendingScore",
    "downloads": "downloads",
    "likes": "likes",
    # Sorted by date alone, the Hub lists whatever was uploaded in the last minute.
    "newest": "trendingScore",
}
# Words that say what kind of thing is wanted, and are in few names that people look for.
_GENERIC_WORDS = frozenset(
    """a ai and best chat current currently downloaded face for free generation gguf good hugging
    huggingface in instruct language large latest llm llms local model models most new newest now
    of on open opensource popular promising recent release released releases source text
    text-generation the to top trending weight weights""".split()
)


def name_words(query: str | None) -> str | None:
    """The part of a query that can be in a model's name: "best Qwen models" is "Qwen"."""
    words = [
        word
        for word in (query or "").replace(",", " ").split()
        if not re.fullmatch(r"20\d\d", word)
        and not all(part in _GENERIC_WORDS for part in word.casefold().split("-"))
    ]
    return " ".join(words) or None


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _count(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _score(item: dict[str, Any]) -> float:
    value = item.get("trendingScore")
    return float(value) if isinstance(value, int | float) else 0.0


def _tags(item: dict[str, Any]) -> list[str]:
    tags = item.get("tags")
    return [tag for tag in tags if isinstance(tag, str)] if isinstance(tags, list) else []


def _tagged(item: dict[str, Any], prefix: str) -> str | None:
    return next((tag.removeprefix(prefix) for tag in _tags(item) if tag.startswith(prefix)), None)


def _date(value: Any) -> str | None:
    return value[:10] if isinstance(value, str) and re.match(r"\d{4}-\d\d-\d\d", value) else None


def _size(item: dict[str, Any]) -> str | None:
    """The number of parameters, the way model names write it: 27B, 4.5B, 350M.

    A size in the name goes first: the count of stored weights is often higher, and an
    answer that calls Qwen4-35B a 57B model looks wrong.
    """
    if named := re.search(r"(?<![\w.])E?(\d+(?:\.\d+)?[BM])(?![a-z0-9])", item["id"], re.IGNORECASE):
        return named.group(1).upper()
    total = _count(_dict(item.get("safetensors")).get("total")) or _count(
        _dict(item.get("gguf")).get("total")
    )
    for unit, suffix in ((10**9, "B"), (10**6, "M")):
        if total >= unit:
            amount = total / unit
            return f"{amount:.0f}{suffix}" if amount >= 10 else f"{amount:.1f}{suffix}"
    return None


def describe(item: dict[str, Any]) -> dict[str, Any]:
    model_id = item["id"]
    task = item.get("pipeline_tag")
    entry = {
        "model_id": model_id,
        "url": f"https://huggingface.co/{model_id}",
        "released": _date(item.get("createdAt")),
        "updated": _date(item.get("lastModified")),
        "parameters": _size(item),
        "reads": "text and images" if task == "image-text-to-text" else None,
        "downloads_last_30_days": _count(item.get("downloads")),
        "likes": _count(item.get("likes")),
        "trending_score": round(_score(item)) or None,
        "license": _tagged(item, "license:"),
        "repacked_from": _tagged(item, "base_model:quantized:"),
        "trained_from": _tagged(item, "base_model:finetune:"),
        "runs_in_llama_cpp": "gguf" in _tags(item),
        "needs_approval_to_download": bool(item.get("gated")),
    }
    return {key: value for key, value in entry.items() if value is not None and value is not False}


async def _listing(
    client: httpx.AsyncClient, task: str, query: str | None, sort_by: str, limit: int
) -> list[dict[str, Any]]:
    payload = await get_json(
        client,
        API_URL,
        {
            **({"search": query} if query else {}),
            "filter": task,
            "sort": _SORT_KEYS[sort_by],
            "direction": -1,
            "limit": limit,
            "expand[]": list(_FIELDS),
        },
        provider="Hugging Face",
        timeout=15.0,
    )
    if not isinstance(payload, list):
        raise HTTPException(status_code=502, detail="Hugging Face returned an unexpected response")
    return [
        item for item in payload if isinstance(item, dict) and isinstance(item.get("id"), str)
    ]


async def search_models(
    client: httpx.AsyncClient,
    query: str | None,
    sort_by: str,
    require_gguf: bool,
    limit: int,
) -> dict[str, Any]:
    asked = (query or "").strip() or None
    names = name_words(asked)
    require_gguf = require_gguf or bool(asked and re.search(r"\bgguf\b", asked, re.IGNORECASE))

    fetched = 60  # Enough for the copies that fall out.
    lists = await asyncio.gather(
        *(
            _listing(client, task, names, sort_by, fetched)
            for task in (("gguf",) if require_gguf else _CHAT_TASKS)
        )
    )
    found = {
        item["id"]: item
        for listing in lists
        for item in listing
        if item.get("pipeline_tag") in (*_CHAT_TASKS, None)
    }
    rows = list(found.values())
    left_out = 0
    if not require_gguf:
        originals = [row for row in rows if not _tagged(row, "base_model:quantized:")]
        if originals:
            left_out = len(rows) - len(originals)
            rows = originals
    if sort_by == "newest":
        # Dates decide among the models that got noticed, or test uploads come first.
        rows = sorted(rows, key=_score, reverse=True)[: 3 * limit]
        rows.sort(key=lambda row: str(row.get("createdAt") or ""), reverse=True)
    elif sort_by == "trending":
        rows.sort(key=_score, reverse=True)
    else:
        rows.sort(key=lambda row: _count(row.get(sort_by)), reverse=True)
    if not rows:
        raise HTTPException(
            status_code=404,
            detail=(
                f"No model or maker on Hugging Face has '{names}' in its name. Leave query out "
                "for the overall list."
                if names
                else "Hugging Face listed no models"
            ),
        )

    notes = [
        {
            "trending": "Ranked by Hugging Face's own trending score, which follows recent interest.",
            "downloads": "Ranked by downloads in the last 30 days. Old models can rank high.",
            "likes": "Ranked by likes since release, which favors older models.",
            "newest": "The most recently released among the ones that are trending.",
        }[sort_by],
        "Take release dates from here, not from memory.",
        "A rank is not a quality test, and what a repository says about itself is unverified.",
    ]
    if asked and names != asked:
        notes.append(
            f"The search only matches names, so it looked for '{names}' instead of '{asked}'."
            if names
            else f"The search only matches names, so '{asked}' was left out: this is the overall list."
        )
    if left_out:
        notes.append("Repacked copies of the same models are left out.")
    return {
        "retrieved_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "ranked_by": sort_by,
        "models": [describe(row) for row in rows[:limit]],
        "note": " ".join(notes),
        "sources": [{"name": "Hugging Face", "url": "https://huggingface.co/models"}],
    }
