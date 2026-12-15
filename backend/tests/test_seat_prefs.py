"""The seat map: "only these seats" / "not these seats" per car type.

The user marks seats on a купе or плацкарт map. Alerts, their dedup hash and
auto-buy must all see only the seats the user would take, and because eticket
reserves a RANGE (not seat numbers) the auto-buy pick must never span a free
seat the user ruled out. If eticket seats the group outside the choice anyway,
the order is cancelled.
"""

from __future__ import annotations

import pytest

from app.core.errors import InvalidPayload
from app.railway import seat_layout
from app.railway.models import CarDetail
from app.railway.user_client import v3_seat_requirements
from app.services.autobuy_service import seats_outside_choice
from app.services.subscription_service import load_seat_prefs, validate_seat_prefs
from app.worker import matcher
from app.worker.seats import pick_partial, pick_seats, range_is_safe

PLATS = "плацкарта"
KUPE = "купе"


def _filt(prefs=None, berth="any", car_types=()):
    return matcher.SubFilter(train_numbers=[], car_types=list(car_types),
                             berth=berth, seat_prefs=prefs)


def _car(number, ctype, places):
    return CarDetail(number=number, type=ctype, places=list(places))


# ---- the berth convention lives in one place -----------------------------------

def test_odd_seats_are_lower_berths():
    assert seat_layout.LOWER_IS_ODD is True
    assert seat_layout.is_lower(1) and seat_layout.is_lower(37) and seat_layout.is_lower(53)
    assert not seat_layout.is_lower(2) and not seat_layout.is_lower(54)


def test_side_berths_are_platskart_37_to_54_only():
    assert seat_layout.is_side(PLATS, 37) and seat_layout.is_side(PLATS, 54)
    assert not seat_layout.is_side(PLATS, 36)
    # In a купе car 37/38 is the half compartment by the conductor.
    assert not seat_layout.is_side(KUPE, 37)


def test_reserve_pins_follow_the_convention():
    assert v3_seat_requirements("Купе", [1, 3]) == {"seatsRange": "1-3", "seatsBottom": 2}
    assert v3_seat_requirements("Купе", [2, 4]) == {"seatsRange": "2-4", "seatsTop": 2}
    assert v3_seat_requirements("Купе", [1, 2]) == {"seatsRange": "1-2"}


# ---- validation ------------------------------------------------------------------

def test_normalize_sorts_and_dedups():
    got = seat_layout.normalize_prefs({KUPE: {"mode": "only", "seats": [5, 1, 5, 3]}})
    assert got == {KUPE: {"mode": "only", "seats": [1, 3, 5]}}


def test_empty_choice_means_no_restriction():
    assert seat_layout.normalize_prefs(None) is None
    assert seat_layout.normalize_prefs({}) is None
    assert seat_layout.normalize_prefs({PLATS: {"mode": "except", "seats": []}}) is None


@pytest.mark.parametrize("raw", [
    {"св": {"mode": "only", "seats": [1]}},          # no map for SV
    {KUPE: {"mode": "maybe", "seats": [1]}},
    {KUPE: {"mode": "only", "seats": [39]}},          # купе map ends at 38
    {PLATS: {"mode": "only", "seats": [55]}},
    {PLATS: {"mode": "only", "seats": [0]}},
    {PLATS: {"mode": "only", "seats": ["1"]}},
    {PLATS: {"mode": "only", "seats": [True]}},
    {PLATS: {"mode": "except", "seats": list(range(1, 55))}},   # nothing left
    [1, 2],
])
def test_bad_choices_are_refused(raw):
    with pytest.raises(InvalidPayload):
        validate_seat_prefs(raw, [])


def test_choice_for_an_unwatched_type_is_dropped():
    raw = {KUPE: {"mode": "only", "seats": [1]}, PLATS: {"mode": "only", "seats": [2]}}
    assert validate_seat_prefs(raw, [KUPE]) == {KUPE: {"mode": "only", "seats": [1]}}
    assert validate_seat_prefs(raw, ["сидячий"]) is None
    # No car types = any type, so both stay.
    assert set(validate_seat_prefs(raw, [])) == {KUPE, PLATS}


def test_jsonb_text_from_the_pool_is_parsed():
    assert load_seat_prefs('{"купе": {"mode": "only", "seats": [1]}}') == \
        {KUPE: {"mode": "only", "seats": [1]}}
    assert load_seat_prefs(None) is None
    assert load_seat_prefs("not json") is None


# ---- matching ----------------------------------------------------------------------

def test_only_keeps_just_the_picked_seats():
    cars = [_car("04", KUPE, [1, 2, 3, 9, 14])]
    snap = matcher.match(_filt({KUPE: {"mode": "only", "seats": [1, 2, 14]}}), "080Ф", cars)
    assert snap == {"04": {"lower": [1], "upper": [2, 14]}}


def test_except_drops_the_picked_seats():
    cars = [_car("09", PLATS, [35, 36, 37, 38, 5])]
    prefs = {PLATS: {"mode": "except", "seats": list(range(37, 55)) + [35, 36]}}
    assert matcher.match(_filt(prefs), "080Ф", cars) == {"09": {"lower": [5], "upper": []}}


