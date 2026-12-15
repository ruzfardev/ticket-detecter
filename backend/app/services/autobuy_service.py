"""Auto-buy orchestrator: order creation → card submit → OTP → done.

State machine:
    reserving       (initial; row inserted, attempting universal-orders/create)
    awaiting_otp    (card submitted, SMS dispatched)
    awaiting_payment (HamkorbankWebView: pay link sent, the user pays on the
                     bank's page; reconcile_pending notices when it is paid)
    paying          (OTP submitted, eticket processing)
    paid            (terminal — success)
    failed          (terminal — explicit error)
    expired         (terminal — hold_until passed)
    cancelled       (terminal — user/system cancelled)

`try_start_autobuy` is called both:
  - Automatically from the watcher when a matching seat is found
  - Manually via POST /api/v1/orders/manual (Phase B "Buy now" tugmasi)

`submit_otp` is called from the mini-app once the user enters the SMS code.
`expire_loop` is the background heartbeat that cancels stale orders.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import asdict, dataclass
from datetime import date as date_t
from datetime import datetime, timedelta, timezone
from typing import Any

import asyncpg

from app.core.errors import AppError, Forbidden, InvalidPayload, NotFound
from app.core.logging import logger
from app.railway import seat_layout, user_auth
from app.railway._auth_common import decrypt
from app.railway.user_client import (
    DISCOUNT_CHILD_UNDER_5,
    CreateOrderArgs,
    OrderConflict,
    PassengerArg,
    PAYMENT_TYPE_HAMKORBANK_HOLD,
    PAYMENT_TYPE_HAMKORBANK_WEBVIEW,
    PAYMENT_TYPE_PAYME,
    PaymentFailed,
    RailwayUserClient,
)
from app.services import card_service

# eticket returns `endLifeTime` without an offset, in Tashkent wall-clock time
# (verified: order created 07:19:56+05:00 -> endLifeTime "07:31:57", a 12-minute
# hold). Reading it as UTC pushed every countdown 5 hours into the future.
TASHKENT_TZ = timezone(timedelta(hours=5))

# Fallback when eticket won't tell us the hold deadline (it 400s for a few
# seconds after create). Its real hold runs ~12 minutes.
DEFAULT_HOLD = timedelta(minutes=10)


# --- exceptions ---

class AutobuyConflict(AppError):
    code = "autobuy_conflict"
    status_code = 409


class CardRequired(AppError):
    code = "card_required"
    status_code = 412


# --- domain ---

@dataclass(slots=True)
class AutobuyOrderDTO:
    id: int
    subscription_id: int
    user_id: int
    railway_friend_cache_id: int | None
    railway_order_id: str | None
    payment_type: str | None
    payment_subid: str | None
    train_number: str
    car_number: str
    seat_number: int
    dep_code: str
    arr_code: str
    travel_date: date_t
    amount_uzs: int | None
    status: str
    failure_reason: str | None
    hold_until: datetime | None
    trigger_source: str
    created_at: datetime
    updated_at: datetime
    friend_name: str | None = None
    last4: str | None = None
    seconds_until_expiry: int | None = None
    seat_numbers: list[int] | None = None
    passenger_names: list[str] | None = None
    # How many codes were submitted, and when eticket first said
    # CONFIRMATION_PROCESSED (the only proof a code was accepted).
    otp_attempts: int = 0
    otp_confirmed_at: datetime | None = None
    # The bank page to pay on, while status is awaiting_payment.
    pay_url: str | None = None

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["travel_date"] = self.travel_date.isoformat()
        d["created_at"] = self.created_at.isoformat()
        d["updated_at"] = self.updated_at.isoformat()
        d["hold_until"] = self.hold_until.isoformat() if self.hold_until else None
        d["otp_confirmed_at"] = (
            self.otp_confirmed_at.isoformat() if self.otp_confirmed_at else None
        )
        return d


_SELECT_ORDER = """
SELECT
  ao.id, ao.subscription_id, ao.user_id, ao.railway_friend_cache_id,
  ao.railway_order_id, ao.payment_type, ao.payment_subid, ao.train_number, ao.car_number,
  ao.seat_number, ao.seat_numbers, ao.dep_code, ao.arr_code, ao.travel_date, ao.amount_uzs,
  ao.status, ao.failure_reason, ao.hold_until, ao.trigger_source,
  ao.created_at, ao.updated_at, ao.otp_attempts, ao.otp_confirmed_at, ao.pay_url,
  TRIM(BOTH ' ' FROM (fc.firstname || ' ' || fc.lastname)) AS friend_name,
  (SELECT array_agg(TRIM(BOTH ' ' FROM (fc2.firstname || ' ' || fc2.lastname)))
     FROM railway_friends_cache fc2 WHERE fc2.id = ANY(ao.passenger_cache_ids)) AS passenger_names,
  c.last4 AS card_last4
