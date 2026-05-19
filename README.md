# Twitter Insights Platform

An async backend platform that ingests X (Twitter) conversations, analyses them with **Grok** (xAI), and exposes actionable insights — sentiment scores, topic clusters, trend detection — through a clean REST API.

---

## Table of Contents

1. [Architecture](#architecture)
2. [Features](#features)
3. [Local Setup](#local-setup)
4. [Docker Deployment](#docker-deployment)
5. [API Reference](#api-reference)
6. [Dataset Ingestion](#dataset-ingestion)
7. [Grok Integration Design](#grok-integration-design)
8. [Scaling to Larger Datasets](#scaling-to-larger-datasets)
9. [Troubleshooting](#troubleshooting)

---

## Architecture

```
┌────────────────────────────────────────────────────────────────┐
│                        FastAPI App                             │
│                                                                │
│  POST /api/v1/conversations     GET /api/v1/insights           │
│         │                               │                      │
│  Token-bucket rate limiter       SQLAlchemy async queries      │
│  (100 req/s inbound)                    │                      │
│         │                         ┌────┴────┐                  │
│  asyncio.Queue (10k cap)          │ SQLite  │                  │
│         │                         │   or    │                  │
│  Background Processor Worker      │Postgres │                  │
│  ┌──────────────────────────┐     └────┬────┘                  │
│  │  Drain queue in batches  │          │                       │
│  │  (up to 20 tweets/call)  │──────────┘                      │
│  │  Sliding-window throttle │                                  │
│  │  (10 Grok calls/s max)   │                                  │
│  └──────────┬───────────────┘                                  │
│             │                                                  │
│       xAI Grok API                                             │
│  (tenacity retry + exp backoff)                                │
└────────────────────────────────────────────────────────────────┘
```

**Key design choices:**

| Concern | Decision | Reason |
|---|---|---|
| Runtime | FastAPI + asyncio | Non-blocking I/O for both inbound and Grok calls |
| Database | SQLite (dev) / PostgreSQL (prod) | Zero-config dev, production-grade swap via `DATABASE_URL` |
| Queue | `asyncio.Queue` | Low latency, zero dependencies; swap for Redis/SQS at scale |
| Rate limiting | Token bucket (inbound) + sliding window (Grok) | Handles burst while staying within API limits |
| Grok batching | 20 tweets per API call | Reduces Grok call count ~20× vs. one-by-one |
| Retries | `tenacity` exponential backoff + jitter | Avoids thundering herd on 429/5xx |
| Fallback | Rule-based analyser | Graceful degradation when Grok is unavailable |

---

## Features

- **Sentiment analysis** — score from −1.0 (very negative) to +1.0 (very positive)
- **Topic clustering** — assigns 1–3 labels per tweet from a curated set:
  `product_issues`, `delivery_problems`, `billing_issues`, `technical_support`,
  `account_issues`, `praise`, `general_inquiry`, `urgent_complaint`,
  `feature_request`, `refund_request`, `order_tracking`, `customer_service`
- **Confidence score** — 0.0–1.0, enabling filtering of low-certainty results
- **Async ingestion** — 100 req/s inbound, queue excess, 429 with `Retry-After`
- **Batch Grok calls** — up to 20 tweets per call, throttled to 10 calls/s
- **Time-windowed queries** — filter insights by timestamp, sentiment, confidence
- **Rule-based fallback** — works even without a Grok API key (lower confidence)
- **Health endpoint** — `/health` for liveness probes

---

## Local Setup

### Prerequisites

- Python 3.11+
- xAI API key from [console.x.ai](https://console.x.ai)

```bash
git clone https://github.com/your-org/twitter-analysis.git
cd twitter-analysis

# Create virtual environment
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate

# Install dependencies
pip install -r requirements.txt

# Configure environment
cp .env.example .env
# Edit .env and set GROK_API_KEY=your_key_here

# Run the server
uvicorn app.main:app --reload --port 8000
```

Open [http://localhost:8000/docs](http://localhost:8000/docs) for the interactive API docs.

---

## Docker Deployment

```bash
# Build and start
docker compose up --build -d

# Check logs
docker compose logs -f api

# Stop
docker compose down
```

The container runs within the specified constraints:
- **CPU**: 2 cores
- **Memory**: 1 GB
- **Storage**: SQLite DB in a named volume (`twitter_insights_data`)

### Environment variables (docker-compose)

Set them in a `.env` file at the project root:

```bash
GROK_API_KEY=your_xai_key
GROK_MODEL=grok-3-mini      # or grok-3
```

---

## API Reference

### `POST /api/v1/conversations`

Submit a conversation for async Grok analysis.

**Request body:**
```json
{
  "text": "Still waiting on my order from last week, no updates at all!",
  "external_id": "tweet_123456",
  "author_id": "user_789",
  "created_at": "2025-11-05T21:00:00Z"
}
```

**202 Accepted:**
```json
{
  "status": "accepted",
  "conversation_id": "conv_a1b2c3d4e5f6",
  "message": "Conversation queued for analysis"
}
```

**429 Too Many Requests:**
```json
{
  "error": "rate_limit_exceeded",
  "retry_after": 5
}
```
Response includes `Retry-After: 5` header.

**400 Bad Request:**
```json
{
  "error": "invalid_schema",
  "details": "Missing required field: text"
}
```

---

### `GET /api/v1/insights`

Retrieve completed analysis results for a time window.

**Query parameters:**

| Parameter | Type | Required | Description |
|---|---|---|---|
| `start_time` | ISO8601 | ✓ | Window start |
| `end_time` | ISO8601 | ✓ | Window end |
| `limit` | int | — | Max results (default 100, max 1000) |
| `min_confidence` | float | — | Minimum Grok confidence (0.0–1.0) |
| `sentiment` | string | — | Filter: `positive`, `negative`, `neutral` |

**Example:**
```
GET /api/v1/insights?start_time=2025-11-05T20:00:00Z&end_time=2025-11-05T22:00:00Z&limit=50&sentiment=negative&min_confidence=0.8
```

**200 Response:**
```json
{
  "insights": [
    {
      "conversation_id": "conv_a1b2c3d4e5f6",
      "timestamp": "2025-11-05T21:15:00Z",
      "text": "Still waiting on my order from last week, no updates at all!",
      "grok_analysis": {
        "sentiment_score": -0.72,
        "clusters": ["delivery_problems", "urgent_complaint"],
        "confidence": 0.94,
        "reasoning": "Strong negative tone about delayed delivery with no communication"
      }
    }
  ],
  "metadata": {
    "total_count": 523,
    "returned_count": 50,
    "start_time": "2025-11-05T20:00:00Z",
    "end_time": "2025-11-05T22:00:00Z"
  }
}
```

---

## Dataset Ingestion

Download the [Customer Support on Twitter dataset](https://www.kaggle.com/datasets/thoughtvector/customer-support-on-twitter) and place the CSV at `data/twcs.csv`.

```bash
# Generate 500 synthetic tweets (no Kaggle download needed)
python scripts/generate_sample.py --count 500
# then load them (requires the API to be running):
python scripts/load_dataset.py --file data/sample_tweets.csv --limit 500

# Or with the real Kaggle dataset (place twcs.csv in data/)
python scripts/load_dataset.py --file data/twcs.csv --limit 2000 --workers 16
```

The loader:
- Concurrently POSTs tweets using configurable worker count
- Automatically backs off on 429 responses
- Filters to inbound customer tweets only (ignores agent replies)
- Prints live progress every 200 submissions

---

## Grok Integration Design

### Prompt Engineering

A single system prompt establishes the analysis framework:
- Strict JSON-only output (no prose)
- Exact cluster labels enforced
- Temperature = 0.1 for consistent structured output
- Batch prompting: up to 20 tweets in one `user` message, numbered `[1]`–`[20]`

### Batching Strategy

```
Queue drain → groups of 20 → 1 Grok call → 20 results
             ↑                                      ↓
         asyncio.Queue                     write to DB + mark complete
```

At 10 Grok calls/s × 20 tweets/call = **200 analyses/second** theoretical throughput.

### Error Handling & Retry

| Error | Behaviour |
|---|---|
| 429 Rate Limit | `tenacity` retries with exp. backoff (1s → 2s → 4s) + jitter |
| 5xx Server Error | Same retry policy |
| JSON parse failure | Retry as individual single-tweet calls |
| All retries exhausted | Rule-based fallback (confidence ≈ 0.4) |
| No API key | Rule-based fallback for entire batch |

### Response Validation

Every Grok response is validated through the `GrokAnalysis` Pydantic model:
- `sentiment_score` clamped to [−1.0, 1.0]
- `confidence` clamped to [0.0, 1.0]
- `clusters` must be a list of known labels
- Missing/extra fields cause item-level retry, not batch failure

---

## Scaling to Larger Datasets

| Layer | Current | At Scale |
|---|---|---|
| Queue | asyncio.Queue (in-process) | Redis Streams / AWS SQS |
| Database | SQLite | PostgreSQL with connection pooling (asyncpg) |
| Workers | 1 background task | Multiple worker processes / Celery / K8s Jobs |
| Storage | Local disk | S3 / GCS for raw data; PostgreSQL for processed |
| Rate limiting | In-memory token bucket | Redis-backed (e.g., `fastapi-limiter`) |
| Deployment | Single container | Kubernetes HPA on queue depth |

**To switch to PostgreSQL:**
```bash
# .env
DATABASE_URL=postgresql+asyncpg://user:pass@host:5432/twitter_insights
```

No code changes required — SQLAlchemy abstracts the engine.

---

## Troubleshooting

**App won't start:**
- Ensure `data/` directory exists (created automatically on startup)
- Check that `GROK_API_KEY` is set in `.env`

**All analyses show confidence ≈ 0.4:**
- Grok is unreachable or the API key is missing — rule-based fallback is active
- Check logs: `docker compose logs api | grep WARN`

**429 responses from the API:**
- The inbound rate limiter (100 req/s) is active — add `Retry-After` backoff in your client
- Increase `INBOUND_RATE_LIMIT` in `.env` if needed

**Conversations stuck in `pending` status:**
- The background processor is running and will pick them up within ~2 seconds
- If stuck after 30s, check Grok API connectivity

**ImportError on startup:**
```bash
pip install -r requirements.txt
```
