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
# How long engines are left alone after none of them gave an answer. SearXNG itself waits
# longer with some, and with others not at all.
REFUSED_SECONDS = 600.0
PAUSE_SECONDS = 1.0
MAX_KEPT = 100


@dataclass(frozen=True, slots=True)
class Found:
    """The pages that a search listed, and the engines that gave no answer, with why."""

    pages: tuple[dict[str, str], ...] = ()
    failed: dict[str, str] = field(default_factory=dict)


class Searches:
    """What all answers share: one search at a time, none twice within ten minutes, and none
    at all for ten minutes after every engine refused.

    The results are kept in memory only, for as long as the server runs.
    """

    def __init__(self, pause_seconds: float = PAUSE_SECONDS) -> None:
        self._pause_seconds = pause_seconds
        self._kept: OrderedDict[tuple[str, str], tuple[float, Found]] = OrderedDict()
        self._refused: dict[str, tuple[float, Found]] = {}
        self._one_at_a_time = asyncio.Lock()
        self._last = 0.0

    async def ask(
        self, category: str, query: str, search: Callable[[], Awaitable[Found]]
    ) -> Found:
        key = (category, " ".join(query.casefold().split()))
        async with self._one_at_a_time:
            for kept in (self._kept.get(key), self._refused.get(category)):
                if kept and time.monotonic() < kept[0]:
                    return kept[1]
            wait = self._last + self._pause_seconds - time.monotonic()
            if self._last and wait > 0:
                await asyncio.sleep(wait)
            try:
                found = await search()
            finally:
                self._last = time.monotonic()
            if found.failed and not found.pages:
                self._refused[category] = (self._last + REFUSED_SECONDS, found)
                return found
            self._kept[key] = (self._last + KEEP_SECONDS, found)
            self._kept.move_to_end(key)
            while len(self._kept) > MAX_KEPT:
                self._kept.popitem(last=False)
            return found
