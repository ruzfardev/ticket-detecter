import asyncio

import pytest

from app.worker import cycle


@pytest.mark.asyncio
async def test_routes_are_polled_side_by_side_but_capped(monkeypatch):
    running = peak = 0

    async def fake_process(pool, g):
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0.02)
        running -= 1

    async def noop(*a, **k):
        return None

    async def due(pool):
        return [{"id": i, "has_premium": True} for i in range(10)]

    monkeypatch.setattr(cycle, "get_pool", lambda: None)
    monkeypatch.setattr(cycle, "_maybe_refresh_groups", noop)
    monkeypatch.setattr(cycle, "_due_groups", due)
    monkeypatch.setattr(cycle, "_process_group", fake_process)
    monkeypatch.setattr(cycle.settings, "watcher_group_concurrency", 4)

    await cycle.run_cycle()
    assert 1 < peak <= 4
