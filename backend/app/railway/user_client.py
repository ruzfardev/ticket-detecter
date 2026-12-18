"""
Per-user HTTP client for eticket.railway.uz.

Phase A: friend/list.
Phase B/C: universal-orders + payment flow (Hamkorbank-Hold + Payme).

The eticket userId needed by `friend/list` is decoded locally from the
JWT 'id' claim (`/users/get` returns 404 for regular accounts).
"""

from __future__ import annotations

import asyncio
import base64
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

import asyncpg
import httpx

from app.core.errors import AppError, RailwayUnavailable, RateLimited
from app.core.logging import logger
from app.railway._auth_common import BASE_URL, CABINET_BASE_URL, headers_for, without_origin
from app.railway.http import eticket_client, network_error, proxy_url
from app.railway.client import get_bucket  # shared TokenBucket (per IP, not per account)
from app.railway.user_auth import (
    RailwayAccountRequired,
    RailwayLoginFailed,
    drop_cabinet_session,
    get_account,
    get_cabinet_auth,
    get_or_refresh_for_user,
    resolve_railway_user_id,
)


# Cookies seeded from the stored cookie string belong to this host.
_HOST = httpx.URL(BASE_URL).host

FRIEND_LIST_URL = f"{BASE_URL}/api/v1/users/friend/list"
# v1/v2 create are dead since the move to eticket.uzrailpass.uz: they answer
# any body, even {}, with 200 and an empty string, and create nothing. The
# site books through v3 reserve (EXPRESS) or hold + add-passenger-info
# (SORBON trains, the ones with a trainId). Kept only to read old UX… orders.
ORDERS_CREATE_URL = f"{BASE_URL}/api/v2/universal-orders/create"
V3_RESERVE_URL = f"{BASE_URL}/api/v3/universal-orders/reserve"
# Body {orderId, userId}; carries paymentId and the order's lifecycle. The v1
# get below answers a v3 order (UO…) with an empty 200.
V3_SNAPSHOT_URL = f"{BASE_URL}/api/v3/universal-orders/get-snapshot"
V3_CANCEL_URL = f"{BASE_URL}/api/v3/universal-orders/cancel"
V3_PAYMENT_END_URL = f"{BASE_URL}/api/v3/universal-orders/query/get/payment-end-time"
V3_HOLD_END_URL = f"{BASE_URL}/api/v3/universal-orders/query/get/hold-end-time"
ORDERS_GET_URL = f"{BASE_URL}/api/v1/universal-orders/get"
ORDERS_END_TIME_URL = f"{BASE_URL}/api/v1/universal-orders/process/end-time"
ORDERS_CANCEL_URL = f"{BASE_URL}/api/v1/universal-orders/cancel"
PAYMENT_TYPE_LIST_URL = f"{BASE_URL}/api/v3/payment-type/list"
PAYMENT_TYPE_LIST_V1_URL = f"{BASE_URL}/api/v1/payment-type/list"
PAYMENT_SELECT_URL = f"{BASE_URL}/api/v1/payment/select-payment-type"
INVOICE_GENERATE_URL = f"{BASE_URL}/api/v1/universal-orders/invoice-generate"

# Purchased tickets (the user's eticket cabinet), read from the new host.
# eticket runs two order systems side by side and the site lists both: v2 is
# what it now calls the "old" orders (ids UX…, placed until late September
# 2026), v3 holds everything placed since (ids UO…). Neither list includes
# the other's orders.
QUERY_ORDERS_LIST_URL = f"{CABINET_BASE_URL}/api/v2/query/orders/list"
QUERY_ORDERS_ARCHIVE_URL = f"{CABINET_BASE_URL}/api/v2/query/orders/archive/list"
QUERY_ORDERS_TICKETS_URL = f"{CABINET_BASE_URL}/api/v2/query/orders/tickets"
QUERY_ORDERS_ARCHIVE_TICKETS_URL = f"{CABINET_BASE_URL}/api/v2/query/orders/archive/tickets"
QUERY_ORDERS_PDF_URL = f"{CABINET_BASE_URL}/api/v2/query/orders/pdf"

V3_ORDERS_LIST_URL = f"{CABINET_BASE_URL}/api/v3/query/orders/list"
V3_ORDERS_ARCHIVE_URL = f"{CABINET_BASE_URL}/api/v3/query/orders/archive/list"
V3_ORDERS_TICKETS_URL = f"{CABINET_BASE_URL}/api/v3/query/orders/tickets"
V3_ORDERS_ARCHIVE_TICKETS_URL = f"{CABINET_BASE_URL}/api/v3/query/orders/archive/tickets"
V3_ORDERS_PDF_URL = f"{CABINET_BASE_URL}/api/v3/query/orders/pdf"
# Whole-order PDF, keyed by orderId. The site falls back on it, and it has
# answered while the v3 query/pdf above failed with "Pdf generatsiya
# qiladigan server bilan aloqada muammo!".
DOCUMENT_PDF_URL = f"{CABINET_BASE_URL}/api/v1/document/{{order_id}}/pdf"

# Gateway-specific. Phase C captures show these two are the live national-
# currency gateways (route-dependent — Afrosiyob → HamkorbankHold, Plaskart → Payme).
HAMKORBANK_HOLD_DO_URL = f"{BASE_URL}/api/v1/hamkorbank-hold/do-payment"
HAMKORBANK_HOLD_PREPARE_URL = f"{BASE_URL}/api/v1/hamkorbank-hold/prepare-payment"
# The Angular method is called `payReceiptHamkorHold` but it posts to
# `confirm-payment`, NOT `pay-receipt` (which exists only for the non-hold
# `/api/v1/hamkorbank/` gateway). Posting to pay-receipt returns a bare 404.
HAMKORBANK_HOLD_CONFIRM_URL = f"{BASE_URL}/api/v1/hamkorbank-hold/confirm-payment"
HAMKORBANK_HOLD_RESEND_URL = f"{BASE_URL}/api/v1/hamkorbank-hold/resend-code"

PAYME_DO_URL = f"{BASE_URL}/api/v1/payme/do-payment"
PAYME_CREATE_CARD_URL = f"{BASE_URL}/api/v1/payme/create-card"
PAYME_VERIFY_CARD_URL = f"{BASE_URL}/api/v1/payme/verify-card"
PAYME_PAY_URL = f"{BASE_URL}/api/v1/payme/pay-receipt"
# Payme's resend goes through the generic paysys-sum endpoint, not
# /api/v1/payme/resend-code (which only appears in a loader-config list).
PAYSYS_SUM_RESEND_URL = f"{BASE_URL}/api/v1/paysys-sum/resend-code"

# HamkorbankWebView. Body {id: paymentSystemId, failedUrl, successUrl}; the
# bank page's payUrl arrives only over the websocket (PREPARE_PAYMENT_SUCCEEDED).
HAMKORBANK_WEBVIEW_PREPARE_URL = f"{BASE_URL}/api/v1/hamkorbank-web-view/prepare-payment"
# eticket's own websocket. Plain JSON frames: send {group: <eticket userId>,
# subscribe: 1}, then receive {status, state, data: {orderId, ...}, message}
# for every order of that user. The site's states, in order: ORDER_CREATED,
# PAYMENT_STARTED, SELECT_PAYMENT_SUCCEEDED (paymentSystemId, totalCost in
# tiyins), PREPARE_PAYMENT_SUCCEEDED (payUrl); failures: ORDER_FAILED,
# SELECT_PAYMENT_FAILED, PREPARE_PAYMENT_FAILED.
EVENTS_WS_URL = BASE_URL.replace("https://", "wss://", 1) + "/ws"


