# SPDX-License-Identifier: AGPL-3.0-or-later
from __future__ import annotations

import time

import pytest

from app.page_text import read_page, telling_title


ADDRESS = "https://news.example/sports/bowl-games-to-watch-on-saturday/ar-AA1abcde"
FILLER = "<p>" + "The game was played in front of a full house. " * 10 + "</p>"


def test_the_main_part_comes_before_what_surrounds_it() -> None:
    page = read_page(
        "<html><head><title>Bowl games</title><style>p { color: red }</style></head><body>"
        "<header>Site name<nav><ul><li>Home<li>Scores</ul></nav></header>"
        '<div role="navigation"><div>Teams</div><div>Tickets</div></div>'
        "<div>Breaking news</div>"
        "<main><article><header><h1>Five games today</h1></header>"
        "<aside><article>A related story</article></aside>"
        "<table><tr><th>Game<th>Time</tr><tr><td>Pinstripe Bowl</td><td>10 AM</td></tr></table>"
        f"<script>var menu = '<main>';</script>{FILLER}</article></main>"
        "<footer>All rights reserved</footer></body></html>",
        ADDRESS,
    )
    assert page.title == "Bowl games"
    assert page.text.startswith("Five games today\nGame | Time\nPinstripe Bowl | 10 AM\nThe game")
    assert page.text.endswith("Breaking news")
    for menu in ("Home", "Teams", "related story", "Site name", "rights reserved", "var menu"):
        assert menu not in page.text
    assert not page.bare


def test_a_page_without_a_main_part_keeps_its_text() -> None:
    # The menu is never closed, as happens on real pages.
    page = read_page(f"<title>Old page</title><nav>Home<div>{FILLER}</div>", ADDRESS)
    assert "played in front" in page.text
    page = read_page(f"<title>Old page</title><div>{FILLER}</div><p>Bye", ADDRESS)
    assert page.text.startswith("The game was played")
    assert page.text.endswith("Bye")


def test_a_page_that_was_cut_off_is_read_up_to_there() -> None:
    html = f"<title>Long</title><main>{FILLER}<p>The last words<script>var x = 1; <p>not text"
    page = read_page(html, ADDRESS)
    assert page.text.endswith("The last words")
    assert "not text" not in page.text


def test_a_short_page_that_needs_no_scripts_is_not_bare() -> None:
    page = read_page("<title>Hi</title><p>This domain is for examples, a|b||c.</p>", ADDRESS)
    assert not page.bare
    # Only the cells of a table are set apart.
    assert page.text == "This domain is for examples, a|b||c."


def test_words_are_whole_however_long_the_page_is() -> None:
    html = "<main>" + "".join(f"<p>game{number:06}</p>" for number in range(20_000)) + "</main>"
    assert len(html) > 200_000
    assert read_page(html, ADDRESS).text.split("\n") == [f"game{n:06}" for n in range(20_000)]


def test_a_page_that_only_its_scripts_would_fill_says_so() -> None:
    page = read_page(
        '<title>News</title><meta name="description" content="Five bowl games are on today.">'
        "<nav>Home</nav><main></main><script>load()</script>",
        ADDRESS,
    )
    assert page.bare
    assert page.text == "Five bowl games are on today.\nHome"
    assert page.title == "Bowl games to watch on saturday (News)"


@pytest.mark.parametrize(
    "html", ["<nav>" * 200_000, "<article><p>x" * 80_000, "<" * 1_000_000, '<a href="' * 100_000]
)
def test_a_broken_page_takes_no_long_time(html: str) -> None:
    started = time.monotonic()
    read_page(html, ADDRESS)
    assert time.monotonic() - started < 8


@pytest.mark.parametrize(
    ("title", "url", "told"),
    [
        (
            "MSN",
            "https://www.msn.com/en-us/sports/ncaafb/five-bowl-games-on-saturday/ar-AA1abcde?ocid=x",
            "Five bowl games on saturday (MSN)",
        ),
        ("msn.com", "https://www.msn.com/en-us/news/a_b_c.html", "A b c (msn.com)"),
        ("", "https://news.example/2026/storm-closes-two-passes.html", "Storm closes two passes (news.example)"),
        # Nothing in the address says more.
        ("MSN", "https://www.msn.com/en-us/news", "MSN"),
        ("", "https://news.example/", "news.example"),
        # A title of its own stays.
        ("MSN Weather", "https://www.msn.com/en-us/a-b-c-d", "MSN Weather"),
        ("Bowl games", "https://www.msn.com/en-us/a-b-c-d", "Bowl games"),
        ("天気予報", "https://www.msn.com/ja-jp/a-b-c-d", "天気予報"),
    ],
)
def test_a_title_tells_pages_of_one_site_apart(title: str, url: str, told: str) -> None:
    assert telling_title(title, url) == told