FROM autobuy_orders ao
LEFT JOIN railway_friends_cache fc ON fc.id = ao.railway_friend_cache_id
LEFT JOIN user_railway_cards c ON c.user_id = ao.user_id
"""


def _row_to_order(row: asyncpg.Record) -> AutobuyOrderDTO:
    secs = None
    if row["hold_until"]:
        delta = (row["hold_until"] - datetime.now(timezone.utc)).total_seconds()
        secs = max(0, int(delta))
    return AutobuyOrderDTO(
        id=row["id"],
        subscription_id=row["subscription_id"],
        user_id=row["user_id"],
        railway_friend_cache_id=row["railway_friend_cache_id"],
        railway_order_id=row["railway_order_id"],
        payment_type=row["payment_type"],
        payment_subid=row["payment_subid"],
        train_number=row["train_number"],
        car_number=row["car_number"],
        seat_number=row["seat_number"],
        dep_code=row["dep_code"],
        arr_code=row["arr_code"],
        travel_date=row["travel_date"],
        amount_uzs=row["amount_uzs"],
        status=row["status"],
        failure_reason=row["failure_reason"],
        otp_attempts=row["otp_attempts"],
        otp_confirmed_at=row["otp_confirmed_at"],
        hold_until=row["hold_until"],
        trigger_source=row["trigger_source"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        friend_name=row.get("friend_name") or None,
        last4=row.get("card_last4"),
        seconds_until_expiry=secs,
        seat_numbers=list(row["seat_numbers"]) if row.get("seat_numbers") else None,
        passenger_names=list(row["passenger_names"]) if row.get("passenger_names") else None,
        pay_url=row.get("pay_url") if row["status"] == "awaiting_payment" else None,
    )


# --- public API ---

async def list_for_user(pool: asyncpg.Pool, user_id: int) -> list[AutobuyOrderDTO]:
    rows = await pool.fetch(
        f"{_SELECT_ORDER} WHERE ao.user_id = $1 ORDER BY ao.created_at DESC LIMIT 50",
        user_id,
    )
    return [_row_to_order(r) for r in rows]


async def get_by_id(pool: asyncpg.Pool, order_id: int, user_id: int) -> AutobuyOrderDTO:
    row = await pool.fetchrow(f"{_SELECT_ORDER} WHERE ao.id = $1", order_id)
    if not row:
        raise NotFound(f"order {order_id} not found")
    if row["user_id"] != user_id:
        raise Forbidden("not your order")
    return _row_to_order(row)


# eticket's own form: under 5 rides on a lap (no seat, CHILD_UNDER_5), under
# 16 is filed inside the accompanying adult's `children` even with a seat.
LAP_CHILD_UNDER = 5
ADULT_FROM = 16


def age_on(birth: date_t, on: date_t) -> int:
    """Completed years of age on `on`."""
    years = on.year - birth.year
    if (on.month, on.day) < (birth.month, birth.day):
        years -= 1
    return years


def arrange_passengers(
    seated: list[tuple[PassengerArg, int]],
    laps: list[tuple[PassengerArg, int]],
) -> list[PassengerArg]:
    """Shape the group the way eticket's booking form does.

    `seated` are passengers with a seat each (any age), `laps` are children
    riding free on a lap; both carry the passenger's age on the travel date.
    Adults stay top-level; every child is filed under an adult, lap children
    spread one per adult. Returns the top-level list.
    """
    adults = [p for p, age in seated if age >= ADULT_FROM]
    minors = [p for p, age in seated if age < ADULT_FROM]
    if (minors or laps) and not adults:
        raise InvalidPayload("a child must travel with an adult passenger",
                             {"code": "adult_required"})
    for i, (child, age) in enumerate(laps):
        if age >= LAP_CHILD_UNDER:
            raise InvalidPayload(
                f"{child.firstname} is {age} on the travel date and needs a seat",
                {"code": "lap_child_too_old"},
            )
        child.discount_type = DISCOUNT_CHILD_UNDER_5
        adults[i % len(adults)].children.append(child)
    for child in minors:
        adults[0].children.append(child)
    return adults


@dataclass(slots=True)
class StartArgs:
    user_id: int
    subscription_id: int
    train_number: str
    car_number: str
    seat_numbers: list[int]   # one per passenger, all in this car
    car_type: str        # e.g. 'Сидячий'
    class_service: str   # e.g. '2Е'
    dep_code: str
    arr_code: str
    dep_date: date_t
    dep_time: str        # 'HH:MM'
    trigger_source: str = "auto"   # 'auto' | 'manual'
    notification_id: int | None = None
    # From the train list; v3 reserve describes the arrival end too. Looked up
    # when a caller has no train at hand (the manual path).
    arrival: str = ""    # 'DD.MM.YYYY HH:MM'
    brand: str = ""
    # The subscription's seat filter for this car type. v3 reserves a range,
    # so eticket may seat the group elsewhere in it; a seat outside these
    # cancels the order (see seats_outside_choice). Manual buys leave them.
    berth: str = "any"
    seat_pref: dict | None = None


async def try_start_autobuy(
    pool: asyncpg.Pool, args: StartArgs,
) -> AutobuyOrderDTO | None:
    """Atomically claim a seat and kick off the booking + card-submit flow.

    Returns the order DTO on success, None if another worker won the race
    (same subscription + seat already in-flight).

    Raises:
        CardRequired       — user hasn't saved a card
        AutobuyConflict    — eticket refused the seat
        RailwayAccountRequired — eticket account not linked / revoked
    """
    sub = await pool.fetchrow(
        """
        SELECT s.id, s.user_id, s.dep_code, s.arr_code, s.travel_date,
               s.autobuy_enabled, s.autobuy_friend_id, s.autobuy_friend_ids,
               s.autobuy_lap_child_ids, s.autobuy_payment_method
        FROM subscriptions s
        WHERE s.id = $1
        """,
        args.subscription_id,
    )
    if not sub or sub["user_id"] != args.user_id:
        raise NotFound("subscription not found")
    if args.trigger_source == "auto" and not sub["autobuy_enabled"]:
        return None
    friend_ids = [int(f) for f in (sub["autobuy_friend_ids"] or []) if f]
    if not friend_ids and sub["autobuy_friend_id"]:
        friend_ids = [int(sub["autobuy_friend_id"])]   # back-compat (pre-multi)
    if not friend_ids:
        raise InvalidPayload("subscription has no passengers selected")
    # Lap children ride without a seat, so they never count towards seats.
    lap_ids = [int(f) for f in (sub["autobuy_lap_child_ids"] or []) if f]
    # Pair each seated passenger with one seat, 1:1.
    seat_numbers = [int(s) for s in (args.seat_numbers or [])]
    if len(seat_numbers) < len(friend_ids):
        # Not enough seats for every passenger yet — watcher retries next tick.
        return None
    seat_numbers = seat_numbers[:len(friend_ids)]

    card = await card_service.get_card(pool, args.user_id)
    if card is None:
        raise CardRequired("Save a card first (/cards/add)")

    account = await user_auth.get_account(pool, args.user_id)
    if account is None or account.link_status != "active":
        raise user_auth.RailwayAccountRequired("eticket account not linked")

    # Atomic seat claim: the partial unique index rejects a duplicate
    # in-flight row for the same (subscription, train, car, seat).
    try:
        row = await pool.fetchrow(
            """
            INSERT INTO autobuy_orders
              (subscription_id, user_id, railway_friend_cache_id, passenger_cache_ids,
               train_number, car_number, seat_number, seat_numbers,
               dep_code, arr_code, travel_date,
               status, trigger_source, notification_id, lap_child_cache_ids)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11,
                    'reserving', $12, $13, $14)
            RETURNING id
            """,
            args.subscription_id, args.user_id, friend_ids[0], friend_ids,
            args.train_number, args.car_number, seat_numbers[0], seat_numbers,
            args.dep_code, args.arr_code, args.dep_date,
            args.trigger_source, args.notification_id, lap_ids,
        )
    except asyncpg.UniqueViolationError:
        # Either the same seat was claimed twice, or this subscription already
        # has an order in flight (idx_autobuy_orders_sub_inflight). Both mean
        # "someone else got there first" — never start a second reservation.
        logger.info("autobuy_claim_rejected",
                    sub_id=args.subscription_id, seat=seat_numbers[0],
                    reason="in-flight order already exists")
        return None

    autobuy_id = row["id"]
    logger.info("autobuy_started", id=autobuy_id, user_id=args.user_id,
                source=args.trigger_source, sub_id=args.subscription_id,
                train=args.train_number, seats=seat_numbers)

    try:
        await _execute_pipeline(pool, autobuy_id, args, sub, friend_ids, seat_numbers, card,
                                lap_ids=lap_ids)
    except Exception as exc:
        await _mark_failed(pool, autobuy_id, str(exc)[:200])
        raise
    return await get_by_id(pool, autobuy_id, args.user_id)


async def _train_arrival(pool: asyncpg.Pool, args: StartArgs) -> tuple[str, str]:
    """(arrival 'DD.MM.YYYY HH:MM', brand) for the train being booked: from
    the caller when it had the train in hand, else from the train list."""
    if args.arrival:
        return args.arrival, args.brand
    from app.railway.client import get_client
    try:
        # The search takes an ISO date, unlike the order body.
        trains = await get_client(pool).list_trains(
            args.dep_code, args.arr_code, args.dep_date.isoformat())
    except Exception as exc:
        logger.warning("autobuy_train_lookup_failed",
                       train=args.train_number, error=str(exc)[:200])
        return "", args.brand
    for t in trains:
        if t.number == args.train_number:
            return t.arrival, args.brand or t.brand
    return "", args.brand


def seats_outside_choice(car_type: str, given: list[int], berth: str,
                         pref: dict | None) -> list[int]:
    """Seats eticket handed out that the subscription does not accept."""
    from app.railway.models import normalize_car_type
    ctype = normalize_car_type(car_type)
    return [int(s) for s in given
            if not seat_layout.seat_matches(ctype, s, berth, pref)]


async def _record_given_seats(
    pool: asyncpg.Pool, autobuy_id: int, asked: list[int], given: list[int],
) -> None:
    """v3 reserves a seat range, so eticket may seat the group differently
    from the numbers we picked. Show the user the seats they actually hold."""
    if not given or sorted(given) == sorted(asked):
        return
    logger.info("autobuy_seats_differ", id=autobuy_id, asked=asked, given=given)
    await pool.execute(
        "UPDATE autobuy_orders SET seat_numbers = $1, seat_number = $2, "
        "updated_at = now() WHERE id = $3",
        given, given[0], autobuy_id,
    )


async def _execute_pipeline(
    pool: asyncpg.Pool,
    autobuy_id: int,
    args: StartArgs,
    sub: asyncpg.Record,
    friend_ids: list[int],
    seat_numbers: list[int],
    card: card_service.CardDTO,
    *,
    lap_ids: list[int] | None = None,
) -> None:
    """Drives create_order → list_payment_types → select → do_payment → submit_card.

    Books all `friend_ids` passengers on `seat_numbers` (paired 1:1) plus any
    `lap_ids` children riding free, in one eticket order — a single payment +
    single OTP covers the whole group.
    """
    lap_ids = list(lap_ids or [])
    # Load every passenger (with decrypted doc, in-memory only), preserving order.
    rows = await pool.fetch(
        """
        SELECT id, firstname, lastname, midname, sex, birth_day,
               doc_type, doc_enc, citizenship, region_id
        FROM railway_friends_cache
        WHERE id = ANY($1::bigint[]) AND user_id = $2
        """,
        friend_ids + lap_ids, args.user_id,
    )
    by_id = {r["id"]: r for r in rows}

    def _arg(fid: int) -> tuple[PassengerArg, int]:
        fr = by_id.get(fid)
        if not fr:
            raise InvalidPayload("passenger not found", {"code": "friend_not_owned"})
        if not fr["doc_enc"]:
            raise InvalidPayload(
                "passenger has no document; refresh /friends/sync",
                {"code": "friend_doc_missing"},
            )
        bd = fr["birth_day"]
        return PassengerArg(
            firstname=fr["firstname"] or "",
            lastname=fr["lastname"] or "",
            midname=fr["midname"] or "",
            birth_day=f"{bd.day:02d}.{bd.month:02d}.{bd.year:04d}",
            gender="Male" if (fr["sex"] or "M").upper() == "M" else "Female",
            citizenship=fr["citizenship"] or "UZB",
            doc_type=fr["doc_type"] or "ПУ",
            doc_id=decrypt(fr["doc_enc"]),
            region_id=fr["region_id"] or "",
        ), age_on(bd, args.dep_date)

    passengers = arrange_passengers(
        [_arg(fid) for fid in friend_ids],
        [_arg(fid) for fid in lap_ids],
    )

    account = await user_auth.get_account(pool, args.user_id)
    railway_user_id = account.railway_user_id if account else None
    if not railway_user_id:
        railway_user_id = await user_auth.resolve_railway_user_id(pool, args.user_id)
    if not railway_user_id:
        raise user_auth.RailwayLoginFailed("Cannot resolve eticket userId; please re-link")

    client = RailwayUserClient(pool, args.user_id)

    dep_dot = f"{args.dep_date.day:02d}.{args.dep_date.month:02d}.{args.dep_date.year:04d}"
    arrival, brand = await _train_arrival(pool, args)
    arr_date, _, arr_time = arrival.partition(" ")
    names = {r["code"]: r["name_uz"] for r in await pool.fetch(
        "SELECT code, name_uz FROM stations WHERE code = ANY($1::text[])",
        [args.dep_code, args.arr_code],
    )}
    create_args = CreateOrderArgs(
        railway_user_id=railway_user_id,
        railway_username=account.username if account else "",
        passengers=passengers,
        dep_code=args.dep_code,
        arr_code=args.arr_code,
        dep_date_dot=dep_dot,
        dep_time=args.dep_time,
        train_number=args.train_number,
        car_number=args.car_number,
        car_type=args.car_type,
        class_service=args.class_service,
        seat_numbers=seat_numbers,
        dep_name=names.get(args.dep_code, ""),
        arr_name=names.get(args.arr_code, ""),
        arr_date_dot=arr_date or None,
        arr_time=arr_time[:5] or None,
        brand=brand or None,
    )
    try:
        created = await client.create_order(create_args)
    except OrderConflict:
        raise AutobuyConflict("Seat taken before our reservation completed")

    await pool.execute(
        """
        UPDATE autobuy_orders SET
          railway_order_id = $1, updated_at = now(),
          raw_create_resp = $2::jsonb
        WHERE id = $3
        """,
        created.order_id,
        _jsonb({"order_id": created.order_id}),
        autobuy_id,
    )

    # Capture hold_until as soon as available. This is bookkeeping for the
    # countdown and the expiry sweeper — it must never abort a purchase.
    # eticket answers end-time with a 400 for a few seconds after create
    # ("Ma'lumot topilmadi"), which used to kill the whole order.
    ts: datetime | None = None
    try:
        end_iso = await client.get_end_time(created.order_id)
        if end_iso:
            ts = datetime.fromisoformat(end_iso.replace("Z", "+00:00"))
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=TASHKENT_TZ)
    except (ValueError, AppError) as exc:
        logger.warning("autobuy_end_time_unavailable",
                       id=autobuy_id, error=str(exc)[:200])
    if ts is None:
        # eticket's hold is ~12 minutes; assume slightly less so we release the
        # seats rather than sit on a reservation that has already lapsed.
        ts = datetime.now(timezone.utc) + DEFAULT_HOLD
        logger.info("autobuy_hold_assumed", id=autobuy_id, hold_until=ts.isoformat())
    await pool.execute(
        "UPDATE autobuy_orders SET hold_until = $1 WHERE id = $2",
        ts, autobuy_id,
    )

    # Optional preferred payment method from the subscription.
    preferred = sub["autobuy_payment_method"] or None

    # The paymentId is assigned BY eticket, not by us: it appears on
    # GET /universal-orders/get/{id} under response.orderPaymentData.paymentId
    # once the order settles. payment-type/list is keyed on that id, so an
    # invented one always comes back empty (confirmed against a browser capture
    # of a real purchase: create -> get -> payment-type/list{paymentId}).
    payment_id: str | None = None
    given_seats: list[int] = []
    groups: list = []
    started = asyncio.get_event_loop().time()
    DEADLINE = 30.0
    attempt = 0
    while asyncio.get_event_loop().time() - started < DEADLINE:
        attempt += 1
        if payment_id is None:
            try:
                state = await client.get_order(created.order_id)
                payment_id = state.payment_id
                if payment_id:
                    logger.info("autobuy_payment_id_ready",
                                id=autobuy_id, attempt=attempt,
                                order_state=state.order_state)
                    await _record_given_seats(pool, autobuy_id, seat_numbers,
                                              state.seat_numbers)
                    given_seats = list(state.seat_numbers or [])
            except Exception as exc:
                logger.warning("autobuy_get_order_poll_error",
                               id=autobuy_id, attempt=attempt,
                               error=str(exc)[:200])
            # Outside the try: this must stop the purchase, not be logged
            # as a poll blip. The caller's _mark_failed cancels the hold and
            # the watcher keeps looking.
            wrong = seats_outside_choice(args.car_type, given_seats, args.berth,
                                         args.seat_pref)
            if wrong:
                logger.warning("autobuy_seats_outside_choice", id=autobuy_id,
                               given=given_seats, wrong=wrong)
                raise AutobuyConflict(
                    "eticket tanlanmagan joy berdi ("
                    + ", ".join(str(s) for s in wrong)
                    + "), buyurtma bekor qilindi, kuzatuv davom etadi",
                    {"code": "seat_outside_choice", "seats": wrong},
                )
        if payment_id:
            # Transient failures (429, 5xx, blips) must not kill the pipeline —
            # keep polling to the deadline.
            try:
                groups = await client.list_payment_types(payment_id)
            except Exception as exc:
                logger.warning("autobuy_payment_types_poll_error",
                               id=autobuy_id, attempt=attempt,
                               error=str(exc)[:200])
                groups = []
            if groups:
                logger.info("autobuy_payment_types_ready",
                            id=autobuy_id, attempt=attempt,
                            elapsed=round(asyncio.get_event_loop().time() - started, 1))
                break
        await asyncio.sleep(2.0)
    if payment_id is None:
        raise PaymentFailed(
            "Eticket did not assign a paymentId to the order in time",
            {"order_id": created.order_id},
        )
    if not groups:
        # One more try after the deadline (in case the last sleep skipped it).
        try:
            groups = await client.list_payment_types(payment_id)
        except Exception as exc:
            logger.warning("autobuy_payment_types_final_error",
                           id=autobuy_id, error=str(exc)[:200])
            groups = []

    available = {g.card_type: g.payment_types for g in groups}
    logger.info("autobuy_payment_types", id=autobuy_id, available=available,
                preferred=preferred)
    chosen = _pick_payment_type(groups, preferred)
    if chosen is None:
        available_str = ", ".join(
            f"{ct}:[{','.join(pts)}]" for ct, pts in available.items()
        ) or "(none)"
        raise PaymentFailed(
            "Bu poyezd uchun mos to'lov usuli topilmadi. "
            f"Eticket taklif qildi: {available_str}",
            {"available": available, "preferred": preferred},
        )

    # eticket picks the gateways per order, so the user's saved preference is not
    # always on offer. We proceed rather than lose the ticket, but the SMS will
    # come from a different sender than they expect — so say which.
    gateway_fallback = bool(preferred) and chosen != preferred_gateway(preferred)
    if gateway_fallback:
        logger.info("autobuy_gateway_fallback", id=autobuy_id,
                    preferred=preferred, chosen=chosen)

    if chosen == PAYMENT_TYPE_HAMKORBANK_WEBVIEW:
        await _hand_over_pay_link(pool, client, autobuy_id, created.order_id, payment_id)
        return

    await client.select_payment_type(created.order_id, payment_id, chosen)
    pay = await client.do_payment(chosen, created.order_id)

    # Submit the stored card. Card is decrypted ONLY here, in-memory.
    decrypted = await card_service.get_decrypted(pool, args.user_id)
    await client.submit_card(chosen, pay.payment_subid,
                             decrypted.pan, decrypted.exp_mmyy,
                             order_id=created.order_id)
    # From here on the bank has already texted the user, so nothing below may
    # raise: failing now would cancel an order they are actively holding a code
    # for. Everything remaining is bookkeeping or notification.
    try:
        await card_service.mark_used(pool, args.user_id)
    except Exception as exc:
        logger.warning("autobuy_card_mark_used_failed",
                       id=autobuy_id, error=str(exc)[:200])

    await pool.execute(
        """
        UPDATE autobuy_orders SET
          payment_type = $1,
          payment_subid = $2,
          amount_uzs = $3,
          status = 'awaiting_otp',
          raw_payment_resp = $4::jsonb,
          updated_at = now()
        WHERE id = $5
        """,
        chosen, pay.payment_subid, pay.amount_uzs,
        _jsonb(pay.raw), autobuy_id,
    )
    logger.info("autobuy_awaiting_otp", id=autobuy_id, payment_type=chosen,
                amount=pay.amount_uzs)
    try:
        await _notify_awaiting_otp(pool, autobuy_id,
                                   gateway=chosen if gateway_fallback else None)
    except Exception as exc:
        # The order is already awaiting_otp and the SMS is out; a Telegram
        # hiccup must not undo that. The user can still open the mini-app.
        logger.warning("autobuy_notify_otp_failed",
                       id=autobuy_id, error=str(exc)[:200])


async def _hand_over_pay_link(
    pool: asyncpg.Pool, client: RailwayUserClient, autobuy_id: int,
    railway_order_id: str, payment_id: str,
) -> None:
    """HamkorbankWebView: get the bank page for this order and send it to the
    user. The card is entered there, by them; the bot only holds the seats
    until they pay or the hold runs out."""
    async with await client.events() as events:
        web = await client.webview_pay_url(railway_order_id, payment_id, events)
    await pool.execute(
        """
        UPDATE autobuy_orders SET
          payment_type = $1,
          payment_subid = $2,
          pay_url = $3,
          amount_uzs = COALESCE($4, amount_uzs),
          status = 'awaiting_payment',
          updated_at = now()
        WHERE id = $5
        """,
        PAYMENT_TYPE_HAMKORBANK_WEBVIEW, web.payment_system_id, web.pay_url,
        web.amount_uzs, autobuy_id,
    )
    logger.info("autobuy_awaiting_payment", id=autobuy_id, amount=web.amount_uzs)
    try:
        await _notify_pay_link(pool, autobuy_id)
    except Exception as exc:
        # The link is saved; the mini-app shows it on the order too.
        logger.warning("autobuy_notify_pay_link_failed",
                       id=autobuy_id, error=str(exc)[:200])


_PREF_MAP = {
    "hamkorbank": PAYMENT_TYPE_HAMKORBANK_HOLD,
    "payme": PAYMENT_TYPE_PAYME,
}


def preferred_gateway(preferred: str | None) -> str | None:
    """The user's saved choice, as an eticket payment-type name."""
    return _PREF_MAP.get((preferred or "").lower())


