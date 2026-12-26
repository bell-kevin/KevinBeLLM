# SPDX-License-Identifier: AGPL-3.0-or-later
from __future__ import annotations

import asyncio
import time

import pytest

from app import searches
from app.searches import Found, Searches


def _answers(found: Found, asked: list[float]):
    async def search() -> Found:
        asked.append(time.monotonic())
        return found

    return search


def test_the_same_words_are_searched_once() -> None:
    async def run() -> None:
        desk = Searches(pause_seconds=0)
        asked: list[float] = []
        found = Found(pages=({"title": "A"},))
        search = _answers(found, asked)
        assert await desk.ask("general", "Bowl games  today", search) is found
        assert await desk.ask("general", "bowl games today", search) is found
        assert len(asked) == 1
        # The news is another search, and so are other words.
        await desk.ask("news", "bowl games today", search)
        await desk.ask("general", "bowl games tomorrow", search)
        assert len(asked) == 3

    asyncio.run(run())


def test_searches_wait_for_each_other() -> None:
    async def run() -> None:
        desk = Searches(pause_seconds=0.05)
        asked: list[float] = []
        search = _answers(Found(), asked)
        await asyncio.gather(*(desk.ask("general", f"words {n}", search) for n in range(4)))
        assert len(asked) == 4
        assert all(later - earlier >= 0.045 for earlier, later in zip(asked, asked[1:]))

    asyncio.run(run())


def test_engines_that_refused_are_left_alone_for_a_while(monkeypatch) -> None:
    now = [1_000.0]
    monkeypatch.setattr("app.searches.time.monotonic", lambda: now[0])

    async def run() -> None:
        desk = Searches(pause_seconds=0)
        asked: list[float] = []
        refused = Found(failed={"brave": "too many requests", "duckduckgo": "CAPTCHA"})
        assert await desk.ask("general", "words", _answers(refused, asked)) is refused
        # Other words would only meet the same refusal.
        assert await desk.ask("general", "other words", _answers(Found(), asked)) is refused
        assert len(asked) == 1
        # The news has engines of its own.
        await desk.ask("news", "words", _answers(Found(), asked))
        assert len(asked) == 2
        now[0] += searches.REFUSED_SECONDS + 1
        found = Found(pages=({"title": "A"},))
        assert await desk.ask("general", "words", _answers(found, asked)) is found

    asyncio.run(run())


@pytest.mark.parametrize(
    ("found", "kept_for"),
    [
        (Found(pages=({"title": "A"},), failed={"brave": "CAPTCHA"}), searches.KEEP_SECONDS),
        (Found(), searches.KEEP_SECONDS),
    ],
)
def test_results_are_kept_for_a_while(monkeypatch, found: Found, kept_for: float) -> None:
    now = [1_000.0]
    monkeypatch.setattr("app.searches.time.monotonic", lambda: now[0])

    async def run() -> None:
        desk = Searches(pause_seconds=0)
        asked: list[float] = []
        search = _answers(found, asked)
        await desk.ask("general", "words", search)
        now[0] += kept_for - 1
        await desk.ask("general", "words", search)
        assert len(asked) == 1
        now[0] += 2
        await desk.ask("general", "words", search)
        assert len(asked) == 2

    asyncio.run(run())


def test_a_search_that_breaks_is_not_kept_and_blocks_no_other() -> None:
    async def run() -> None:
        desk = Searches(pause_seconds=0)

        async def breaks() -> Found:
            raise RuntimeError("the search service is down")

        with pytest.raises(RuntimeError):
            await desk.ask("general", "words", breaks)
        asked: list[float] = []
        await desk.ask("general", "words", _answers(Found(), asked))
        assert len(asked) == 1

    asyncio.run(run())


def test_only_so_many_results_are_kept(monkeypatch) -> None:
    monkeypatch.setattr("app.searches.MAX_KEPT", 2)

    async def run() -> None:
        desk = Searches(pause_seconds=0)
        asked: list[float] = []
        for words in ("a", "b", "c", "a"):
            await desk.ask("general", words, _answers(Found(), asked))
        assert len(asked) == 4

    asyncio.run(run())
