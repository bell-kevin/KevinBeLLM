# SPDX-License-Identifier: AGPL-3.0-or-later
from __future__ import annotations

import asyncio
import time

import pytest

from app import searches
from app.searches import Found, Searches


def _answers(found: Found, asked: list[float]):
    async def search(_resting: tuple[str, ...]) -> Found:
        asked.append(time.monotonic())
        return found

    return search


def test_the_same_words_are_searched_once() -> None:
    async def run() -> None:
        desk = Searches(pause_seconds=0)
        asked: list[float] = []
        found = Found(pages=({"title": "A"},))
        search = _answers(found, asked)
        assert await desk.ask("general", "Bowl games  today", search) == found
        assert await desk.ask("general", "bowl games today", search) == found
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


def test_an_engine_that_refused_is_left_alone_for_a_while(monkeypatch) -> None:
    now = [1_000.0]
    monkeypatch.setattr("app.searches.time.monotonic", lambda: now[0])

    async def run() -> None:
        desk = Searches(pause_seconds=0)
        left_alone: list[tuple[str, ...]] = []

        def engines(**failed: str):
            async def search(resting: tuple[str, ...]) -> Found:
                left_alone.append(resting)
                asked = {name: why for name, why in failed.items() if name not in resting}
                return Found(failed=asked)

            return search

        refusals = {"brave": "Too many requests", "duckduckgo": "CAPTCHA", "google": "timeout"}
        assert (await desk.ask("general", "a", engines(**refusals))).failed == refusals
        # The engine that was only slow is asked again, and so are those of the news.
        found = await desk.ask("general", "b", engines(**refusals))
        assert found.failed == refusals
        await desk.ask("news", "a", engines())
        assert left_alone == [(), ("brave", "duckduckgo"), ()]
        now[0] += searches.REFUSED_SECONDS + 1
        assert (await desk.ask("general", "c", engines())).failed == {}
        assert left_alone[-1] == ()

    asyncio.run(run())


def test_one_search_without_results_does_not_stop_the_next(monkeypatch) -> None:
    """An engine that answered with nothing was once silenced along with those that refused."""

    async def run() -> None:
        desk = Searches(pause_seconds=0)
        asked: list[float] = []
        nothing = Found(failed={"brave.news": "too many requests"})
        found = Found(pages=({"title": "A"},))
        assert not (await desk.ask("news", "long words", _answers(nothing, asked))).pages
        assert (await desk.ask("news", "words", _answers(found, asked))).pages
        assert len(asked) == 2

    asyncio.run(run())


@pytest.mark.parametrize(
    ("found", "kept_for"),
    [
        (Found(pages=({"title": "A"},), failed={"brave": "CAPTCHA"}), searches.KEEP_SECONDS),
        (Found(), searches.KEEP_SECONDS),
        (Found(failed={"brave": "CAPTCHA"}), searches.KEEP_SECONDS),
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


def test_a_slow_engine_may_answer_the_same_words_a_moment_later() -> None:
    async def run() -> None:
        desk = Searches(pause_seconds=0)
        asked: list[float] = []
        slow = Found(failed={"brave": "CAPTCHA", "duckduckgo": "timeout"})
        await desk.ask("general", "words", _answers(slow, asked))
        await desk.ask("general", "words", _answers(slow, asked))
        assert len(asked) == 2

    asyncio.run(run())


def test_a_search_that_breaks_is_not_kept_and_blocks_no_other() -> None:
    async def run() -> None:
        desk = Searches(pause_seconds=0)

        async def breaks(_resting: tuple[str, ...]) -> Found:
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