def _pick_payment_type(groups, preferred: str | None) -> str | None:
    """Pick a national-currency payment type, honouring the user's preference.

    The preference is advisory — the mini-app labels it "ixtiyoriy" (optional).
    eticket decides per order which gateways it offers, so refusing to fall back
    just means no ticket: a Toshkent→Navoiy order offering only Payme failed
    outright for a user who had picked Humo/Uzcard, even though their card works
    through either gateway.

    Falling back is fine; doing it *silently* is not. The caller compares the
    result against `preferred_gateway()` and tells the user which gateway the
    SMS will come from, so an unexpected sender is never a surprise.
    """
    SUPPORTED = {PAYMENT_TYPE_HAMKORBANK_HOLD, PAYMENT_TYPE_PAYME}
    national: list[str] = []
    for g in groups:
        if g.card_type == "NATIONAL_CURRENCY":
            national.extend(g.payment_types)
    wanted = preferred_gateway(preferred)
    if wanted and wanted in national:
        return wanted
    for t in national:
        if t in SUPPORTED:
            return t
    # Only when nothing the bot can pay itself is offered: the seat is still
    # won, and the user pays on the bank's page through a link.
    if PAYMENT_TYPE_HAMKORBANK_WEBVIEW in national:
        return PAYMENT_TYPE_HAMKORBANK_WEBVIEW
    return None


