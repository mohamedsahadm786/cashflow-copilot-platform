"""The model catalog: `models.toml` loaded and checked once at start.

A bad catalog stops the process at start (like a bad setting), not at the first AI call
in production: a tier pointing at an unknown provider, a missing model class, a price that
isn't a positive decimal.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from enum import StrEnum
from pathlib import Path
from typing import Any

from cashflow.db.enums import LlmTask, ResidencyTier
from cashflow.llm.breaker import BreakerSettings
from cashflow.llm.types import Usage

DEFAULT_CATALOG = Path(__file__).with_name("models.toml")
MILLION = Decimal(1_000_000)
MICRO = Decimal("0.000001")  # cost precision: NUMERIC(12, 6) in llm_usage
EFFORT_LEVELS = frozenset({"low", "medium", "high"})  # the levels both providers accept


class ModelClass(StrEnum):
    SMALL = "small"  # extract, classify: cheap and fast
    MID = "mid"  # reason, draft: judgment


@dataclass(frozen=True, slots=True)
class ModelSpec:
    provider: str
    model: str
    # USD per 1M tokens
    input: Decimal
    output: Decimal
    cache_read: Decimal
    cache_write: Decimal

    def cost(self, usage: Usage) -> Decimal:
        total = (
            usage.input_tokens * self.input
            + usage.output_tokens * self.output
            + usage.cache_read_tokens * self.cache_read
            + usage.cache_write_tokens * self.cache_write
        ) / MILLION
        return total.quantize(MICRO, rounding=ROUND_HALF_UP)


@dataclass(frozen=True, slots=True)
class TaskSpec:
    model_class: ModelClass
    max_output_tokens: int


@dataclass(frozen=True, slots=True)
class Catalog:
    tiers: dict[ResidencyTier, tuple[str, ...]]
    tasks: dict[LlmTask, TaskSpec]
    timeouts_s: dict[ModelClass, float]
    effort: dict[ModelClass, str]
    models: dict[tuple[str, ModelClass], ModelSpec]
    breaker: BreakerSettings

    def providers_for(self, tier: ResidencyTier) -> tuple[str, ...]:
        return self.tiers[tier]

    def model(self, provider: str, model_class: ModelClass) -> ModelSpec:
        return self.models[(provider, model_class)]


class CatalogError(ValueError):
    pass


def _price(raw: Any, where: str) -> Decimal:
    try:
        value = Decimal(str(raw))
    except InvalidOperation as exc:
        raise CatalogError(f"{where}: {raw!r} is not a decimal") from exc
    if not value.is_finite() or value < 0:
        raise CatalogError(f"{where}: price must be >= 0")
    return value


def load_catalog(path: Path = DEFAULT_CATALOG) -> Catalog:
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise CatalogError(f"{path}: {exc}") from exc

    models: dict[tuple[str, ModelClass], ModelSpec] = {}
    for provider, classes in raw.get("providers", {}).items():
        for mc in ModelClass:
            entry = classes.get(mc.value)
            where = f"providers.{provider}.{mc.value}"
            if entry is None:
                raise CatalogError(f"{where} is missing (every provider needs both classes)")
            if not isinstance(entry.get("model"), str) or not entry["model"]:
                raise CatalogError(f"{where}.model must be a model id")
            models[(provider, mc)] = ModelSpec(
                provider=provider,
                model=entry["model"],
                **{
                    k: _price(entry.get(k), f"{where}.{k}")
                    for k in ("input", "output", "cache_read", "cache_write")
                },
            )

    known = {p for p, _ in models}
    tiers: dict[ResidencyTier, tuple[str, ...]] = {}
    for tier in ResidencyTier:
        listed = raw.get("tiers", {}).get(tier.value)
        if listed is None:
            raise CatalogError(f"tiers.{tier.value} is missing (use [] for none yet)")
        unknown = [p for p in listed if p not in known]
        if unknown:
            raise CatalogError(f"tiers.{tier.value}: no [providers.*] entry for {unknown}")
        if len(set(listed)) != len(listed):
            raise CatalogError(f"tiers.{tier.value}: a provider is listed twice")
        tiers[tier] = tuple(listed)

    tasks: dict[LlmTask, TaskSpec] = {}
    for task in LlmTask:
        entry = raw.get("tasks", {}).get(task.value)
        if entry is None:
            raise CatalogError(f"tasks.{task.value} is missing")
        max_out = entry.get("max_output_tokens")
        if not isinstance(max_out, int) or max_out <= 0:
            raise CatalogError(f"tasks.{task.value}.max_output_tokens must be > 0")
        try:
            tasks[task] = TaskSpec(ModelClass(entry.get("model_class")), max_out)
        except ValueError as exc:
            raise CatalogError(f"tasks.{task.value}.model_class: {exc}") from exc

    timeouts: dict[ModelClass, float] = {}
    for mc in ModelClass:
        seconds = raw.get("timeouts_s", {}).get(mc.value)
        if not isinstance(seconds, int | float) or not 0 < seconds <= 110:
            # 110 s leaves room inside the 120 s Temporal activity timeout (section 9).
            raise CatalogError(f"timeouts_s.{mc.value} must be in (0, 110]")
        timeouts[mc] = float(seconds)

    effort: dict[ModelClass, str] = {}
    for mc in ModelClass:
        level = raw.get("effort", {}).get(mc.value)
        if level not in EFFORT_LEVELS:
            raise CatalogError(f"effort.{mc.value} must be one of {sorted(EFFORT_LEVELS)}")
        effort[mc] = level

    return Catalog(
        tiers=tiers,
        tasks=tasks,
        timeouts_s=timeouts,
        effort=effort,
        models=models,
        breaker=_breaker(raw.get("breaker", {})),
    )


def _breaker(raw: dict[str, Any]) -> BreakerSettings:
    def number(name: str, low: float, high: float, *, whole: bool) -> Any:
        value = raw.get(name)
        kind = int if whole else int | float
        if isinstance(value, bool) or not isinstance(value, kind) or not low <= value <= high:
            raise CatalogError(f"breaker.{name} must be in [{low}, {high}]")
        return value

    return BreakerSettings(
        consecutive_failures=number("consecutive_failures", 1, 100, whole=True),
        failure_rate=float(number("failure_rate", 0.01, 1, whole=False)),
        window_s=float(number("window_s", 1, 3600, whole=False)),
        min_calls=number("min_calls", 1, 10_000, whole=True),
        open_s=float(number("open_s", 1, 3600, whole=False)),
    )
