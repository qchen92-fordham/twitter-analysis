"""
Integration tests for the Twitter Insights Platform API.

Run with:
  pytest tests/ -v

The tests use FastAPI's TestClient in async mode with an in-memory SQLite
database so no external services (Grok, file system DB) are needed.
"""

from __future__ import annotations

import asyncio
import pytest
from datetime import datetime, timezone, timedelta
from httpx import AsyncClient, ASGITransport
from unittest.mock import AsyncMock, patch

from app.main import app
from app.database import init_db, engine, Base
from app.schemas import GrokAnalysis


# ── Fixtures ───────────────────────────────────────────────────────────────────

@pytest.fixture(scope="session")
def event_loop():
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture(autouse=True, scope="session")
async def setup_db():
    """Create tables once for the whole test session."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)


@pytest.fixture
async def client():
    """Async HTTPX client wired to the FastAPI app (no real server needed)."""
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as ac:
        yield ac


MOCK_ANALYSIS = GrokAnalysis(
    sentiment_score=-0.75,
    clusters=["delivery_problems", "urgent_complaint"],
    confidence=0.92,
    reasoning="Strong negative sentiment about delayed delivery",
)


# ── Health check ───────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_health(client: AsyncClient):
    resp = await client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


# ── POST /api/v1/conversations ─────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_submit_conversation_accepted(client: AsyncClient):
    payload = {
        "text": "Still waiting on my order, it's been 2 weeks!",
        "external_id": "tweet_001",
        "author_id": "user_abc",
    }
    resp = await client.post("/api/v1/conversations", json=payload)
    assert resp.status_code == 202
    body = resp.json()
    assert body["status"] == "accepted"
    assert body["conversation_id"].startswith("conv_")
    assert "message" in body


@pytest.mark.asyncio
async def test_submit_missing_text_returns_422(client: AsyncClient):
    resp = await client.post("/api/v1/conversations", json={"author_id": "x"})
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_submit_blank_text_returns_422(client: AsyncClient):
    resp = await client.post("/api/v1/conversations", json={"text": "   "})
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_submit_returns_unique_ids(client: AsyncClient):
    ids = []
    for i in range(5):
        resp = await client.post("/api/v1/conversations", json={"text": f"Tweet number {i}"})
        assert resp.status_code == 202
        ids.append(resp.json()["conversation_id"])
    assert len(set(ids)) == 5, "All conversation IDs should be unique"


# ── GET /api/v1/insights ───────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_get_insights_empty(client: AsyncClient):
    start = "2020-01-01T00:00:00Z"
    end = "2020-01-02T00:00:00Z"
    resp = await client.get(f"/api/v1/insights?start_time={start}&end_time={end}")
    assert resp.status_code == 200
    body = resp.json()
    assert "insights" in body
    assert "metadata" in body
    assert body["metadata"]["total_count"] >= 0


@pytest.mark.asyncio
async def test_get_insights_missing_params(client: AsyncClient):
    resp = await client.get("/api/v1/insights?start_time=2024-01-01T00:00:00Z")
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_get_insights_end_before_start(client: AsyncClient):
    resp = await client.get(
        "/api/v1/insights"
        "?start_time=2024-01-02T00:00:00Z"
        "&end_time=2024-01-01T00:00:00Z"
    )
    assert resp.status_code == 400


@pytest.mark.asyncio
async def test_get_insights_invalid_sentiment(client: AsyncClient):
    resp = await client.get(
        "/api/v1/insights"
        "?start_time=2024-01-01T00:00:00Z"
        "&end_time=2024-01-02T00:00:00Z"
        "&sentiment=unknown"
    )
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_get_insights_limit_bounds(client: AsyncClient):
    resp = await client.get(
        "/api/v1/insights"
        "?start_time=2024-01-01T00:00:00Z"
        "&end_time=2024-01-02T00:00:00Z"
        "&limit=1001"
    )
    assert resp.status_code == 422


# ── Grok client unit tests ─────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_grok_parse_valid_response():
    from app.grok_client import _parse_grok_response
    raw = """[
        {
            "sentiment_score": -0.8,
            "clusters": ["delivery_problems"],
            "confidence": 0.9,
            "reasoning": "Package delay complaint"
        }
    ]"""
    results = _parse_grok_response(raw, expected_count=1)
    assert len(results) == 1
    assert results[0]["sentiment_score"] == -0.8
    assert "delivery_problems" in results[0]["clusters"]


@pytest.mark.asyncio
async def test_grok_parse_strips_markdown():
    from app.grok_client import _parse_grok_response
    raw = """```json
[{"sentiment_score": 0.5, "clusters": ["praise"], "confidence": 0.85, "reasoning": "Positive"}]
```"""
    results = _parse_grok_response(raw, expected_count=1)
    assert results[0]["sentiment_score"] == 0.5


@pytest.mark.asyncio
async def test_grok_parse_wrong_count_raises():
    from app.grok_client import _parse_grok_response
    raw = '[{"sentiment_score": 0.5, "clusters": ["praise"], "confidence": 0.85, "reasoning": "ok"}]'
    with pytest.raises(ValueError, match="Expected 2 results"):
        _parse_grok_response(raw, expected_count=2)


@pytest.mark.asyncio
async def test_fallback_analysis_delivery():
    from app.grok_client import _fallback_analysis
    result = _fallback_analysis("Where is my package? It hasn't delivered yet!")
    assert "delivery_problems" in result["clusters"] or "order_tracking" in result["clusters"]
    assert result["confidence"] < 0.6  # fallback is low-confidence


@pytest.mark.asyncio
async def test_fallback_analysis_praise():
    from app.grok_client import _fallback_analysis
    result = _fallback_analysis("Love your amazing customer service, thanks so much!")
    assert result["sentiment_score"] > 0
    assert "praise" in result["clusters"]


# ── Rate limiter unit tests ────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_token_bucket_allows_within_limit():
    from app.rate_limiter import TokenBucket
    bucket = TokenBucket(rate=10, capacity=10)
    for _ in range(10):
        assert await bucket.acquire() is True


@pytest.mark.asyncio
async def test_token_bucket_rejects_when_empty():
    from app.rate_limiter import TokenBucket
    bucket = TokenBucket(rate=1, capacity=1)
    assert await bucket.acquire() is True
    assert await bucket.acquire() is False  # bucket empty


@pytest.mark.asyncio
async def test_token_bucket_refills_over_time():
    from app.rate_limiter import TokenBucket
    import time
    bucket = TokenBucket(rate=10, capacity=1)
    await bucket.acquire()  # empty it
    assert await bucket.acquire() is False
    # Simulate refill by waiting; in tests we directly manipulate _last_refill
    bucket._last_refill -= 1.0  # pretend 1 second passed
    assert await bucket.acquire() is True
