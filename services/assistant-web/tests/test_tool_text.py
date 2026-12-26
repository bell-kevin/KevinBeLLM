# SPDX-License-Identifier: AGPL-3.0-or-later
from __future__ import annotations

import pytest

from app.tool_text import VisibleText, parse_tool_calls, strip_tool_syntax, tools_prompt
from app.tools import tool_definitions


CALL = (
    "<tool_call>\n<function=web_search>\n<parameter=query>\ncolorado news\n"
    "</parameter>\n</function>\n</tool_call>"
)


# What the deployed model wrote when Fast offered it no tools and it wanted one anyway.
IMPROVISED = (
    "<tool_call>\n<function=web_search_tool_call>\n"
    '{"query":"best open-weight LLMs 2026","count":10}\n'
    "</invoke>\n</parameter>\n</invoke>"
)


def _shown(text: str, size: int) -> str:
    visible = VisibleText()
    return "".join(
        visible.feed(text[start : start + size]) for start in range(0, len(text), size)
    )


@pytest.mark.parametrize("size", [1, 2, 3, 7, 1_000])
@pytest.mark.parametrize(
    ("text", "shown"),
    [
        (CALL, ""),
        (f"Let me look.\n\n{CALL}", "Let me look.\n\n"),
        (f"{CALL}\n{CALL}\nDone.", "\nDone."),
        ("<function=calculate>\n<parameter=expression>\n1+1\n</parameter>\n</function>", ""),
        ("Partial.\n<tool_call>\n<function=news_search>\n<param", "Partial.\n"),
        (IMPROVISED, ""),
        (f"I'll look that up.{CALL}", "I'll look that up."),
        ("First. <tool_call>{}</tool_call> Then.", "First.  Then."),
        ('<invoke name="web_search">\n</invoke>\nHello.', "\nHello."),
        ("Hello.\n</parameter>\n</invoke>\nBye.", "Hello.\n\n\nBye."),
        ("<function_calls>\nx\n</function_calls>\nBye.", "\nBye."),
        # Ordinary text that only resembles a call goes through whole.
        ("5 < 6 and\n<b>bold</b>\n< spaced\n", "5 < 6 and\n<b>bold</b>\n< spaced\n"),
        ("The <tool_call> tag is inline here.", "The <tool_call> tag is inline here."),
        ("Use `<function=x>` and </invoke> here.", "Use `<function=x>` and </invoke> here."),
        (f"Like this:\n```xml\n{CALL}\n```\nDone.", f"Like this:\n```xml\n{CALL}\n```\nDone."),
        ("- one\n  - two\n\n    code\n", "- one\n  - two\n\n    code\n"),
    ],
)
def test_calls_are_hidden_however_the_stream_is_cut(text: str, shown: str, size: int) -> None:
    assert _shown(text, size).strip("\n") == shown.strip("\n")


def test_values_get_the_type_that_the_schema_asks_for() -> None:
    text = (
        "Checking.\n<tool_call>\n<function=get_weather>\n<parameter=location>\n80012\n</parameter>\n"
        "<parameter=forecast_days>\n5\n</parameter>\n</function>\n</tool_call>\n"
        "<tool_call>\n<function=convert>\n<parameter=amount>\n12.5\n</parameter>\n"
        "<parameter=from_unit>\nmiles\n</parameter>\n<parameter=to_unit>\nkm\n</parameter>\n"
        "</function>\n</tool_call>"
    )
    prose, calls = parse_tool_calls(text, tool_definitions())
    assert prose == "Checking."
    assert [call["function"] for call in calls] == [
        {"name": "get_weather", "arguments": {"location": "80012", "forecast_days": 5}},
        {"name": "convert", "arguments": {"amount": 12.5, "from_unit": "miles", "to_unit": "km"}},
    ]


def test_a_call_without_its_closing_tags_is_still_read() -> None:
    text = "<tool_call>\n<function=define_word>\n<parameter=word>\nephemeral"
    _prose, calls = parse_tool_calls(text, tool_definitions())
    assert calls == [{"function": {"name": "define_word", "arguments": {"word": "ephemeral"}}}]


def test_the_json_form_of_earlier_models_is_read_too() -> None:
    text = '<tool_call>\n{"name": "wikipedia", "arguments": {"topic": "Boulder, Colorado"}}\n</tool_call>'
    _prose, calls = parse_tool_calls(text, tool_definitions())
    assert calls == [{"function": {"name": "wikipedia", "arguments": {"topic": "Boulder, Colorado"}}}]


def test_an_example_of_the_syntax_is_not_run() -> None:
    text = (
        "A call looks like this:\n"
        "<tool_call>\n<function=my_function>\n</function>\n</tool_call>\nThat is all."
    )
    assert parse_tool_calls(text, tool_definitions()) == (text, [])
    assert parse_tool_calls("No calls here.", tool_definitions()) == ("No calls here.", [])


def test_an_improvised_call_is_read_as_far_as_it_goes() -> None:
    prose, calls = parse_tool_calls(IMPROVISED, tool_definitions())
    assert prose == ""
    assert calls == [
        {
            "function": {
                "name": "web_search",
                "arguments": {"query": "best open-weight LLMs 2026", "count": 10},
            }
        }
    ]


@pytest.mark.parametrize("value", ['["top news today", "more"]', "top news today"])
def test_a_made_up_plural_is_read_as_the_parameter(value: str) -> None:
    text = (
        "<tool_call>\n<function=web_search>\n<parameter=queries>\n"
        f"{value}\n</parameter>\n</function>\n</tool_call>"
    )
    _prose, calls = parse_tool_calls(text, tool_definitions())
    assert calls == [{"function": {"name": "web_search", "arguments": {"query": "top news today"}}}]


def test_stripping_leaves_ordinary_text_alone() -> None:
    for text in ("a < b", "if x <", "a <- b", "1 << 2\n<br>", "```\n<tool_call>\n```"):
        assert strip_tool_syntax(text) == text
        assert parse_tool_calls(text, tool_definitions()) == (text, [])
    assert strip_tool_syntax("Cut off here <tool_ca") == "Cut off here"
    assert strip_tool_syntax("") == ""


def test_the_prompt_lists_every_tool_and_the_format() -> None:
    prompt = tools_prompt(tool_definitions())
    assert prompt.startswith("# Tools\n")
    for tool in tool_definitions():
        assert f'"name": "{tool["function"]["name"]}"' in prompt
    assert "<function=example_function_name>" in prompt
