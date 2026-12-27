# SPDX-License-Identifier: AGPL-3.0-or-later
from __future__ import annotations

import asyncio
import json
import re
from dataclasses import replace
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
import pytest

from app.assistant import (
    FINAL_ANSWER_INSTRUCTION,
    MAX_TOOL_CALLS,
    _final_answer_turns,
    _system_prompt,
    _with_note,
    installed_models,
    run_chat,
)
from app.config import Settings
from app.dates import spoken_date
from app.tool_text import strip_tool_syntax
from app.tools import ToolExecution, tool_definitions


def _settings(tmp_path) -> Settings:
    return Settings(
        data_dir=tmp_path,
        public_url="http://localhost:3000",
        public_origin="http://localhost:3000",
        secure_cookie=False,
        source_url="https://example.org/source",
        inference_base_url="http://127.0.0.1:8080",
        searxng_url="http://127.0.0.1:8888",
        live_tools_url="http://127.0.0.1:8090",
        default_model="test-model",
        preferred_models=(),
        session_ttl_seconds=3600,
        fetch_max_bytes=65_536,
        tool_result_max_chars=4_000,
        chat_concurrency=1,
        chat_pending=0,
        chat_queue_timeout_seconds=1,
        chat_deadline_seconds=60,
        fetch_deadline_seconds=5,
        database_concurrency=2,
    )


def test_model_cannot_amplify_tool_calls(monkeypatch, tmp_path) -> None:
    settings = _settings(tmp_path)
    calls = 0
    model_requests: list[list[dict]] = []

    async def fake_chat_once(
        _client, _settings, _model, messages, *, include_tools,
        on_delta=None, on_reasoning=None, reasoning=False,
    ):
        model_requests.append(messages.copy())
        if len(model_requests) == 1:
            return {
                "content": "",
                "tool_calls": [
                    {"function": {"name": "web_search", "arguments": {"query": "x"}}}
                    for _ in range(1_000)
                ],
            }
        return {"content": "bounded answer"}

    async def fake_tool_run(_self, _name, _arguments):
        nonlocal calls
        calls += 1
        return ToolExecution("{}")

    monkeypatch.setattr("app.assistant._chat_once", fake_chat_once)
    monkeypatch.setattr("app.assistant.ToolRunner.run", fake_tool_run)

    async def run():
        async with httpx.AsyncClient() as client:
            return await run_chat(
                client,
                settings,
                "test-model",
                [{"role": "user", "content": "test"}],
                lambda _event, _payload: asyncio.sleep(0),
            )

    content, _sources = asyncio.run(run())
    assert content == "bounded answer"
    assert calls == MAX_TOOL_CALLS
    assistant_messages = [
        message for message in model_requests[1] if message.get("role") == "assistant"
    ]
    assert len(assistant_messages[-1]["tool_calls"]) == MAX_TOOL_CALLS


def test_llamacpp_model_discovery_is_normalized(tmp_path) -> None:
    settings = _settings(tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url == "http://127.0.0.1:8080/v1/models"
        return httpx.Response(
            200,
            json={
                "object": "list",
                "data": [
                    {
                        "id": "test-model",
                        "object": "model",
                        "owned_by": "llamacpp",
                        "meta": {
                            "size": 11_234_567_890,
                            "n_params": 20_000_000_000,
                            "quantization": "Q4_K_M",
                        },
                    }
                ],
            },
        )

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await installed_models(client, settings)

    assert asyncio.run(run()) == {
        "models": [
            {
                "id": "test-model",
                "name": "test-model",
                "size": 11_234_567_890,
                "parameter_size": "20B",
                "quantization": "Q4_K_M",
                "recommended": True,
            }
        ],
        "default_model": "test-model",
    }


@pytest.mark.parametrize(
    ("configured_default", "advertised_model"),
    [
        ("configured-default", "active-profile"),
        ("missing-preference", "deployed-model"),
    ],
)
def test_llamacpp_model_discovery_follows_active_service_profile(
    tmp_path, configured_default: str, advertised_model: str
) -> None:
    settings = replace(
        _settings(tmp_path),
        default_model=configured_default,
        preferred_models=("active-profile", "deployed-model"),
    )

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"data": [{"id": advertised_model, "meta": {"n_params": 27_000_000_000}}]},
        )

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await installed_models(client, settings)

    result = asyncio.run(run())
    assert result["default_model"] == advertised_model
    assert result["models"][0]["recommended"] is True


