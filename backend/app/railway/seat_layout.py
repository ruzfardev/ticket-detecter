"""Berth facts for купе and плацкарт cars, and the user's seat choice.

Everything that decides whether a seat number is a lower or an upper berth
reads `is_lower` here, so the convention lives in one place:

    odd = lower, even = upper        (railway.uz / RZD numbering)

That holds for the compartment berths 1-36, the купе half-compartment 37/38
next to the conductor, and the плацкарт side berths 37-54 (side pair 53/54
faces compartment 1, 37/38 faces compartment 9). eticket draws odd numbers on
the top row of its plan-view map, which is NOT the upper berth. If eticket
ever proves the opposite, flip LOWER_IS_ODD (and the mini-app's twin in
mini-app/src/lib/carLayouts.ts).

A subscription's seat choice (`seat_prefs`) is per car type, because car
numbers change from train to train and date to date:

    {"купе":      {"mode": "only",   "seats": [1, 3, 5]},
     "плацкарта": {"mode": "except", "seats": [37, 38, 35, 36]}}

'only'   — just these seats count; any other free seat is ignored.
'except' — every seat counts but these.
A car type with no entry is not restricted.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

LOWER_IS_ODD = True

# Highest seat number on the map we draw for each type. A real car may sell
# fewer (a купе car without 37/38); a number above this is a layout we do not
# know, see `seat_matches`.
LAST_SEAT: dict[str, int] = {"купе": 38, "плацкарта": 54}
PREF_TYPES = frozenset(LAST_SEAT)
MODES = frozenset({"only", "except"})


def is_lower(seat: int) -> bool:
    return (int(seat) % 2 == 1) == LOWER_IS_ODD


def is_side(car_type: str, seat: int) -> bool:
    return car_type == "плацкарта" and 37 <= int(seat) <= 54


class InvalidSeatPrefs(ValueError):
    pass


def normalize_prefs(raw: Any) -> dict[str, dict] | None:
    """Validate a seat choice from the API; None means no restriction.

    Raises InvalidSeatPrefs with a reason the mini-app can show."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise InvalidSeatPrefs("seat_prefs must be an object")
    out: dict[str, dict] = {}
    for ctype, pref in raw.items():
        if ctype not in PREF_TYPES:
            raise InvalidSeatPrefs(f"seat choice is only for купе/плацкарта, not {ctype!r}")
        if not isinstance(pref, dict):
            raise InvalidSeatPrefs(f"{ctype}: must be an object")
        mode = pref.get("mode")
        if mode not in MODES:
            raise InvalidSeatPrefs(f"{ctype}: mode must be 'only' or 'except'")
        seats_raw = pref.get("seats")
        if not isinstance(seats_raw, list):
            raise InvalidSeatPrefs(f"{ctype}: seats must be a list")
        seats: set[int] = set()
        for s in seats_raw:
            if isinstance(s, bool) or not isinstance(s, int):
                raise InvalidSeatPrefs(f"{ctype}: seat {s!r} is not a number")
            if not 1 <= s <= LAST_SEAT[ctype]:
                raise InvalidSeatPrefs(f"{ctype}: no seat {s} on this car")
            seats.add(s)
        if not seats:
            continue    # nothing picked = no restriction
        if mode == "except" and len(seats) >= LAST_SEAT[ctype]:
            raise InvalidSeatPrefs(f"{ctype}: every seat is excluded, nothing left to watch")
        out[ctype] = {"mode": mode, "seats": sorted(seats)}
    return out or None


def pref_for(prefs: dict | None, car_type: str) -> dict | None:
    if not prefs:
        return None
    return prefs.get(car_type)


def seat_matches(car_type: str, seat: int, berth: str = "any",
                 pref: dict | None = None) -> bool:
    """Whether one seat number satisfies the subscription for this car type.

    `berth` ('lower' | 'upper' | 'any') is the older, coarser filter; both
    apply when both are set. A number beyond the drawn map (unknown layout)
    cannot have been picked, so 'only' never matches it and 'except' lets it
    through."""
    seat = int(seat)
    if car_type in PREF_TYPES and berth in ("lower", "upper"):
        if is_lower(seat) != (berth == "lower"):
            return False
    if pref:
        picked = seat in set(pref.get("seats") or [])
        return picked if pref.get("mode") == "only" else not picked
    return True


def allowed_seats(car_type: str, places: Iterable[int], berth: str = "any",
                  pref: dict | None = None) -> list[int]:
    return sorted(int(p) for p in places if seat_matches(car_type, p, berth, pref))


def unknown_seats(car_type: str, places: Iterable[int]) -> list[int]:
    """Seat numbers a car sells that our map does not draw."""
    last = LAST_SEAT.get(car_type)
    if last is None:
        return []
    return sorted(int(p) for p in places if int(p) > last)


def seat_list(seats: Iterable[int], limit: int = 8) -> str:
    """'1, 3, 37–54': runs of three or more consecutive seats are folded
    (the mini-app's seatList does the same)."""
    s = sorted(set(int(x) for x in seats))
    parts: list[str] = []
    i = 0
    while i < len(s):
        j = i
        while j + 1 < len(s) and s[j + 1] == s[j] + 1:
            j += 1
        if j - i >= 2:
            parts.append(f"{s[i]}–{s[j]}")
        else:
            parts.extend(str(x) for x in s[i:j + 1])
        i = j + 1
    if len(parts) > limit:
        return ", ".join(parts[:limit]) + f" +{len(parts) - limit}"
    return ", ".join(parts)


def describe(prefs: dict | None) -> str:
    """One line for the bot: 'Kupe: faqat 1, 3 · Plaskart: emas 37–54'."""
    if not prefs:
        return ""
    names = {"купе": "Kupe", "плацкарта": "Plaskart"}
    parts = []
    for ctype in ("купе", "плацкарта"):
        p = prefs.get(ctype)
        if not p or not p.get("seats"):
            continue
        word = "faqat" if p["mode"] == "only" else "emas"
        parts.append(f"{names[ctype]}: {word} {seat_list(p['seats'])}")
    return " · ".join(parts)
