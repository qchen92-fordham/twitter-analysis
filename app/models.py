import uuid
from datetime import datetime, timezone
from typing import Optional
from sqlalchemy import String, Float, DateTime, Text, JSON, ForeignKey, Index
from sqlalchemy.orm import Mapped, mapped_column, relationship
from app.database import Base


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _uuid() -> str:
    return f"conv_{uuid.uuid4().hex[:12]}"


def _insight_uuid() -> str:
    return f"ins_{uuid.uuid4().hex[:12]}"


class Conversation(Base):
    __tablename__ = "conversations"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    external_id: Mapped[Optional[str]] = mapped_column(String, nullable=True, index=True)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    author_id: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    # When the original tweet was created (from dataset)
    tweet_created_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # When we ingested it
    ingested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    # pending | processing | completed | failed
    status: Mapped[str] = mapped_column(String, default="pending")
    extra: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)

    insight: Mapped[Optional["Insight"]] = relationship(
        "Insight", back_populates="conversation", uselist=False, lazy="select"
    )

    __table_args__ = (
        Index("ix_conversations_ingested_at", "ingested_at"),
        Index("ix_conversations_status", "status"),
    )


class Insight(Base):
    __tablename__ = "insights"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_insight_uuid)
    conversation_id: Mapped[str] = mapped_column(
        String, ForeignKey("conversations.id"), nullable=False, unique=True, index=True
    )
    sentiment_score: Mapped[float] = mapped_column(Float, nullable=False)
    clusters: Mapped[list] = mapped_column(JSON, nullable=False)
    confidence: Mapped[float] = mapped_column(Float, nullable=False)
    reasoning: Mapped[str] = mapped_column(Text, nullable=False)
    analyzed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)

    conversation: Mapped["Conversation"] = relationship(
        "Conversation", back_populates="insight"
    )

    __table_args__ = (
        Index("ix_insights_analyzed_at", "analyzed_at"),
        Index("ix_insights_sentiment", "sentiment_score"),
        Index("ix_insights_confidence", "confidence"),
    )