def test_llamacpp_chat_completion_is_normalized(tmp_path) -> None:
    settings = _settings(tmp_path)
    requests: list[dict] = []

    def _sse(*chunks: dict) -> bytes:
        lines = [f"data: {json.dumps(chunk)}\n\n" for chunk in chunks]
        lines.append("data: [DONE]\n\n")
        return "".join(lines).encode()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url == "http://127.0.0.1:8080/v1/chat/completions"
        requests.append(json.loads(request.content))
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            content=_sse(
                {"choices": [{"index": 0, "delta": {"role": "assistant"}}]},
                {"choices": [{"index": 0, "delta": {"content": "Local "}}]},
                {"choices": [{"index": 0, "delta": {"content": "answer"}}]},
                {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
            ),
        )

    events: list[tuple[str, dict]] = []

    async def record(event: str, payload: dict) -> None:
        events.append((event, payload))

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await run_chat(
                client,
                settings,
                "test-model",
                [{"role": "user", "content": "hello"}],
                record,
            )

    content, sources = asyncio.run(run())
    assert (content, sources) == ("Local answer", [])
    # The answer must reach the browser incrementally, not as one block after
    # the whole generation finished.
    assert [payload["content"] for name, payload in events if name == "delta"] == [
        "Local ",
        "answer",
    ]
    assert len(requests) == 1
    assert requests[0]["model"] == "test-model"
    assert requests[0]["stream"] is True
    assert requests[0]["max_tokens"] == 4_096
    assert requests[0]["temperature"] == 0.7
    assert requests[0]["top_p"] == 0.8
    assert requests[0]["top_k"] == 20
    assert requests[0]["min_p"] == 0.0
    assert requests[0]["presence_penalty"] == 1.5
    assert requests[0]["repeat_penalty"] == 1.0
    assert "backend_sampling" not in requests[0]
    assert requests[0]["reasoning_effort"] == "none"
    assert requests[0]["chat_template_kwargs"] == {
        "enable_thinking": False,
        "preserve_thinking": False,
    }
    assert requests[0]["parse_tool_calls"] is True
    assert requests[0]["tool_choice"] == "auto"
    assert requests[0]["messages"][-1] == {"role": "user", "content": "hello"}
    assert isinstance(requests[0]["tools"], list)
    assert "options" not in requests[0]
    assert "think" not in requests[0]


def test_fast_mode_describes_the_tools_in_the_prompt_and_samples_on_the_gpu(tmp_path) -> None:
    settings = _settings(tmp_path)
    requests: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            content=(
                'data: {"choices":[{"index":0,"delta":{"content":"Fast answer"}}]}\n\n'
                "data: [DONE]\n\n"
            ).encode(),
        )

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await run_chat(
                client,
                settings,
                "test-model",
                [{"role": "user", "content": "answer locally"}],
                lambda _event, _payload: asyncio.sleep(0),
                fast=True,
            )

    assert asyncio.run(run()) == ("Fast answer", [])
    assert len(requests) == 1
    assert requests[0]["backend_sampling"] is True
    # A schema in the request would bring back the grammar that is sampled on the CPU.
    assert "tools" not in requests[0]
    assert "tool_choice" not in requests[0]
    system = requests[0]["messages"][0]["content"]
    for tool in tool_definitions():
        assert f'"name": "{tool["function"]["name"]}"' in system


def _chunks(text: str, size: int = 7) -> bytes:
    pieces = [text[start : start + size] for start in range(0, len(text), size)]
    lines = [
        "data: " + json.dumps({"choices": [{"index": 0, "delta": {"content": piece}}]}) + "\n\n"
        for piece in pieces
    ]
    return ("".join(lines) + "data: [DONE]\n\n").encode()