def test_no_wanted_seat_free_means_no_alert():
    cars = [_car("04", KUPE, [9, 11])]
    assert matcher.match(_filt({KUPE: {"mode": "only", "seats": [1]}}), "080Ф", cars) is None


def test_choice_applies_to_every_car_of_that_type():
    cars = [_car("04", KUPE, [1, 3]), _car("06", KUPE, [1, 5]), _car("09", PLATS, [1, 5])]
    snap = matcher.match(_filt({KUPE: {"mode": "only", "seats": [1]}}), "080Ф", cars)
    # купе cars narrowed; the плацкарт car has no choice and stays whole.
    assert snap == {"04": {"lower": [1], "upper": []},
                    "06": {"lower": [1], "upper": []},
                    "09": {"lower": [1, 5], "upper": []}}


def test_berth_and_choice_both_apply():
    cars = [_car("04", KUPE, [1, 2, 3, 4])]
    snap = matcher.match(_filt({KUPE: {"mode": "only", "seats": [1, 2]}}, berth="lower"),
                         "080Ф", cars)
    assert snap == {"04": {"lower": [1], "upper": []}}


def test_seat_beyond_the_map_never_matches_only_but_passes_except():
    cars = [_car("04", KUPE, [40])]
    assert matcher.match(_filt({KUPE: {"mode": "only", "seats": [1]}}), "1", cars) is None
    assert matcher.match(_filt({KUPE: {"mode": "except", "seats": [1]}}), "1", cars) == \
        {"04": {"lower": [], "upper": [40]}}


def test_dedup_hash_ignores_seats_outside_the_choice():
    prefs = {KUPE: {"mode": "only", "seats": [1]}}
    a = matcher.match(_filt(prefs), "1", [_car("04", KUPE, [1, 9])])
    b = matcher.match(_filt(prefs), "1", [_car("04", KUPE, [1, 9, 11, 12])])
    assert matcher.snapshot_hash(a) == matcher.snapshot_hash(b)


def test_seated_cars_are_untouched():
    cars = [_car("02", "сидячий", [5, 6])]
    snap = matcher.match(_filt({KUPE: {"mode": "only", "seats": [1]}}), "1", cars)
    assert snap == {"02": {"places": [5, 6]}}


# ---- auto-buy: the v3 range must not hold an unwanted free seat -----------------------

def test_range_safety_respects_the_berth_pin():
    # 1-5 pinned to lower berths can only give 1, 3, 5: a free upper 2 is harmless.
    assert range_is_safe(KUPE, [1, 5], forbidden=[2, 4])
    assert not range_is_safe(KUPE, [1, 5], forbidden=[3])
    # Mixed levels are not pinned, so anything in 1-2 can be handed out.
    assert not range_is_safe(KUPE, [1, 4], forbidden=[2])


def test_any_pick_skips_a_range_spanning_an_excluded_seat():
    # Allowed 1, 17, 21; excluded 9 is free: 1-17 could give 9. 17-21 is safe.
    got = pick_seats(KUPE, [1, 17, 21], 2, "any", forbidden=[9])
    assert got == ([17, 21], False)


def test_any_pick_gives_up_when_every_range_is_unsafe():
    assert pick_seats(KUPE, [1, 17], 2, "any", forbidden=[9]) is None


def test_together_pick_pins_a_level_to_step_over_an_excluded_seat():
    # Compartment 1: 1, 3 allowed and free, 2 free but excluded. 1+3 pinned
    # lower never reaches 2.
    assert pick_seats(KUPE, [1, 3], 2, "together", forbidden=[2]) == ([1, 3], True)


def test_together_pick_rejects_a_mixed_range_over_an_excluded_seat():
    # 1 and 4 only: range 1-4 unpinned, 2 and 3 are free but excluded.
    assert pick_seats(KUPE, [1, 4], 2, "together", forbidden=[2, 3]) is None


def test_partial_pick_also_stays_safe():
    assert pick_partial(KUPE, [1, 17], 3, "any", forbidden=[9]) == ([1], True)


def test_without_forbidden_seats_the_old_pick_is_unchanged():
    assert pick_seats(PLATS, [3, 17], 2, "any") == ([3, 17], False)


# ---- auto-buy: eticket seats the group outside the choice ------------------------------

def test_given_seats_outside_only_are_flagged():
    pref = {"mode": "only", "seats": [1, 3]}
    assert seats_outside_choice("Купе", [1, 3], "any", pref) == []
    assert seats_outside_choice("Купе", [1, 2], "any", pref) == [2]


def test_given_excluded_seat_is_flagged():
    pref = {"mode": "except", "seats": [37, 38]}
    assert seats_outside_choice("Плацкартный", [37, 5], "any", pref) == [37]


def test_given_wrong_berth_is_flagged_without_a_map_choice():
    assert seats_outside_choice("Купе", [2], "lower", None) == [2]


def test_no_choice_accepts_any_seat():
    assert seats_outside_choice("Купе", [2, 40], "any", None) == []
    assert seats_outside_choice("Сидячий", [12], "lower", None) == []


def test_bot_line_folds_runs():
    prefs = {KUPE: {"mode": "only", "seats": [1, 3]},
             PLATS: {"mode": "except", "seats": list(range(37, 55))}}
    assert seat_layout.describe(prefs) == "Kupe: faqat 1, 3 · Plaskart: emas 37–54"
