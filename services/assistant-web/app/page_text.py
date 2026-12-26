# SPDX-License-Identifier: AGPL-3.0-or-later
"""The words of a web page, with what the page is about ahead of what surrounds it."""

from __future__ import annotations

import re
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Literal
from urllib.parse import unquote, urlsplit


Part = Literal["main", "other", "menu", "skip"]

# What an element is, by its tag or by the role that a site gives a plain <div>.
_PARTS: dict[str, Part] = {
    "main": "main",
    "article": "main",
    "nav": "menu",
    "navigation": "menu",
    "menu": "menu",
    "header": "menu",
    "banner": "menu",
    "footer": "menu",
    "contentinfo": "menu",
    "aside": "menu",
    "complementary": "menu",
    "search": "menu",
    "script": "skip",
    "style": "skip",
    "svg": "skip",
    "noscript": "skip",
    "template": "skip",
    "select": "skip",
    "textarea": "skip",
    "iframe": "skip",
    "dialog": "skip",
}
_LINES = frozenset(
    "address article blockquote br caption dd div dl dt figcaption figure footer h1 h2 h3 h4 h5 h6 "
    "header hr li main nav ol option p pre section table tr ul".split()
)
_CELLS = frozenset({"td", "th"})
# Marks the start of a cell until its row is put together. No page has this in its text.
_CELL = "\x1f"
# A page is read for at most this long. Its size is bounded where it is fetched.
_READING_SECONDS = 5.0
_PIECE_CHARS = 65_536
# No real page nests its parts anywhere near this deep.
_MAX_OPEN = 100
# With less text than this, the menus and the description of a page are worth reading too,
# and if it has scripts, they are what would fill it in.
_SHORT_CHARS = 200


@dataclass(slots=True)
class _Open:
    tag: str
    # What the text in it is, which also depends on what the element itself stands in.
    part: Part
    # Elements of the same tag inside it, whose end tags are not this one's.
    inside: int = 0


@dataclass(slots=True)
class Page:
    title: str
    text: str
    # Whether the page shows next to nothing to a reader that runs no scripts.
    bare: bool = field(default=False)


class _Reader(HTMLParser):
    """Sorts the text by the part of the page it stands in.

    Real pages leave elements open, so an end tag closes whatever is still open inside
    its element, and text that ends up in no part at all is kept as "other".
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.shared_title = ""
        self.description = ""
        self.texts: dict[Part, list[str]] = {"main": [], "other": [], "menu": []}
        self._open: list[_Open] = []
        self._in_title = False
        self.has_scripts = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "meta":
            self._meta(dict(attrs))
            return
        self.has_scripts = self.has_scripts or tag == "script"
        role = next((value for name, value in attrs if name == "role" and value), "")
        part = _PARTS.get(role.casefold()) or _PARTS.get(tag)
        if part and len(self._open) < _MAX_OPEN:
            self._open.append(_Open(tag, self._part_in(self._part, part, tag)))
        else:
            for element in reversed(self._open):
                if element.tag == tag:
                    element.inside += 1
                    break
        if tag == "title":
            self._in_title = self._part != "skip" and not self.title
        self._break(tag)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        # "<svg/>" opens nothing.
        if tag == "meta":
            self._meta(dict(attrs))
        self._break(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False
        for at in range(len(self._open) - 1, -1, -1):
            element = self._open[at]
            if element.tag != tag:
                continue
            if element.inside:
                element.inside -= 1
            else:
                del self._open[at:]
            break
        self._break(tag)

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
        elif self._part != "skip":
            self.texts[self._part].append(data)

    def _break(self, tag: str) -> None:
        if self._part != "skip" and (tag in _LINES or tag in _CELLS):
            self.texts[self._part].append(_CELL if tag in _CELLS else "\n")

    @property
    def _part(self) -> Part:
        return self._open[-1].part if self._open else "other"

    @staticmethod
    def _part_in(around: Part, part: Part, tag: str) -> Part:
        if "skip" in (around, part):
            return "skip"
        if around == "main" and tag == "header":
            # The header of an article has its title and its date.
            return "main"
        if around == "menu" and tag == "article":
            # Related stories beside the text are articles as well, but no main part.
            return "menu"
        return part

    def _meta(self, attributes: dict[str, str | None]) -> None:
        name = (attributes.get("property") or attributes.get("name") or "").casefold()
        content = attributes.get("content") or ""
        if name == "og:title":
            self.shared_title = self.shared_title or content
        elif name in {"description", "og:description"}:
            self.description = self.description or content


def _lines(parts: list[str]) -> Iterator[str]:
    previous = ""
    for raw in " ".join(parts).split("\n"):
        line = " | ".join(filter(None, (" ".join(cell.split()) for cell in raw.split(_CELL))))
        if line and line != previous:
            yield line
            previous = line


def _pieces(html: str) -> Iterator[str]:
    """Cut in front of a tag, so that no word is read as two."""
    start = 0
    while start < len(html):
        end = start + _PIECE_CHARS
        tag = html.rfind("<", start + 1, end) if end < len(html) else -1
        end = tag if tag > start else end
        yield html[start:end]
        start = end


def read_page(html: str, url: str) -> Page:
    """The title and the text of a page. Its menus only count when there is little else."""
    reader = _Reader()
    stop = time.monotonic() + _READING_SECONDS
    for piece in _pieces(html):
        reader.feed(piece)
        if time.monotonic() > stop:
            break
    else:
        reader.close()
    text = "\n".join([*_lines(reader.texts["main"]), *_lines(reader.texts["other"])])
    short = len(text) < _SHORT_CHARS
    if short:
        text = "\n".join([*_lines([reader.description, "\n", text]), *_lines(reader.texts["menu"])])
    titles = (" ".join(title.split()) for title in (reader.title, reader.shared_title))
    title = next((title for title in titles if title and not only_names_site(title, url)), "")
    return Page(
        title or telling_title(reader.title, url), text, bare=short and reader.has_scripts
    )


# ---------- Titles ----------


def _site(url: str) -> str:
    return (urlsplit(url).hostname or "").casefold().removeprefix("www.")


def only_names_site(title: str, url: str) -> bool:
    """Whether a title is no more than "MSN" or "msn.com" for a page of msn.com."""
    letters = re.sub(r"[^\w.]", "", title.casefold()).strip(".")
    site = _site(url)
    names = {site, *site.split("."), ".".join(site.split(".")[-2:])}
    return not letters or letters in names


def telling_title(title: str, url: str) -> str:
    """A title that tells two pages of one site apart, from the address if need be.

    News sites put the headline in the address, as in
    /sports/bowl-games-to-watch-on-saturday/ar-AA1abcde.
    """
    title = " ".join(title.split())
    if not only_names_site(title, url):
        return title
    named = title or _site(url)
    slugs = (
        re.sub(r"\.\w{2,5}$", "", unquote(segment)) for segment in urlsplit(url).path.split("/")
    )
    words = max((re.split(r"[-_+ ]+", slug.strip("-_ ")) for slug in slugs), key=len, default=[])
    if len(words) < 3:
        return named
    headline = " ".join(words)
    return f"{headline[:1].upper()}{headline[1:]} ({named})"