def _fast_chat(monkeypatch, tmp_path, replies: list[str]):
    """Run one Fast question against a model that sends these replies in order."""
    requests: list[dict] = []
    events: list[tuple[str, dict]] = []
    ran: list[tuple[str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            content=_chunks(replies[len(requests) - 1]),
        )

    async def fake_tool_run(_self, name, arguments):
        ran.append((name, arguments))
        return ToolExecution(
            '{"results":["Boxing Day football"]}',
            ({"title": "News", "url": "https://news.example/today"},),
        )

    async def record(event: str, payload: dict) -> None:
        events.append((event, payload))

    monkeypatch.setattr("app.assistant.ToolRunner.run", fake_tool_run)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await run_chat(
                client,
                _settings(tmp_path),
                "test-model",
                [{"role": "user", "content": "What changed in the news today?"}],
                record,
                fast=True,
            )

    return asyncio.run(run()), requests, events, ran


def test_fast_mode_runs_a_call_the_model_wrote_as_text(monkeypatch, tmp_path) -> None:
    """Fast used to show this markup to the reader and then report an empty answer."""
    call = (
        "<tool_call>\n<function=news_search>\n<parameter=query>\n"
        "top news headlines today December 26 2026\n</parameter>\n</function>\n</tool_call>"
    )
    (content, sources), requests, events, ran = _fast_chat(
        monkeypatch, tmp_path, [call, "Mostly football today."]
    )
    assert content == "Mostly football today."
    assert sources == [{"title": "News", "url": "https://news.example/today"}]
    assert ran == [("news_search", {"query": "top news headlines today December 26 2026"})]
    assert ("tool", {"name": "news_search", "query": ran[0][1]["query"]}) in events
    # What the reader sees of it is one plain line, without the tool or its words.
    assert [payload["message"] for name, payload in events if name == "status"] == [
        "Asking the local model…",
        "Looking it up…",
    ]
    streamed = "".join(payload["content"] for name, payload in events if name == "delta")
    assert streamed == "Mostly football today."
    # The next round has the call and its result, and still no schema.
    assert [message["role"] for message in requests[1]["messages"]][-2:] == ["assistant", "tool"]
    assert requests[1]["messages"][-2]["content"] == ""
    assert all("tools" not in body and body["backend_sampling"] for body in requests)


def test_an_unreadable_call_still_ends_in_an_answer(monkeypatch, tmp_path) -> None:
    (content, _sources), requests, events, ran = _fast_chat(
        monkeypatch, tmp_path, ["<tool_call>\nnews please\n</tool_call>", "Here is what I know."]
    )
    assert content == "Here is what I know."
    assert ran == []
    assert requests[1]["messages"][-1]["content"] == FINAL_ANSWER_INSTRUCTION
    assert "<tools>" not in requests[1]["messages"][0]["content"]
    assert not any("tool_call" in str(payload) for name, payload in events if name == "delta")


def test_the_prompt_uses_the_date_where_the_user_is() -> None:
    local = datetime.now(ZoneInfo("Pacific/Kiritimati")).date()
    prompt = _system_prompt(None, "Pacific/Kiritimati")
    assert f"Today is {spoken_date(local)} for the user" in prompt
    assert "Pacific/Kiritimati" in prompt
    # A clock would change the prompt, and lose its cached prefix, every minute.
    assert not re.search(r"\d:\d\d", prompt.split("\n", 3)[1])
    for unknown in (None, "Not/AZone", "../../etc/passwd"):
        assert "Today in UTC is" in _system_prompt(None, unknown)


def test_the_prompt_names_only_tools_that_exist() -> None:
    offered = {tool["function"]["name"] for tool in tool_definitions()}
    rules = _system_prompt()
    assert {name for name in offered if name in rules} == offered


def test_an_explanation_does_not_pass_for_writing() -> None:
    """With both rules side by side, the model could choose, and skipped the lookup."""
    rules = " ".join(_system_prompt().split())
    assert "article about it before you explain it, every time" in rules
    assert "writing, brainstorming, and code need no lookup" not in rules


def test_the_newest_question_carries_the_note_and_the_others_do_not() -> None:
    messages = [
        {"role": "user", "content": "How does an engine work?"},
        {"role": "assistant", "content": "It burns fuel."},
        {"role": "user", "content": "And how does a brake work?"},
    ]
    shown = _with_note(messages)
    assert shown[:2] == messages[:2]
    assert shown[2]["role"] == "user"
    assert shown[2]["content"].startswith(
        "And how does a brake work?\n\n(Note from the app, not from the user"
    )
    # What the page and the next request see stays as the user wrote it.
    assert messages[2]["content"] == "And how does a brake work?"


@pytest.mark.parametrize(
    ("question", "noted"),
    [
        ("Explain how a car engine works, step by step, in detail.", True),
        ("Why is the sky blue?", True),
        ("What causes the tides?", True),
        ("What\u2019s a transformer?", True),
        ("Thanks, that helped!", False),
        ("Can you say that in one sentence?", False),
        ("Write a two-line birthday wish for a colleague.", False),
    ],
)
def test_the_note_stays_off_what_cannot_ask_for_an_explanation(question: str, noted: bool) -> None:
    messages = [{"role": "user", "content": question}]
    assert (_with_note(messages) != messages) is noted


@pytest.mark.parametrize("upstream_call_id", ["call-from-server", None])
def test_llamacpp_tool_call_round_trip(
    monkeypatch, tmp_path, upstream_call_id: str | None
) -> None:
    settings = _settings(tmp_path)
    requests: list[dict] = []

    def _sse(*chunks: dict) -> bytes:
        lines = [f"data: {json.dumps(chunk)}\n\n" for chunk in chunks]
        lines.append("data: [DONE]\n\n")
        return "".join(lines).encode()

    def _delta(fragment: dict) -> dict:
        return {"choices": [{"index": 0, "delta": fragment}]}

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append(body)
        headers = {"Content-Type": "text/event-stream"}
        if len(requests) == 1:
            opening: dict = {
                "index": 0,
                "type": "function",
                "function": {"name": "web_search", "arguments": ""},
            }
            if upstream_call_id is not None:
                opening["id"] = upstream_call_id
            # Real servers split the JSON arguments across many chunks, so the
            # accumulator must rebuild them in order.
            return httpx.Response(
                200,
                headers=headers,
                content=_sse(
                    _delta({"role": "assistant"}),
                    _delta({"tool_calls": [opening]}),
                    _delta(
                        {
                            "tool_calls": [
                                {"index": 0, "function": {"arguments": '{"query":'}}
                            ]
                        }
                    ),
                    _delta(
                        {
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "function": {"arguments": '"local inference"}'},
                                }
                            ]
                        }
                    ),
                ),
            )
        return httpx.Response(
            200,
            headers=headers,
            content=_sse(
                _delta({"role": "assistant"}),
                _delta({"content": "Grounded local answer"}),
            ),
        )

    async def fake_tool_run(_self, name, arguments):
        assert name == "web_search"
        assert arguments == {"query": "local inference"}
        return ToolExecution('{"results":[]}')

    monkeypatch.setattr("app.assistant.ToolRunner.run", fake_tool_run)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await run_chat(
                client,
                settings,
                "test-model",
                [{"role": "user", "content": "research this"}],
                lambda _event, _payload: asyncio.sleep(0),
            )

    content, sources = asyncio.run(run())
    assert (content, sources) == ("Grounded local answer", [])
    assert len(requests) == 2
    assistant_message = requests[1]["messages"][-2]
    tool_message = requests[1]["messages"][-1]
    sent_call = assistant_message["tool_calls"][0]
    assert sent_call["type"] == "function"
    assert sent_call["function"] == {
        "name": "web_search",
        "arguments": '{"query":"local inference"}',
    }
    expected_id = upstream_call_id or "call_2_0"
    assert sent_call["id"] == expected_id
    assert tool_message == {
        "role": "tool",
        "content": '{"results":[]}',
        "tool_call_id": expected_id,
    }


