"""
Grok API client with:
- Batch analysis (up to N tweets per call to minimise API round-trips)
- Exponential backoff with jitter on 429 / 5xx errors
- Strict JSON response validation
- Per-item fallback when a batch partially fails
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import re
import time
from typing import Any

from openai import AsyncOpenAI, RateLimitError, APIStatusError, APIConnectionError
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential_jitter,
    before_sleep_log,
)

from app.config import settings
from app.schemas import GrokAnalysis

logger = logging.getLogger(__name__)

# Ordered list of valid cluster labels Grok must choose from
CLUSTER_LABELS = [
    "product_issues",
    "delivery_problems",
    "billing_issues",
    "technical_support",
    "account_issues",
    "praise",
    "general_inquiry",
    "urgent_complaint",
    "feature_request",
    "refund_request",
    "order_tracking",
    "customer_service",
]

SYSTEM_PROMPT = """You are a senior customer-support analyst specialising in social-media triage.
Analyse each tweet and return a JSON array — one object per tweet, in the same order.

Each object MUST have exactly these fields:
  "sentiment_score": float in [-1.0, 1.0]  (−1 = very negative, 0 = neutral, +1 = very positive)
  "clusters":        string array, 1-3 items chosen from the allowed labels below
  "confidence":      float in [0.0, 1.0]   (how certain you are of this analysis)
  "reasoning":       string, max 30 words, explaining key signals

Allowed cluster labels (use exact strings):
product_issues, delivery_problems, billing_issues, technical_support, account_issues,
praise, general_inquiry, urgent_complaint, feature_request, refund_request,
order_tracking, customer_service

Rules:
- Output ONLY the JSON array. No markdown, no explanation outside the array.
- Ensure the array length equals the number of input tweets.
- Be precise: a rant about a late delivery is "delivery_problems" + "urgent_complaint", not generic "product_issues".
- A CSAT score above 0.5 means positive; below −0.3 means negative; otherwise neutral-ish.
"""


def _make_user_prompt(tweets: list[dict]) -> str:
    lines = [f"Analyse these {len(tweets)} tweets:\n"]
    for i, t in enumerate(tweets, 1):
        lines.append(f"[{i}] {t['text']}")
    return "\n".join(lines)


def _parse_grok_response(raw: str, expected_count: int) -> list[dict]:
    """Extract and validate the JSON array from Grok's response text."""
    # Strip markdown code fences if present
    raw = re.sub(r"```(?:json)?|```", "", raw).strip()

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        # Try to salvage by finding the first [ ... ] block
        match = re.search(r"\[.*\]", raw, re.DOTALL)
        if not match:
            raise ValueError(f"No JSON array found in response: {raw[:200]}") from exc
        data = json.loads(match.group())

    if not isinstance(data, list):
        raise ValueError(f"Expected JSON array, got {type(data).__name__}")

    if len(data) != expected_count:
        raise ValueError(
            f"Expected {expected_count} results, got {len(data)}"
        )

    validated: list[dict] = []
    for i, item in enumerate(data):
        try:
            analysis = GrokAnalysis(**item)
            validated.append(analysis.model_dump())
        except Exception as exc:
            raise ValueError(f"Item {i} failed validation: {exc}") from exc

    return validated


def _fallback_analysis(text: str) -> dict:
    """Rule-based fallback when Grok is unavailable for a specific item."""
    text_lower = text.lower()
    negative_words = {"angry", "hate", "terrible", "awful", "broken", "never", "worst", "useless", "scam"}
    positive_words = {"love", "great", "amazing", "excellent", "thanks", "perfect", "awesome", "wonderful"}
    negative_score = sum(1 for w in negative_words if w in text_lower)
    positive_score = sum(1 for w in positive_words if w in text_lower)
    if negative_score > positive_score:
        sentiment = -0.5
    elif positive_score > negative_score:
        sentiment = 0.5
    else:
        sentiment = 0.0

    clusters = ["general_inquiry"]
    if any(w in text_lower for w in ("deliver", "ship", "package", "arrive", "track")):
        clusters = ["delivery_problems", "order_tracking"]
    elif any(w in text_lower for w in ("charge", "bill", "refund", "payment", "money")):
        clusters = ["billing_issues", "refund_request"]
    elif any(w in text_lower for w in ("account", "login", "password", "access")):
        clusters = ["account_issues"]
    elif any(w in text_lower for w in ("bug", "crash", "error", "not working", "broken")):
        clusters = ["technical_support", "product_issues"]
    elif any(w in text_lower for w in ("love", "great", "thanks", "amazing")):
        clusters = ["praise"]

    return GrokAnalysis(
        sentiment_score=sentiment,
        clusters=clusters,
        confidence=0.40,
        reasoning="Rule-based fallback; Grok unavailable",
    ).model_dump()


