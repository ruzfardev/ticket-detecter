"""A login that eticket refuses for lack of a captcha is not retried for hours."""
import httpx
import pytest

from app.railway import _auth_common as ac


class _Client:
    """Stands in for eticket_client(): csrf -> line-runner -> login."""

    calls: list[str] = []

    def __init__(self, *a, **k):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return None

    async def get(self, url, headers=None):
        _Client.calls.append(url)
        req = httpx.Request("GET", url)
        if url.endswith("csrf-token"):
            return httpx.Response(200, headers={"set-cookie": "XSRF-TOKEN=x; Path=/"}, request=req)
        return httpx.Response(204, request=req)

    async def post(self, url, json=None, headers=None):
        _Client.calls.append(url)
        return httpx.Response(400, json={"message": "reCaptcha token is missing"},
                              request=httpx.Request("POST", url))


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setattr(ac, "eticket_client", _Client)
    monkeypatch.setattr(ac, "_captcha_pause_until", 0.0)
    _Client.calls = []


async def test_a_captcha_refusal_pauses_all_logins_without_blaming_the_password():
    with pytest.raises(ac.LoginCaptchaRequired):
        await ac.login_flow("u", "p")
    tried = len(_Client.calls)
    assert tried == 3
    with pytest.raises(ac.LoginCaptchaRequired, match="not retrying"):
        await ac.login_flow("someone-else", "p2")
    assert len(_Client.calls) == tried                     # no traffic at all
    assert not isinstance(ac.LoginCaptchaRequired("x"), RuntimeError)


async def test_logins_resume_after_the_pause(monkeypatch):
    with pytest.raises(ac.LoginCaptchaRequired):
        await ac.login_flow("u", "p")
    monkeypatch.setattr(ac, "_captcha_pause_until", 0.0)  # 6 h later
    with pytest.raises(ac.LoginCaptchaRequired, match="needs a captcha:"):
        await ac.login_flow("u", "p")
    assert len(_Client.calls) == 6
