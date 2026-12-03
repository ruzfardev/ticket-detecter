"""Auto-buy books through eticket's v3 reserve, the way the site does.

Since the move to eticket.uzrailpass.uz the v1/v2 create endpoints answer any
body, even {}, with an empty 200 and create nothing, and v1 get answers a v3
order (UO…) with an empty 200 too. The site reserves through
v3/universal-orders/reserve and reads the order back from get-snapshot. These
shapes come from the site's booking page (buildReserveRequest, buildTickets,
buildV3PassengerInfo) and from the snapshot of a real paid v3 order.
"""

from __future__ import annotations

import asyncio

import pytest

from app.railway.user_client import (
    DISCOUNT_CHILD_UNDER_5,
    CreateOrderArgs,
    OrderConflict,
    PassengerArg,
    RailwayUserClient,
    is_v3_order,
    parse_v3_snapshot,
    v3_reserve_body,
    v3_seat_requirements,
    v3_tickets,
)


def _p(first: str, *, sex: str = "Male", mid: str = "Ali o'g'li",
       bd: str = "05.03.1990", discount: str = "REGULAR") -> PassengerArg:
    return PassengerArg(firstname=first, lastname="Karimov", midname=mid, birth_day=bd,
                        gender=sex, citizenship="UZB", doc_type="ПУ",
                        doc_id="AA1234567", region_id="", discount_type=discount)


def _args(**kw) -> CreateOrderArgs:
    base = dict(
        railway_user_id="uid-1", railway_username="user@example.com",
        passengers=[_p("Aziz")], dep_code="2900000", arr_code="2900790",
        dep_date_dot="19.12.2026", dep_time="19:45", train_number="056ЖА",
        car_number="13", car_type="Плацкартный", class_service="3П",
        seat_numbers=[1, 3], dep_name="Toshkent", arr_name="Urganch",
        arr_date_dot="20.12.2026", arr_time="09:10", brand="Yo'lovchi",
    )
    base.update(kw)
    return CreateOrderArgs(**base)


# ---- the reserve body ---------------------------------------------------------

def test_reserve_body_matches_the_site():
    body = v3_reserve_body(_args())
    assert {k: body[k] for k in ("channel", "orderKind", "paymentMode", "groupType",
                                  "orderType", "providerType", "documentMode")} == {
        "channel": "WEB", "orderKind": "RETAIL", "paymentMode": "CARD",
        "groupType": "INDIVIDUALS", "orderType": "INDIVIDUAL",
        "providerType": "EXPRESS", "documentMode": "NAMED",
    }
    item = body["subItems"][0]
    assert item["trainInfo"] == {
        "trainNumber": "056ЖА", "carNumber": "13", "carType": "Плацкартный",
        "serviceClass": "3П", "directionSequence": 1, "brand": "Yo'lovchi",
    }
    assert item["departure"] == {"code": "2900000", "name": "Toshkent",
                                 "date": "2026-12-19", "time": "19:45:00"}
    assert item["arrival"] == {"code": "2900790", "name": "Urganch",
                               "date": "2026-12-20", "time": "09:10:00"}
    assert (item["hasInsurance"], item["hasCateringOrder"], item["hasGreenTicket"]) == (False,) * 3
    assert body["webCustomer"] == {"id": "uid-1", "username": "user@example.com",
                                   "ip": "eticket.uzrailpass.uz"}


def test_passenger_info_as_a_real_v3_order_stores_it():
    t = v3_tickets([_p("Aziz", sex="Female")])[0]
    assert t["pricingMode"] == "FULL"
    assert t["hasPatronymics"] is True
    assert t["passengerInfo"] == {
        "fullName": "Karimov=Aziz=Ali o'g'li",
        "documentId": "AA1234567",
        "documentType": "ПУ",            # the Cyrillic code, not PASSPORT
        "gender": "FEMALE",
        "citizenship": "UZB",
        "birthday": "1990-03-05",
        "regionId": "03",
        "discountType": "REGULAR",
        "referenceDocument": None, "prefix": None, "tariffCode": None,
        "child": None,
    }


def test_no_patronymic():
    assert v3_tickets([_p("Aziz", mid="")])[0]["hasPatronymics"] is False


def test_lap_child_rides_inside_the_adults_ticket():
    adult = _p("Ota")
    adult.children.append(_p("Bola", bd="01.01.2024", discount=DISCOUNT_CHILD_UNDER_5))
    tickets = v3_tickets([adult])
    assert len(tickets) == 1
    child = tickets[0]["passengerInfo"]["child"]
    assert child["fullName"] == "Karimov=Bola=Ali o'g'li"
    assert child["discountType"] == "REGULAR"     # the site maps CHILD_* to REGULAR
    assert child["child"] is None


def test_seated_minor_is_a_ticket_of_their_own():
    adult = _p("Ota")
    adult.children.append(_p("Ogil", bd="01.01.2014"))
    tickets = v3_tickets([adult])
    assert [t["passengerInfo"]["fullName"].split("=")[1] for t in tickets] == ["Ota", "Ogil"]
    assert all(t["passengerInfo"]["child"] is None for t in tickets)


def test_two_lap_children_on_one_adult_are_refused():
    adult = _p("Ota")
    adult.children += [_p("A", discount=DISCOUNT_CHILD_UNDER_5),
                       _p("B", discount=DISCOUNT_CHILD_UNDER_5)]
    with pytest.raises(OrderConflict):
        v3_tickets([adult])


# ---- seats: v3 reserves a range ---------------------------------------------

def test_two_lower_berths_pin_the_lower_level():
    # 1-3 alone would let eticket hand out 2, the upper berth between them.
    assert v3_seat_requirements("Плацкартный", [3, 1]) == {"seatsRange": "1-3", "seatsBottom": 2}