# --- Exceptions ---

class OrderConflict(AppError):
    code = "order_conflict"
    status_code = 409


class PaymentFailed(AppError):
    code = "payment_failed"
    status_code = 400


# --- Payment-type vocabulary (eticket's strings) ---

PAYMENT_TYPE_HAMKORBANK_HOLD = "HamkorbankHold"
PAYMENT_TYPE_PAYME = "Payme"
# The user pays on Hamkorbank's own page (a payUrl); the bot only gets them
# there. Since Dec 2026 eticket offers national cards nothing else.
PAYMENT_TYPE_HAMKORBANK_WEBVIEW = "HamkorbankWebView"
SUPPORTED_PAYMENT_TYPES = {PAYMENT_TYPE_HAMKORBANK_HOLD, PAYMENT_TYPE_PAYME}


# Discount types eticket's own booking form sends. A child under 5 rides on an
# adult's lap without a seat and is filed inside that adult's `children`;
# every other passenger, child or not, is REGULAR — the age tariff (5-10 at
# half fare) is eticket's own decision from the birth date.
DISCOUNT_REGULAR = "REGULAR"
DISCOUNT_CHILD_UNDER_5 = "CHILD_UNDER_5"


@dataclass(slots=True)
class PassengerArg:
    firstname: str
    lastname: str
    midname: str
    birth_day: str            # 'DD.MM.YYYY'
    gender: str               # 'Male' | 'Female'
    citizenship: str          # 'UZB'
    doc_type: str             # 'ПУ' | 'СР' | ...
    doc_id: str
    region_id: str
    discount_type: str = DISCOUNT_REGULAR
    # Passengers filed under this one: lap children (no seat) and, as eticket's
    # form does it, anyone under 16 travelling on their own seat.
    children: list["PassengerArg"] = field(default_factory=list)


@dataclass(slots=True)
class CreateOrderArgs:
    railway_user_id: str
    railway_username: str
    # passengers (1..N, all in the same car — one order, one payment, one OTP)
    passengers: list[PassengerArg]
    # route
    dep_code: str
    arr_code: str
    dep_date_dot: str         # 'DD.MM.YYYY'
    dep_time: str             # 'HH:MM'
    train_number: str
    car_number: str
    car_type: str             # Cyrillic, e.g. 'Сидячий', 'Плацкартный'
    class_service: str        # e.g. '2Е', '3П'
    seat_numbers: list[int]   # one per passenger, same order
    # v3 reserve also describes both ends of the trip, as the site does.
    dep_name: str = ""
    arr_name: str = ""
    arr_date_dot: str | None = None   # 'DD.MM.YYYY'
    arr_time: str | None = None       # 'HH:MM'
    brand: str | None = None


@dataclass(slots=True)
class CreatedOrder:
    order_id: str


@dataclass(slots=True)
class PaymentTypeGroup:
    card_type: str            # 'NATIONAL_CURRENCY' | 'FOREIGN_CURRENCY'
    show_type: str            # 'PRIORITIZED' | 'OPTIONAL'
    payment_types: list[str]


@dataclass(slots=True)
class DoPaymentResult:
    payment_subid: str        # hamkorbankHoldId / paymeId / ...
    amount_uzs: int           # in soums (not tiyins)
    raw: dict[str, Any]


@dataclass(slots=True)
class WebViewPayment:
    pay_url: str              # Hamkorbank's page, acq-invoice.hamkorbank.uz
    payment_system_id: str
    amount_uzs: int | None    # totalCost arrives in tiyins


@dataclass(slots=True)
class OrderState:
    order_id: str
    end_life_time: str | None         # ISO timestamp
    amount_uzs: int | None
    payment_id: str | None            # response.orderPaymentData.paymentId
    order_state: str | None           # e.g. 'ORDER_IN_PROCESS'
    raw: dict[str, Any]
    # Seats eticket actually gave (v3 reserves by range, not by number).
    seat_numbers: list[int] = field(default_factory=list)


@dataclass(slots=True)
class PurchasedTicket:
    """One leg of a purchased order, as shown in the eticket cabinet."""
    order_id: str
    order_item_id: str
    created_at: str            # "2026-08-20 11:47:55" — feed back via _api_created_date
    final_status: str          # order-level, e.g. ORDER_COMPLETED_SUCCESSFULLY
    amount_uzs: int
    train_number: str
    train_type: str
    car_number: str
    car_type: str
    dep_station: str
    arr_station: str
    dep_at: str                # "2026-10-15 17:20:00" (Tashkent wall clock)
    arr_at: str
    seats: list[str]
    qr_url: str | None
    raw: dict[str, Any]
    # From the month archive rather than the active list. The detail endpoint
    # differs (the active one answers 204 for an archived leg), so this has
    # to travel with the leg.
    archived: bool = False
    # Which order system the leg lives in, "v2" or "v3" — picks the detail and
    # PDF endpoints, so it travels with the leg too.
    source: str = "v2"


@dataclass(slots=True)
class FriendRecord:
    friend_id: str
    firstname: str
    lastname: str
    midname: str | None
    sex: str | None              # 'M' | 'F'
    birth_day: str               # 'DD.MM.YYYY' as returned by eticket
    doc_type: str | None
    doc: str | None
    citizenship: str | None
    region_id: str | None
    your_self: bool


def _payment_error_message(r: httpx.Response) -> str:
    """Pull a human-readable reason out of an eticket payment rejection.

    Shapes seen in the wild: `{"message": "..."}`, `{"error": "..."}`, and the
    Spring default `{"status":404,"error":"Not Found","message":null}`.
    """
    try:
        body = r.json()
    except ValueError:
        body = None
    if isinstance(body, dict):
        for key in ("message", "error", "detail"):
            val = body.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()[:200]
    return f"Payment rejected by eticket (HTTP {r.status_code})"


# eticket serves its archive month by month; a month of travel fits in a page
# or two, and the cap keeps a runaway total from turning into a request storm.
ARCHIVE_PAGE_LENGTH = 20
ARCHIVE_MAX_PAGES = 5


