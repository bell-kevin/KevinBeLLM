# SPDX-License-Identifier: AGPL-3.0-or-later
"""An answer keeps going, and stays readable, while its page is away."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from typing import Any

from app import answers as answers_module
from app.answers import Answer, AnswerStore


SESSION = b"one session"
ANSWER_ID = "a" * 32


class Script:
    """Work that says one thing at a time, when the test lets it."""

    def __init__(self, answer: Answer):
        self.answer = answer
        self.ended = 0
        self.cancelled = False
        self._steps: asyncio.Queue[tuple[str, dict[str, Any]] | None] = asyncio.Queue()
        answer.run(self._work(), self._on_end)

    async def _work(self) -> None:
        try:
            while (step := await self._steps.get()) is not None:
                await self.answer.emit(*step)
        except asyncio.CancelledError:
            self.cancelled = True
            raise

    def _on_end(self) -> None:
        self.ended += 1

    async def say(self, event: str, **payload: Any) -> None:
        self._steps.put_nowait((event, payload))
        await settle()

    async def finish(self, content: str) -> None:
        await self.say("done", content=content, model="m", sources=[])
        self._steps.put_nowait(None)
        await settle()


async def settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


def parse(frame: str) -> tuple[str, dict[str, Any]]:
    event, data = frame.rstrip("\n").split("\n")
    return event.removeprefix("event: "), json.loads(data.removeprefix("data: "))


class Page:
    """A connection that collects what it is sent."""

    def __init__(self, answer: Answer, *, returning: bool = False):
        self.answer = answer
        self.received: list[tuple[str, dict[str, Any]]] = []
        answer.attach()
        self.task = asyncio.create_task(self._read(returning))

    async def _read(self, returning: bool) -> None:
        try:
            async for frame in self.answer.read(from_start=returning, heartbeat="test"):
                if not frame.startswith(":"):
                    self.received.append(parse(frame))
        finally:
            self.answer.detach()

    async def leave(self) -> None:
        await settle()
        self.task.cancel()
        await asyncio.wait({self.task})


def run(test: Callable[[], Awaitable[None]]) -> None:
    asyncio.run(asyncio.wait_for(test(), timeout=5))


def test_the_answer_goes_on_after_its_page_leaves_and_is_complete_on_return() -> None:
    async def exercise() -> None:
        store = AnswerStore()
        answer = Answer(1, model="m", question="Why?")
        store.add(SESSION, ANSWER_ID, answer)
        script = Script(answer)
        page = Page(answer)
        await script.say("status", message="Asking")
        await script.say("tool", name="Web search", query="why")
        await script.say("reasoning", content="Let me ")
        await script.say("delta", content="A preamble")
        await page.leave()

        await script.say("reasoning", content="think.")
        await script.say("reset")
        await script.say("delta", content="Because ")
        await script.say("delta", content="it")

        returned = Page(answer, returning=True)
        await settle()
        assert returned.received == [
            (
                "snapshot",
                {
                    "model": "m",
                    "question": "Why?",
                    "status": "Asking",
                    "tools": [{"name": "Web search", "query": "why"}],
                    "reasoning": "Let me think.",
                    "content": "Because it",
                },
            )
        ]
        await script.say("delta", content=" is.")
        await script.finish("Because it is.")
        await asyncio.wait({returned.task})
        assert [event for event, _ in returned.received] == ["snapshot", "delta", "done"]
        assert script.ended == 1 and not script.cancelled

        # The same again for a page that only comes back once it is over.
        late = Page(store.get(SESSION, ANSWER_ID), returning=True)
        await asyncio.wait({late.task})
        assert late.received[0][1]["content"] == "Because it is."
        assert late.received[1] == ("done", {"content": "Because it is.", "model": "m", "sources": []})
        await store.close()
        assert len(store) == 0

    run(exercise)


def test_a_failed_answer_can_still_be_read_with_what_it_had() -> None:
    async def exercise() -> None:
        answer = Answer(1)
        script = Script(answer)
        await script.say("delta", content="Half of ")
        await script.say("error", message="The model stopped")
        script._steps.put_nowait(None)
        await settle()
        page = Page(answer, returning=True)
        await asyncio.wait({page.task})
        assert page.received[0][1]["content"] == "Half of "
        assert page.received[1:] == [("error", {"message": "The model stopped"})]
        answer.stop()

    run(exercise)


def test_an_answer_that_ends_before_the_first_read_is_still_sent() -> None:
    async def exercise() -> None:
        answer = Answer(1)
        script = Script(answer)
        answer.attach()
        reading = answer.read(from_start=False, heartbeat="test")
        await script.say("delta", content="Quick")
        await script.finish("Quick")
        assert answer.finished
        assert [parse(frame)[0] async for frame in reading] == ["delta", "done"]
        answer.stop()

    run(exercise)


def test_nothing_said_while_a_returning_page_catches_up_is_lost() -> None:
    async def exercise() -> None:
        answer = Answer(1)
        script = Script(answer)
        await script.say("delta", content="one ")
        answer.attach()
        reading = answer.read(from_start=True, heartbeat="test")
        assert parse(await anext(reading))[1]["content"] == "one "
        # The connection is still busy with the snapshot when the answer fails.
        await script.say("delta", content="two")
        await script.say("error", message="The model stopped")
        script._steps.put_nowait(None)
        await settle()
        assert [parse(frame) async for frame in reading] == [
            ("delta", {"content": "two"}),
            ("error", {"message": "The model stopped"}),
        ]
        answer.stop()

    run(exercise)


def test_stopping_ends_the_work_and_drops_what_was_not_sent() -> None:
    async def exercise() -> None:
        store = AnswerStore()
        answer = Answer(1)
        store.add(SESSION, ANSWER_ID, answer)
        script = Script(answer)
        await script.say("delta", content="one")
        answer.attach()
        reading = answer.read(from_start=False, heartbeat="test")
        assert parse(await anext(reading)) == ("delta", {"content": "one"})
        await script.say("delta", content="two")

        store.release(SESSION, ANSWER_ID)
        assert [frame async for frame in reading] == []
        await answer.wait_ended()
        await settle()
        assert script.cancelled and script.ended == 1
        assert store.get(SESSION, ANSWER_ID) is None

    run(exercise)


def test_work_that_is_cancelled_before_it_starts_still_gives_its_place_back() -> None:
    async def exercise() -> None:
        answer = Answer(1)
        script = Script(answer)
        answer.stop()
        await answer.wait_ended()
        await settle()
        assert script.ended == 1 and answer.finished

    run(exercise)


def test_without_an_id_the_answer_stops_with_its_connection() -> None:
    async def exercise() -> None:
        store = AnswerStore()
        answer = Answer(1, resumable=False)
        store.add(SESSION, ANSWER_ID, answer)
        script = Script(answer)
        page = Page(answer)
        await script.say("delta", content="one")
        await page.leave()
        await answer.wait_ended()
        await settle()
        assert script.cancelled and len(store) == 0

    run(exercise)


def test_an_answer_nobody_reads_does_not_run_or_stay_forever(monkeypatch) -> None:
    monkeypatch.setattr(answers_module, "UNREAD_SECONDS", 0.05)
    monkeypatch.setattr(answers_module, "KEEP_SECONDS", 0.05)

    async def exercise() -> None:
        store = AnswerStore()
        unread, finished, read = Answer(1), Answer(1), Answer(1)
        for number, answer in enumerate((unread, finished, read)):
            store.add(SESSION, str(number), answer)
        scripts = [Script(answer) for answer in (unread, finished, read)]
        await Page(unread).leave()
        # Coming back in time cancels the countdown.
        await Page(read).leave()
        page = Page(read, returning=True)
        await scripts[1].finish("All of it")
        assert len(store) == 3
        await asyncio.sleep(0.15)
        assert scripts[0].cancelled and not scripts[2].cancelled
        assert store.get(SESSION, "0") is None and store.get(SESSION, "1") is None
        assert store.get(SESSION, "2") is read
        await page.leave()
        await store.close()

    run(exercise)


def test_unread_answers_make_room_for_another_chat(monkeypatch) -> None:
    async def exercise() -> None:
        store = AnswerStore()
        left, watched = Answer(1), Answer(1)
        store.add(SESSION, "left", left)
        store.add(SESSION, "watched", watched)
        scripts = [Script(left), Script(watched)]
        await Page(left).leave()
        page = Page(watched)
        await settle()

        # Another session waits its turn while the page may still come back.
        await store.make_room(b"another session")
        assert not scripts[0].cancelled
        monkeypatch.setattr(answers_module, "YIELD_SECONDS", 0)
        await store.make_room(b"another session")
        # The slot is free by the time make_room returns, not some time after.
        assert scripts[0].cancelled
        assert not scripts[1].cancelled
        await page.leave()

        # A new question from the same session replaces the one it left, at once.
        monkeypatch.setattr(answers_module, "YIELD_SECONDS", 120)
        await store.make_room(SESSION)
        assert scripts[1].cancelled and len(store) == 0

    run(exercise)


def test_answers_are_kept_apart_and_bounded(monkeypatch) -> None:
    monkeypatch.setattr(answers_module, "KEEP_ANSWERS", 2)

    async def exercise() -> None:
        store = AnswerStore()
        for number in range(4):
            answer = Answer(1 + number % 2)
            store.add(SESSION, str(number), answer)
            await Script(answer).finish("Done")
            # Never one over the limit, not even until the next question.
            assert len(store) == min(number + 1, 2)
        assert store.get(SESSION, "1") is None
        assert store.get(SESSION, "2") is not None and store.get(SESSION, "3") is not None
        assert store.get(b"another session", "3") is None
        store.release(b"another session", "3")
        assert store.get(SESSION, "3") is not None
        store.stop_user(2)
        assert store.get(SESSION, "3") is None and store.get(SESSION, "2") is not None
        await store.close()

    run(exercise)


def test_overlapping_answers_stay_within_the_limit_and_the_newest_is_kept(monkeypatch) -> None:
    monkeypatch.setattr(answers_module, "KEEP_ANSWERS", 2)

    async def exercise() -> None:
        store = AnswerStore()
        other = b"another session"
        keys = [(SESSION, "long"), (SESSION, "a"), (other, "a"), (SESSION, "b"), (other, "b")]
        scripts = {}
        for key in keys:
            answer = Answer(1 if key[0] == SESSION else 2)
            store.add(*key, answer)
            scripts[key] = Script(answer)

        def kept() -> list[tuple[bytes, str]]:
            return [key for key in keys if (held := store.get(*key)) and held.finished]

        # Running answers do not count, and none of them is dropped for a finished one.
        assert len(store) == 5 and kept() == []
        await scripts[SESSION, "a"].finish("Mine")
        # A failed answer waits for its page like any other.
        await scripts[other, "a"].say("error", message="The model stopped")
        scripts[other, "a"]._steps.put_nowait(None)
        await settle()
        assert kept() == [(SESSION, "a"), (other, "a")]
        await scripts[SESSION, "b"].finish("Mine too")
        assert kept() == [(other, "a"), (SESSION, "b")]
        await scripts[other, "b"].finish("Theirs")
        assert kept() == [(SESSION, "b"), (other, "b")]
        assert store.get(SESSION, "long") is not None and not scripts[SESSION, "long"].cancelled

        # The first one asked is the last to finish. Its page has had no chance to come
        # back yet, so an answer that has waited longer goes instead.
        await scripts[SESSION, "long"].finish("At last")
        assert kept() == [(SESSION, "long"), (other, "b")] and len(store) == 2
        returned = Page(store.get(SESSION, "long"), returning=True)
        await asyncio.wait({returned.task})
        assert returned.received[-1][1]["content"] == "At last"
        # The same id in another session is another answer, or none.
        assert store.get(other, "long") is None and store.get(SESSION, "b") is None
        await store.close()
        assert len(store) == 0

    run(exercise)


def test_a_page_that_is_still_reading_gets_all_of_an_answer_that_is_dropped(monkeypatch) -> None:
    monkeypatch.setattr(answers_module, "KEEP_ANSWERS", 1)

    async def exercise() -> None:
        store = AnswerStore()
        slow = Answer(1)
        store.add(SESSION, "slow", slow)
        script = Script(slow)
        slow.attach()
        reading = slow.read(from_start=False, heartbeat="test")
        await script.say("delta", content="one ")
        assert parse(await anext(reading)) == ("delta", {"content": "one "})
        await script.say("delta", content="two")
        await script.finish("one two")

        newer = Answer(1)
        store.add(SESSION, "newer", newer)
        await Script(newer).finish("Newer")
        assert store.get(SESSION, "slow") is None and store.get(SESSION, "newer") is newer
        assert [parse(frame) async for frame in reading] == [
            ("delta", {"content": "two"}),
            ("done", {"content": "one two", "model": "m", "sources": []}),
        ]
        slow.detach()
        await store.close()

    run(exercise)
