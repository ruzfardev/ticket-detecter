"""HamkorbankWebView: the bot wins the seat, the user pays on the bank page.

Since Dec 2026 eticket offers national cards only this gateway. The flow, as
the site runs it and as verified live against a real (then cancelled) order:
select-payment-type → websocket SELECT_PAYMENT_SUCCEEDED {paymentSystemId,
totalCost} → hamkorbank-web-view/prepare-payment → websocket
PREPARE_PAYMENT_SUCCEEDED {payUrl}. Neither HTTP answer carries what the next
step needs; only the socket does, and it may replay another order's frame.
"""

from __future__ import annotations

import asyncio

import pytest

from app.railway.user_client import (
    EticketEvents,
    PaymentFailed,
    PaymentTypeGroup,
    RailwayUserClient,
)
from app.services.autobuy_service import _pick_payment_type

PAY_URL = "https://acq-invoice.hamkorbank.uz/invoice/abc"


def _events() -> EticketEvents:
    return EticketEvents("uid-1", "c=1", "UA")


def _frame(state, order="UO1", status="Success", **data):
    return {"status": status, "state": state, "data": {"orderId": order, **data}}


# ---- waiting on the socket ----------------------------------------------------

def test_wait_skips_another_orders_frame():
    ev = _events()
    ev.feed(_frame("ORDER_FAILED", order="UO_OLD", status="Error"))   # replayed on subscribe
    ev.feed(_frame("SELECT_PAYMENT_SUCCEEDED", paymentSystemId="UX9"))
    data = asyncio.run(ev.wait_for("UO1", "SELECT_PAYMENT_SUCCEEDED", fail=("ORDER_FAILED",)))
    assert data["paymentSystemId"] == "UX9"


def test_wait_returns_a_frame_that_arrives_later():
    async def go():
        ev = _events()
        async def later():
            await asyncio.sleep(0.05)
            ev.feed(_frame("PREPARE_PAYMENT_SUCCEEDED", payUrl=PAY_URL))
        asyncio.create_task(later())
        return await ev.wait_for("UO1", "PREPARE_PAYMENT_SUCCEEDED", timeout=2)
    assert asyncio.run(go())["payUrl"] == PAY_URL


def test_a_failure_state_for_this_order_raises_with_its_message():
    ev = _events()
    ev.feed({"status": "Error", "state": "PREPARE_PAYMENT_FAILED",
             "message": {"uz": "Bank javob bermadi", "ru": "..."}, "data": {"orderId": "UO1"}})
    with pytest.raises(PaymentFailed, match="Bank javob bermadi"):
        asyncio.run(ev.wait_for("UO1", "PREPARE_PAYMENT_SUCCEEDED",
                                fail=("PREPARE_PAYMENT_FAILED",)))


def test_silence_times_out():
    with pytest.raises(PaymentFailed):
        asyncio.run(_events().wait_for("UO1", "SELECT_PAYMENT_SUCCEEDED", timeout=0.1))


# ---- the whole hand-over --------------------------------------------------------

def test_webview_pay_url_runs_the_sites_steps():
    client = RailwayUserClient.__new__(RailwayUserClient)
    ev = _events()
    posts: list[tuple[str, dict]] = []

    async def fake_post(url, payload, **_):
        posts.append((url, payload))
        if url.endswith("/payment/select-payment-type"):
            ev.feed(_frame("SELECT_PAYMENT_SUCCEEDED", paymentType="HamkorbankWebView",
                           paymentSystemId="UX31", totalCost=45500000))
            return {"data": {"paymentId": "UO1_PAYMENT"}}
        if url.endswith("/hamkorbank-web-view/prepare-payment"):
            ev.feed(_frame("PREPARE_PAYMENT_SUCCEEDED", payUrl=PAY_URL))
            return {"data": {"hamkorWebViewId": "UX31"}, "error": None}
        raise AssertionError(url)

    client._post = fake_post  # type: ignore[method-assign]
    web = asyncio.run(client.webview_pay_url("UO1", "UO1_PAYMENT", ev))
    assert (web.pay_url, web.payment_system_id, web.amount_uzs) == (PAY_URL, "UX31", 455000)
    assert posts[0][1] == {"id": "UO1", "paymentId": "UO1_PAYMENT",
                           "type": "HamkorbankWebView", "withLoyaltyProgram": None}
    prepare = posts[1][1]
    assert prepare["id"] == "UX31"
    assert prepare["successUrl"].startswith("https://eticket.uzrailpass.uz/")
    assert prepare["failedUrl"].endswith("/pages/cancel-order/UO1")


def test_a_link_that_is_not_https_is_refused():
    client = RailwayUserClient.__new__(RailwayUserClient)
    ev = _events()

    async def fake_post(url, payload, **_):
        if "select-payment-type" in url:
            ev.feed(_frame("SELECT_PAYMENT_SUCCEEDED", paymentSystemId="UX31"))
        else:
            ev.feed(_frame("PREPARE_PAYMENT_SUCCEEDED", payUrl="javascript:alert(1)"))
        return {}

    client._post = fake_post  # type: ignore[method-assign]
    with pytest.raises(PaymentFailed):
        asyncio.run(client.webview_pay_url("UO1", "UO1_PAYMENT", ev))


# ---- choosing it ----------------------------------------------------------------

def _groups(*national):
    return [PaymentTypeGroup("FOREIGN_CURRENCY", "OPTIONAL", ["OctoBankFC", "StripeIntegration"]),
            PaymentTypeGroup("NATIONAL_CURRENCY", "PRIORITIZED", list(national))]


def test_webview_when_it_is_all_eticket_offers():
    assert _pick_payment_type(_groups("HamkorbankWebView"), None) == "HamkorbankWebView"


def test_a_gateway_the_bot_pays_itself_still_wins():
    assert _pick_payment_type(_groups("HamkorbankWebView", "Payme"), None) == "Payme"
    assert _pick_payment_type(_groups("HamkorbankWebView", "HamkorbankHold"), "payme") \
        == "HamkorbankHold"


def test_foreign_gateways_never_count():
    assert _pick_payment_type(_groups(), None) is None
