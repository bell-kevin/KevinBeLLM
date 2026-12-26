# SPDX-License-Identifier: AGPL-3.0-or-later
"""The chat routes when the connection drops, comes back, or belongs to someone else."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import FastAPI

from app.config import Settings
from app.database import Database
from app.main import create_app
from app.security import SESSION_COOKIE, csrf_token, hash_password


MODEL = "kevinbellm-27b"
PASSWORD = "a-secure-test-password"
ANSWER_ID = "0123456789abcdef" * 2


def _settings(tmp_path) -> Settings:
    return Settings(
        data_dir=tmp_path,
        public_url="http://testserver",
        public_origin="http://testserver",
        secure_cookie=False,
        source_url="https://example.org/source",
        inference_base_url="http://127.0.0.1:8080",
        searxng_url="http://127.0.0.1:8888",
        live_tools_url="http://127.0.0.1:8090",
        default_model=MODEL,
        preferred_models=(),
        session_ttl_seconds=3600,
        fetch_max_bytes=65_536,
        tool_result_max_chars=4_000,
        chat_concurrency=1,
        chat_pending=1,
        chat_queue_timeout_seconds=1,
        chat_deadline_seconds=60,
        fetch_deadline_seconds=5,
        database_concurrency=2,
        zoo_api_base_url="http://127.0.0.1:3000/v1",
    )


class Model:
    """Stands in for run_chat: says "Hello", then waits until the test lets it finish."""

    def __init__(self) -> None:
        self.calls = 0
        self.cancelled = 0
        self.may_finish = asyncio.Event()

    async def run_chat(self, _http, _settings, _model, _messages, emit, *_args, **_kwargs):
        self.calls += 1
        try:
            await emit("status", {"message": "Asking the local model…"})
            await emit("delta", {"content": "Hello"})
            await self.may_finish.wait()
            await emit("delta", {"content": " there"})
        except asyncio.CancelledError:
            self.cancelled += 1
            raise
        return "Hello there", []


class Connection:
    """One request, sent straight to the app, that the test can cut at any moment.

    TestClient and httpx's ASGI transport both collect the whole response first, so
    neither can leave in the middle of one.
    """

    def __init__(
        self,
        application: FastAPI,
        method: str,
        path: str,
        *,
        session: str | None = None,
        csrf: bool = True,
        body: dict[str, Any] | None = None,
    ):
        headers = [(b"host", b"testserver"), (b"content-type", b"application/json")]
        if session is not None:
            headers.append((b"cookie", f"{SESSION_COOKIE}={session}".encode()))
            if csrf:
                headers.append((b"x-csrf-token", csrf_token(session).encode()))
        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "root_path": "",
            "query_string": b"",
            "headers": headers,
            "client": ("127.0.0.1", 50_000),
            "server": ("testserver", 80),
            "state": {},
        }
        self.status = 0
        self.text = ""
        self._request: list[dict[str, Any]] = [
            {
                "type": "http.request",
                "body": json.dumps(body).encode() if body is not None else b"",
                "more_body": False,
            }
        ]
        self._cut = asyncio.Event()
        self._changed = asyncio.Event()
        self.task = asyncio.create_task(application(scope, self._receive, self._send))

    async def _receive(self) -> dict[str, Any]:
        if self._request:
            return self._request.pop()
        await self._cut.wait()
        return {"type": "http.disconnect"}

    async def _send(self, message: dict[str, Any]) -> None:
        if message["type"] == "http.response.start":
            self.status = message["status"]
        else:
            self.text += message.get("body", b"").decode()
        self._changed.set()

    async def until(self, text: str) -> None:
        while text not in self.text:
            assert not self.task.done(), f"ended without {text!r}: {self.status} {self.text}"
            self._changed.clear()
            await asyncio.wait(
                {self.task, waiting := asyncio.create_task(self._changed.wait())},
                return_when=asyncio.FIRST_COMPLETED,
            )
            waiting.cancel()

    async def cut(self) -> None:
        self._cut.set()
        await asyncio.wait({self.task})

    async def ended(self) -> Connection:
        await self.task
        return self


def _ask(answer_id: str | None = ANSWER_ID) -> dict[str, Any]:
    body: dict[str, Any] = {"model": MODEL, "messages": [{"role": "user", "content": "Hi?"}]}
    return body if answer_id is None else {**body, "answer_id": answer_id}


def _run(tmp_path, monkeypatch, test: Callable[..., Awaitable[None]]) -> None:
    async def exercise() -> None:
        database = Database(tmp_path, 3600)
        await database.initialize()
        await database.bootstrap_user(
            "owner@example.test", "Local Owner", await hash_password(PASSWORD)
        )
        user = await database.user_for_login("owner@example.test")
        sessions = [await database.create_session(user.id) for _ in range(2)]

        model = Model()

        async def catalog(*_args: Any) -> dict[str, Any]:
            return {"default_model": MODEL, "models": [{"id": MODEL}]}

        monkeypatch.setattr("app.main.run_chat", model.run_chat)
        monkeypatch.setattr("app.main.installed_models", catalog)
        application = create_app(_settings(tmp_path))
        async with application.router.lifespan_context(application):
            await test(application, model, *sessions)
            # Whatever happened, the next chat finds every place free again.
            model.may_finish.set()
            for _ in range(200):
                if not application.state.active_chats:
                    break
                await asyncio.sleep(0.01)
            assert application.state.active_chats == {}
            assert application.state.chat_slots._value == 1
            assert application.state.chat_admission._value == 2

    asyncio.run(asyncio.wait_for(exercise(), timeout=30))


def test_a_dropped_connection_does_not_lose_the_answer(tmp_path, monkeypatch) -> None:
    async def exercise(application, model, session, _other) -> None:
        first = Connection(application, "POST", "/api/chat", session=session, body=_ask())
        await first.until('event: delta\ndata: {"content":"Hello"}')
        await first.cut()
        assert model.cancelled == 0

        path = f"/api/chat/{ANSWER_ID}"
        back = Connection(application, "GET", path, session=session)
        await back.until('"question":"Hi?"')
        assert '"content":"Hello"' in back.text
        model.may_finish.set()
        await back.ended()
        assert 'event: delta\ndata: {"content":" there"}' in back.text
        assert 'event: done\ndata: {"model":"kevinbellm-27b","sources":[],"content":"Hello there"}' in back.text

        # Finished answers wait for a page that comes back later, too.
        late = await Connection(application, "GET", path, session=session).ended()
        assert "event: done" in late.text
        assert model.calls == 1

        forgotten = await Connection(application, "DELETE", path, session=session).ended()
        assert forgotten.status == 204
        assert (await Connection(application, "GET", path, session=session).ended()).status == 404
        # Saying so twice is fine.
        again = await Connection(application, "DELETE", path, session=session).ended()
        assert again.status == 204

    _run(tmp_path, monkeypatch, exercise)


def test_the_same_question_sent_twice_is_answered_once(tmp_path, monkeypatch) -> None:
    async def exercise(application, model, session, _other) -> None:
        first = Connection(application, "POST", "/api/chat", session=session, body=_ask())
        await first.until("event: delta")
        await first.cut()
        second = Connection(application, "POST", "/api/chat", session=session, body=_ask())
        await second.until("event: snapshot")
        model.may_finish.set()
        await second.ended()
        assert "event: done" in second.text
        assert model.calls == 1

    _run(tmp_path, monkeypatch, exercise)


def test_only_the_session_that_asked_can_read_or_stop_an_answer(tmp_path, monkeypatch) -> None:
    async def exercise(application, model, session, other) -> None:
        asked = Connection(application, "POST", "/api/chat", session=session, body=_ask())
        await asked.until("event: delta")
        path = f"/api/chat/{ANSWER_ID}"

        for connection, status in (
            (Connection(application, "GET", path), 401),
            (Connection(application, "DELETE", path), 401),
            # The same person, signed in somewhere else.
            (Connection(application, "GET", path, session=other), 404),
            (Connection(application, "DELETE", path, session=other), 204),
            (Connection(application, "DELETE", path, session=session, csrf=False), 403),
            (Connection(application, "GET", "/api/chat/not-an-id", session=session), 422),
        ):
            await connection.ended()
            assert connection.status == status
            assert "Hello" not in connection.text
        assert model.cancelled == 0
        model.may_finish.set()
        await asked.ended()
        assert "event: done" in asked.text

    _run(tmp_path, monkeypatch, exercise)


def test_stop_ends_the_work_even_after_the_connection_dropped(tmp_path, monkeypatch) -> None:
    async def exercise(application, model, session, _other) -> None:
        path = f"/api/chat/{ANSWER_ID}"
        for connected in (True, False):
            asked = Connection(application, "POST", "/api/chat", session=session, body=_ask())
            await asked.until("event: delta")
            if not connected:
                await asked.cut()
            stopped = await Connection(application, "DELETE", path, session=session).ended()
            assert stopped.status == 204
            await asked.ended()
            assert "event: done" not in asked.text
        while application.state.active_chats:
            await asyncio.sleep(0.01)
        assert model.cancelled == 2

    _run(tmp_path, monkeypatch, exercise)


def test_signing_out_or_changing_the_password_drops_every_answer(tmp_path, monkeypatch) -> None:
    for number, (path, body) in enumerate(
        (
            ("/api/auth/logout", None),
            (
                "/api/auth/change-password",
                {"current_password": PASSWORD, "new_password": "another-secure-password"},
            ),
        )
    ):

        async def exercise(application, model, session, other, path=path, body=body) -> None:
            model.may_finish.set()
            finished = Connection(
                application, "POST", "/api/chat", session=other, body=_ask("f" * 32)
            )
            await finished.ended()
            assert "event: done" in finished.text
            model.may_finish.clear()
            left = Connection(application, "POST", "/api/chat", session=session, body=_ask())
            await left.until("event: delta")
            await left.cut()
            assert len(application.state.answers) == 2

            ended = await Connection(application, "POST", path, session=session, body=body).ended()
            assert ended.status == 204
            assert len(application.state.answers) == 0
            while application.state.active_chats:
                await asyncio.sleep(0.01)
            assert model.cancelled == 1
            gone = Connection(application, "GET", f"/api/chat/{ANSWER_ID}", session=session)
            assert (await gone.ended()).status == 401

        directory = tmp_path / str(number)
        directory.mkdir()
        _run(directory, monkeypatch, exercise)


def test_an_older_page_without_an_id_still_stops_with_its_connection(tmp_path, monkeypatch) -> None:
    async def exercise(application, model, session, _other) -> None:
        asked = Connection(application, "POST", "/api/chat", session=session, body=_ask(None))
        await asked.until("event: delta")
        await asked.cut()
        while application.state.active_chats:
            await asyncio.sleep(0.01)
        assert model.cancelled == 1
        assert len(application.state.answers) == 0

    _run(tmp_path, monkeypatch, exercise)


def test_an_answer_nobody_reads_makes_room_for_the_next_chat(tmp_path, monkeypatch) -> None:
    async def exercise(application, model, session, other) -> None:
        left = Connection(application, "POST", "/api/chat", session=session, body=_ask())
        await left.until("event: delta")
        await left.cut()

        # Someone else waits their turn at first, so a locked phone keeps its answer.
        busy = Connection(application, "POST", "/api/chat", session=other, body=_ask("b" * 32))
        await busy.ended()
        assert "remained busy" in busy.text
        assert model.cancelled == 0
        monkeypatch.setattr("app.answers.YIELD_SECONDS", 0)
        next_in_line = Connection(
            application, "POST", "/api/chat", session=other, body=_ask("c" * 32)
        )
        await next_in_line.until("event: delta")
        assert model.cancelled == 1

        # The same session's next question replaces the one it left, without a wait.
        monkeypatch.setattr("app.answers.YIELD_SECONDS", 3600)
        await next_in_line.cut()
        replacement = Connection(
            application, "POST", "/api/chat", session=other, body=_ask("d" * 32)
        )
        await replacement.until("event: delta")
        assert model.cancelled == 2
        model.may_finish.set()
        await replacement.ended()
        assert "event: done" in replacement.text

    _run(tmp_path, monkeypatch, exercise)
