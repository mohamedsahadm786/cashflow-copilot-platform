"""The gateway without Postgres or Redis, for eval runs (`evals/`), never for the app.

    gateway, usage = offline_gateway(LlmMode.REPLAY, providers={}, budget_usd=Decimal("10"))

Everything that makes a call a gateway call still applies: the catalog, versioned prompts,
validation with one repair, record/replay fixtures, the breakers and the budget. Only the
stores live in memory: one `global`-tier tenant, a spend counter that refuses past
`budget_usd` (the eval's spending cap), and the usage rows kept in a list so the eval can
report what it cost.

`keep_recorded=True` (record mode only) answers from an existing recording when there is
one and calls the provider only for what's missing, like VCR's "new episodes". Without it a
second recording run over shared steps (two models behind the same quarantined extract)
records new extract answers under the same keys and orphans the first run's later calls
(found in 2.4b).
"""

from __future__ import annotations

import datetime as dt
import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

from cashflow.config import REPO_ROOT
from cashflow.db.enums import LlmMode, LlmTask, ResidencyTier
from cashflow.llm.catalog import Catalog, load_catalog
from cashflow.llm.fixtures import FixtureStore
from cashflow.llm.gateway import LlmGateway
from cashflow.llm.prompts import PromptStore
from cashflow.llm.providers import Embedder, Provider
from cashflow.llm.types import (
    AiSchema,
    BudgetExceeded,
    CallContext,
    FixtureMissing,
    GatewayResult,
    PromptRef,
    TenantPolicy,
)
from cashflow.llm.usage import UsageRecord

FIXTURES = REPO_ROOT / "backend" / "tests" / "fixtures" / "llm"


@dataclass
class _Policy:
    budget: Decimal

    async def get(self, tenant_id: uuid.UUID) -> TenantPolicy:
        return TenantPolicy(tenant_id, ResidencyTier.GLOBAL, self.budget)


@dataclass
class _Spend:
    spent: Decimal = Decimal(0)

    async def reserve(
        self, tenant_id: uuid.UUID, day: dt.date, amount: Decimal, budget: Decimal
    ) -> None:
        if self.spent + amount > budget:
            raise BudgetExceeded(tenant_id, self.spent, budget)
        self.spent += amount

    async def settle(
        self, tenant_id: uuid.UUID, day: dt.date, reserved: Decimal, actual: Decimal
    ) -> None:
        self.spent += actual - reserved


@dataclass
class MemoryUsage:
    rows: list[UsageRecord] = field(default_factory=list)

    async def write(self, record: UsageRecord) -> None:
        self.rows.append(record)

    @property
    def cost_usd(self) -> Decimal:
        return sum((r.cost_usd for r in self.rows), Decimal(0))


class _ReplayFirst(LlmGateway):
    """Record mode that keeps every answer already recorded (see the module docstring)."""

    def __init__(self, replay: LlmGateway, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._replay = replay

    async def complete[T: AiSchema](
        self,
        *,
        task: LlmTask,
        tenant_id: uuid.UUID,
        prompt: PromptRef,
        variables: dict[str, Any],
        schema: type[T],
        ctx: CallContext,
    ) -> GatewayResult[T]:
        try:
            return await self._replay.complete(
                task=task,
                tenant_id=tenant_id,
                prompt=prompt,
                variables=variables,
                schema=schema,
                ctx=ctx,
            )
        except FixtureMissing:
            return await super().complete(
                task=task,
                tenant_id=tenant_id,
                prompt=prompt,
                variables=variables,
                schema=schema,
                ctx=ctx,
            )


def offline_gateway(
    mode: LlmMode,
    providers: dict[str, Provider],
    budget_usd: Decimal,
    fixtures_dir: Path = FIXTURES,
    catalog: Catalog | None = None,
    *,
    keep_recorded: bool = False,
    embedder: Embedder | None = None,
) -> tuple[LlmGateway, MemoryUsage]:
    """`catalog` lets an eval swap the model class of a task (2.4b: Haiku on `reason`) or
    the embedding model (3.4: the model comparison); `embedder` embeds for real."""
    usage = MemoryUsage()
    parts: dict[str, Any] = {
        "catalog": catalog or load_catalog(),
        "prompts": PromptStore(),
        "fixtures": FixtureStore(fixtures_dir),
        "policies": _Policy(budget_usd),
        "spend": _Spend(),
        "usage": usage,
    }
    if keep_recorded and mode is LlmMode.RECORD:
        replay = LlmGateway(mode=LlmMode.REPLAY, providers={}, **parts | {"usage": MemoryUsage()})
        return _ReplayFirst(replay, mode=mode, providers=providers, **parts), usage
    return LlmGateway(mode=mode, providers=providers, embedder=embedder, **parts), usage
