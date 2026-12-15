"""Choosing seats for an auto-buy group inside one car.

One eticket order covers one car, so every seat comes from the same one. The
subscription says whether the group must sit together
(`autobuy_seat_adjacency`):

  'any'       any free seats in the car. A shared compartment is still taken
              when the car has one; otherwise the lowest numbers, as before.
  'together'  only seats in one compartment. A group larger than a
              compartment may spread over neighbouring compartments.

"Together" means the berths of one compartment — 1-3, 5-7, 2-4 — never the
side berths across the aisle (37-54 in a плацкарт), which the user explicitly
does not count as sitting together.

Seat numbering comes from railway.uz's car layouts: compartment k holds seats
4k-3..4k in плацкарт and купе, 2k-1..2k in SV and lux cars; odd numbers are the
lower berths. Seated cars have no published layout, so there "together" is
the closest thing we can tell from numbers alone: consecutive seats.

eticket's v3 reserve takes a seat RANGE, not seat numbers: asking for 1 and 5
is asking for "any two of 1-5" (pinned to lower or upper berths when every
chosen seat is one kind). So a pick is only safe when no free seat the user
does not want — `forbidden` — lies inside that range: eticket could hand it
out instead. `forbidden` is the car's free seats the subscription filtered
out (not on the user's map choice, or the wrong berth).
"""

from __future__ import annotations

from collections.abc import Iterable

from app.railway.seat_layout import is_lower

# car type -> (seats per compartment, last compartment seat). Seats above the
# last one are side berths (плацкарт) or service seats and never "together".
COMPARTMENTS: dict[str, tuple[int, int]] = {
    "плацкарта": (4, 36),
    "купе": (4, 36),
    "св": (2, 18),
    "люкс": (2, 18),
}

# Only these have the odd = lower / even = upper convention.
_BERTH_TYPES = {"плацкарта", "купе"}

ADJACENCY_ANY = "any"
ADJACENCY_TOGETHER = "together"


def _lower_first(car_type: str, seats: Iterable[int]) -> list[int]:
    """Lower berths before upper ones, then by number. A group asking for two
    seats in a compartment gets 1-3 (both lower) before 1-2."""
    if car_type in _BERTH_TYPES:
        return sorted(seats, key=lambda s: (not is_lower(s), s))
    return sorted(seats)


def range_is_safe(car_type: str, chosen: Iterable[int], forbidden: Iterable[int]) -> bool:
    """Whether reserving `chosen` as a v3 range can only hand out wanted seats.

    Mirrors user_client.v3_seat_requirements: the range is min..max, pinned
    to one berth level when every chosen seat shares it."""
    chosen = sorted(int(s) for s in chosen)
    if not chosen:
        return False
    lo, hi = chosen[0], chosen[-1]
    pin: bool | None = None          # True = lower only, False = upper only
    if car_type in _BERTH_TYPES:
        levels = {is_lower(s) for s in chosen}
        if len(levels) == 1:
            pin = levels.pop()
    for f in forbidden:
        f = int(f)
        if lo <= f <= hi and (pin is None or is_lower(f) == pin):
            return False
    return True


def _candidates(car_type: str, taken: list[int], n: int) -> list[list[int]]:
    """Ways to take `n` of a compartment group: lower berths first, then the
    same group pinned to one berth level (a narrower v3 range)."""
    out = [sorted(_lower_first(car_type, taken)[:n])]
    if car_type in _BERTH_TYPES:
        lows = sorted(s for s in taken if is_lower(s))
        highs = sorted(s for s in taken if not is_lower(s))
        for lst in (lows, highs):
            if len(lst) >= n and lst[:n] not in out:
                out.append(lst[:n])
    return out