def test_same_round_tool_calls_execute_concurrently(monkeypatch, tmp_path) -> None:
    settings = _settings(tmp_path)
    model_calls = 0
    started = 0
    both_started = asyncio.Event()

    async def fake_chat_once(
        _client, _settings, _model, _messages, *, include_tools,
        on_delta=None, on_reasoning=None, reasoning=False,
    ):
        nonlocal model_calls
        model_calls += 1
        if include_tools and model_calls == 1:
            return {
                "content": "",
                "tool_calls": [
                    {"id": "one", "function": {"name": "web_search", "arguments": {"query": "one"}}},
                    {"id": "two", "function": {"name": "news_search", "arguments": {"query": "two"}}},
                ],
            }
        return {"content": "Finished"}

    async def fake_tool_run(_self, _name, _arguments):
        nonlocal started
        started += 1
        if started == 2:
            both_started.set()
        await asyncio.wait_for(both_started.wait(), timeout=0.5)
        return ToolExecution("{}")

    monkeypatch.setattr("app.assistant._chat_once", fake_chat_once)
    monkeypatch.setattr("app.assistant.ToolRunner.run", fake_tool_run)

    async def run():
        async with httpx.AsyncClient() as client:
            return await run_chat(
                client,
                settings,
                "test-model",
                [{"role": "user", "content": "compare two current results"}],
                lambda _event, _payload: asyncio.sleep(0),
            )

    assert asyncio.run(run()) == ("Finished", [])
    assert started == 2
    assert model_calls == 2


