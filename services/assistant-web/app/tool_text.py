# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tool calls as text: the ones the model writes, and none in what a lookup returns.

With a schema in the request, llama.cpp describes the tools to the model and parses the
calls itself, at the price of a grammar that it samples on the CPU. Without one, both
jobs are done here, so that Fast mode can look things up at full speed.

What a lookup returns is only ever reading matter. The chat template's own markup is
taken out of it, so that no text from outside is read as part of the conversation.
"""

from __future__ import annotations

import json
import re
from typing import Any


# The wording of the Qwen chat template that the deployed model was trained with. The
# system prompt follows it, as in the template, so the model sees what it would have
# seen had the schema been in the request.
_FORMAT = """If you choose to call a function ONLY reply in the following format with NO suffix:

<tool_call>
<function=example_function_name>
<parameter=example_parameter_1>
value_1
</parameter>
<parameter=example_parameter_2>
This is the value for the second parameter
that can span
multiple lines
</parameter>
</function>
</tool_call>

<IMPORTANT>
Reminder:
- Function calls MUST follow the specified format: an inner <function=...></function> block must be nested within <tool_call></tool_call> XML tags
- Required parameters MUST be specified
- You may provide optional reasoning for your function call in natural language BEFORE the function call, but NOT after
- If there is no function call available, answer the question like normal with your current knowledge and do not tell the user about function calls
</IMPORTANT>"""


def tools_prompt(definitions: list[dict[str, Any]]) -> str:
    listed = "\n".join(json.dumps(tool, ensure_ascii=False) for tool in definitions)
    return (
        "# Tools\n\nYou have access to the following functions:\n\n"
        f"<tools>\n{listed}\n</tools>\n\n{_FORMAT}"
    )


# ---------- Keeping markup out of what a lookup returns ----------

# The template's control tokens, and the tags around calls, results, and thoughts.
_TEMPLATE_MARKUP_RE = re.compile(
    r"<\|[^<>|]{0,60}\|?>|</?"
    r"(?:tool_calls?|tool_responses?|tools|function(?:_calls?)?|parameters?|invoke"
    r"|think(?:ing)?)"
    r"\b(?:[^<>]{0,300}>)?",
    re.IGNORECASE,
)


def without_template_markup(value: Any) -> Any:
    """A lookup's result with every such mark replaced, in all of its texts."""
    if isinstance(value, str):
        # The replacement can't be part of a mark, so that what is left can't form one.
        return _TEMPLATE_MARKUP_RE.sub("[removed]", value)
    if isinstance(value, dict):
        return {
            without_template_markup(key): without_template_markup(item)
            for key, item in value.items()
        }
    if isinstance(value, list | tuple):
        return [without_template_markup(item) for item in value]
    return value


# ---------- Keeping tool markup off the page ----------

# What begins a call, and what ends it. A model without a schema improvises: it has
# mixed several of these in one reply, and left out the closing tag. A call that never
# ends hides the rest of the reply, and then the answer is asked for again.
_TAGS = {
    "<tool_call": "</tool_call>",
    "<function=": "</function>",
    "<function_call": "</function_call",
    "<invoke": "</invoke>",
    "<|tool_call": "",
    # Closing tags that are left over, on a line of their own.
    "</tool_call": ">",
    "</function": ">",
    "</parameter": ">",
    "</invoke": ">",
}


class VisibleText:
    """Passes streamed text on without the tool calls, whose markup means nothing to a reader.

    A tag arrives in pieces, so text from a "<" on is held back for as long as it could
    still become one. A call starts a line, or follows a sentence as "<tool_call>" with
    the call itself after it. Prose that names a tag, and code blocks, go through whole.
    """

    def __init__(self) -> None:
        self._held = ""
        self._line = ""
        self._in_code_block = False
        # What ends the call being hidden: None when there is none, "" for never.
        self._closer: str | None = None

    def _show(self, text: str) -> str:
        *finished, rest = text.split("\n")
        for part in finished:
            if (self._line + part).lstrip().startswith("```"):
                self._in_code_block = not self._in_code_block
            self._line = ""
        self._line += rest
        return text

    def _tag_at(self, text: str) -> str | None:
        """The tag that text starts with, "" for none, or None when it is too early to say."""
        start = text.casefold()
        tag = next((tag for tag in _TAGS if start.startswith(tag)), None)
        starts_line = not self._line.strip()
        if tag is None:
            return None if any(tag.startswith(start) for tag in _TAGS) else ""
        if starts_line:
            return tag
        if tag == "<tool_call":
            body = start.removeprefix("<tool_call>")
            if body == start:
                return None if "<tool_call>".startswith(start) else ""
            if not body.strip(" "):
                return None
            return tag if body.lstrip(" ")[0] in "\n<{" else ""
        return ""

    def feed(self, piece: str) -> str:
        text, self._held = self._held + piece, ""
        shown: list[str] = []
        while text:
            if self._closer is not None:
                end = text.casefold().find(self._closer) if self._closer else -1
                if end < 0:
                    # The closing tag can be split between two pieces as well.
                    self._held = text[-(len(self._closer) or 1) :]
                    break
                text = text[end + len(self._closer) :]
                # "</function_call" also ends "<function_calls>", so its ">" is still to come.
                self._closer = None if self._closer.endswith(">") else ">"
                continue
            if self._in_code_block:
                line_end = text.find("\n") + 1 or len(text)
                shown.append(self._show(text[:line_end]))
                text = text[line_end:]
                continue
            start = text.find("<")
            # A code block that opens before the "<" protects it.
            line_end = text.find("\n") + 1
            if start < 0 or 0 < line_end <= start:
                cut = line_end or len(text)
                shown.append(self._show(text[:cut]))
                text = text[cut:]
                continue
            shown.append(self._show(text[:start]))
            text = text[start:]
            tag = self._tag_at(text)
            if tag is None:
                self._held = text
                break
            if tag:
                self._closer = _TAGS[tag]
            else:
                shown.append(self._show("<"))
                text = text[1:]
        return "".join(shown)

    def rest(self) -> str:
        """What was still held back when the text ended, unless it began a call."""
        return self._held if self._closer is None and len(self._held) == 1 else ""