def test_upper_berths_pin_the_upper_level():
    assert v3_seat_requirements("Купе", [2, 4]) == {"seatsRange": "2-4", "seatsTop": 2}


def test_mixed_berths_send_the_range_only():
    assert v3_seat_requirements("Плацкартный", [1, 2]) == {"seatsRange": "1-2"}


def test_seated_cars_have_no_berth_levels():
    assert v3_seat_requirements("Сидячий", [5, 7]) == {"seatsRange": "5-7"}


def test_single_seat():
    assert v3_seat_requirements("Плацкартный", [37]) == {"seatsRange": "37-37", "seatsBottom": 1}


# ---- reading the order back -------------------------------------------------

def _snapshot(lifecycle: str | None, payment_id: str | None = "PAY-1") -> dict:
    return {"messageLevel": "OK", "code": 200, "response": {
        "orderId": "UO1", "paymentId": payment_id, "lifecycle": lifecycle,
        "items": [
            {"@type": "ExpressItem", "status": "CONFIRMED", "tickets": [
                {"seatNumber": "3", "tariff": {"amount": 250000}},
                {"seatNumber": "1", "tariff": {"amount": 250000}},
            ]},
            {"@type": "InsuranceItem", "status": "RESERVED", "tickets": [
                {"seatNumber": "9", "tariff": {"amount": 5000}},
            ]},
        ]}}


def test_completed_order_is_paid():
    st = parse_v3_snapshot("UO1", _snapshot("COMPLETED"))
    assert st.order_state == "ORDER_COMPLETED_SUCCESSFULLY"
    assert st.payment_id == "PAY-1"
    assert st.amount_uzs == 500000          # train tickets only
    assert st.seat_numbers == [1, 3]


@pytest.mark.parametrize("lifecycle", ["RESERVED", "IN_PROCESS", "WHATEVER_NEW", None])
def test_any_other_lifecycle_reads_as_unsettled_never_as_failed(lifecycle):
    # Guessing "failed" from a state we have not seen once told a user with a
    # charged card that their code was wrong.
    st = parse_v3_snapshot("UO1", _snapshot(lifecycle))
    assert st.order_state == "ORDER_IN_PROCESS"


def test_payment_id_may_not_exist_yet():
    assert parse_v3_snapshot("UO1", _snapshot(None, payment_id=None)).payment_id is None


def test_empty_answer_is_no_state():
    assert parse_v3_snapshot("UO1", {}).order_state is None


def test_order_id_prefix_picks_the_system():
    assert is_v3_order("UO7ABC")
    assert not is_v3_order("UX77Z6KOU4B1RY")


# ---- the client calls -------------------------------------------------------

def _client(answer):
    client = RailwayUserClient.__new__(RailwayUserClient)
    client._user_id = 1
    client._railway_uid = "uid-1"
    calls: list[tuple[str, object]] = []

    async def fake_post(url, payload, **_):
        calls.append((url, payload))
        return answer

    async def fake_get(url):
        calls.append((url, None))
        return answer

    client._post = fake_post  # type: ignore[method-assign]
    client._get = fake_get    # type: ignore[method-assign]
    return client, calls


def test_reserve_without_an_order_id_is_a_conflict():
    client, _ = _client({"response": None})
    with pytest.raises(OrderConflict):
        asyncio.run(client.create_order(_args()))


def test_get_order_reads_the_v3_snapshot():
    client, calls = _client(_snapshot("COMPLETED"))
    st = asyncio.run(client.get_order("UO1"))
    assert calls[0][0].endswith("/api/v3/universal-orders/get-snapshot")
    assert calls[0][1] == {"orderId": "UO1", "userId": "uid-1"}
    assert st.order_state == "ORDER_COMPLETED_SUCCESSFULLY"


def test_end_time_falls_back_to_the_hold_timer():
    client = RailwayUserClient.__new__(RailwayUserClient)
    urls: list[str] = []

    async def fake_get(url):
        urls.append(url)
        if "payment-end-time" in url:
            return {"response": {"code": 400, "message": "Schedule not found", "response": None}}
        return {"response": {"code": 200, "response": {"expiryTime": "2026-12-03T21:10:00.123456"}}}

    client._get = fake_get  # type: ignore[method-assign]
    assert asyncio.run(client.get_end_time("UO1")) == "2026-12-03T21:10:00.123456"
    assert "payment-end-time" in urls[0] and "hold-end-time" in urls[1]


# ---- the pipeline's train lookup ---------------------------------------------

def test_arrival_lookup_searches_with_an_iso_date(monkeypatch):
    # The order body takes DD.MM.YYYY, the train search an ISO date; sending
    # the dotted one got a 400 from the live search.
    from datetime import date
    from types import SimpleNamespace

    import app.railway.client as rc
    from app.services import autobuy_service as ab

    seen = []

    class FakeClient:
        async def list_trains(self, dep, arr, day):
            seen.append(day)
            return [SimpleNamespace(number="766Ф", arrival="20.12.2026 09:43", brand="Afrosiyob")]

    monkeypatch.setattr(rc, "get_client", lambda pool=None: FakeClient())
    args = ab.StartArgs(user_id=1, subscription_id=1, train_number="766Ф", car_number="08",
                        seat_numbers=[5], car_type="Сидячий", class_service="1С",
                        dep_code="2900000", arr_code="2900700", dep_date=date(2026, 12, 20),
                        dep_time="07:30")
    assert asyncio.run(ab._train_arrival(None, args)) == ("20.12.2026 09:43", "Afrosiyob")
    assert seen == ["2026-12-20"]