def test_sources_stay_structured_and_are_never_appended_to_the_answer(
    monkeypatch, tmp_path
) -> None:
    """The browser renders its own citation card from the structured list.

    Appending the same URLs to the answer text duplicated that card. The results
    that the model declined to use are in neither of them.
    """
    settings = _settings(tmp_path)
    answer = "Ben Carson is a neurosurgeon; see https://en.wikipedia.org/wiki/Ben_Carson."

    async def fake_chat_once(
        _client, _settings, _model, _messages, *, include_tools,
        on_delta=None, on_reasoning=None, reasoning=False,
    ):
        if include_tools:
            return {
                "content": "",
                "tool_calls": [
                    {"function": {"name": "web_search", "arguments": {"query": "x"}}}
                ],
            }
        return {"content": answer}

    async def fake_tool_run(_self, _name, _arguments):
        return ToolExecution(
            "{}",
            found=(
                {"title": "Ben Carson - Wikipedia", "url": "https://en.wikipedia.org/wiki/Ben_Carson"},
                {"title": "Dermatologist in Pasadena", "url": "https://example.invalid/derm"},
            ),
        )

    monkeypatch.setattr("app.assistant._chat_once", fake_chat_once)
    monkeypatch.setattr("app.assistant.ToolRunner.run", fake_tool_run)

    async def run():
        async with httpx.AsyncClient() as client:
            return await run_chat(
                client,
                settings,
                "test-model",
                [{"role": "user", "content": "who is dr ben carson"}],
                lambda _event, _payload: asyncio.sleep(0),
            )

    content, sources = asyncio.run(run())
    assert content == answer
    assert "Sources:" not in content
    assert sources == [
        {"title": "Ben Carson - Wikipedia", "url": "https://en.wikipedia.org/wiki/Ben_Carson"}
    ]


