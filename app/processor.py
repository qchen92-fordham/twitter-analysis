"""
Background async processor.

Drains the in-memory queue, groups conversations into batches,
calls Grok, then writes insights back to the database.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

from sqlalchemy import update, select

from app.config import settings
from app.database import AsyncSessionLocal
from app.grok_client import grok_client
from app.models import Conversation, Insight

logger = logging.getLogger(__name__)

# Single shared queue consumed by the background worker
_queue: asyncio.Queue[str] = asyncio.Queue(maxsize=settings.queue_max_size)


def get_queue() -> asyncio.Queue[str]:
    return _queue


async def enqueue(conversation_id: str) -> bool:
    """
    Add a conversation_id to the processing queue.
    Returns False if the queue is full (caller should 429).
    """
    try:
        _queue.put_nowait(conversation_id)
        return True
    except asyncio.QueueFull:
        return False


async def _fetch_conversations(ids: list[str]) -> list[dict]:
    """Load conversation rows from DB by id list."""
    async with AsyncSessionLocal() as session:
        result = await session.execute(
            select(Conversation).where(Conversation.id.in_(ids))
        )
        rows = result.scalars().all()
    return [{"id": r.id, "text": r.text} for r in rows]


async def _mark_processing(ids: list[str]) -> None:
    async with AsyncSessionLocal() as session:
        await session.execute(
            update(Conversation)
            .where(Conversation.id.in_(ids))
            .values(status="processing")
        )
        await session.commit()


async def _persist_insights(pairs: list[tuple[str, dict]]) -> None:
    """Write a list of (conversation_id, analysis_dict) to the insights table."""
    async with AsyncSessionLocal() as session:
        for conv_id, analysis in pairs:
            insight = Insight(
                conversation_id=conv_id,
                sentiment_score=analysis["sentiment_score"],
                clusters=analysis["clusters"],
                confidence=analysis["confidence"],
                reasoning=analysis["reasoning"],
                analyzed_at=datetime.now(timezone.utc),
            )
            session.add(insight)
            await session.execute(
                update(Conversation)
                .where(Conversation.id == conv_id)
                .values(status="completed")
            )
        await session.commit()


async def _mark_failed(ids: list[str]) -> None:
    async with AsyncSessionLocal() as session:
        await session.execute(
            update(Conversation)
            .where(Conversation.id.in_(ids))
            .values(status="failed")
        )
        await session.commit()


async def _process_batch(ids: list[str]) -> None:
    """End-to-end processing for a batch of conversation IDs."""
    await _mark_processing(ids)
    conversations = await _fetch_conversations(ids)

    if not conversations:
        return

    try:
        analyses = await grok_client.analyze_batch(conversations)
        pairs = [(c["id"], a) for c, a in zip(conversations, analyses)]
        await _persist_insights(pairs)
        logger.info("Processed batch of %d conversations", len(ids))
    except Exception as exc:
        logger.error("Batch processing failed: %s", exc, exc_info=True)
        await _mark_failed(ids)


async def processor_worker() -> None:
    """
    Long-running background coroutine.
    Accumulates items from the queue into batches of up to `batch_size`,
    then calls Grok once per batch.
    """
    logger.info("Processor worker started (batch_size=%d)", settings.batch_size)
    batch: list[str] = []

    while True:
        try:
            # Block until at least one item arrives
            conv_id = await asyncio.wait_for(_queue.get(), timeout=2.0)
            batch.append(conv_id)
            _queue.task_done()

            # Drain additional items without blocking (fill the batch)
            while len(batch) < settings.batch_size:
                try:
                    extra = _queue.get_nowait()
                    batch.append(extra)
                    _queue.task_done()
                except asyncio.QueueEmpty:
                    break

            await _process_batch(batch)
            batch = []

        except asyncio.TimeoutError:
            # Flush any partial batch accumulated during the timeout window
            if batch:
                await _process_batch(batch)
                batch = []
        except asyncio.CancelledError:
            # Graceful shutdown: flush remaining
            if batch:
                await _process_batch(batch)
            logger.info("Processor worker stopped")
            raise
        except Exception as exc:
            logger.error("Unexpected error in processor worker: %s", exc, exc_info=True)
            batch = []  # discard poisoned batch; items already marked failed
