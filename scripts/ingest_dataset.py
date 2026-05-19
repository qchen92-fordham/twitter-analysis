#!/usr/bin/env python3
"""
Dataset ingestion script for the Customer Support on Twitter dataset.

Usage:
    python -m scripts.ingest_dataset --csv data/twcs.csv --limit 2000

The CSV is available at:
    https://www.kaggle.com/datasets/thoughtvector/customer-support-on-twitter

This script:
  1. Reads the CSV (streaming, low memory footprint).
  2. Filters to inbound customer tweets only (inbound == True).
  3. Deduplicates by tweet_id.
  4. Inserts conversations into the database in batches.
  5. Enqueues them for Grok analysis via the REST API (optional --enqueue flag).
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pandas as pd
from sqlalchemy import select

# Allow running as `python -m scripts.ingest_dataset` from repo root
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import settings
from app.database import AsyncSessionLocal, init_db
from app.models import Conversation

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
)
logger = logging.getLogger(__name__)

BATCH_DB_SIZE = 500   # rows per DB commit
API_CONCURRENCY = 20  # concurrent POST requests when --enqueue is used


def load_csv(path: str, limit: int) -> pd.DataFrame:
    logger.info("Loading CSV: %s (limit=%d)", path, limit)
    chunks = []
    total = 0
    for chunk in pd.read_csv(path, chunksize=5000, low_memory=False):
        # Keep inbound customer messages only
        if "inbound" in chunk.columns:
            chunk = chunk[chunk["inbound"].astype(str).str.lower().isin(["true", "1"])]
        # Drop rows with no text
        if "text" in chunk.columns:
            chunk = chunk.dropna(subset=["text"])
        chunks.append(chunk)
        total += len(chunk)
        if total >= limit:
            break

    df = pd.concat(chunks, ignore_index=True).head(limit)
    logger.info("Loaded %d inbound tweets", len(df))
    return df


def parse_created_at(val) -> datetime | None:
    if pd.isna(val):
        return None
    try:
        dt = pd.to_datetime(val, utc=True)
        return dt.to_pydatetime()
    except Exception:
        return None


async def ingest_to_db(df: pd.DataFrame) -> list[str]:
    """Insert conversations directly into the database. Returns list of IDs."""
    await init_db()

    ids: list[str] = []
    batch: list[Conversation] = []

    async with AsyncSessionLocal() as session:
        for _, row in df.iterrows():
            ext_id = str(row.get("tweet_id", "")) or None
            text = str(row.get("text", "")).strip()
            if not text:
                continue

            # Skip if already ingested (idempotent re-runs)
            if ext_id:
                exists = await session.scalar(
                    select(Conversation.id).where(Conversation.external_id == ext_id).limit(1)
                )
                if exists:
                    ids.append(exists)
                    continue

            conv = Conversation(
                text=text,
                external_id=ext_id,
                author_id=str(row.get("author_id", "")) or None,
                tweet_created_at=parse_created_at(row.get("created_at")),
                status="pending",
            )
            session.add(conv)
            batch.append(conv)

            if len(batch) >= BATCH_DB_SIZE:
                await session.flush()   # assigns IDs without committing
                ids.extend(c.id for c in batch)
                await session.commit()
                logger.info("Committed %d rows (total so far: %d)", len(batch), len(ids))
                batch = []
                # Re-open session to avoid long transactions
                async with AsyncSessionLocal() as session:
                    pass

        if batch:
            await session.flush()
            ids.extend(c.id for c in batch)
            await session.commit()
            logger.info("Committed final batch of %d rows", len(batch))

    return ids


async def enqueue_via_api(ids_and_texts: list[tuple[str, str]], base_url: str) -> None:
    """POST each conversation to the running API for async Grok analysis."""
    sem = asyncio.Semaphore(API_CONCURRENCY)
    success = 0
    failures = 0

    async def post_one(client: httpx.AsyncClient, conv_id: str, text: str) -> None:
        nonlocal success, failures
        async with sem:
            try:
                resp = await client.post(
                    f"{base_url}/api/v1/conversations",
                    json={"text": text},
                    timeout=10,
                )
                if resp.status_code in (200, 202):
                    success += 1
                else:
                    failures += 1
                    logger.warning("POST failed %s: %s", conv_id, resp.text[:100])
            except Exception as exc:
                failures += 1
                logger.warning("POST error %s: %s", conv_id, exc)

    async with httpx.AsyncClient() as client:
        tasks = [post_one(client, cid, text) for cid, text in ids_and_texts]
        await asyncio.gather(*tasks)

    logger.info("API enqueue: %d succeeded, %d failed", success, failures)


async def main() -> None:
    parser = argparse.ArgumentParser(description="Ingest Customer Support Twitter dataset")
    parser.add_argument("--csv", required=True, help="Path to twcs.csv")
    parser.add_argument("--limit", type=int, default=2000, help="Max rows to ingest (1k–5k)")
    parser.add_argument(
        "--enqueue",
        action="store_true",
        help="Also POST conversations to the running API for Grok analysis",
    )
    parser.add_argument(
        "--api-url",
        default="http://localhost:8000",
        help="Base URL of the running API (used with --enqueue)",
    )
    args = parser.parse_args()

    if not Path(args.csv).exists():
        logger.error("CSV not found: %s", args.csv)
        sys.exit(1)

    df = load_csv(args.csv, args.limit)

    logger.info("Ingesting %d conversations to database …", len(df))
    ids = await ingest_to_db(df)
    logger.info("Done. Ingested %d conversations.", len(ids))

    if args.enqueue:
        # Build (id, text) pairs for already-inserted rows
        text_map: dict[str, str] = {
            str(row.get("tweet_id", "")): str(row.get("text", ""))
            for _, row in df.iterrows()
        }
        pairs = [(cid, df.iloc[i]["text"]) for i, cid in enumerate(ids) if i < len(df)]
        logger.info("Enqueueing %d conversations via API at %s …", len(pairs), args.api_url)
        await enqueue_via_api(pairs, args.api_url)


if __name__ == "__main__":
    asyncio.run(main())
