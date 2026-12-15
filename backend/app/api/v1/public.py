"""Public, unauthenticated numbers: the landing page and the mini-app read them."""

from __future__ import annotations

import asyncpg
from fastapi import APIRouter, Depends, Response

from app.api.deps import db_pool
from app.services import growth_stats

router = APIRouter(prefix="/public", tags=["public"])


@router.get("/stats")
async def public_stats(response: Response, pool: asyncpg.Pool = Depends(db_pool)) -> dict:
    """All-time totals since launch (cached 10 min)."""
    response.headers["Cache-Control"] = "public, max-age=600"
    return await growth_stats.public_totals(pool)