def strip_tool_syntax(text: str) -> str:
    """Remove tool-call markup a model emitted as prose after tools were withdrawn."""
    visible = VisibleText()
    return (visible.feed(text) + visible.rest()).strip()


# ---------- Reading the calls ----------

_CODE_BLOCK_RE = re.compile(r"^[ \t]*```.*?(?:^[ \t]*```|\Z)", re.DOTALL | re.MULTILINE)
_CALL_RE = re.compile(
    r"<tool_call\s*>(?P<body>.*?)(?:</tool_call\s*>|(?=<tool_call\s*>)|\Z)",
    re.DOTALL | re.IGNORECASE,
)
_FUNCTION_RE = re.compile(
    r"<function\s*=\s*(?P<name>[\w.-]{1,100})\s*>(?P<body>.*?)"
    r"(?:</function\s*>|(?=<function\s*=)|\Z)",
    re.DOTALL | re.IGNORECASE,
)
_PARAMETER_RE = re.compile(
    r"<parameter\s*=\s*(?P<name>\w{1,100})\s*>(?P<value>.*?)"
    r"(?:</parameter\s*>|(?=<parameter\s*=)|\Z)",
    re.DOTALL | re.IGNORECASE,
)


def _typed(value: str, kind: Any) -> Any:
    """The template writes every value as text. Give it back the type of the schema."""
    value = value.strip()
    if kind == "string" or not value:
        return value
    try:
        return json.loads(value.lower() if kind == "boolean" else value)
    except ValueError:
        return value


def _json_object(text: str) -> dict[str, Any] | None:
    """The JSON object that a text starts with, whatever stray tags follow it."""
    text = text.lstrip()
    if not text.startswith("{"):
        return None
    try:
        value, _end = json.JSONDecoder().raw_decode(text)
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def _offered_name(name: str, offered: dict[str, Any]) -> str:
    """The tool that is meant by a name with a bit too much on it: web_search_tool_call."""
    short = re.sub(r"(?:_tool)?(?:_call)?$", "", name)
    return short if name not in offered and short in offered else name


def _offered_arguments(arguments: dict[str, Any], properties: dict[str, Any]) -> dict[str, Any]:
    """Read a made-up plural, like queries for query, as its first value."""
    for wanted in properties:
        plural = f"{wanted[:-1]}ies" if wanted.endswith("y") else f"{wanted}s"
        if wanted in arguments or plural in properties or plural not in arguments:
            continue
        values = arguments[plural]
        if isinstance(values, str):
            try:
                values = json.loads(values)
            except ValueError:
                values = [values]
        if isinstance(values, list) and values:
            others = {key: value for key, value in arguments.items() if key != plural}
            arguments = others | {wanted: values[0]}
    return arguments


def parse_tool_calls(
    content: str, definitions: list[dict[str, Any]]
) -> tuple[str, list[dict[str, Any]]]:
    """Split a reply into its prose and the calls in it, in the shape llama.cpp returns.

    A call to a tool that is not offered counts only when the reply is nothing else: the
    model then hears which tools there are. In a reply with prose it is an example of
    the syntax, which is not for running.
    """
    prose = strip_tool_syntax(content)
    if prose == content.strip():
        return content, []
    offered = {
        tool["function"]["name"]: tool["function"]["parameters"].get("properties", {})
        for tool in definitions
    }
    text = _CODE_BLOCK_RE.sub("", content)
    calls: list[dict[str, Any]] = []
    for block in [match.group("body") for match in _CALL_RE.finditer(text)] or [text]:
        for function in _FUNCTION_RE.finditer(block):
            name, body = _offered_name(function.group("name"), offered), function.group("body")
            properties = offered.get(name, {})
            arguments = {
                parameter.group("name"): _typed(
                    parameter.group("value"),
                    properties.get(parameter.group("name"), {}).get("type"),
                )
                for parameter in _PARAMETER_RE.finditer(body)
            }
            arguments = _offered_arguments(arguments or _json_object(body) or {}, properties)
            calls.append({"name": name, "arguments": arguments})
        # Earlier Qwen models write the whole call as one JSON object.
        call = _json_object(block)
        if call and isinstance(call.get("name"), str):
            name = _offered_name(call["name"], offered)
            calls.append({"name": name, "arguments": call.get("arguments") or {}})
    if not calls or (prose and not any(call["name"] in offered for call in calls)):
        return content, []
    return prose, [{"function": call} for call in calls]