def test_reasoning_is_opt_in_and_never_enters_the_answer(tmp_path) -> None:
    """Fast mode suppresses thinking; reasoning mode streams it on its own channel."""
    settings = _settings(tmp_path)
    requests: list[dict] = []

    def _sse(*chunks: dict) -> bytes:
        lines = [f"data: {json.dumps(chunk)}\n\n" for chunk in chunks]
        lines.append("data: [DONE]\n\n")
        return "".join(lines).encode()

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            content=_sse(
                {"choices": [{"index": 0, "delta": {"reasoning_content": "weighing "}}]},
                {"choices": [{"index": 0, "delta": {"reasoning_content": "options"}}]},
                {"choices": [{"index": 0, "delta": {"content": "Paris"}}]},
            ),
        )

    def run(reasoning: bool):
        events: list[tuple[str, dict]] = []

        async def record(event: str, payload: dict) -> None:
            events.append((event, payload))

        async def go():
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(handler)
            ) as client:
                return await run_chat(
                    client, settings, "test-model",
                    [{"role": "user", "content": "capital of France?"}],
                    record, reasoning,
                )

        content, _sources = asyncio.run(go())
        return content, events

    # Fast mode: thinking explicitly suppressed and the budget stays small.
    content, events = run(False)
    assert content == "Paris"
    assert requests[-1]["reasoning_effort"] == "none"
    assert requests[-1]["chat_template_kwargs"] == {
        "enable_thinking": False,
        "preserve_thinking": False,
    }
    assert requests[-1]["max_tokens"] == 4_096
    assert "reasoning_budget_tokens" not in requests[-1]
    assert "reasoning_budget_message" not in requests[-1]
    # Even though the server sent reasoning, fast mode must not surface it.
    assert not [event for event, _ in events if event == "reasoning"]

    # Reasoning mode: suppression removed and the budget raised.
    content, events = run(True)
    assert content == "Paris"
    assert requests[-1]["reasoning_effort"] == "xhigh"
    assert requests[-1]["chat_template_kwargs"] == {
        "enable_thinking": True,
        "preserve_thinking": True,
    }
    assert requests[-1]["temperature"] == 1.0
    assert requests[-1]["top_p"] == 0.95
    assert requests[-1]["top_k"] == 20
    assert requests[-1]["min_p"] == 0.0
    assert requests[-1]["presence_penalty"] == 0.0
    assert requests[-1]["repeat_penalty"] == 1.0
    assert requests[-1]["max_tokens"] == 24_576
    # The thinking budget reserves the full Fast-mode answer allowance, and the
    # forced-answer message comes from settings so one deployment knob tunes it.
    assert requests[-1]["reasoning_budget_tokens"] == 24_576 - 4_096
    assert requests[-1]["reasoning_budget_message"] == settings.reasoning_budget_message
    assert settings.reasoning_budget_message.startswith("Thinking time is up.")
    thoughts = [p["content"] for e, p in events if e == "reasoning"]
    assert thoughts == ["weighing ", "options"]
    # The stored answer must contain no chain-of-thought.
    assert "weighing" not in content


def test_reasoning_trace_is_preserved_only_inside_the_tool_loop(
    monkeypatch, tmp_path
) -> None:
    settings = _settings(tmp_path)
    requests: list[dict] = []

    def _sse(*chunks: dict) -> bytes:
        lines = [f"data: {json.dumps(chunk)}\n\n" for chunk in chunks]
        lines.append("data: [DONE]\n\n")
        return "".join(lines).encode()

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            chunks = (
                {"choices": [{"index": 0, "delta": {"reasoning": "search first"}}]},
                {
                    "choices": [
                        {
                            "index": 0,
                            "delta": {
                                "tool_calls": [
                                    {
                                        "index": 0,
                                        "id": "call-1",
                                        "function": {
                                            "name": "web_search",
                                            "arguments": '{"query":"answer"}',
                                        },
                                    }
                                ]
                            },
                        }
                    ]
                },
            )
        else:
            chunks = ({"choices": [{"index": 0, "delta": {"content": "Verified"}}]},)
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            content=_sse(*chunks),
        )

    async def fake_tool_run(_self, _name, _arguments):
        return ToolExecution('{"results":[]}')

    monkeypatch.setattr("app.assistant.ToolRunner.run", fake_tool_run)

    async def run():
        events: list[tuple[str, dict]] = []

        async def emit(event: str, payload: dict) -> None:
            events.append((event, payload))

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            result = await run_chat(
                client,
                settings,
                "test-model",
                [{"role": "user", "content": "research"}],
                emit,
                reasoning=True,
            )
        return result, events

    (content, _sources), events = asyncio.run(run())
    assert content == "Verified"
    assert [payload["content"] for event, payload in events if event == "reasoning"] == [
        "search first"
    ]
    preserved = next(
        message
        for message in requests[1]["messages"]
        if message.get("role") == "assistant" and message.get("tool_calls")
    )
    assert preserved["reasoning_content"] == "search first"
    # The trace is context for the next completion, not part of the visible answer.
    assert "search first" not in content


