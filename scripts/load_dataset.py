#!/usr/bin/env python3
"""
Bulk-load the Kaggle "Customer Support on Twitter" dataset into the platform.

Usage
-----
  python scripts/load_dataset.py --file data/twcs.csv --limit 2000 --workers 8

The script POSTs each tweet to POST /api/v1/conversations concurrently using
httpx.AsyncClient, respects the inbound rate limit (100 req/s), and prints a
progress summary on completion.

Dataset
-------
Download from https://www.kaggle.com/datasets/thoughtvector/customer-support-on-twitter
and place twcs.csv in the data/ directory (or pass --file).
The CSV has columns: tweet_id, author_id, inbound, created_at, text, response_tweet_id, in_response_to_tweet_id
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from pathlib import Path

import httpx
import pandas as pd

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)

BASE_URL = "http://localhost:8000"
ENDPOINT = f"{BASE_URL}/api/v1/conversations"


def load_csv(path: Path, limit: int) -> list[dict]:
    """Read and normalise the Kaggle dataset CSV."""
    df = pd.read_csv(path, dtype=str)

    # Keep only inbound tweets (customer messages, not support agent replies)
    if "inbound" in df.columns:
        df = df[df["inbound"].str.strip().str.lower() == "true"]

    # Drop rows missing text
    df = df[df["text"].notna() & (df["text"].str.strip() != "")]

    # Apply limit
    df = df.head(limit)

    records = []
    for _, row in df.iterrows():
        records.append({
            "text": str(row.get("text", "")).strip(),
            "external_id": str(row.get("tweet_id", "")) or None,
            "author_id": str(row.get("author_id", "")) or None,
            "created_at": str(row.get("created_at", "")) or None,
        })
    return records


async def post_conversation(
    client: httpx.AsyncClient,
    record: dict,
    semaphore: asyncio.Semaphore,
) -> tuple[bool, str]:
    """POST a single conversation; returns (success, conversation_id|error)."""
    async with semaphore:
        payload = {k: v for k, v in record.items() if v}  # drop None values
        for attempt in range(4):
            try:
                resp = await client.post(ENDPOINT, json=payload, timeout=15.0)
                if resp.status_code == 202:
                    return True, resp.json().get("conversation_id", "")
                if resp.status_code == 429:
                    retry_after = int(resp.headers.get("Retry-After", "5"))
                    await asyncio.sleep(retry_after)
                    continue
                logger.warning("Unexpected %d for tweet %s", resp.status_code, record.get("external_id"))
                return False, f"HTTP {resp.status_code}"
            except httpx.RequestError as exc:
                if attempt < 3:
                    await asyncio.sleep(2 ** attempt)
                else:
                    return False, str(exc)
    return False, "max retries exceeded"


async def run(file: Path, limit: int, workers: int) -> None:
    logger.info("Loading dataset from %s (limit=%d)", file, limit)
    records = load_csv(file, limit)
    logger.info("Loaded %d inbound tweets", len(records))

    semaphore = asyncio.Semaphore(workers)
    ok = failed = 0

    async with httpx.AsyncClient() as client:
        # Check server is up
        try:
            health = await client.get(f"{BASE_URL}/health", timeout=5.0)
            health.raise_for_status()
        except Exception as exc:
            logger.error("Server not reachable at %s: %s", BASE_URL, exc)
            sys.exit(1)

        tasks = [post_conversation(client, r, semaphore) for r in records]

        chunk_size = 200
        for i in range(0, len(tasks), chunk_size):
            chunk = tasks[i : i + chunk_size]
            results = await asyncio.gather(*chunk, return_exceptions=True)
            for res in results:
                if isinstance(res, Exception):
                    failed += 1
                elif res[0]:
                    ok += 1
                else:
                    failed += 1
            logger.info("Progress: %d/%d submitted (%d failed)", ok + failed, len(records), failed)

    logger.info("Done — accepted: %d, failed: %d", ok, failed)


def main() -> None:
    parser = argparse.ArgumentParser(description="Bulk-load Twitter dataset into the insights platform")
    parser.add_argument("--file", type=Path, default=Path("data/twcs.csv"), help="Path to twcs.csv")
    parser.add_argument("--limit", type=int, default=2000, help="Max tweets to submit (default 2000)")
    parser.add_argument("--workers", type=int, default=8, help="Concurrent HTTP workers (default 8)")
    args = parser.parse_args()

    if not args.file.exists():
        logger.error(
            "Dataset file not found: %s\n"
            "Download from https://www.kaggle.com/datasets/thoughtvector/customer-support-on-twitter\n"
            "and place twcs.csv in the data/ directory.",
            args.file,
        )
        sys.exit(1)

    asyncio.run(run(args.file, args.limit, args.workers))


if __name__ == "__main__":
    main()
