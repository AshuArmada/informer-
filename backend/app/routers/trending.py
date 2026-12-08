from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.poller import get_trending_snapshot
from app.schemas import TrendingResponse

router = APIRouter(prefix="/api/trending", tags=["trending"])


@router.get("", response_model=TrendingResponse)
async def get_trending(db: AsyncSession = Depends(get_db)) -> TrendingResponse:
    return TrendingResponse(**(await get_trending_snapshot(db, force_refresh=False)))


@router.post("/refresh", response_model=TrendingResponse)
async def refresh_trending(db: AsyncSession = Depends(get_db)) -> TrendingResponse:
    return TrendingResponse(**(await get_trending_snapshot(db, force_refresh=True)))