def parse_purchased_orders(
    data: dict[str, Any], *, archived: bool = False,
) -> list[PurchasedTicket]:
    """Flatten eticket's order list into one PurchasedTicket per leg (item).

    Shared by the active list and the month archive: both return
    `data[].items[]` in the same shape, the archive merely adds
    `currentPage` / `totalElements` alongside.
    """
    out: list[PurchasedTicket] = []
    for order in (data.get("data") or []):
        created = str(order.get("createDateTime") or "")
        for item in (order.get("items") or []):
            dep = item.get("departure") or {}
            arr = item.get("arrival") or {}
            train = item.get("train") or {}
            car = item.get("car") or {}
            out.append(PurchasedTicket(
                order_id=str(order.get("orderId") or ""),
                order_item_id=str(item.get("orderItemId") or ""),
                created_at=created,
                final_status=str(order.get("finalStatus") or ""),
                amount_uzs=int(float(item.get("totalCost") or 0)),
                train_number=str(train.get("number") or ""),
                train_type=str(train.get("type") or ""),
                car_number=str(car.get("number") or ""),
                car_type=str(car.get("type") or ""),
                dep_station=str(dep.get("stationName") or ""),
                arr_station=str(arr.get("stationName") or ""),
                dep_at=str(dep.get("dateTime") or ""),
                arr_at=str(arr.get("dateTime") or ""),
                seats=[str(t.get("seat") or "") for t in (item.get("tickets") or [])],
                qr_url=item.get("qrCode") or None,
                raw=item,
                archived=archived,
            ))
    return out


_TASHKENT = timezone(timedelta(hours=5))


def _tashkent_wall_clock(iso: str) -> str:
    """`"2026-09-29T01:26:26.689804Z"` -> `"2026-09-29 06:26:26"`.

    v3 stamps orders in UTC; v2, the reminders and the mini-app all speak
    Tashkent wall clock, so v3 is brought over to that on the way in.
    """
    s = (iso or "").strip()
    if not s:
        return s
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return s
    if dt.tzinfo is not None:
        dt = dt.astimezone(_TASHKENT)
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _v3_point(p: dict[str, Any]) -> str:
    """v3 `{date: "2026-10-08", time: "21:45:00"}` -> `"2026-10-08 21:45:00"`."""
    date, time_ = str(p.get("date") or ""), str(p.get("time") or "")
    return f"{date} {time_}".strip()


def parse_v3_orders(
    data: dict[str, Any], *, archived: bool = False,
) -> list[PurchasedTicket]:
    """Flatten a v3 order list into PurchasedTickets, shaped like v2's.

    Same envelope as v2 (`data[].items[]`, `totalElements`), different items:
    stations are `{code, name, date, time}` and the train sits in `trainInfo`.
    """
    out: list[PurchasedTicket] = []
    for order in (data.get("data") or []):
        created = _tashkent_wall_clock(str(order.get("createDateTime") or ""))
        for item in (order.get("items") or []):
            dep = item.get("departure") or {}
            arr = item.get("arrival") or {}
            train = item.get("trainInfo") or {}
            out.append(PurchasedTicket(
                order_id=str(order.get("orderId") or ""),
                order_item_id=str(item.get("orderItemId") or ""),
                created_at=created,
                final_status=str(order.get("finalStatus") or ""),
                amount_uzs=int(float(item.get("totalCost") or 0)),
                train_number=str(train.get("trainNumber") or ""),
                train_type=str(train.get("carType") or ""),
                car_number=str(train.get("carNumber") or ""),
                car_type=str(train.get("carType") or ""),
                dep_station=str(dep.get("name") or ""),
                arr_station=str(arr.get("name") or ""),
                dep_at=_v3_point(dep),
                arr_at=_v3_point(arr),
                seats=[str(t.get("seatNumber") or t.get("seat") or "")
                       for t in (item.get("tickets") or [])],
                qr_url=item.get("qrCode") or None,
                raw=item,
                archived=archived,
                source="v3",
            ))
    return out


def passenger_body(p: PassengerArg, *, nested: bool = False) -> dict[str, Any]:
    """One passenger as eticket's create-order payload wants it.

    Mirrors the site's own form: a top-level passenger carries a `children`
    list (possibly empty); a passenger filed under another one carries
    `children: null`.
    """
    return {
        "birthDay": p.birth_day,
        "gender": p.gender,
        "children": None if nested else [passenger_body(c, nested=True) for c in p.children],
        "citizenship": p.citizenship,
        "docType": p.doc_type,
        "firstname": p.firstname,
        "lastname": p.lastname,
        "midname": p.midname,
        "regionId": p.region_id,
        "docId": p.doc_id,
        "discount": {
            "type": p.discount_type, "pinfl": "",
            "studentId": "", "tariff": "", "prefix": "",
        },
    }


# ---- v3 booking (eticket.uzrailpass.uz) ----------------------------------
#
# Shapes copied from the site's own booking page (lazy chunk 12, Dec 2026:
# buildReserveRequest / buildTickets / buildV3PassengerInfo) and checked
# against the snapshot of a real v3 order: documentType stays the Cyrillic
# code ('ПУ'), citizenship 'UZB', fullName 'Last=First=Middle', ISO birthday.

V3_WEB_IP = "eticket.uzrailpass.uz"   # the site sends window.location.hostname
V3_REGION_ID = "03"                   # the site sends "03" for everyone
DISCOUNT_CHILD_FROM_5_TO_10 = "CHILD_FROM_5_TO_10"
_V3_DISCOUNTS = {"STUDENT", "REGULAR", "PENSIONER", "DISABLED", "ELDERLY_ALONE",
                 "MILITARY", "DEPUTY", "ELDERLY_ALONE_CARER"}

# What eticket's `lifecycle` means to us. Only a value seen on a real paid
# order is mapped to paid; everything else reads as still in process, never
# as failed: a guessed failure is how a charged card was once reported as a
# wrong code. An unpaid order is closed by the hold-expiry sweep, which checks
# for a payment before it cancels anything.
V3_LIFECYCLE_PAID = {"COMPLETED"}


def _iso_date(dot: str | None) -> str | None:
    """'DD.MM.YYYY' -> 'YYYY-MM-DD'."""
    if not dot:
        return None
    d, m, y = dot.split(".")
    return f"{y}-{m}-{d}"


def _hms(hhmm: str | None) -> str | None:
    if not hhmm:
        return None
    return hhmm if hhmm.count(":") == 2 else f"{hhmm}:00"


def v3_passenger_info(p: PassengerArg, child: PassengerArg | None = None) -> dict[str, Any]:
    discount = p.discount_type if p.discount_type in _V3_DISCOUNTS else DISCOUNT_REGULAR
    return {
        "fullName": "=".join(x.strip() for x in (p.lastname, p.firstname, p.midname)),
        "documentId": p.doc_id,
        "documentType": p.doc_type or "PASSPORT",
        "gender": "FEMALE" if p.gender.upper().startswith("F") else "MALE",
        "citizenship": p.citizenship or "UZB",
        "birthday": _iso_date(p.birth_day),
        "regionId": V3_REGION_ID,
        # The site turns CHILD_* into REGULAR: age pricing goes by pricingMode.
        "discountType": discount,
        "referenceDocument": None,
        "prefix": None,
        "tariffCode": None,
        "child": v3_passenger_info(child) if child else None,
    }


def v3_tickets(passengers: list[PassengerArg]) -> list[dict[str, Any]]:
    """One ticket per seat. `passengers` is arrange_passengers' tree: adults
    on top, lap children (CHILD_UNDER_5) and own-seat minors filed under them.
    v3 has no tree: a lap child rides inside one adult's ticket as `child`,
    and a minor with a seat is a ticket of their own."""
    out: list[dict[str, Any]] = []
    minors: list[PassengerArg] = []
    for adult in passengers:
        laps = [c for c in adult.children if c.discount_type == DISCOUNT_CHILD_UNDER_5]
        minors += [c for c in adult.children if c.discount_type != DISCOUNT_CHILD_UNDER_5]
        if len(laps) > 1:
            raise OrderConflict("eticket allows one lap child per adult")
        out.append(_v3_ticket(adult, laps[0] if laps else None))
    out += [_v3_ticket(m) for m in minors]
    return out


