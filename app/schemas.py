from __future__ import annotations
from datetime import datetime
from typing import Optional, List
from pydantic import BaseModel, Field, field_validator, model_validator


# ── Inbound request ────────────────────────────────────────────────────────────

class ConversationIn(BaseModel):
    """Payload for POST /api/v1/conversations."""
    text: str = Field(..., min_length=1, max_length=4096, description="Tweet / message text")
    external_id: Optional[str] = Field(None, description="Original tweet ID from dataset")
    author_id: Optional[str] = Field(None, description="Author identifier")
    created_at: Optional[datetime] = Field(None, description="Original tweet timestamp (ISO8601)")
    extra: Optional[dict] = Field(None, description="Any additional metadata")

    @field_validator("text")
    @classmethod
    def text_not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("text must not be blank")
        return v.strip()


# ── Acceptance response ────────────────────────────────────────────────────────

class ConversationAccepted(BaseModel):
    status: str = "accepted"
    conversation_id: str
    message: str = "Conversation queued for analysis"


# ── Error responses ────────────────────────────────────────────────────────────

class ErrorResponse(BaseModel):
    error: str
    details: Optional[str] = None


class RateLimitResponse(BaseModel):
    error: str = "rate_limit_exceeded"
    retry_after: int = 5


# ── Analysis / insight structures ─────────────────────────────────────────────

class GrokAnalysis(BaseModel):
    sentiment_score: float = Field(..., ge=-1.0, le=1.0)
    clusters: List[str]
    confidence: float = Field(..., ge=0.0, le=1.0)
    reasoning: str

    @field_validator("sentiment_score", "confidence")
    @classmethod
    def round_floats(cls, v: float) -> float:
        return round(v, 4)


class InsightOut(BaseModel):
    conversation_id: str
    timestamp: datetime
    text: str
    grok_analysis: GrokAnalysis

    model_config = {"from_attributes": True}


class InsightsMetadata(BaseModel):
    total_count: int
    returned_count: int
    start_time: datetime
    end_time: datetime


class InsightsResponse(BaseModel):
    insights: List[InsightOut]
    metadata: InsightsMetadata


# ── Query parameters ───────────────────────────────────────────────────────────

class InsightsQuery(BaseModel):
    start_time: datetime
    end_time: datetime
    limit: int = Field(default=100, ge=1, le=1000)
    min_confidence: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    sentiment: Optional[str] = Field(default=None, pattern="^(positive|negative|neutral)$")

    @model_validator(mode="after")
    def end_after_start(self) -> "InsightsQuery":
        if self.end_time <= self.start_time:
            raise ValueError("end_time must be after start_time")
        return self
