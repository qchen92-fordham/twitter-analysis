from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import get_db
from app.models import Conversation
from app.processor import enqueue, get_queue
from app.rate_limiter import get_inbound_limiter
from app.schemas import ConversationAccepted, ConversationIn, ErrorResponse, RateLimitResponse

router = APIRouter(prefix="/api/v1/conversations", tags=["conversations"])


@router.post(
    "",
    status_code=202,
    response_model=ConversationAccepted,
    responses={
        400: {"model": ErrorResponse},
        429: {"model": RateLimitResponse},
    },
    summary="Submit a conversation for analysis",
)
async def submit_conversation(
    payload: ConversationIn,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> ConversationAccepted:
    # ── Inbound rate limit ──────────────────────────────────────────────────
    limiter = get_inbound_limiter(rate=settings.inbound_rate_limit)
    allowed = await limiter.acquire()
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail={"error": "rate_limit_exceeded", "retry_after": 5},
            headers={"Retry-After": "5"},
        )

    # ── Queue capacity check ────────────────────────────────────────────────
    q = get_queue()
    if q.qsize() >= settings.queue_max_size:
        raise HTTPException(
            status_code=429,
            detail={"error": "rate_limit_exceeded", "retry_after": 10},
            headers={"Retry-After": "10"},
        )

    # ── Persist to DB ───────────────────────────────────────────────────────
    conversation = Conversation(
        text=payload.text,
        external_id=payload.external_id,
        author_id=payload.author_id,
        tweet_created_at=payload.created_at,
        ingested_at=datetime.now(timezone.utc),
        status="pending",
        extra=payload.extra,
    )
    db.add(conversation)
    await db.commit()
    await db.refresh(conversation)

    # ── Enqueue for async processing ────────────────────────────────────────
    queued = await enqueue(conversation.id)
    if not queued:
        # Queue full after our size check — extremely unlikely but handle it
        raise HTTPException(
            status_code=429,
            detail={"error": "rate_limit_exceeded", "retry_after": 5},
            headers={"Retry-After": "5"},
        )

    return ConversationAccepted(conversation_id=conversation.id)