def _jsonb(obj: Any) -> str:
    """Serialize a Python object for asyncpg JSONB columns."""
    return json.dumps(obj, ensure_ascii=False, default=str)


# --- OTP / cancel / expiry ---

async def submit_otp(
    pool: asyncpg.Pool, user_id: int, autobuy_id: int, otp: str,
) -> AutobuyOrderDTO:
    order = await get_by_id(pool, autobuy_id, user_id)
    if order.status != "awaiting_otp":
        raise InvalidPayload(
            f"Order is in state {order.status!r}; cannot submit OTP",
            {"status": order.status},
        )
    if not order.payment_type or not order.railway_order_id or not order.payment_subid:
        raise InvalidPayload("Order is missing payment state")

    await pool.execute(
        "UPDATE autobuy_orders SET status='paying', "
        "otp_attempts = otp_attempts + 1, updated_at=now() WHERE id=$1",
        autobuy_id,
    )
    client = RailwayUserClient(pool, user_id)
    try:
        confirm_resp = await client.confirm_otp(
            order.payment_type, order.payment_subid, otp,
            order_id=order.railway_order_id,
        )
        # eticket answers 200 for a rejected code too, so keep the body: it is
        # the only record of what the gateway actually said.
        logger.info("autobuy_otp_submitted", id=autobuy_id,
                    response=str(confirm_resp)[:400])
    except Exception as exc:
        # Any failure here leaves the hold intact, so return the order to
        # `awaiting_otp` and let the user re-enter the code. Reverting only on
        # PaymentFailed used to strand the row in `paying` forever whenever
        # eticket answered with anything else.
        await pool.execute(
            """
            UPDATE autobuy_orders SET status='awaiting_otp',
              failure_reason=$1, updated_at=now()
            WHERE id=$2
            """,
            str(exc)[:200], autobuy_id,
        )
        raise

    # CONFIRMATION_PROCESSED is eticket saying "a code was already accepted for
    # this hold" (observed on every retype after a good code, orders 62/63). It
    # is the one response that proves the bank took the code — remember it, so
    # nobody downstream can call this a wrong code again.
    already_processed = is_confirmation_processed(confirm_resp)
    if already_processed:
        await pool.execute(
            "UPDATE autobuy_orders SET "
            "otp_confirmed_at = COALESCE(otp_confirmed_at, now()) WHERE id=$1",
            autobuy_id,
        )
        logger.info("autobuy_otp_already_processed", id=autobuy_id)

    # A 2xx from confirm-payment means "code accepted for processing", NOT
    # "ticket bought" — eticket settles asynchronously. Only `orderState` is
    # authoritative, so that is the ONLY thing we judge on.
    #
    # We used to also read the `{"data": ..., "error": ...}` envelope and treat
    # `data == null && error` as a rejection. That rule came from a single
    # observation of a wrong code, with no successful response to contrast it
    # against — and it was wrong: eticket returns the same envelope on success,
    # so correct codes were reported as incorrect AFTER the card had been
    # charged. Never infer a verdict from one negative example.
    settled, order_state = await _await_order_settled(
        client, order.railway_order_id,
    )
    if not settled:
        if order_state in ORDER_STATE_FAILED:
            # eticket reached a terminal state that is not paid — safe to say so.
            reason = _UNSETTLED_REASON.get(
                order_state, "To'lov amalga oshmadi.")
            await pool.execute(
                """
                UPDATE autobuy_orders SET status='awaiting_otp',
                  failure_reason=$1, updated_at=now()
                WHERE id=$2
                """,
                reason[:200], autobuy_id,
            )
            logger.warning("autobuy_otp_rejected", id=autobuy_id,
                           order_state=order_state)
            raise PaymentFailed(reason, {"order_state": order_state})

        # Still ORDER_IN_PROCESS: we genuinely do not know yet. The card may
        # already have been charged, so claiming "wrong code" here is the one
        # thing we must never do. Leave the order in `paying`; the worker's
        # reconciler settles it, and the mini-app polls until it flips.
        reason = (REASON_CODE_ACCEPTED_WAITING if already_processed
                  else REASON_CHECKING)
        await pool.execute(
            """
            UPDATE autobuy_orders SET status='paying',
              failure_reason=$1, updated_at=now()
            WHERE id=$2
            """,
            reason, autobuy_id,
        )
        logger.info("autobuy_otp_pending", id=autobuy_id,
                    order_state=order_state, already_processed=already_processed)
        return await get_by_id(pool, autobuy_id, user_id)

    await pool.execute(
        """
        UPDATE autobuy_orders SET status='paid', failure_reason=NULL,
          updated_at=now()
        WHERE id=$1
        """,
        autobuy_id,
    )
    deactivated = await _deactivate_if_everyone_seated(pool, autobuy_id)
    await pool.execute(
        "UPDATE subscriptions SET autobuy_fail_count = 0 "
        "WHERE id = (SELECT subscription_id FROM autobuy_orders WHERE id = $1)",
        autobuy_id,
    )
    logger.info("autobuy_paid", id=autobuy_id,
                subscription_deactivated=deactivated)
    await _notify_terminal(pool, autobuy_id, "paid")
    return await get_by_id(pool, autobuy_id, user_id)


