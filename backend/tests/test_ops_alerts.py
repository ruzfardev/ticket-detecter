from app.services.ops_alerts import SearchHealth, StallWatch


def test_search_failures_alert_once_then_recover():
    h = SearchHealth(now=0)
    h.fail("403")
    assert h.poll(60) is None                      # too soon
    assert "failing" in h.poll(200)                # past 3 min with no success
    assert h.poll(260) is None                     # no repeat spam
    h.ok(300)
    assert "works again" in h.poll(301)
    assert h.poll(400) is None


def test_a_blip_between_successes_never_alerts():
    h = SearchHealth(now=0)
    h.fail("net")
    h.ok(30)
    assert h.poll(400) is None


def test_long_outage_reminds_every_half_hour():
    h = SearchHealth(now=0)
    h.fail("403")
    assert h.poll(200)
    assert h.poll(1000) is None
    assert "still failing" in h.poll(2100)


def test_stall_alerts_once_and_recovers():
    w = StallWatch()
    assert w.poll(0, 10) is None
    assert "not polled" in w.poll(60, 200)
    assert w.poll(120, 260) is None
    assert "polling routes again" in w.poll(180, 5)
    assert w.poll(240, None) is None
