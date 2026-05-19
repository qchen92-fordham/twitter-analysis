from __future__ import annotations

from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, Query, HTTPException
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.database import get_db
from app.models import Conversation, Insight
from app.schemas import GrokAnalysis, InsightOut, InsightsMetadata, InsightsResponse

router = APIRouter(prefix="/api/v1/insights", tags=["insights"])


@router.get(
    "",
    response_model=InsightsResponse,
    summary="Retrieve analysis results within a time window",
)
async def get_insights(
    start_time: datetime = Query(..., description="ISO8601 start timestamp"),
    end_time: datetime = Query(..., description="ISO8601 end timestamp"),
    limit: int = Query(default=100, ge=1, le=1000),
    min_confidence: Optional[float] = Query(default=None, ge=0.0, le=1.0),
    sentiment: Optional[str] = Query(default=None, pattern="^(positive|negative|neutral)$"),
    db: AsyncSession = Depends(get_db),
) -> InsightsResponse:
    if end_time <= start_time:
        raise HTTPException(status_code=400, detail="end_time must be after start_time")

    # ── Build base query: join Insight → Conversation ────────────────────────
    stmt = (
        select(Insight)
        .join(Conversation, Insight.conversation_id == Conversation.id)
        .where(
            Conversation.ingested_at >= start_time,
            Conversation.ingested_at <= end_time,
        )
        .options(selectinload(Insight.conversation))
    )

    if min_confidence is not None:
        stmt = stmt.where(Insight.confidence >= min_confidence)

    if sentiment == "positive":
        stmt = stmt.where(Insight.sentiment_score > 0.1)
    elif sentiment == "negative":
        stmt = stmt.where(Insight.sentiment_score < -0.1)
    elif sentiment == "neutral":
        stmt = stmt.where(
            Insight.sentiment_score >= -0.1,
            Insight.sentiment_score <= 0.1,
        )

    # ── Count total matching (for metadata) ─────────────────────────────────
    count_stmt = select(func.count()).select_from(stmt.subquery())
    total: int = (await db.execute(count_stmt)).scalar_one()

    # ── Paginated result ────────────────────────────────────────────────────
    stmt = stmt.order_by(Insight.analyzed_at.desc()).limit(limit)
    rows = (await db.execute(stmt)).scalars().all()

    insights_out = [
        InsightOut(
            conversation_id=row.conversation_id,
            timestamp=row.conversation.ingested_at,
            text=row.conversation.text,
            grok_analysis=GrokAnalysis(
                sentiment_score=row.sentiment_score,
                clusters=row.clusters,
                confidence=row.confidence,
                reasoning=row.reasoning,
            ),
        )
        for row in rows
    ]

    return InsightsResponse(
        insights=insights_out,
        metadata=InsightsMetadata(
            total_count=total,
            returned_count=len(insights_out),
            start_time=start_time,
            end_time=end_time,
        ),
    )