def _v3_ticket(p: PassengerArg, lap: PassengerArg | None = None) -> dict[str, Any]:
    if p.discount_type == DISCOUNT_CHILD_FROM_5_TO_10:
        mode = "CHILD"
    elif p.discount_type in _V3_DISCOUNTS and p.discount_type != DISCOUNT_REGULAR:
        mode = "DISCOUNTED"
    else:
        mode = "FULL"
    return {
        "passengerInfo": v3_passenger_info(p, lap),
        "pricingMode": mode,
        "hasPatronymics": bool((p.midname or "").strip()),
    }


def v3_seat_requirements(car_type: str, seats: list[int]) -> dict[str, Any]:
    """v3 reserves a range, not seat numbers: eticket picks len(tickets) seats
    inside `seatsRange`. Asking for 1 and 3 is asking for 1-3, which also
    holds 2, so in berth cars the berth level is pinned when every chosen
    seat shares one (app.railway.seat_layout.is_lower) — then 1-3 can only
    be 1+3. app.worker.seats.range_is_safe mirrors this rule."""
    from app.railway.models import BERTH_TYPES, normalize_car_type
    from app.railway.seat_layout import is_lower
    seats = sorted(int(x) for x in seats)
    req: dict[str, Any] = {"seatsRange": f"{seats[0]}-{seats[-1]}"}
    if normalize_car_type(car_type) in BERTH_TYPES:
        if all(is_lower(x) for x in seats):
            req["seatsBottom"] = len(seats)
        elif not any(is_lower(x) for x in seats):
            req["seatsTop"] = len(seats)
    return req


def v3_web_customer(railway_user_id: str, username: str) -> dict[str, str]:
    return {"id": railway_user_id, "username": username, "ip": V3_WEB_IP}


def v3_reserve_body(args: CreateOrderArgs) -> dict[str, Any]:
    return {
        "channel": "WEB",
        "orderKind": "RETAIL",
        "paymentMode": "CARD",
        "groupType": "INDIVIDUALS",
        "orderType": "INDIVIDUAL",
        "providerType": "EXPRESS",
        "documentMode": "NAMED",
        "subItems": [{
            "trainInfo": {
                "trainNumber": args.train_number,
                "carNumber": args.car_number,
                "carType": args.car_type,
                "serviceClass": args.class_service,
                "directionSequence": 1,
                "brand": args.brand,
            },
            "departure": {
                "code": args.dep_code,
                "name": args.dep_name,
                "date": _iso_date(args.dep_date_dot),
                "time": _hms(args.dep_time),
            },
            "arrival": {
                "code": args.arr_code,
                "name": args.arr_name,
                "date": _iso_date(args.arr_date_dot),
                "time": _hms(args.arr_time),
            },
            "hasInsurance": False,
            "hasCateringOrder": False,
            "hasGreenTicket": False,
            "reserveSeatRequirements": v3_seat_requirements(args.car_type, args.seat_numbers),
            "tickets": v3_tickets(args.passengers),
        }],
        "webCustomer": v3_web_customer(args.railway_user_id, args.railway_username),
    }


def parse_v3_snapshot(order_id: str, data: dict[str, Any]) -> OrderState:
    body = (data or {}).get("response") or {}
    lifecycle = body.get("lifecycle")
    amount = None
    seats: list[int] = []
    for item in body.get("items") or []:
        if item.get("@type") not in ("ExpressItem", "SorbonItem"):
            continue
        for t in item.get("tickets") or []:
            a = (t.get("tariff") or {}).get("amount")
            if isinstance(a, (int, float)):
                amount = int(amount or 0) + int(a)
            try:
                seats.append(int(t.get("seatNumber")))
            except (TypeError, ValueError):
                pass
    if not body:
        state = None
    elif lifecycle in V3_LIFECYCLE_PAID:
        state = "ORDER_COMPLETED_SUCCESSFULLY"
    else:
        state = "ORDER_IN_PROCESS"
    return OrderState(
        order_id=order_id,
        end_life_time=None,
        amount_uzs=amount,
        payment_id=body.get("paymentId") or None,
        order_state=state,
        raw=data,
        seat_numbers=sorted(seats),
    )


def is_v3_order(order_id: str) -> bool:
    """v2 order ids start with UX; everything placed since the v3 cutover
    (late Sept 2026) starts with UO."""
    return not str(order_id).startswith("UX")


def _decode_pdf(data: dict[str, Any]) -> bytes:
    b64 = (data or {}).get("pdf")
    if not b64:
        raise RailwayUnavailable("eticket returned no pdf payload")
    try:
        blob = base64.b64decode(b64)
    except Exception as exc:
        raise RailwayUnavailable(f"pdf is not valid base64: {exc}")
    if not blob.startswith(b"%PDF"):
        raise RailwayUnavailable("decoded payload is not a PDF")
    return blob