# User-facing reasons for an order that is not settled yet. None of them may
# claim the code was wrong — we have no response that proves that.
REASON_CHECKING = "To'lov tekshirilmoqda"
REASON_UNSETTLED_RETRY = (
    "To'lov hali tasdiqlanmadi. Kod noto'g'ri bo'lsa qaytadan kiriting; "
    "to'g'ri bo'lsa biroz kuting."
)
REASON_CODE_ACCEPTED_WAITING = (
    "Kod qabul qilingan. Eticket to'lovni yakunlashini kutyapmiz — "
    "qayta kiritish shart emas."
)
REASON_CODE_ACCEPTED_STUCK = (
    "Kod qabul qilingan, lekin eticket to'lovni hali yakunlamadi. "
    "Bu ularning tomonida qotib qolgan bo'lishi mumkin: agar 2–3 daqiqada "
    "o'zgarmasa, buyurtmani bekor qiling — qidiruv davom etadi."
)
# How long after an accepted code we stop calling it "waiting" and say so.
CONFIRMED_STUCK_AFTER = timedelta(seconds=120)


def is_confirmation_processed(resp: Any) -> bool:
    """True when eticket says the hold's confirmation was already consumed.

    Observed shape (orders 62, 63): ``{"data": None, "error": "CONFIRMATION_PROCESSED"}``.
    A successful first confirm looks different (``error`` is a dict carrying
    ``hamkorbankHoldId``), so only the exact string counts.
    """
    return isinstance(resp, dict) and resp.get("error") == "CONFIRMATION_PROCESSED"


