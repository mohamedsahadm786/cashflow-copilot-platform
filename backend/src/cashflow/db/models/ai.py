"""What every LLM call cost, one row per gateway call (docs/BLUEPRINT.md sections 5.7 and 13).

Written by `cashflow.llm.usage` after each call, whatever the outcome. It is the truth for
spend: the Redis counter (`t:{t}:llm:spend:{date}`) is a fast copy for the budget check,
and is rebuilt from this table when Redis is down. A repaired answer is one row with the
tokens of both attempts, because the caller made one request.

Prompt text and answers are **not** stored here: the row is safe to show on a cost
dashboard, and quarantined email text never lands in it.
"""

from __future__ import annotations

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Index,
    Integer,
    SmallInteger,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from cashflow.db.base import Base, CreatedAt, TenantFk, UsdCost, UuidPk, db_enum
from cashflow.db.enums import LlmCallStatus, LlmMode, LlmTask, ResidencyTier


class LlmUsage(UuidPk, TenantFk, CreatedAt, Base):
    __tablename__ = "llm_usage"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        # "What did this tenant spend today?" (the budget fallback and the cost report).
        Index("ix_llm_usage_tenant_id_created_at", "tenant_id", "created_at"),
        CheckConstraint(
            "input_tokens >= 0 AND output_tokens >= 0 AND cached_tokens >= 0"
            " AND cache_write_tokens >= 0",
            name="tokens_not_negative",
        ),
        CheckConstraint("cost_usd >= 0", name="cost_not_negative"),
        CheckConstraint("latency_ms >= 0", name="latency_not_negative"),
        CheckConstraint("prompt_version >= 1", name="prompt_version_positive"),
        # Replayed answers cost nothing: no provider was called.
        CheckConstraint("mode <> 'replay' OR cost_usd = 0", name="replay_is_free"),
    )

    task: Mapped[LlmTask] = mapped_column(db_enum(LlmTask, "llm_task"))
    prompt_name: Mapped[str] = mapped_column(Text)
    prompt_version: Mapped[int] = mapped_column(SmallInteger)
    tier: Mapped[ResidencyTier] = mapped_column(db_enum(ResidencyTier, "llm_tier"))
    mode: Mapped[LlmMode] = mapped_column(db_enum(LlmMode, "llm_mode"))
    # Empty when the call was refused before a provider was chosen (budget).
    provider: Mapped[str | None] = mapped_column(Text)
    model: Mapped[str | None] = mapped_column(Text)
    input_tokens: Mapped[int] = mapped_column(Integer, server_default="0")
    output_tokens: Mapped[int] = mapped_column(Integer, server_default="0")
    cached_tokens: Mapped[int] = mapped_column(Integer, server_default="0")  # cache reads
    cache_write_tokens: Mapped[int] = mapped_column(Integer, server_default="0")
    cost_usd: Mapped[UsdCost] = mapped_column(server_default="0")
    latency_ms: Mapped[int] = mapped_column(Integer, server_default="0")
    status: Mapped[LlmCallStatus] = mapped_column(db_enum(LlmCallStatus, "llm_call_status"))
    quarantined: Mapped[bool] = mapped_column(Boolean)
    workflow_id: Mapped[str | None] = mapped_column(Text)
    trace_id: Mapped[str | None] = mapped_column(Text)
