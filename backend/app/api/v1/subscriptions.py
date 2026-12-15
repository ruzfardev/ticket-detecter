"""Subscriptions CRUD — Mini App ownership."""

from __future__ import annotations

from datetime import date as date_t

import asyncpg
from app.core.logging import logger
from fastapi import APIRouter, Body, Depends
from pydantic import BaseModel, Field

from app.api.deps import current_user, db_pool
from app.services import subscription_service, user_service
from app.services.user_service import UserRow

router = APIRouter(prefix="/subscriptions", tags=["subscriptions"])


class CreateSub(BaseModel):
    dep_code: str = Field(pattern=r"^\d{7}$")
    arr_code: str = Field(pattern=r"^\d{7}$")
    travel_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    train_numbers: list[str] = Field(default_factory=list)
    car_types: list[str] = Field(default_factory=list)
    berth: str = Field(default="any", pattern="^(lower|upper|any)$")
    # Seats picked on the купе/плацкарт map, per car type — see
    # app.railway.seat_layout. Omitted or null = any seat.
    seat_prefs: dict | None = None


class PatchSub(BaseModel):
    is_active: bool | None = None


class PatchAutobuy(BaseModel):
    enabled: bool
    friend_ids: list[int] | None = None
    # back-compat: accept a single friend_id too
    friend_id: int | None = None
    payment_method: str | None = None
    # 'all' (default) or 'partial' — see subscription_service.SEAT_STRATEGIES
    seat_strategy: str | None = None
    # 'any' (default) or 'together' — see app.worker.seats. Omitted = unchanged.
    seat_adjacency: str | None = None
    # Children under 5 riding on a lap: no seat, filed under an adult
    lap_child_ids: list[int] | None = None


@router.get("")
async def list_subs(
    user: UserRow = Depends(current_user),
    pool: asyncpg.Pool = Depends(db_pool),
) -> dict:
    subs = await subscription_service.list_for_user(pool, user.id, include_inactive=True)
    slot = await user_service.get_slot_stats(pool, user.id)
    return {
        "subscriptions": [s.to_dict() for s in subs],
        "slot": {"max": slot.max, "used": slot.used},
    }


@router.post("", status_code=201)
async def create_sub(
    body: CreateSub = Body(...),
    user: UserRow = Depends(current_user),
    pool: asyncpg.Pool = Depends(db_pool),
) -> dict:
    subscription_service.validate_payload(
        body.dep_code, body.arr_code, body.car_types, body.berth,
    )
    seat_prefs = subscription_service.validate_seat_prefs(body.seat_prefs, body.car_types)
    sub = await subscription_service.create(
        pool=pool,
        user_id=user.id,
        dep_code=body.dep_code,
        arr_code=body.arr_code,
        travel_date=date_t.fromisoformat(body.travel_date),
        train_numbers=body.train_numbers,
        car_types=body.car_types,
        berth=body.berth,
        seat_prefs=seat_prefs,
    )
    # An invited user's first alert pays the invite out (+7 days to both).
    try:
        from app.services import growth
        await growth.reward_referral(pool, user.id)
    except Exception as exc:
        logger.warning("referral_reward_failed", user_id=user.id, error=str(exc)[:200])
    slot = await user_service.get_slot_stats(pool, user.id)
    return {
        "subscription": sub.to_dict(),
        "slot": {"max": slot.max, "used": slot.used},
    }


@router.patch("/{sub_id}")
async def patch_sub(
    sub_id: int,
    body: PatchSub = Body(...),
    user: UserRow = Depends(current_user),
    pool: asyncpg.Pool = Depends(db_pool),
) -> dict:
    if body.is_active is None:
        sub = await subscription_service.get_by_id(pool, sub_id, user.id)
    else:
        sub = await subscription_service.update_active(pool, sub_id, user.id, body.is_active)
    return {"subscription": sub.to_dict()}


@router.patch("/{sub_id}/autobuy")
async def patch_autobuy(
    sub_id: int,
    body: PatchAutobuy = Body(...),
    user: UserRow = Depends(current_user),
    pool: asyncpg.Pool = Depends(db_pool),
) -> dict:
    friend_ids = body.friend_ids
    if not friend_ids and body.friend_id is not None:
        friend_ids = [body.friend_id]   # back-compat with single-friend clients
    sub = await subscription_service.update_autobuy(
        pool=pool,
        sub_id=sub_id,
        user_id=user.id,
        enabled=body.enabled,
        friend_ids=friend_ids,
        payment_method=body.payment_method,
        seat_strategy=body.seat_strategy,
        lap_child_ids=body.lap_child_ids,
        seat_adjacency=body.seat_adjacency,
    )
    return {"subscription": sub.to_dict()}


@router.delete("/{sub_id}", status_code=204)
async def delete_sub(
    sub_id: int,
    user: UserRow = Depends(current_user),
    pool: asyncpg.Pool = Depends(db_pool),
) -> None:
    await subscription_service.delete(pool, sub_id, user.id)