# eticket's own `orderState` vocabulary (from its Angular bundle + live capture).
# An unpaid, still-held order sits at ORDER_IN_PROCESS.
ORDER_STATE_PAID = {
    "ORDER_COMPLETED_SUCCESSFULLY",
    "ORDER_FINISHED_WITH_CORPORATE_CONFIRMATION_SUCCEEDED",
}
ORDER_STATE_IN_PROGRESS = {"ORDER_IN_PROCESS"}
# Terminal states that are definitively not a purchase.
ORDER_STATE_FAILED = {
    "ORDER_FAILED",
    "ORDER_FINISHED_WITH_ORDER_LIFECYCLE_DEADLINE_TIME_EXPIRED",
}

_UNSETTLED_REASON = {
    "ORDER_FAILED":
        "To'lov amalga oshmadi. Kodni qayta kiriting.",
    "ORDER_FINISHED_WITH_ORDER_LIFECYCLE_DEADLINE_TIME_EXPIRED":
        "Bron muddati tugadi — to'lov amalga oshmadi.",
}


async def _await_order_settled(
    client: RailwayUserClient, railway_order_id: str,
    deadline_s: float = 12.0,
) -> tuple[bool, str | None]:
    """Poll eticket until the order leaves ORDER_IN_PROCESS.

    Returns `(paid, last_order_state)`. Anything other than a confirmed paid
    state counts as not paid — we would rather make the user retype a code than
    tell them they own a ticket they do not.
    """
    started = asyncio.get_event_loop().time()
    state: str | None = None
    while asyncio.get_event_loop().time() - started < deadline_s:
        try:
            snapshot = await client.get_order(railway_order_id)
            state = snapshot.order_state
        except Exception as exc:
            logger.warning("autobuy_settle_poll_error",
                           order=railway_order_id, error=str(exc)[:200])
            state = None
        if state in ORDER_STATE_PAID:
            return True, state
        if state and state not in ORDER_STATE_IN_PROGRESS:
            # A terminal state that is not a paid one — stop early.
            return False, state
        await asyncio.sleep(2.0)
    return False, state


async def resend_otp(
    pool: asyncpg.Pool, user_id: int, autobuy_id: int,
) -> None:
    order = await get_by_id(pool, autobuy_id, user_id)
    if order.status not in ("awaiting_otp", "paying"):
        raise InvalidPayload(f"Cannot resend OTP in state {order.status!r}")
    if not order.payment_type or not order.payment_subid:
        raise InvalidPayload("Order missing payment state")
    client = RailwayUserClient(pool, user_id)
    await client.resend_otp(order.payment_type, order.payment_subid)


async def cancel(
    pool: asyncpg.Pool, user_id: int, autobuy_id: int,
) -> AutobuyOrderDTO:
    order = await get_by_id(pool, autobuy_id, user_id)
    if order.status in ("paid", "cancelled", "expired", "failed"):
        return order
    if order.railway_order_id:
        client = RailwayUserClient(pool, user_id)
        # A pay link is paid outside the bot, so the user may cancel a minute
        # after paying. Cancelling a paid ticket cannot be undone: ask first.
        try:
            state = (await client.get_order(order.railway_order_id)).order_state
        except Exception as exc:
            logger.warning("autobuy_cancel_state_check_failed",
                           id=autobuy_id, error=str(exc)[:200])
            state = None
        if state in ORDER_STATE_PAID:
            await pool.execute(
                "UPDATE autobuy_orders SET status='paid', failure_reason=NULL, "
                "updated_at=now() WHERE id=$1",
                autobuy_id,
            )
            logger.info("autobuy_cancel_found_paid", id=autobuy_id)
            await _deactivate_if_everyone_seated(pool, autobuy_id)
            await _notify_terminal(pool, autobuy_id, "paid")
            return await get_by_id(pool, autobuy_id, user_id)
        try:
            account = await user_auth.get_account(pool, user_id)
            railway_user_id = (account.railway_user_id if account else None) \
                or await user_auth.resolve_railway_user_id(pool, user_id) \
                or ""
            await client.cancel_order(order.railway_order_id, railway_user_id)
        except Exception as exc:
            logger.warning("autobuy_cancel_remote_failed",
                           id=autobuy_id, error=str(exc)[:200])
    await pool.execute(
        "UPDATE autobuy_orders SET status='cancelled', updated_at=now() WHERE id=$1",
        autobuy_id,
    )
    logger.info("autobuy_cancelled", id=autobuy_id)
    return await get_by_id(pool, autobuy_id, user_id)


async def _mark_failed(pool: asyncpg.Pool, autobuy_id: int, reason: str) -> None:
    # Free the eticket reservation if we created one but couldn't finish.
    row = await pool.fetchrow(
        "SELECT user_id, railway_order_id FROM autobuy_orders WHERE id=$1",
        autobuy_id,
    )
    if row and row["railway_order_id"]:
        try:
            account = await user_auth.get_account(pool, row["user_id"])
            railway_user_id = (account.railway_user_id if account else None) \
                or await user_auth.resolve_railway_user_id(pool, row["user_id"]) \
                or ""
            client = RailwayUserClient(pool, row["user_id"])
            await client.cancel_order(row["railway_order_id"], railway_user_id)
            logger.info("autobuy_remote_cancelled_on_failure",
                        id=autobuy_id, railway_order_id=row["railway_order_id"])
        except Exception as exc:
            logger.warning("autobuy_remote_cancel_on_failure_error",
                           id=autobuy_id, error=str(exc)[:200])
    await pool.execute(
        """
        UPDATE autobuy_orders
        SET status='failed', failure_reason=$1, updated_at=now()
        WHERE id=$2 AND status IN ('reserving','awaiting_otp','awaiting_payment','paying')
        """,
        reason, autobuy_id,
    )
    logger.warning("autobuy_failed", id=autobuy_id, reason=reason)
    await _notify_terminal(pool, autobuy_id, "failed", reason)
    await _register_failure(pool, autobuy_id)


