"""The model catalog: `models.toml` loaded and checked once at start.

A bad catalog stops the process at start (like a bad setting), not at the first AI call
in production: a tier pointing at an unknown provider, a missing model class, a price that
isn't a positive decimal.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, replace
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
# ADR-031: providers that may only ever serve the `global` tier, whatever models.toml says.
# OpenRouter is a US routing layer in front of the model (data passes through it), so a
# `uae_*` tier listing it is a catalog error at start, not a tenant's data leaving the UAE.
GLOBAL_ONLY_PROVIDERS = frozenset({"openrouter"})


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


# 3.4: the providers an embedding model may run on. Only `local` (in the worker process, on
# CPU): it runs wherever the worker runs, so it is inside every residency tier by construction.
# A hosted embedding API would need a per-tier list like the chat providers.
EMBEDDING_PROVIDERS = frozenset({"local"})
EMBEDDING_KINDS = ("query", "document")


@dataclass(frozen=True, slots=True)
class EmbeddingSpec:
    """The one embedding model of a deployment (`[embedding]`, phase 3.4, ADR-025).

    `revision` pins the exact model files (a Hugging Face commit), so the vectors stored in
    `embeddings` and the recordings stay comparable; `prompts` are the model's own query and
    document prefixes (part of the fixture key: change one, re-embed)."""

    provider: str
    model: str
    revision: str
    dim: int
    max_seq_length: int
    batch_size: int
    prompts: dict[str, str]


@dataclass(frozen=True, slots=True)
class Catalog:
    tiers: dict[ResidencyTier, tuple[str, ...]]
    tasks: dict[LlmTask, TaskSpec]
    timeouts_s: dict[ModelClass, float]
    effort: dict[ModelClass, str]
    models: dict[tuple[str, ModelClass], ModelSpec]
    breaker: BreakerSettings
    embedding: EmbeddingSpec

    def providers_for(self, tier: ResidencyTier) -> tuple[str, ...]:
        return self.tiers[tier]

    def model(self, provider: str, model_class: ModelClass) -> ModelSpec:
        return self.models[(provider, model_class)]

    def with_global_primary(self, provider: str) -> Catalog:
        """The same catalog with `provider` moved to the front of the `global` tier (ADR-031,
        `LLM_GLOBAL_PRIMARY`). Only a provider already in that tier can be moved: the setting
        reorders the tier, it can never add a provider to it, nor touch another tier."""
        listed = self.tiers[ResidencyTier.GLOBAL]
        if provider not in listed:
            raise CatalogError(f"LLM_GLOBAL_PRIMARY={provider!r} is not in tiers.global")
        reordered = (provider, *(p for p in listed if p != provider))
        return replace(self, tiers=self.tiers | {ResidencyTier.GLOBAL: reordered})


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
        outside = sorted(set(listed) & GLOBAL_ONLY_PROVIDERS)
        if tier is not ResidencyTier.GLOBAL and outside:
            raise CatalogError(f"tiers.{tier.value}: {outside} may only serve the global tier")
        tiers[tier] = tuple(listed)

    tasks: dict[LlmTask, TaskSpec] = {}
    for task in LlmTask:
        if task is LlmTask.EMBED:
            continue  # no model class: `[embedding]` below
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
        embedding=_embedding(raw.get("embedding", {})),
    )


def _embedding(raw: dict[str, Any]) -> EmbeddingSpec:
    def whole(name: str, low: int, high: int) -> int:
        value = raw.get(name)
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            raise CatalogError(f"embedding.{name} must be a whole number in [{low}, {high}]")
        return value

    provider = raw.get("provider")
    if provider not in EMBEDDING_PROVIDERS:
        raise CatalogError(f"embedding.provider must be one of {sorted(EMBEDDING_PROVIDERS)}")
    for name in ("model", "revision"):
        if not isinstance(raw.get(name), str) or not raw[name]:
            raise CatalogError(f"embedding.{name} must be set")
    prompts = raw.get("prompts", {})
    if not isinstance(prompts, dict) or set(prompts) != set(EMBEDDING_KINDS):
        raise CatalogError(f"embedding.prompts needs exactly {list(EMBEDDING_KINDS)}")
    if not all(isinstance(v, str) for v in prompts.values()):
        raise CatalogError('embedding.prompts values must be strings ("" for none)')
    return EmbeddingSpec(
        provider=provider,
        model=raw["model"],
        revision=raw["revision"],
        # pgvector's HNSW index takes up to 2,000 dimensions.
        dim=whole("dim", 8, 2000),
        max_seq_length=whole("max_seq_length", 16, 8192),
        batch_size=whole("batch_size", 1, 256),
        prompts=dict(prompts),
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
