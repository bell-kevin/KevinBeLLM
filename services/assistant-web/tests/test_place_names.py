# SPDX-License-Identifier: AGPL-3.0-or-later
from __future__ import annotations

import pytest

from app.place_names import as_named


def _conversation(*texts: str) -> list[dict[str, str]]:
    roles = ("user", "assistant")
    return [{"role": roles[at % 2], "content": text} for at, text in enumerate(texts)]


@pytest.mark.parametrize(
    ("place", "asked", "named", "added"),
    [
        # The model completed the town by itself.
        ("Aurora, Illinois", "How is the weather in Aurora tomorrow?", "Aurora", "Illinois"),
        ("Aurora, IL", "weather in aurora", "Aurora", "IL"),
        ("Aurora Illinois", "weather in Aurora", "Aurora", "Illinois"),
        ("Aurora, Illinois, USA", "weather in Aurora", "Aurora", "Illinois, USA"),
        # A typing mistake is still the name of the town.
        ("Aurora, Illinois", "weather in Auroa tomorrow", "Aurora", "Illinois"),
        # Everyday words are no states, and a town's own name does not say its state.
        ("Aurora, Indiana", "weather in Aurora in the morning", "Aurora", "Indiana"),
        ("Portland, Oregon", "weather in portland or seattle", "Portland", "Oregon"),
        ("Aurora, USA", "tell us the weather in Aurora", "Aurora", "USA"),
        ("Kansas City, Kansas", "what time is it in Kansas City", "Kansas City", "Kansas"),
        # What the user did name stays.
        ("Aurora, Ontario, Canada", "weather in Aurora, Canada", "Aurora, Canada", "Ontario"),
    ],
)
def test_a_state_that_the_model_added_is_told_apart(
    place: str, asked: str, named: str, added: str
) -> None:
    assert as_named(place, _conversation(asked)) == (named, added)


@pytest.mark.parametrize(
    ("place", "asked"),
    [
        ("Aurora, Illinois", "weather in Aurora, Illinois"),
        ("Aurora, Illinois", "weather in Aurora, IL"),
        ("Aurora, Illinois", "weather in aurora il"),
        ("Aurora, IL", "weather in Aurora, Illinois"),
        ("Aurora, Illinois", "In Illinois, how is the weather in Aurora?"),
        ("Aurora, Illinois", "weather in Aurora, Ilinois"),
        ("Washington, D.C.", "weather in washington dc"),
        ("Birmingham, UK", "what time is it in Birmingham, England"),
        ("Aurora, United States", "weather in Aurora, U.S."),
        # A town that the user did not name was worked out together with its state.
        ("Chicago, Illinois", "weather at Wrigley Field"),
        ("Salt Lake City", "weather in salt lake"),
        ("80012", "weather in 80012"),
    ],
)
def test_a_place_that_the_user_settled_stays_whole(place: str, asked: str) -> None:
    assert as_named(place, _conversation(asked)) == (place, None)


def test_a_follow_up_goes_by_the_town_in_the_answer() -> None:
    answer = "It is 40°F in Aurora, Colorado. There is also an Aurora in Illinois."
    talk = ("How is the weather in Aurora?", answer)
    for question in ("And on Monday?", "I meant the other one", "What about the other Aurora?"):
        assert as_named("Aurora, Illinois", _conversation(*talk, question)) == (
            "Aurora, Illinois",
            None,
        )
    # Asking for the town again is a new question, which an earlier guess does not settle.
    assert as_named("Aurora, Illinois", _conversation(*talk, "Any earthquakes near Aurora?")) == (
        "Aurora",
        "Illinois",
    )
    # Unless the user named the state before.
    talk = ("How is the weather in Aurora, Illinois?", "It is 20°F there.")
    assert as_named("Aurora, Illinois", _conversation(*talk, "Any earthquakes near Aurora?")) == (
        "Aurora, Illinois",
        None,
    )


def test_without_a_conversation_nothing_is_taken_away() -> None:
    assert as_named("Aurora, Illinois", ()) == ("Aurora, Illinois", None)
    assert as_named("", _conversation("hello")) == ("", None)