class GrokClient:
    """Async Grok API client with rate-limiting and retry logic."""

    def __init__(self) -> None:
        self._client = AsyncOpenAI(
            api_key=settings.grok_api_key or "placeholder",
            base_url=settings.grok_base_url,
        )
        # Sliding-window semaphore: max N concurrent Grok calls per second
        self._semaphore = asyncio.Semaphore(settings.grok_rate_limit)
        self._call_times: list[float] = []
        self._lock = asyncio.Lock()

    async def _throttle(self) -> None:
        """Ensure we stay within grok_rate_limit calls/second."""
        async with self._lock:
            now = time.monotonic()
            # Remove timestamps older than 1 second
            self._call_times = [t for t in self._call_times if now - t < 1.0]
            if len(self._call_times) >= settings.grok_rate_limit:
                # Wait until the oldest call rolls off the 1-second window
                sleep_for = 1.0 - (now - self._call_times[0]) + 0.01
                if sleep_for > 0:
                    await asyncio.sleep(sleep_for)
                self._call_times = [t for t in self._call_times if time.monotonic() - t < 1.0]
            self._call_times.append(time.monotonic())

    @retry(
        retry=retry_if_exception_type((RateLimitError, APIStatusError, APIConnectionError)),
        stop=stop_after_attempt(settings.max_retries + 1),
        wait=wait_exponential_jitter(
            initial=settings.retry_base_delay,
            max=30,
            jitter=1,
        ),
        before_sleep=before_sleep_log(logger, logging.WARNING),
        reraise=True,
    )
    async def _call_grok(self, messages: list[dict]) -> str:
        """Single Grok API call, retried on transient errors."""
        await self._throttle()
        response = await self._client.chat.completions.create(
            model=settings.grok_model,
            messages=messages,
            temperature=0.1,      # low temperature → consistent structured output
            max_tokens=2048,
            response_format={"type": "json_object"} if len(messages) <= 2 else None,
        )
        return response.choices[0].message.content or ""

    async def analyze_batch(self, conversations: list[dict]) -> list[dict]:
        """
        Analyse a batch of conversations in one Grok call.
        Falls back to per-item rule-based analysis on total failure.
        Returns a list of dicts matching GrokAnalysis schema, same order as input.
        """
        if not conversations:
            return []

        if not settings.grok_api_key:
            logger.warning("GROK_API_KEY not set — using rule-based fallback for all items")
            return [_fallback_analysis(c["text"]) for c in conversations]

        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": _make_user_prompt(conversations)},
        ]

        try:
            raw = await self._call_grok(messages)
            results = _parse_grok_response(raw, len(conversations))
            logger.info("Grok analysed batch of %d conversations", len(conversations))
            return results
        except (RateLimitError, APIStatusError, APIConnectionError) as exc:
            logger.error("Grok API error after retries: %s — using fallback", exc)
            return [_fallback_analysis(c["text"]) for c in conversations]
        except ValueError as exc:
            logger.error("Grok response parse error: %s — retrying individually", exc)
            return await self._analyze_individually(conversations)

    async def _analyze_individually(self, conversations: list[dict]) -> list[dict]:
        """Fallback: analyse each tweet in isolation when batch parsing fails."""
        results = []
        for conv in conversations:
            try:
                batch_result = await self.analyze_batch([conv])
                results.append(batch_result[0])
            except Exception as exc:
                logger.warning("Individual analysis failed for conv %s: %s", conv.get("id"), exc)
                results.append(_fallback_analysis(conv["text"]))
        return results


# Module-level singleton
grok_client = GrokClient()