async def _deactivate_if_everyone_seated(
    pool: asyncpg.Pool, autobuy_id: int,
) -> int | None:
    """Stop watching once the whole group has tickets — not before.

    With the 'partial' seat strategy an order can cover fewer passengers than
    the subscription asked for. Switching the subscription off then would strand
    the rest of the group with no ticket and no watcher, so it keeps running and
    the fail counter is reset (this attempt succeeded).
    """
    row = await pool.fetchrow(
        """
        SELECT s.id,
               COALESCE(array_length(s.autobuy_friend_ids, 1), 1) AS wanted,
               COALESCE(array_length(o.seat_numbers, 1), 1)       AS got
        FROM autobuy_orders o
        JOIN subscriptions s ON s.id = o.subscription_id
        WHERE o.id = $1
        """,
        autobuy_id,
    )
    if row is None:
        return None
    await pool.execute(
        "UPDATE subscriptions SET autobuy_fail_count = 0 WHERE id = $1", row["id"],
    )
    if row["got"] < row["wanted"]:
        logger.info("autobuy_partial_keeps_watching", sub_id=row["id"],
                    wanted=row["wanted"], got=row["got"])
        return None
    return await pool.fetchval(
        "UPDATE subscriptions SET is_active = false, updated_at = now() "
        "WHERE id = $1 AND is_active RETURNING id",
        row["id"],
    )


async def reconcile_pending(pool: asyncpg.Pool) -> int:
    """Settle orders whose payment outcome we could not determine in time.

    eticket clears a card before it flips `orderState`, so an order can sit in
    `paying` while the money has already moved. Reporting that as a failure is
    the worst thing we can do, so submit_otp leaves it pending and this sweep
    resolves it: paid when eticket confirms, back to `awaiting_otp` if it is
    clearly still unpaid and there is hold time left to retry in.
    """
    rows = await pool.fetch(
        """
        SELECT id, user_id, status, railway_order_id, hold_until, updated_at,
               otp_confirmed_at, failure_reason
        FROM autobuy_orders
        WHERE status IN ('paying', 'awaiting_otp', 'awaiting_payment')
          AND railway_order_id IS NOT NULL
          AND updated_at < now() - interval '20 seconds'
        ORDER BY id DESC
        LIMIT 20
        """,
    )
    settled = 0
    now = datetime.now(timezone.utc)
    for row in rows:
        client = RailwayUserClient(pool, row["user_id"])
        try:
            state = (await client.get_order(row["railway_order_id"])).order_state
        except Exception as exc:
            logger.warning("autobuy_reconcile_error",
                           id=row["id"], error=str(exc)[:200])
            continue

        if state in ORDER_STATE_PAID:
            # Covers `awaiting_otp` too: a code can be accepted and the card
            # charged while our row still says we are waiting for it. That is
            # exactly how a paid ticket got shown to a user as "wrong code".
            updated = await pool.fetchval(
                "UPDATE autobuy_orders SET status='paid', failure_reason=NULL, "
                "updated_at=now() "
                "WHERE id=$1 AND status IN "
                "('paying','awaiting_otp','awaiting_payment','reserving') "
                "RETURNING id",
                row["id"],
            )
            if updated is None:
                continue          # someone else settled it first
            await _deactivate_if_everyone_seated(pool, row["id"])
            settled += 1
            logger.info("autobuy_reconciled_paid", id=row["id"],
                        was=row["status"], order_state=state)
            await _notify_terminal(pool, row["id"], "paid")
            continue

        # Not paid. Only a `paying` row needs rescuing; an `awaiting_otp` row
        # is already where the user needs it, and expire_stale closes the rest.
        hold = row["hold_until"]
        if not (row["status"] == "paying" and state in ORDER_STATE_IN_PROGRESS
                and hold and hold > now):
            continue

        if row["otp_confirmed_at"] is None:
            # No proof the code was taken: hand it back so a mistyped code can
            # be corrected while the hold is alive. We do NOT know it was
            # wrong — a slow settlement looks identical — so say exactly that.
            await pool.execute(
                """
                UPDATE autobuy_orders SET status='awaiting_otp',
                  failure_reason=$1, updated_at=now()
                WHERE id=$2 AND status='paying'
                """,
                REASON_UNSETTLED_RETRY, row["id"],
            )
            logger.info("autobuy_reconciled_retryable", id=row["id"])
            continue

        # eticket confirmed it consumed a code (CONFIRMATION_PROCESSED) and the
        # order still has not settled. Retyping cannot help, so keep it in
        # `paying`; past the grace window, tell the user it looks stuck on
        # eticket's side and that cancelling hands the seat back to the search.
        # (Order 62: 10+ minutes in this state, paymentType never attached.)
        if (now - row["otp_confirmed_at"] > CONFIRMED_STUCK_AFTER
                and row["failure_reason"] != REASON_CODE_ACCEPTED_STUCK):
            await pool.execute(
                "UPDATE autobuy_orders SET failure_reason=$1, updated_at=now() "
                "WHERE id=$2 AND status='paying'",
                REASON_CODE_ACCEPTED_STUCK, row["id"],
            )
            logger.warning("autobuy_confirmed_but_unsettled", id=row["id"],
                           confirmed_at=row["otp_confirmed_at"].isoformat())
    return settled


async def expire_stale(pool: asyncpg.Pool) -> int:
    """Cancel orders whose hold_until has passed. Returns expired count."""
    now = datetime.now(timezone.utc)
    grace = now - timedelta(seconds=15)
    rows = await pool.fetch(
        """
        SELECT id, user_id, railway_order_id, otp_attempts
        FROM autobuy_orders
        WHERE status IN ('reserving','awaiting_otp','awaiting_payment','paying')
          AND hold_until IS NOT NULL
          AND hold_until < $1
        LIMIT 50
        """,
        grace,
    )
    expired = 0
    for row in rows:
        if row["railway_order_id"]:
            client = RailwayUserClient(pool, row["user_id"])
            # eticket settles payments asynchronously, so an order can become
            # paid between our last check and this sweep. Never cancel without
            # asking first — cancelling a paid ticket is unrecoverable.
            try:
                state = (await client.get_order(row["railway_order_id"])).order_state
            except Exception as exc:
                logger.warning("autobuy_expire_state_check_failed",
                               id=row["id"], error=str(exc)[:200])
                state = None
            if state in ORDER_STATE_PAID:
                await pool.execute(
                    """
                    UPDATE autobuy_orders SET status='paid', failure_reason=NULL,
                      updated_at=now()
                    WHERE id=$1
                    """,
                    row["id"],
                )
                logger.info("autobuy_paid_late", id=row["id"], order_state=state)
                await _notify_terminal(pool, row["id"], "paid")
                continue
            try:
                account = await user_auth.get_account(pool, row["user_id"])
                railway_user_id = (account.railway_user_id if account else None) \
                    or await user_auth.resolve_railway_user_id(pool, row["user_id"]) \
                    or ""
                await client.cancel_order(row["railway_order_id"], railway_user_id)
            except Exception as exc:
                logger.warning("autobuy_expire_remote_failed",
                               id=row["id"], error=str(exc)[:200])
        await pool.execute(
            "UPDATE autobuy_orders SET status='expired', updated_at=now() WHERE id=$1",
            row["id"],
        )
        expired += 1
        logger.info("autobuy_expired", id=row["id"],
                    otp_attempts=row["otp_attempts"])
        await _notify_terminal(pool, row["id"], "expired")
        # The failure budget exists to stop re-holding seats for someone who is
        # not there to type the code. An order that expired *after* codes were
        # submitted is eticket/the bank failing to settle, not the user's
        # absence — disarming on it cost order 62's user their auto-buy.
        if row["otp_attempts"] == 0:
            await _register_failure(pool, row["id"])
        else:
            logger.info("autobuy_expired_after_otp_not_counted", id=row["id"])
    return expired