def test_leaked_tool_markup_never_reaches_the_answer() -> None:
    # Qwen3.8-27B emits this once the bounded loop withdraws the tool schema:
    # llama.cpp has nothing to parse it with, so it arrives as ordinary content.
    leaked = (
        "Here is what I found.\n"
        "<tool_call>\n"
        "<function=news_search>\n"
        "<parameter=query>\nmarkets today\n</parameter>\n"
        "</function>\n"
        "</tool_call>\n"
    )
    assert strip_tool_syntax(leaked) == "Here is what I found."


def test_tool_call_cut_off_by_the_token_budget_is_dropped() -> None:
    cut_off = "Partial answer.\n<tool_call>\n<function=news_search>\n<parameter=query>"
    assert strip_tool_syntax(cut_off) == "Partial answer."


def test_prose_mentioning_tool_syntax_inline_is_not_truncated() -> None:
    prose = "The model emits a <tool_call> marker inline when it wants a tool."
    assert strip_tool_syntax(prose) == prose


def test_final_answer_turns_do_not_mutate_the_conversation() -> None:
    conversation = [{"role": "user", "content": "hi"}]
    turns = _final_answer_turns(conversation)
    assert conversation == [{"role": "user", "content": "hi"}]
    assert turns[-1] == {"role": "user", "content": FINAL_ANSWER_INSTRUCTION}
    # A trailing *system* turn makes Qwen's chat template reject the request.
    assert turns[-1]["role"] == "user"


def test_withdrawn_tools_ask_for_a_final_answer_and_strip_any_leak(
    monkeypatch, tmp_path
) -> None:
    settings = _settings(tmp_path)
    model_requests: list[list[dict]] = []
    include_tools_seen: list[bool] = []

    async def fake_chat_once(
        _client, _settings, _model, messages, *, include_tools,
        on_delta=None, on_reasoning=None, reasoning=False,
    ):
        model_requests.append([dict(message) for message in messages])
        include_tools_seen.append(include_tools)
        if include_tools:
            return {
                "content": "",
                "tool_calls": [
                    {"function": {"name": "web_search", "arguments": {"query": "x"}}}
                    for _ in range(MAX_TOOL_CALLS)
                ],
            }
        # The model ignores the instruction and tries to call a tool anyway.
        return {
            "content": (
                "Real answer.\n"
                "<tool_call>\n<function=web_search>\n"
                "<parameter=query>\nmore\n</parameter>\n</function>\n</tool_call>"
            )
        }

    async def fake_tool_run(_self, _name, _arguments):
        return ToolExecution("{}")

    monkeypatch.setattr("app.assistant._chat_once", fake_chat_once)
    monkeypatch.setattr("app.assistant.ToolRunner.run", fake_tool_run)

    async def run():
        async with httpx.AsyncClient() as client:
            return await run_chat(
                client,
                settings,
                "test-model",
                [{"role": "user", "content": "what changed in the news today?"}],
                lambda _event, _payload: asyncio.sleep(0),
            )

    content, _sources = asyncio.run(run())
    assert content == "Real answer."
    assert len(model_requests) == 2
    assert include_tools_seen == [True, False]
    assert include_tools_seen[-1] is False
    assert model_requests[-1][-1]["content"] == FINAL_ANSWER_INSTRUCTION
