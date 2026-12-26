# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tell a state or country that the user named from one that the model added.

A town that the user names alone is most likely the one near them, and the place search
works that out from their time zone. Models like to complete a town with a state all the
same, now and then with the wrong one, and a state settles which town is meant.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from difflib import get_close_matches

US_STATES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas",
    "CA": "California", "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware",
    "FL": "Florida", "GA": "Georgia", "HI": "Hawaii", "ID": "Idaho",
    "IL": "Illinois", "IN": "Indiana", "IA": "Iowa", "KS": "Kansas",
    "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland",
    "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota", "MS": "Mississippi",
    "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada",
    "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York",
    "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma",
    "OR": "Oregon", "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina",
    "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas", "UT": "Utah",
    "VT": "Vermont", "VA": "Virginia", "WA": "Washington", "WV": "West Virginia",
    "WI": "Wisconsin", "WY": "Wyoming", "DC": "District of Columbia",
}  # fmt: skip
_CODES = {name.casefold(): code for code, name in US_STATES.items()}
# Longest first, so "West Virginia" is found before "Virginia".
_STATE_NAMES = sorted(_CODES, key=len, reverse=True)
# Codes that are also everyday words, which only count in capitals.
_WORD_CODES = frozenset({"in", "or", "me", "hi", "ok", "oh", "us"})
# Countries that go by several names. A model may use another one than the user did.
_COUNTRIES = (
    frozenset({"us", "usa", "america", "united states", "united states of america"}),
    frozenset(
        {"uk", "gb", "united kingdom", "great britain", "britain", "england", "scotland",
         "wales", "northern ireland"}
    ),
    frozenset({"netherlands", "the netherlands", "holland"}),
)  # fmt: skip
# "The other Aurora" points back at a town that an answer named.
_POINTS_BACK = re.compile(r"\b(?:other|another|different|second)\b", re.IGNORECASE)


def _plain(text: str) -> str:
    """Words with single spaces between them, and "D.C." as "DC"."""
    return " ".join(re.findall(r"\w+", text.replace(".", "").replace("'", "")))


def _exactly(name: str, text: str) -> bool:
    return f" {name} " in f" {text.casefold()} "


def _said(name: str, text: str) -> bool:
    """Whether the text has the name, or something close enough to be a typing mistake."""
    name = _plain(name).casefold()
    if not name:
        return False
    if _exactly(name, text):
        return True
    if len(name) < 4:
        return False
    words = text.casefold().split()
    size = len(name.split())
    phrases = {" ".join(words[at : at + size]) for at in range(len(words) - size + 1)}
    return bool(get_close_matches(name, phrases, n=1, cutoff=0.75))


def _split(place: str) -> tuple[str, list[str]]:
    """ "Paris TX" and "Paris, Texas, USA" as a town and what it is in."""
    parts = [part.strip() for part in place.split(",") if part.strip()]
    if len(parts) != 1:
        return (parts[0], parts[1:]) if parts else ("", [])
    words = parts[0].split()
    for name in _STATE_NAMES:
        size = len(name.split())
        if len(words) > size and " ".join(words[-size:]).casefold() == name:
            return " ".join(words[:-size]), [" ".join(words[-size:])]
    if len(words) > 1 and words[-1].replace(".", "").upper() in US_STATES:
        return " ".join(words[:-1]), [words[-1]]
    return parts[0], []


def _region_said(region: str, town: str, text: str) -> bool:
    """Whether the text names the region in any of its forms: "Pennsylvania", "PA", "pa"."""
    region = _plain(region).casefold()
    region = US_STATES.get(region.upper(), region).casefold()
    town = _plain(town).casefold()
    code = _CODES.get(region)
    if code:
        if code in text.split():
            return True
        lower = code.casefold()
        if lower not in _WORD_CODES and _exactly(f"{town} {lower}", text):
            return True
    # The town's own words are no region: "Kansas City" does not say which of its two states.
    without_town = re.sub(rf"\b{re.escape(town)}\b", " ", text, flags=re.IGNORECASE)
    for names in _COUNTRIES:
        if region in names:
            words = without_town.split()
            return "US" in words and "us" in names or any(
                _exactly(name, without_town) for name in names - _WORD_CODES
            )
    return _said(region, " ".join(without_town.split()))


def as_named(place: str, conversation: Sequence[dict[str, str]]) -> tuple[str, str | None]:
    """The place as far as the user named it, and the state or country the model added.

    "Aurora, Illinois" stays whole for "Aurora IL", and also for "Wrigley Field", since a
    town that the user did not name was worked out together with its state. For "Aurora" it
    becomes "Aurora" with "Illinois" as the model's guess.
    """
    town, regions = _split(place)
    if not regions or not conversation:
        return place, None

    def texts(messages: Iterable[dict[str, str]], *roles: str) -> str:
        return _plain("\n".join(m["content"] for m in messages if m.get("role") in roles))

    asked = texts(conversation[-1:], "user")
    typed = texts(conversation, "user")
    if not _said(town, typed):
        return place, None
    # "And on Monday?" goes by the town in the last answer, state included. A question that
    # names the town again does not, or one wrong guess would settle the rest of the chat.
    follows_up = not _said(town, asked) or _POINTS_BACK.search(asked)
    text = texts(conversation, "user", "assistant") if follows_up else typed
    named = [region for region in regions if _region_said(region, town, text)]
    added = [region for region in regions if region not in named]
    if not added:
        return place, None
    return ", ".join([town, *named]), ", ".join(added)
