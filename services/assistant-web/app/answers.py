# SPDX-License-Identifier: AGPL-3.0-or-later
"""Chat answers that outlive the connection that asked for them.

A phone that locks, switches apps, or changes networks drops the page's connection. The
answer used to stop with it. Here the model's work belongs to an ``Answer`` instead, and a
connection only reads from it, so the page can come back and pick the answer up.

Answers live in this process's memory and nowhere else. Only the browser session that
asked can read one, and none of them stays for long: the page tells the server to forget an
answer as soon as it has all of it, and the limits below cover a page that never returns.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable, Coroutine
from typing import Any


# A running answer that no page has read for this long is stopped.
UNREAD_SECONDS = 10 * 60
# One that no page has read for this long gives way as soon as another chat needs the model.
YIELD_SECONDS = 2 * 60
# A finished answer waits this long for its page to come back.
KEEP_SECONDS = 30 * 60
# Finished answers that wait at the same time. The one that finished first goes first.
KEEP_ANSWERS = 8
HEARTBEAT_SECONDS = 12.0


def sse(event: str, payload: dict[str, Any]) -> str:
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return f"event: {event}\ndata: {data}\n\n"


class Answer:
    """One answer while it is written and until its page has it."""

    def __init__(
        self,
        user_id: int,
        *,
        model: str = "",
        question: str = "",
        resumable: bool = True,
    ):
        self.user_id = user_id
        self.resumable = resumable
        self.finished = False
        self.stopped = False
        self.unread_since: float | None = None
        self._readers = 0
        self._task: asyncio.Task[None] | None = None
        self._timer: asyncio.TimerHandle | None = None
        self._on_finish: Callable[[], None] | None = None
        self._on_forget: Callable[[], None] | None = None
        self._changed = asyncio.Event()
        # What connected pages still have to be sent, in order.
        self._events: list[tuple[str, dict[str, Any]]] = []
        # The same answer in one piece, for a page that comes back.
        self._start = {"model": model, "question": question}
        self._status = ""
        self._tools: list[dict[str, Any]] = []
        self._reasoning: list[str] = []
        self._content: list[str] = []
        self._ending: tuple[str, dict[str, Any]] | None = None

    # The model's side

    def run(self, work: Coroutine[Any, Any, None], on_end: Callable[[], None]) -> asyncio.Task[None]:
        """Do the work in a task of its own. ``on_end`` runs even if it never starts."""

        def ended(task: asyncio.Task[None]) -> None:
            if not task.cancelled():
                task.exception()
            on_end()
            self.finish()

        self._task = asyncio.create_task(work)
        self._task.add_done_callback(ended)
        return self._task

    async def emit(self, event: str, payload: dict[str, Any]) -> None:
        if event == "status":
            self._status = str(payload.get("message", ""))
        elif event == "tool":
            self._tools.append(payload)
        elif event == "reasoning":
            self._reasoning.append(str(payload.get("content", "")))
        elif event == "delta":
            self._content.append(str(payload.get("content", "")))
        elif event == "reset":
            self._content.clear()
        elif event in {"done", "error"}:
            self._ending = (event, payload)
        self._events.append((event, payload))
        self._wake()

    def finish(self) -> None:
        if self.finished:
            return
        self.finished = True
        # Pages that are still reading hold on to the list; a page that comes back gets
        # the snapshot, so the pieces do not have to stay.
        self._events = []
        self._wake()
        if self._ending is None:
            self.stop()
        else:
            self._after(KEEP_SECONDS, self.forget)
            if self._on_finish is not None:
                self._on_finish()

    def stop(self) -> None:
        """End the work and every page's reading at once, dropping what was not sent."""
        self.stopped = True
        if self._task is not None and not self._task.done():
            self._task.cancel()
        self._wake()
        self.forget()

    def forget(self) -> None:
        """Stop keeping the answer. A page that is still reading a finished one may go on."""
        self._set_timer(None)
        if self._on_forget is not None:
            on_forget, self._on_forget = self._on_forget, None
            on_forget()

    def when_finished(self, callback: Callable[[], None]) -> None:
        """Called once the work is over, if there is an answer to keep."""
        self._on_finish = callback

    def when_forgotten(self, callback: Callable[[], None]) -> None:
        self._on_forget = callback

    async def wait_ended(self) -> None:
        if self._task is not None:
            await asyncio.wait({self._task})

    # The page's side

    def snapshot(self) -> dict[str, Any]:
        return {
            **self._start,
            "status": self._status,
            "tools": list(self._tools),
            "reasoning": "".join(self._reasoning),
            "content": "".join(self._content),
        }

    def attach(self) -> None:
        self._readers += 1
        self.unread_since = None
        if not self.finished:
            self._set_timer(None)

    def detach(self) -> None:
        self._readers -= 1
        if self._readers > 0 or self.stopped:
            return
        if not self.resumable:
            self.stop()
            return
        if self.finished:
            return
        self.unread_since = asyncio.get_running_loop().time()
        self._after(UNREAD_SECONDS, self.stop)

    def read(self, *, from_start: bool, heartbeat: str) -> AsyncIterator[str]:
        """Stream the answer: live from here on, after a snapshot if the page returns."""
        # Take the list now. The work could end before the connection asks for a word.
        return self._read(self._events, from_start, heartbeat)

    async def _read(
        self, events: list[tuple[str, dict[str, Any]]], from_start: bool, heartbeat: str
    ) -> AsyncIterator[str]:
        position = 0
        if from_start:
            if self.finished:
                events = [self._ending] if self._ending is not None else []
            else:
                position = len(events)
            yield sse("snapshot", self.snapshot())
        while not self.stopped:
            changed = self._changed
            if position < len(events):
                event, payload = events[position]
                position += 1
                yield sse(event, payload)
            elif self.finished:
                return
            else:
                try:
                    await asyncio.wait_for(changed.wait(), timeout=HEARTBEAT_SECONDS)
                except TimeoutError:
                    yield f": heartbeat {heartbeat}\n\n"

    # Timing

    def _wake(self) -> None:
        changed, self._changed = self._changed, asyncio.Event()
        changed.set()

    def _after(self, seconds: float, action: Callable[[], None]) -> None:
        self._set_timer(asyncio.get_running_loop().call_later(seconds, action))

    def _set_timer(self, timer: asyncio.TimerHandle | None) -> None:
        if self._timer is not None:
            self._timer.cancel()
        self._timer = timer


