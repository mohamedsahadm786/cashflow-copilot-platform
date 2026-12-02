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
from cashflow.db.enums import LlmMode, ResidencyTier
from cashflow.llm.catalog import Catalog, load_catalog
from cashflow.llm.fixtures import FixtureStore
from cashflow.llm.gateway import LlmGateway, ReplayFirstGateway
from cashflow.llm.prompts import PromptStore
from cashflow.llm.providers import Embedder, Provider
from cashflow.llm.types import (
    BudgetExceeded,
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


def offline_gateway(
    mode: LlmMode,
    providers: dict[str, Provider],
    budget_usd: Decimal,
    fixtures_dir: Path = FIXTURES,
    catalog: Catalog | None = None,
    *,
    keep_recorded: bool = False,
    embedder: Embedder | None = None,
    prompts: PromptStore | None = None,
    fixtures: FixtureStore | None = None,
    global_primary: str | None = None,
) -> tuple[LlmGateway, MemoryUsage]:
    """`catalog` lets an eval swap the model class of a task (2.4b: Haiku on `reason`) or
    the embedding model (3.4: the model comparison); `embedder` embeds for real.
    `prompts` and `fixtures` (3.8, the red team) swap the stores: a prompt store that plants
    a canary in each system part, and a fixture store that keeps those recordings apart
    (a key covers the prompt's name and version, not its words) and sees every answer.
    `global_primary` (ADR-031): the `global` tier's first provider, as `LLM_GLOBAL_PRIMARY`
    sets it for the app (`settings.llm_global_primary`); None keeps the catalog's order."""
    usage = MemoryUsage()
    chosen = catalog or load_catalog()
    if global_primary is not None:
        chosen = chosen.with_global_primary(global_primary)
    parts: dict[str, Any] = {
        "catalog": chosen,
        "prompts": prompts or PromptStore(),
        "fixtures": fixtures or FixtureStore(fixtures_dir),
        "policies": _Policy(budget_usd),
        "spend": _Spend(),
        "usage": usage,
    }
    if keep_recorded and mode is LlmMode.RECORD:
        replay = LlmGateway(mode=LlmMode.REPLAY, providers={}, **parts | {"usage": MemoryUsage()})
        return (
            ReplayFirstGateway(replay, mode=mode, providers=providers, embedder=embedder, **parts),
            usage,
        )
    return LlmGateway(mode=mode, providers=providers, embedder=embedder, **parts), usage