class EticketEvents:
    """eticket's order events for one user, as the site's websocket gets them.

    Open it before the call whose outcome you wait for: frames are pushed
    once, and on subscribe the socket may replay an old frame of another
    order, so waits always match on orderId.
    """

    def __init__(self, group: str, cookie: str, user_agent: str) -> None:
        self._group = group
        self._headers = {"Origin": BASE_URL, "User-Agent": user_agent, "Cookie": cookie}
        self._frames: list[dict[str, Any]] = []
        self._arrived = asyncio.Event()
        self._ws = None
        self._reader: asyncio.Task | None = None

    async def __aenter__(self) -> "EticketEvents":
        import json

        import websockets
        try:
            self._ws = await websockets.connect(
                EVENTS_WS_URL, additional_headers=self._headers, open_timeout=15,
                proxy=proxy_url())
            await self._ws.send(json.dumps({"group": self._group, "subscribe": 1}))
        except Exception as exc:
            raise RailwayUnavailable(f"eticket websocket: {exc}")
        self._reader = asyncio.create_task(self._read())
        return self

    async def __aexit__(self, *exc) -> None:
        if self._reader:
            self._reader.cancel()
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:
                pass

    async def _read(self) -> None:
        import json
        try:
            async for raw in self._ws:
                try:
                    frame = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(frame, dict):
                    self._frames.append(frame)
                    self._arrived.set()
        except Exception as exc:
            logger.warning("eticket_ws_closed", error=str(exc)[:200])

    def feed(self, frame: dict[str, Any]) -> None:
        """For tests: a frame as if it came off the socket."""
        self._frames.append(frame)
        self._arrived.set()

    async def wait_for(
        self, order_id: str, state: str, *, fail: tuple[str, ...] = (),
        timeout: float = 30.0,
    ) -> dict[str, Any]:
        """The `data` of the first frame for `order_id` in `state`; raises
        PaymentFailed on a `fail` state or when nothing came in time."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        seen = 0
        while True:
            for frame in self._frames[seen:]:
                data = frame.get("data") if isinstance(frame.get("data"), dict) else {}
                if data.get("orderId") != order_id:
                    continue
                if frame.get("state") == state:
                    return data
                if frame.get("state") in fail:
                    msg = frame.get("message")
                    text = (msg.get("uz") or msg.get("ru")) if isinstance(msg, dict) else msg
                    raise PaymentFailed(text or f"eticket: {frame.get('state')}",
                                        {"state": frame.get("state")})
            seen = len(self._frames)
            left = deadline - loop.time()
            if left <= 0:
                raise PaymentFailed(f"eticket did not report {state} in time",
                                    {"state": state})
            self._arrived.clear()
            try:
                await asyncio.wait_for(self._arrived.wait(), left)
            except asyncio.TimeoutError:
                pass


class RailwayUserClient:
    """Per-user eticket client.

    Shares ONE cookie jar across every call of this instance so eticket's
    Set-Cookie responses persist between requests — critical for the payment
    flow: eticket binds the in-progress order to the session cookie
    (``X-VS-Id``) it (re)issues while the order is being formed. A fresh
    cookie set per call drops that binding, so ``payment-type/list`` can't
    find the order and returns 204 (the historical "no supported
    NATIONAL_CURRENCY" dead-end). The browser works precisely because it keeps
    the cookie. HTTP clients are still per-call (cheap, auto-closed); only the
    jar is shared.
    """

    def __init__(self, pool: asyncpg.Pool, user_id: int):
        self._pool = pool
        self._user_id = user_id
        self._jar: httpx.Cookies | None = None
        self._railway_uid: str | None = None

    async def _prepare(self) -> tuple[httpx.Cookies, dict[str, str]]:
        """Return the shared cookie jar + fresh auth headers (Cookie stripped).

        The jar is seeded once from the stored cookie_str, then carried across
        the create -> payment-type/list -> do-payment -> pay-receipt sequence
        (updated from each response's Set-Cookie). Authorization / X-XSRF-TOKEN
        are refreshed on every call in case the token was renewed mid-flight.
        """
        headers = (await get_or_refresh_for_user(self._pool, self._user_id)).as_headers()
        cookie_hdr = headers.pop("Cookie", "") or ""
        if self._jar is None:
            self._jar = httpx.Cookies()
            for part in cookie_hdr.split(";"):
                part = part.strip()
                if "=" in part:
                    k, _, v = part.partition("=")
                    if k.strip():
                        self._jar.set(k.strip(), v.strip(), domain=_HOST)
        return self._jar, headers

    async def _post(self, url: str, payload: dict[str, Any],
                    *, payment_errors: bool = False,
                    extra_headers: dict[str, str] | None = None) -> dict[str, Any]:
        await get_bucket().acquire()
        jar, headers = await self._prepare()
        if extra_headers:
            headers = {**headers, **extra_headers}
        try:
            async with eticket_client(timeout=20, cookies=jar,
                                         follow_redirects=False) as http:
                r = await http.post(url, json=payload, headers=headers)
                jar.extract_cookies(r)   # persist Set-Cookie for the next call
        except httpx.HTTPError as e:
            raise await network_error(url, e)
        await self._handle_status(r, url, payment_errors=payment_errors)
        # 204 No Content / empty body — return empty dict to keep callers simple.
        body = (r.text or "").strip()
        if not body:
            return {}
        try:
            return r.json()
        except ValueError:
            raise RailwayUnavailable(f"{url} returned non-JSON body")

    async def _handle_status(self, r: httpx.Response, url: str = "",
                             *, payment_errors: bool = False) -> None:
        short_url = url.replace(BASE_URL, "") if url else ""
        if r.status_code == 429:
            raise RateLimited("railway.uz returned 429")
        if r.status_code == 401:
            # Force a re-login on next call by clearing tokens.
            await self._pool.execute(
                """
                UPDATE user_railway_accounts
                SET access_token = NULL, csrf_token = NULL, cookie_str = NULL,
                    token_exp_at = NULL
                WHERE user_id = $1
                """,
                self._user_id,
            )
            raise RailwayLoginFailed("eticket session invalid; will retry")
        if r.status_code >= 500:
            raise RailwayUnavailable(f"railway.uz {r.status_code} {short_url}")
        # On payment endpoints a 4xx is eticket rejecting the input (bad OTP,
        # declined card) — a user-fixable payment error, not an outage. Surface
        # it as PaymentFailed so the caller can keep the order retryable.
        if payment_errors and 400 <= r.status_code < 500:
            logger.warning("railway_payment_rejected", user_id=self._user_id,
                           url=short_url, status=r.status_code,
                           body=r.text[:200])
            raise PaymentFailed(
                _payment_error_message(r),
                {"status": r.status_code, "url": short_url},
            )
        # Accept any 2xx (200 OK, 204 No Content). Reject everything else.
        if not (200 <= r.status_code < 300):
            logger.warning(
                "railway_user_unexpected_status",
                user_id=self._user_id,
                url=short_url,
                status=r.status_code,
                body=r.text[:200],
            )
            raise RailwayUnavailable(f"railway.uz {r.status_code} {short_url}")

    async def _post_text(self, url: str, payload: dict[str, Any]) -> str:
        """Same as `_post` but used when eticket returns a bare JSON string."""
        await get_bucket().acquire()
        jar, headers = await self._prepare()
        try:
            async with eticket_client(timeout=20, cookies=jar,
                                         follow_redirects=False) as http:
                r = await http.post(url, json=payload, headers=headers)
                jar.extract_cookies(r)
        except httpx.HTTPError as e:
            raise await network_error(url, e)
        await self._handle_status(r, url)
        return r.text

    async def _get(self, url: str) -> dict[str, Any]:
        await get_bucket().acquire()
        jar, headers = await self._prepare()
        try:
            async with eticket_client(timeout=20, cookies=jar,
                                         follow_redirects=False) as http:
                r = await http.get(url, headers=headers)
                jar.extract_cookies(r)
        except httpx.HTTPError as e:
            raise await network_error(url, e)
        await self._handle_status(r, url)
        try:
            return r.json()
        except ValueError:
            raise RailwayUnavailable(f"{url} returned non-JSON body")

    # ---- universal-orders ----

    async def create_order(self, args: CreateOrderArgs) -> CreatedOrder:
        """Reserve the seats through v3, as the site does for EXPRESS trains.

        eticket answers with the new order id at once and books asynchronously
        (the site learns the outcome over a websocket); get_order's snapshot is
        where the paymentId shows up once the reservation went through.
        """
        data = await self._post(V3_RESERVE_URL, v3_reserve_body(args))
        order_id = data.get("response") if isinstance(data, dict) else data
        if not isinstance(order_id, str) or not order_id.strip():
            logger.warning("railway_v3_reserve_no_order_id",
                           user_id=self._user_id, body=str(data)[:300])
            raise OrderConflict("eticket did not return an orderId")
        return CreatedOrder(order_id=order_id.strip())

    async def _railway_user_id(self) -> str:
        if self._railway_uid is None:
            account = await get_account(self._pool, self._user_id)
            uid = (account.railway_user_id if account else None) \
                or await resolve_railway_user_id(self._pool, self._user_id)
            if not uid:
                raise RailwayLoginFailed("Cannot resolve eticket userId; please re-link")
            self._railway_uid = uid
        return self._railway_uid

    async def get_order(self, order_id: str) -> OrderState:
        if is_v3_order(order_id):
            data = await self._post(V3_SNAPSHOT_URL, {
                "orderId": order_id, "userId": await self._railway_user_id(),
            })
            return parse_v3_snapshot(order_id, data)
        data = await self._get(f"{ORDERS_GET_URL}/{order_id}")
        body = data.get("response") or {}
        amount = None
        for item in (body.get("expressItemData") or []):
            for ticket in (item.get("tickets") or []):
                t = (ticket.get("tariff") or {}).get("amount")
                if isinstance(t, (int, float)):
                    amount = int(amount or 0) + int(t)
        pay_data = body.get("orderPaymentData") or {}
        return OrderState(
            order_id=order_id,
            end_life_time=None,
            amount_uzs=amount,
            payment_id=(pay_data.get("paymentId") or None),
            order_state=(body.get("orderState") or None),
            raw=data,
        )

    async def get_end_time(self, order_id: str) -> str | None:
        """When the hold runs out, as naive Tashkent time (or ISO)."""
        if not is_v3_order(order_id):
            data = await self._get(f"{ORDERS_END_TIME_URL}/{order_id}")
            return ((data.get("response") or {}).get("endLifeTime")) or None
        # The answer is nested twice: {response: {code, message, response:
        # {expiryTime}}}; before a payment exists the inner one says
        # "Schedule not found", so the hold timer is the fallback.
        for url in (V3_PAYMENT_END_URL, V3_HOLD_END_URL):
            data = await self._get(f"{url}/{order_id}")
            inner = ((data.get("response") or {}).get("response")) or {}
            expiry = inner.get("expiryTime") if isinstance(inner, dict) else None
            if expiry:
                # Up to 9 fraction digits; fromisoformat takes at most 6.
                return re.sub(r"\.(\d{6})\d+", r".\1", expiry)
        return None

    async def cancel_order(self, order_id: str, railway_user_id: str) -> None:
        if not is_v3_order(order_id):
            await self._post(
                f"{ORDERS_CANCEL_URL}/{order_id}",
                {"orderId": order_id, "userId": railway_user_id},
            )
            return
        account = await get_account(self._pool, self._user_id)
        await self._post(V3_CANCEL_URL, {
            "orderId": order_id,
            "webCustomer": v3_web_customer(
                railway_user_id or await self._railway_user_id(),
                account.username if account else ""),
            "cashierOperator": None,
        })

    # ---- payment selection ----

    async def list_payment_types(self, payment_id: str) -> list[PaymentTypeGroup]:
        """Try the v3 endpoint first (browser default), fall back to v1.

        A failing variant (404, 5xx, network) must not abort the purchase —
        callers poll this until eticket has the order ready, so any per-URL
        error just means "no data from this variant, try the next".
        """
        for url in (PAYMENT_TYPE_LIST_URL, PAYMENT_TYPE_LIST_V1_URL):
            try:
                out = await self._list_payment_types_one(url, payment_id)
            except (RailwayUnavailable, RateLimited) as exc:
                logger.warning("railway_payment_type_list_failed",
                               user_id=self._user_id,
                               url=url.split("/api/", 1)[-1],
                               error=str(exc)[:200])
                continue
            if out:
                return out
        return []

    async def _list_payment_types_one(
        self, url: str, payment_id: str,
    ) -> list[PaymentTypeGroup]:
        raw = await self._post_text(url, {"paymentId": payment_id})
        try:
            import json
            data: Any = json.loads(raw) if raw.strip() else []
        except ValueError:
            logger.warning("railway_payment_type_list_bad_json",
                           user_id=self._user_id, url=url.split("/api/", 1)[-1],
                           raw=raw[:300])
            return []
        arr = data if isinstance(data, list) else (
            data.get("data") if isinstance(data, dict) else None
        ) or []
        if not arr:
            logger.warning("railway_payment_type_list_empty",
                           user_id=self._user_id, url=url.split("/api/", 1)[-1],
                           raw=raw[:300])
        out: list[PaymentTypeGroup] = []
        for g in arr:
            if not isinstance(g, dict):
                continue
            out.append(PaymentTypeGroup(
                card_type=str(g.get("cardType") or ""),
                show_type=str(g.get("showType") or ""),
                payment_types=[str(x) for x in (g.get("paymentTypes") or [])],
            ))
        return out

    async def generate_invoice(self, order_id: str) -> None:
        """Best-effort precondition before payment-type/list — JS bundle places
        this call right before payment routing. Tolerant of 4xx/204."""
        try:
            await self._post(INVOICE_GENERATE_URL, {"orderId": order_id})
        except Exception as exc:
            logger.info("railway_invoice_generate_skipped",
                        user_id=self._user_id, error=str(exc)[:120])

    async def select_payment_type(
        self, order_id: str, payment_id: str, payment_type: str,
    ) -> None:
        await self._post(PAYMENT_SELECT_URL, {
            "id": order_id,
            "paymentId": payment_id,
            "type": payment_type,
            "withLoyaltyProgram": None,
        })

    async def events(self) -> EticketEvents:
        """This user's eticket websocket (use as `async with`)."""
        auth = await get_or_refresh_for_user(self._pool, self._user_id)
        return EticketEvents(await self._railway_user_id(), auth.cookie_str,
                             headers_for(BASE_URL)["User-Agent"])

    async def webview_pay_url(
        self, order_id: str, payment_id: str, events: EticketEvents,
    ) -> WebViewPayment:
        """Pick HamkorbankWebView and get the bank page the user pays on.

        Same steps as the site, verified live (Dec 2026): select-payment-type
        → SELECT_PAYMENT_SUCCEEDED {paymentSystemId, totalCost} →
        prepare-payment → PREPARE_PAYMENT_SUCCEEDED {payUrl}. Neither HTTP
        answer carries what the next step needs; only the socket does.
        """
        await self.select_payment_type(order_id, payment_id, PAYMENT_TYPE_HAMKORBANK_WEBVIEW)
        sel = await events.wait_for(order_id, "SELECT_PAYMENT_SUCCEEDED",
                                    fail=("SELECT_PAYMENT_FAILED", "ORDER_FAILED"))
        psid = str(sel.get("paymentSystemId") or "")
        if not psid:
            raise PaymentFailed("eticket gave no paymentSystemId", {"order_id": order_id})
        # Where the bank sends the browser afterwards: the site's own pages,
        # as the site passes them. Paid or not, the bot learns it from eticket.
        await self._post(HAMKORBANK_WEBVIEW_PREPARE_URL, {
            "id": psid,
            "failedUrl": f"{BASE_URL}/uz/pages/cancel-order/{order_id}",
            "successUrl": f"{BASE_URL}/uz/pages/status-check",
        })
        prep = await events.wait_for(order_id, "PREPARE_PAYMENT_SUCCEEDED",
                                     fail=("PREPARE_PAYMENT_FAILED", "ORDER_FAILED"))
        pay_url = str(prep.get("payUrl") or "")
        if not pay_url.startswith("https://"):
            raise PaymentFailed("eticket gave no payment link", {"order_id": order_id})
        cost = sel.get("totalCost")
        return WebViewPayment(
            pay_url=pay_url, payment_system_id=psid,
            amount_uzs=int(cost) // 100 if isinstance(cost, (int, float)) else None,
        )

    # ---- gateway-specific do-payment ----

    async def do_payment(
        self, payment_type: str, order_id: str,
    ) -> DoPaymentResult:
        if payment_type == PAYMENT_TYPE_HAMKORBANK_HOLD:
            data = await self._post(HAMKORBANK_HOLD_DO_URL, {"orderId": order_id})
            sub_id = str(data.get("id") or "")
            tiyins = int(data.get("totalCost") or 0)
            return DoPaymentResult(
                payment_subid=sub_id,
                amount_uzs=tiyins // 100,
                raw=data,
            )
        if payment_type == PAYMENT_TYPE_PAYME:
            data = await self._post(PAYME_DO_URL, {"orderId": order_id})
            sub_id = str(data.get("paymeId") or "")
            tiyins = int(data.get("dataAmount") or 0)
            return DoPaymentResult(
                payment_subid=sub_id,
                amount_uzs=tiyins // 100,
                raw=data,
            )
        raise PaymentFailed(
            f"Unsupported payment type: {payment_type}",
            {"supported": sorted(SUPPORTED_PAYMENT_TYPES)},
        )

    async def submit_card(
        self,
        payment_type: str,
        payment_subid: str,
        card_number: str,
        card_expiry_mmyy: str,
        *,
        order_id: str,
    ) -> None:
        """Submit card details. eticket dispatches SMS-OTP after this call.

        The two gateways take different bodies — Payme wants the orderId and its
        own `paymeId`, Hamkorbank-Hold only the hold `id`. Sending Hamkorbank's
        shape to Payme is a flat 400.
        """
        # Strip any spaces / dashes from PAN before sending.
        pan = "".join(ch for ch in card_number if ch.isdigit())
        exp = "".join(ch for ch in card_expiry_mmyy if ch.isdigit())[:4]
        if len(pan) < 12 or len(exp) != 4:
            raise PaymentFailed("Invalid card format")
        if payment_type == PAYMENT_TYPE_HAMKORBANK_HOLD:
            await self._post(HAMKORBANK_HOLD_PREPARE_URL, {
                "id": payment_subid,
                "cardNumber": pan,
                "cardExpiry": exp,
            }, payment_errors=True)
            return
        if payment_type == PAYMENT_TYPE_PAYME:
            # Verbatim from the site's `pay()`:
            # createReceiptPayme({orderId, paymeId, cardNumber, cardExpiry})
            await self._post(PAYME_CREATE_CARD_URL, {
                "orderId": order_id,
                "paymeId": payment_subid,
                "cardNumber": pan,
                "cardExpiry": exp,
            }, payment_errors=True)
            return
        raise PaymentFailed(f"Unsupported payment type: {payment_type}")

    async def confirm_otp(
        self, payment_type: str, payment_subid: str, otp: str,
        *, order_id: str,
    ) -> dict[str, Any]:
        """Submit the SMS-OTP and return eticket's raw response.

        Body field is `confirmationCode` (not `code`) — taken verbatim from the
        site's own `sendSMS()`: `payReceiptHamkorHold({id, confirmationCode})`.

        ⚠️ A 2xx here does NOT mean the ticket was bought. eticket settles the
        order asynchronously (its web UI opens a websocket to learn the
        outcome), and a wrong code still came back 200. Callers MUST confirm the
        order reached a paid `orderState` before reporting success.
        """
        otp = "".join(ch for ch in (otp or "") if ch.isdigit())
        if not otp:
            raise PaymentFailed("OTP is empty")
        if payment_type == PAYMENT_TYPE_HAMKORBANK_HOLD:
            return await self._post(HAMKORBANK_HOLD_CONFIRM_URL, {
                "id": payment_subid,
                "confirmationCode": otp,
            }, payment_errors=True)
        if payment_type == PAYMENT_TYPE_PAYME:
            # Verbatim from the site's `sendSMS()`:
            # payReceiptPayme({orderId, paymeId, smsCode}) — note `smsCode`,
            # which differs from Hamkorbank's `confirmationCode`.
            return await self._post(PAYME_VERIFY_CARD_URL, {
                "orderId": order_id,
                "paymeId": payment_subid,
                "smsCode": otp,
            }, payment_errors=True)
        raise PaymentFailed(f"Unsupported payment type: {payment_type}")

    async def resend_otp(self, payment_type: str, payment_subid: str) -> None:
        if payment_type == PAYMENT_TYPE_HAMKORBANK_HOLD:
            await self._post(HAMKORBANK_HOLD_RESEND_URL, {"id": payment_subid})
            return
        if payment_type == PAYMENT_TYPE_PAYME:
            await self._post(PAYSYS_SUM_RESEND_URL, {"paySysSumId": payment_subid})
            return
        raise PaymentFailed(f"Unsupported payment type: {payment_type}")

    # ---- purchased tickets (eticket cabinet) ----

    async def _cabinet_request(
        self, method: str, url: str, payload: dict[str, Any] | None = None,
        *, extra_headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """One call to the cabinet host, with its own session.

        A 401 drops the cached cabinet token and retries once with a fresh
        login; the railway.uz tokens auto-buy relies on are left alone.
        """
        for attempt in (1, 2):
            await get_bucket().acquire()
            auth = await get_cabinet_auth(self._pool, self._user_id)
            base = headers_for(CABINET_BASE_URL)
            headers = {
                # A browser sends Origin on POSTs only, not on same-origin GETs.
                **(without_origin(base) if method == "GET" else base),
                "Content-Type": "application/json",
                "Authorization": f"Bearer {auth.access_token}",
                "X-XSRF-TOKEN": auth.csrf_token,
                "Cookie": auth.cookie_str,
                **(extra_headers or {}),
            }
            try:
                async with eticket_client(timeout=30, follow_redirects=False) as http:
                    if method == "GET":
                        r = await http.get(url, headers=headers)
                    else:
                        r = await http.post(url, json=payload, headers=headers)
            except httpx.HTTPError as e:
                raise await network_error(url, e)
            if r.status_code == 401 and attempt == 1:
                drop_cabinet_session(self._user_id)
                continue
            break
        short_url = url.replace(CABINET_BASE_URL, "")
        if r.status_code == 429:
            raise RateLimited("eticket returned 429")
        if r.status_code == 401:
            raise RailwayLoginFailed("eticket cabinet session invalid")
        if not (200 <= r.status_code < 300):
            logger.warning("railway_cabinet_unexpected_status", user_id=self._user_id,
                           url=short_url, status=r.status_code, body=r.text[:200])
            raise RailwayUnavailable(f"eticket {r.status_code} {short_url}")
        # 204 No Content (an empty archive month, an unknown leg) -> {}.
        body = (r.text or "").strip()
        if not body:
            return {}
        try:
            return r.json()
        except ValueError:
            raise RailwayUnavailable(f"{short_url} returned non-JSON body")

    async def _cabinet_post(
        self, url: str, payload: dict[str, Any],
        *, extra_headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        return await self._cabinet_request("POST", url, payload, extra_headers=extra_headers)

    async def _cabinet_get(self, url: str) -> dict[str, Any]:
        return await self._cabinet_request("GET", url)

    @staticmethod
    def _api_created_date(created_at: str) -> str:
        """`"2026-08-20 11:47:55"` -> `"2026-08-20T11:47:55+05:00"`.

        The list endpoint returns a space-separated timestamp, but tickets/pdf
        demand ISO with the Tashkent offset — send it back as received and they
        answer a bare 400 with no message. (v3 legs are stored in the same
        Tashkent format, see `_tashkent_wall_clock`, and v3 wants the same.)
        """
        s = (created_at or "").strip().replace(" ", "T")
        if not s:
            return s
        return s if ("+" in s[10:] or s.endswith("Z")) else f"{s}+05:00"

    async def list_purchased(
        self, page: int = 0, length: int = 20,
    ) -> list[PurchasedTicket]:
        """Active orders from the user's eticket cabinet — the "Faol
        buyurtmalar" page, from both order systems. eticket moves a trip to
        the archive once it is over, so this is upcoming travel only; see
        `list_archived`.

        One system failing still yields the other's trips; only when both
        fail is it an error.
        """
        async def one(url: str, parse) -> list[PurchasedTicket]:
            data = await self._cabinet_post(
                url, {"page": page, "length": length},
                extra_headers={"page": str(page), "limit": str(length)},
            )
            return parse(data)

        return await self._both(
            "list", one(QUERY_ORDERS_LIST_URL, parse_purchased_orders),
            one(V3_ORDERS_LIST_URL, parse_v3_orders),
        )

    async def list_archived(self, year_month: str) -> list[PurchasedTicket]:
        """Past orders for one calendar month ("2026-08") — the "Oldingi
        buyurtmalar" page, from both order systems. eticket keys its archive
        by month and answers a request without one with 400 "Date is null",
        so there is no way to ask for everything at once.
        """
        return await self._both(
            "archive",
            self._archive_pages(QUERY_ORDERS_ARCHIVE_URL, year_month,
                                lambda d: parse_purchased_orders(d, archived=True)),
            self._archive_pages(V3_ORDERS_ARCHIVE_URL, year_month,
                                lambda d: parse_v3_orders(d, archived=True)),
        )

    async def _archive_pages(self, url: str, year_month: str, parse) -> list[PurchasedTicket]:
        """One archive month from one system, following `totalElements`."""
        out: list[PurchasedTicket] = []
        page, length = 0, ARCHIVE_PAGE_LENGTH
        while True:
            data = await self._cabinet_post(
                url,
                {"page": page, "length": length,
                 "filterData": {"yearMonth": year_month}},
                extra_headers={"page": str(page), "limit": str(length)},
            )
            got = data.get("data") or []
            out.extend(parse(data))
            page += 1
            total = int(data.get("totalElements") or 0)
            if not got or page * length >= total or page >= ARCHIVE_MAX_PAGES:
                return out

    async def _both(self, what: str, v2, v3) -> list[PurchasedTicket]:
        res = await asyncio.gather(v2, v3, return_exceptions=True)
        errors = [r for r in res if isinstance(r, BaseException)]
        if len(errors) == len(res):
            raise errors[0]
        for src, r in zip(("v2", "v3"), res):
            if isinstance(r, BaseException):
                logger.warning("railway_cabinet_source_failed", user_id=self._user_id,
                               what=what, source=src, error=str(r)[:160])
        return [t for r in res if not isinstance(r, BaseException) for t in r]

    async def get_purchased_detail(
        self, order_item_id: str, created_at: str, *,
        archived: bool = False, source: str = "v2",
    ) -> dict[str, Any]:
        """Passengers, per-ticket status and return window for one order item.

        `ticket.status` is independent of the order's `finalStatus` — a returned
        ticket still sits under an ORDER_COMPLETED_SUCCESSFULLY order, and the
        list endpoints carry no ticket status at all, so this is the only place
        a return shows up. (v3 puts the status on the item instead; see
        `summarize_tickets`.)

        Archived legs have their own endpoint: asked about one, the active
        endpoint answers 204 with an empty body rather than an error. (The PDF
        endpoint, by contrast, serves both.)
        """
        if source == "v3":
            url = V3_ORDERS_ARCHIVE_TICKETS_URL if archived else V3_ORDERS_TICKETS_URL
        else:
            url = QUERY_ORDERS_ARCHIVE_TICKETS_URL if archived else QUERY_ORDERS_TICKETS_URL
        return await self._cabinet_post(url, {
            "orderItemId": order_item_id,
            "createdDate": self._api_created_date(created_at),
        })

    async def get_purchased_pdf(
        self, order_item_id: str, created_at: str, *,
        source: str = "v2", order_id: str = "",
    ) -> bytes:
        """The printable ticket. Returns decoded PDF bytes.

        Despite the endpoint name this is NOT a binary response: it answers
        `application/json` with `{"pdf": "<base64>"}`, so streaming the body
        straight through would hand the user a broken file.

        A v3 leg is printed from the whole-order document first and from
        v3 query/pdf only if that fails — see DOCUMENT_PDF_URL.
        """
        body = {"orderItemId": order_item_id,
                "createdDate": self._api_created_date(created_at)}
        if source != "v3":
            return _decode_pdf(await self._cabinet_post(QUERY_ORDERS_PDF_URL, body))
        try:
            if not order_id:
                raise RailwayUnavailable("no orderId for the v3 document pdf")
            return _decode_pdf(await self._cabinet_get(DOCUMENT_PDF_URL.format(order_id=order_id)))
        except (RailwayUnavailable, RateLimited) as exc:
            logger.info("railway_document_pdf_failed", user_id=self._user_id,
                        order_id=order_id, error=str(exc)[:160])
            return _decode_pdf(await self._cabinet_post(V3_ORDERS_PDF_URL, body))

    # ---- friends (Phase A) ----

    async def list_friends(self, railway_user_id: str) -> list[FriendRecord]:
        data = await self._post(FRIEND_LIST_URL, {"userId": railway_user_id})
        # Eticket returns either a bare array or `{"data": [...]}` depending on
        # version; accept both.
        arr = data if isinstance(data, list) else (data.get("data") or [])
        out: list[FriendRecord] = []
        for f in arr:
            try:
                out.append(FriendRecord(
                    friend_id=str(f["friendId"]),
                    firstname=str(f.get("firstname") or "").strip(),
                    lastname=str(f.get("lastname") or "").strip(),
                    midname=(str(f.get("midname") or "").strip() or None),
                    sex=(str(f.get("sex") or "").strip()[:1] or None),
                    birth_day=str(f.get("birthDay") or "").strip(),
                    doc_type=(str(f.get("docType") or "").strip() or None),
                    doc=(str(f.get("doc") or "").strip() or None),
                    citizenship=(str(f.get("citizenship") or "").strip() or None),
                    region_id=(str(f.get("regionId") or "").strip() or None),
                    your_self=bool(f.get("yourSelf")),
                ))
            except KeyError:
                logger.warning("railway_friend_skipped", reason="missing_id", row=f)
                continue
        return out
