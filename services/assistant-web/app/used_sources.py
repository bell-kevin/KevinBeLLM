# SPDX-License-Identifier: AGPL-3.0-or-later
"""Which pages are listed under an answer: the ones it used, not all that were found."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

from .tools import AddressKey, address_key, typed_addresses


Source = Mapping[str, Any]

# The page draws no more than this.
MAX_SOURCES = 20
MAX_CLOSEST = 3
MIN_SHARED_WORDS = 3
MIN_SHARED_WITH_ARTICLE = 2
_SMALL_WORDS = frozenset({"a", "an", "and", "at", "by", "for", "in", "of", "on", "or", "the", "to"})


def used_sources(
    answer: str, looked_up: Iterable[Source], found: Iterable[Source]
) -> list[dict[str, str]]:
    """The sources of an answer, first the ones it links, in the order it links them.

    ``looked_up`` came from a lookup of one thing, or is a page that was opened. ``found``
    are search results: the model reads all of them, and uses a few.
    """
    lookups = _by_address(looked_up)
    results = _by_address(found)
    pages = results | lookups

    used: dict[AddressKey, Source] = {}
    for url in typed_addresses(answer):
        key = _find(pages, address_key(url))
        if key is not None:
            used.setdefault(key, pages[key])
    # An answer often uses a lookup without a link to it, so a lookup is left out only
    # when the answer is about something else.
    words = _words(answer)
    mentioned = {
        key: source
        for key, source in lookups.items()
        if _is_mentioned(source.get("about"), words)
    }
    # The article about a town has the name of the town, and so does its forecast. Beside
    # another lookup, an article counts only when the answer says something from it.
    beside_another = any("text" not in source for source in mentioned.values())
    for key, source in mentioned.items():
        if not beside_another or _says_something_from(source, answer):
            used.setdefault(key, source)
    # An answer that names nothing still says what it rests on.
    chosen = list((used or lookups).values()) or _closest(answer, results.values())
    return [
        {"title": source["title"][:200] or source["url"], "url": source["url"][:2048]}
        for source in chosen[:MAX_SOURCES]
    ]


def _by_address(sources: Iterable[Source]) -> dict[AddressKey, Source]:
    pages: dict[AddressKey, Source] = {}
    for source in sources:
        key = address_key(source["url"])
        if key is not None:
            pages.setdefault(key, source)
    return pages


def _find(pages: Mapping[AddressKey, Source], wanted: AddressKey | None) -> AddressKey | None:
    if wanted is None or wanted in pages:
        return wanted
    # Models leave out what follows the question mark, which is often only tracking.
    host, path, query = wanted
    same_page = [key for key in pages if key[:2] == (host, path) and not (query and key[2])]
    return same_page[0] if len(same_page) == 1 else None


def _words(text: str) -> set[str]:
    return set(re.findall(r"\w+", text.casefold())) - _SMALL_WORDS


def _is_mentioned(names: Iterable[str] | None, words: set[str]) -> bool:
    """Whether an answer has at least half the words of one of these names."""
    if not names:
        # A lookup that gives no names is always used, such as a forecast.
        return True
    return any(
        len(name_words & words) * 2 >= len(name_words)
        for name in names
        if (name_words := _words(name))
    )


def _says_something_from(source: Source, answer: str) -> bool:
    """Whether an answer shares more with the text of a lookup than what it is called."""
    if "text" not in source:
        return True
    named = _long_words(" ".join(source.get("about") or ()))
    shared = (_long_words(answer) & _long_words(source["text"])) - named
    return len(shared) >= MIN_SHARED_WITH_ARTICLE


def _closest(answer: str, results: Iterable[Source]) -> list[Source]:
    """The search results that say the most of what an answer without links says."""
    words = _long_words(answer)
    shared = [
        (len(words & _long_words(f"{result['title']} {result.get('text', '')}")), result)
        for result in results
    ]
    shared = [item for item in shared if item[0] >= MIN_SHARED_WORDS]
    shared.sort(key=lambda item: item[0], reverse=True)
    return [result for _count, result in shared[:MAX_CLOSEST]]


def _long_words(text: str) -> set[str]:
    return {word for word in _words(text) if len(word) >= 5}
