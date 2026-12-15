"""
Match a subscription against a list of CarDetail.

Returns a snapshot dict suitable for notification_log.seats_snapshot:
  { car_number: {"lower": [seat#], "upper": [seat#]} }     # for плацкарта/купе
  { car_number: {"places": [seat#]} }                       # other types

Returns None if nothing matches (so worker skips notification).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from app.core.logging import logger
from app.railway import seat_layout
from app.railway.models import BERTH_TYPES, CarDetail


@dataclass(slots=True)
class SubFilter:
    train_numbers: list[str]       # empty = any
    car_types: list[str]           # empty = any
    berth: str                     # 'lower' | 'upper' | 'any'
    # Seats picked on the map, per car type (app.railway.seat_layout).
    seat_prefs: dict | None = None


def match(filt: SubFilter, train_number: str, cars: list[CarDetail]) -> dict | None:
    """Return snapshot dict, or None if no seats match."""
    if filt.train_numbers and train_number not in filt.train_numbers:
        return None

    car_type_set = set(filt.car_types) if filt.car_types else None
    snapshot: dict[str, dict] = {}

    for car in cars:
        if car_type_set is not None and car.type not in car_type_set:
            continue
        if not car.places:
            continue

        if car.type in BERTH_TYPES:
            # Only the seats the user would take: an alert, its dedup hash and
            # auto-buy all see the same narrowed list.
            pref = seat_layout.pref_for(filt.seat_prefs, car.type)
            if pref:
                odd = seat_layout.unknown_seats(car.type, car.places)
                if odd:
                    logger.info("seat_map_unknown_seats", car=car.number,
                                car_type=car.type, seats=odd)
            places = seat_layout.allowed_seats(car.type, car.places, filt.berth, pref)
            if not places:
                continue
            lower = [p for p in places if seat_layout.is_lower(p)]
            upper = [p for p in places if not seat_layout.is_lower(p)]
            snapshot[car.number] = {"lower": lower, "upper": upper}
        else:
            # Other car types — berth has no meaning
            snapshot[car.number] = {"places": sorted(car.places)}

    return snapshot or None


def snapshot_hash(snapshot: dict) -> str:
    canonical = json.dumps(snapshot, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()[:16]


def count_seats(snapshot: dict) -> int:
    total = 0
    for car in snapshot.values():
        total += len(car.get("lower", []))
        total += len(car.get("upper", []))
        total += len(car.get("places", []))
    return total