# After this many consecutive failed/expired attempts, auto-buy switches itself
# off. Retrying forever re-holds seats every ~12 minutes and trips the bank's
# OTP rate limits; the subscription keeps sending plain alerts.
MAX_CONSECUTIVE_FAILURES = 3


async def _register_failure(pool: asyncpg.Pool, autobuy_id: int) -> None:
    """Count a failed attempt, and disarm auto-buy once the budget is spent."""
    row = await pool.fetchrow(
        """
        UPDATE subscriptions s
        SET autobuy_fail_count = s.autobuy_fail_count + 1
        FROM autobuy_orders o
        WHERE o.id = $1 AND s.id = o.subscription_id AND s.autobuy_enabled
        RETURNING s.id, s.user_id, s.autobuy_fail_count
        """,
        autobuy_id,
    )
    if row is None or row["autobuy_fail_count"] < MAX_CONSECUTIVE_FAILURES:
        return
    await pool.execute(
        "UPDATE subscriptions SET autobuy_enabled = false, updated_at = now() "
        "WHERE id = $1",
        row["id"],
    )
    logger.warning("autobuy_disarmed_after_failures",
                   sub_id=row["id"], failures=row["autobuy_fail_count"])
    await _notify_autobuy_disarmed(pool, row["id"], row["autobuy_fail_count"])


async def _reset_failures(pool: asyncpg.Pool, subscription_id: int) -> None:
    await pool.execute(
        "UPDATE subscriptions SET autobuy_fail_count = 0 WHERE id = $1",
        subscription_id,
    )


async def _notify_autobuy_disarmed(
    pool: asyncpg.Pool, subscription_id: int, failures: int,
) -> None:
    info = await pool.fetchrow(
        """
        SELECT u.tg_user_id, s.travel_date,
               sd.name_uz AS dep_name, sa.name_uz AS arr_name
        FROM subscriptions s
        JOIN users u ON u.id = s.user_id
        JOIN stations sd ON sd.code = s.dep_code
        JOIN stations sa ON sa.code = s.arr_code
        WHERE s.id = $1
        """,
        subscription_id,
    )
    if not info:
        return
    from app.worker.notifier_tg import send_autobuy_disarmed
    await send_autobuy_disarmed(
        info["tg_user_id"],
        subscription_id=subscription_id,
        route_name=f"{info['dep_name']} → {info['arr_name']}",
        travel_date=info["travel_date"].isoformat(),
        failures=failures,
    )


async def _notify_awaiting_otp(
    pool: asyncpg.Pool, autobuy_id: int, *, gateway: str | None = None,
) -> None:
    info = await pool.fetchrow(
        """
        SELECT ao.id, ao.train_number, ao.car_number, ao.seat_number,
               ao.seat_numbers, ao.travel_date, ao.amount_uzs, ao.hold_until,
               u.tg_user_id,
               sd.name_uz AS dep_name, sa.name_uz AS arr_name,
               (SELECT array_agg(trim(f.firstname || ' ' || f.lastname))
                  FROM railway_friends_cache f
                 WHERE f.id = ANY(ao.passenger_cache_ids)) AS passenger_names
        FROM autobuy_orders ao
        JOIN users u ON u.id = ao.user_id
        JOIN stations sd ON sd.code = ao.dep_code
        JOIN stations sa ON sa.code = ao.arr_code
        WHERE ao.id = $1
        """,
        autobuy_id,
    )
    if not info:
        return
    from app.worker.notifier_tg import send_autobuy_otp_needed
    await send_autobuy_otp_needed(
        info["tg_user_id"],
        order_id=info["id"],
        route_name=f"{info['dep_name']} → {info['arr_name']}",
        travel_date=info["travel_date"].isoformat(),
        train_number=info["train_number"],
        car_number=info["car_number"],
        seat_numbers=list(info["seat_numbers"] or [info["seat_number"]]),
        passenger_names=list(info["passenger_names"] or []),
        amount_uzs=info["amount_uzs"],
        hold_until=info["hold_until"],
        gateway=gateway,
    )


async def _notify_pay_link(pool: asyncpg.Pool, autobuy_id: int) -> None:
    info = await pool.fetchrow(
        """
        SELECT ao.id, ao.train_number, ao.car_number, ao.seat_number,
               ao.seat_numbers, ao.travel_date, ao.amount_uzs, ao.hold_until,
               ao.pay_url, u.tg_user_id,
               sd.name_uz AS dep_name, sa.name_uz AS arr_name,
               (SELECT array_agg(trim(f.firstname || ' ' || f.lastname))
                  FROM railway_friends_cache f
                 WHERE f.id = ANY(ao.passenger_cache_ids)) AS passenger_names
        FROM autobuy_orders ao
        JOIN users u ON u.id = ao.user_id
        JOIN stations sd ON sd.code = ao.dep_code
        JOIN stations sa ON sa.code = ao.arr_code
        WHERE ao.id = $1
        """,
        autobuy_id,
    )
    if not info or not info["pay_url"]:
        return
    from app.worker.notifier_tg import send_autobuy_pay_link
    await send_autobuy_pay_link(
        info["tg_user_id"],
        order_id=info["id"],
        route_name=f"{info['dep_name']} → {info['arr_name']}",
        travel_date=info["travel_date"].isoformat(),
        train_number=info["train_number"],
        car_number=info["car_number"],
        seat_numbers=list(info["seat_numbers"] or [info["seat_number"]]),
        passenger_names=list(info["passenger_names"] or []),
        amount_uzs=info["amount_uzs"],
        hold_until=info["hold_until"],
        pay_url=info["pay_url"],
    )


async def _notify_terminal(
    pool: asyncpg.Pool, autobuy_id: int, status: str,
    failure_reason: str | None = None,
) -> None:
    info = await pool.fetchrow(
        """
        SELECT ao.id, ao.train_number, ao.car_number, ao.seat_number,
               ao.seat_numbers, ao.travel_date, ao.amount_uzs,
               u.tg_user_id,
               sd.name_uz AS dep_name, sa.name_uz AS arr_name
        FROM autobuy_orders ao
        JOIN users u ON u.id = ao.user_id
        JOIN stations sd ON sd.code = ao.dep_code
        JOIN stations sa ON sa.code = ao.arr_code
        WHERE ao.id = $1
        """,
        autobuy_id,
    )
    if not info:
        return
    from app.worker.notifier_tg import send_autobuy_terminal
    await send_autobuy_terminal(
        info["tg_user_id"],
        order_id=info["id"],
        status=status,
        route_name=f"{info['dep_name']} → {info['arr_name']}",
        travel_date=info["travel_date"].isoformat(),
        train_number=info["train_number"],
        car_number=info["car_number"],
        seat_numbers=list(info["seat_numbers"] or [info["seat_number"]]),
        amount_uzs=info["amount_uzs"],
        failure_reason=failure_reason,
    )