def pick_together(car_type: str, free: Iterable[int], n: int,
                  forbidden: Iterable[int] = ()) -> list[int] | None:
    """`n` seats that sit together, or None if the car has no such group."""
    seats = sorted(set(int(s) for s in free))
    forbidden = set(int(s) for s in forbidden) - set(seats)
    if n <= 0 or len(seats) < n:
        return None

    layout = COMPARTMENTS.get(car_type)
    if layout is None:
        # No layout: the first run of `n` consecutive numbers. A run has no
        # gaps, so nothing forbidden can sit inside its range.
        for i in range(len(seats) - n + 1):
            if seats[i + n - 1] - seats[i] == n - 1:
                return seats[i:i + n]
        return None

    size, last = layout
    # A group that fits in one compartment must sit in one: 3 and 5 are
    # neighbours by number but a wall apart. Only a larger group spreads, and
    # over no more compartments than it needs.
    max_span = -(-n // size)
    by_comp: dict[int, list[int]] = {}
    for s in seats:
        if 1 <= s <= last:
            by_comp.setdefault((s - 1) // size, []).append(s)

    # Fewest compartments first, then the most lower berths, then the front
    # of the car.
    best: tuple[tuple[int, int, int], list[int]] | None = None
    for start in sorted(by_comp):
        taken: list[int] = []
        k = start
        while k in by_comp and k - start < max_span:
            taken.extend(by_comp[k])
            if len(taken) >= n:
                break
            k += 1
        if len(taken) < n:
            continue
        for chosen in _candidates(car_type, taken, n):
            if not range_is_safe(car_type, chosen, forbidden):
                continue
            lowers = sum(1 for s in chosen if is_lower(s)) if car_type in _BERTH_TYPES else 0
            score = (k - start + 1, -lowers, start)
            if best is None or score < best[0]:
                best = (score, chosen)
            break
    return best[1] if best else None


def _safe_scattered(car_type: str, seats: list[int], n: int,
                    forbidden: set[int]) -> list[int] | None:
    """`n` seats anywhere in the car whose v3 range holds nothing forbidden:
    the tightest window over all free seats, or over one berth level."""
    lists = [seats]
    if car_type in _BERTH_TYPES:
        lists += [[s for s in seats if is_lower(s)], [s for s in seats if not is_lower(s)]]
    best: tuple[tuple[int, int], list[int]] | None = None
    for lst in lists:
        for i in range(len(lst) - n + 1):
            w = lst[i:i + n]
            if not range_is_safe(car_type, w, forbidden):
                continue
            score = (w[-1] - w[0], w[0])
            if best is None or score < best[0]:
                best = (score, w)
    return best[1] if best else None


def pick_seats(
    car_type: str, free: Iterable[int], n: int, adjacency: str,
    forbidden: Iterable[int] = (),
) -> tuple[list[int], bool] | None:
    """`n` seats for the group and whether they sit together, or None.

    With 'together' only a group that sits together is returned; with 'any' a
    together group wins when there is one, and the lowest numbers otherwise —
    or, when some free seats are unwanted, the tightest range that holds none
    of them.
    """
    seats = sorted(set(int(s) for s in free))
    forbidden = set(int(s) for s in forbidden) - set(seats)
    together = pick_together(car_type, seats, n, forbidden)
    if together:
        return together, True
    if adjacency == ADJACENCY_TOGETHER or len(seats) < n or n <= 0:
        return None
    if not forbidden:
        return seats[:n], False
    got = _safe_scattered(car_type, seats, n, forbidden)
    return (got, False) if got else None


def pick_partial(
    car_type: str, free: Iterable[int], n: int, adjacency: str,
    forbidden: Iterable[int] = (),
) -> tuple[list[int], bool] | None:
    """The largest group short of `n` the car can seat under the same rule —
    for the 'partial' strategy, when nobody's car fits the whole group."""
    seats = sorted(set(int(s) for s in free))
    forbidden = list(forbidden)
    for m in range(min(n - 1, len(seats)), 0, -1):
        got = pick_seats(car_type, seats, m, adjacency, forbidden)
        if got:
            return got
    return None
