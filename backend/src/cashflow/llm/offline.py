"""The gateway without Postgres or Redis, for eval runs (`evals/`), never for the app.

    gateway, usage = offline_gateway(LlmMode.REPLAY, providers={}, budget_usd=Decimal("10"))

Everything that makes a call a gateway call still applies: the catalog, versioned prompts,
validation with one repair, record/replay fixtures, the breakers and the budget. Only the
stores live in memory: one `global`-tier tenant, a spend counter that refuses past
`budget_usd` (the eval's spending cap), and the usage rows kept in a list so the eval can
report what it cost.
"""

from __future__ import annotations

import datetime as dt
import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from cashflow.config import REPO_ROOT
from cashflow.db.enums import LlmMode, ResidencyTier
from cashflow.llm.catalog import load_catalog
from cashflow.llm.fixtures import FixtureStore
from cashflow.llm.gateway import LlmGateway
from cashflow.llm.prompts import PromptStore
from cashflow.llm.providers import Provider
from cashflow.llm.types import BudgetExceeded, TenantPolicy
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
) -> tuple[LlmGateway, MemoryUsage]:
    usage = MemoryUsage()
    gateway = LlmGateway(
        mode=mode,
        catalog=load_catalog(),
        prompts=PromptStore(),
        fixtures=FixtureStore(fixtures_dir),
        policies=_Policy(budget_usd),
        spend=_Spend(),
        usage=usage,
        providers=providers,
    )
    return gateway, usage