class AnswerStore:
    """The answers of every session, found by the session that asked and the page's id."""

    def __init__(self) -> None:
        self._answers: dict[tuple[bytes, str], Answer] = {}

    def __len__(self) -> int:
        return len(self._answers)

    def get(self, session: bytes, answer_id: str) -> Answer | None:
        return self._answers.get((session, answer_id))

    def add(self, session: bytes, answer_id: str, answer: Answer) -> None:
        key = (session, answer_id)
        self._answers[key] = answer

        def forget() -> None:
            if self._answers.get(key) is answer:
                del self._answers[key]

        def finished() -> None:
            if self._answers.get(key) is not answer:
                return
            # Behind the ones that finished before it. A long answer that was asked first
            # must not be the first to go in the moment it is done.
            self._answers[key] = self._answers.pop(key)
            self._drop_oldest()

        answer.when_finished(finished)
        answer.when_forgotten(forget)

    def _drop_oldest(self) -> None:
        finished = [kept for kept in self._answers.values() if kept.finished]
        for kept in finished[: max(0, len(finished) - KEEP_ANSWERS)]:
            kept.forget()

    def release(self, session: bytes, answer_id: str) -> None:
        """The page is done with it: stop it if it is running, or stop keeping it."""
        answer = self.get(session, answer_id)
        if answer is None:
            return
        if answer.finished:
            answer.forget()
        else:
            answer.stop()

    def stop_user(self, user_id: int) -> None:
        for answer in tuple(self._answers.values()):
            if answer.user_id == user_id:
                answer.stop()

    async def make_room(self, session: bytes | None = None) -> None:
        """Stop running answers that nobody is reading, before another chat queues.

        A session's own new question replaces the one it walked away from. Everyone else's
        gets ``YIELD_SECONDS`` first, so a locked phone does not lose its answer at once.
        """
        now = asyncio.get_running_loop().time()
        leaving = [
            answer
            for (owner, _id), answer in self._answers.items()
            if not answer.finished
            and answer.unread_since is not None
            and (owner == session or now - answer.unread_since >= YIELD_SECONDS)
        ]
        await self._stop_and_wait(leaving)

    async def close(self) -> None:
        await self._stop_and_wait(list(self._answers.values()))

    @staticmethod
    async def _stop_and_wait(answers: list[Answer]) -> None:
        for answer in answers:
            answer.stop()
        for answer in answers:
            await answer.wait_ended()
