# SPDX-License-Identifier: AGPL-3.0-or-later
"""Go easy on the search engines.

They are asked from one address at home, as a person would, and refuse an address that
asks too often. A model with a question can put eight searches out within a minute, some
of them in the same words.
"""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field


KEEP_SECONDS = 600.0
# How long an engine is left alone after it refused. SearXNG itself waits longer with some,
# and with others not at all.
REFUSED_SECONDS = 600.0
PAUSE_SECONDS = 1.0
MAX_KEPT = 100
# SearXNG's words for an engine that turned this server away. Its other ones, such as
# "timeout", say nothing about the next search.
_REFUSALS = ("captcha", "too many requests", "access denied")


@dataclass(frozen=True, slots=True)
class Found:
    """The pages that a search listed, and the engines that gave no answer, with why."""

    pages: tuple[dict[str, str], ...] = ()
    failed: dict[str, str] = field(default_factory=dict)


class Searches:
    """What all answers share: one search at a time, none twice within ten minutes, and none
    at all for ten minutes with an engine that refused.

    Each engine rests by itself. One that answered, even with nothing, is asked again.
    The results are kept in memory only, for as long as the server runs.
    """

    def __init__(self, pause_seconds: float = PAUSE_SECONDS) -> None:
        self._pause_seconds = pause_seconds
        self._kept: OrderedDict[tuple[str, str], tuple[float, Found]] = OrderedDict()
        self._resting: dict[tuple[str, str], tuple[float, str]] = {}
        self._one_at_a_time = asyncio.Lock()
        self._last = 0.0

    async def ask(
        self,
        category: str,
        query: str,
        search: Callable[[tuple[str, ...]], Awaitable[Found]],
    ) -> Found:
        """What ``search`` finds. It is given the engines to leave alone."""
        key = (category, " ".join(query.casefold().split()))
        async with self._one_at_a_time:
            kept = self._kept.get(key)
            if kept and time.monotonic() < kept[0]:
                return kept[1]
            wait = self._last + self._pause_seconds - time.monotonic()
            if self._last and wait > 0:
                await asyncio.sleep(wait)
            resting = self._resting_engines(category)
            try:
                answer = await search(tuple(resting))
            finally:
                self._last = time.monotonic()
            for engine, reason in answer.failed.items():
                if _refused(reason) and engine not in resting:
                    self._resting[category, engine] = (self._last + REFUSED_SECONDS, reason)
            found = Found(answer.pages, resting | answer.failed)
            if found.pages or all(map(_refused, answer.failed.values())):
                self._keep(key, found)
            return found

    def _resting_engines(self, category: str) -> dict[str, str]:
        return {
            engine: reason
            for (of, engine), (until, reason) in self._resting.items()
            if of == category and time.monotonic() < until
        }

    def _keep(self, key: tuple[str, str], found: Found) -> None:
        self._kept[key] = (self._last + KEEP_SECONDS, found)
        self._kept.move_to_end(key)
        while len(self._kept) > MAX_KEPT:
            self._kept.popitem(last=False)


def _refused(reason: str) -> bool:
    return any(refusal in reason.casefold() for refusal in _REFUSALS)
