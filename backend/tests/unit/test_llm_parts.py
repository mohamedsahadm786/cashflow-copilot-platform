"""The gateway's building blocks: the catalog, prompt files, fixture keys, money units."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from cashflow.db.enums import LlmTask, ResidencyTier
from cashflow.llm.budget import from_micros, spend_key, to_micros
from cashflow.llm.catalog import CatalogError, ModelClass, load_catalog
from cashflow.llm.fixtures import fixture_key
from cashflow.llm.prompts import PromptStore
from cashflow.llm.types import PromptError, PromptRef, Usage

# ---------------------------------------------------------------- catalog


def test_the_shipped_catalog_loads_and_covers_every_task_and_tier() -> None:
    catalog = load_catalog()
    assert set(catalog.tasks) == set(LlmTask) - {LlmTask.EMBED}  # embed: [embedding]
    assert set(catalog.tiers) == set(ResidencyTier)
    for providers in catalog.tiers.values():
        for p in providers:
            for mc in ModelClass:
                assert catalog.model(p, mc).input > 0


def test_uae_tiers_have_no_global_provider() -> None:
    catalog = load_catalog()
    for tier in (ResidencyTier.UAE_MANAGED, ResidencyTier.UAE_SELFHOSTED):
        assert not {"anthropic", "openai", "openrouter"} & set(catalog.providers_for(tier))


def test_openrouter_is_global_only_with_the_anthropic_models_and_anthropic_stays_first() -> None:
    """ADR-031: the default order is unchanged (Anthropic first); OpenRouter serves the same
    two models under its own ids, at the same token prices."""
    catalog = load_catalog()
    assert catalog.providers_for(ResidencyTier.GLOBAL) == ("anthropic", "openai", "openrouter")
    assert catalog.model("openrouter", ModelClass.SMALL).model == "anthropic/claude-haiku-5.5"
    assert catalog.model("openrouter", ModelClass.MID).model == "anthropic/claude-sonnet-5.5"
    for mc in ModelClass:
        direct, routed = catalog.model("anthropic", mc), catalog.model("openrouter", mc)
        assert (routed.input, routed.output) == (direct.input, direct.output)


def test_the_global_primary_reorders_the_global_tier_only() -> None:
    catalog = load_catalog().with_global_primary("openrouter")
    assert catalog.providers_for(ResidencyTier.GLOBAL) == ("openrouter", "anthropic", "openai")
    for tier in (ResidencyTier.UAE_MANAGED, ResidencyTier.UAE_SELFHOSTED):
        assert catalog.providers_for(tier) == load_catalog().providers_for(tier)
    assert load_catalog().with_global_primary("anthropic") == load_catalog()


def test_the_global_primary_can_never_add_a_provider_to_the_tier() -> None:
    with pytest.raises(CatalogError, match=r"not in tiers\.global"):
        load_catalog().with_global_primary("onprem_vllm")


def test_cost_is_exact_to_the_micro_dollar() -> None:
    spec = load_catalog().model("anthropic", ModelClass.SMALL)  # $0.10 in / $0.50 out
    assert spec.cost(Usage(input_tokens=1, output_tokens=1)) == Decimal("0.000001")
    assert spec.cost(Usage(input_tokens=1_000_000)) == Decimal("0.100000")


CATALOG_OK = """
[tiers]
global = ["p"]
uae_managed = []
uae_selfhosted = []
[tasks]
extract = { model_class = "small", max_output_tokens = 10 }
classify = { model_class = "small", max_output_tokens = 10 }
reason = { model_class = "mid", max_output_tokens = 10 }
draft = { model_class = "mid", max_output_tokens = 10 }
[timeouts_s]
small = 30
mid = 60
[effort]
small = "low"
mid = "medium"
[breaker]
consecutive_failures = 5
failure_rate = 0.5
window_s = 30
min_calls = 10
open_s = 60
[providers.p.small]
model = "s"
input = "1"
output = "1"
cache_read = "0"
cache_write = "1"
[providers.p.mid]
model = "m"
input = "1"
output = "1"
cache_read = "0"
cache_write = "1"
[embedding]
provider = "local"
model = "e"
revision = "r1"
dim = 8
max_seq_length = 64
batch_size = 2
[embedding.prompts]
query = "q: "
document = ""
"""


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (('global = ["p"]', 'global = ["q"]'), "no \\[providers"),
        (('global = ["p"]', 'global = ["p", "p"]'), "listed twice"),
        (("uae_managed = []\n", ""), "uae_managed is missing"),
        (("[providers.p.mid]", "[providers.p.big]"), "providers.p.mid is missing"),
        (('input = "1"', 'input = "-1"'), "price must be >= 0"),
        (('input = "1"', 'input = "cheap"'), "not a decimal"),
        (("mid = 60", "mid = 600"), "timeouts_s.mid"),
        (('model_class = "mid"', 'model_class = "huge"'), "model_class"),
        (('mid = "medium"', 'mid = "max"'), "effort.mid"),
        (("consecutive_failures = 5", "consecutive_failures = 0"), "consecutive_failures"),
        (("consecutive_failures = 5", "consecutive_failures = 2.5"), "consecutive_failures"),
        (("failure_rate = 0.5", "failure_rate = 50"), "failure_rate"),
        (("open_s = 60\n", ""), "open_s"),
        # 3.4: only a local embedding model (a hosted one would need a per-tier list)
        (('provider = "local"', 'provider = "openai"'), "embedding.provider"),
        (('revision = "r1"', 'revision = ""'), "embedding.revision"),
        (("dim = 8", "dim = 4096"), "embedding.dim"),
        (('query = "q: "\n', ""), "embedding.prompts"),
    ],
)
def test_a_broken_catalog_stops_the_start(
    tmp_path: Path, change: tuple[str, str], message: str
) -> None:
    path = tmp_path / "models.toml"
    path.write_text(CATALOG_OK.replace(*change, 1), encoding="utf-8")
    with pytest.raises(CatalogError, match=message):
        load_catalog(path)


@pytest.mark.parametrize("tier", ["uae_managed", "uae_selfhosted"])
def test_openrouter_in_a_uae_tier_stops_the_start(tmp_path: Path, tier: str) -> None:
    """ADR-031: OpenRouter routes through the US; listing it for a UAE tier is refused at
    start, so no `uae_*` tenant's text can ever be sent to it."""
    text = CATALOG_OK.replace("providers.p.", "providers.openrouter.").replace(
        'global = ["p"]', 'global = ["openrouter"]'
    )
    path = tmp_path / "models.toml"
    path.write_text(text.replace(f"{tier} = []", f'{tier} = ["openrouter"]'), encoding="utf-8")
    with pytest.raises(CatalogError, match="may only serve the global tier"):
        load_catalog(path)


def test_the_test_catalog_itself_is_valid(tmp_path: Path) -> None:
    path = tmp_path / "models.toml"
    path.write_text(CATALOG_OK, encoding="utf-8")
    assert load_catalog(path).providers_for(ResidencyTier.GLOBAL) == ("p",)


# ---------------------------------------------------------------- prompts
def _store(tmp_path: Path, text: str) -> PromptStore:
    (tmp_path / "p").mkdir()
    (tmp_path / "p" / "v1.md").write_text(text, encoding="utf-8")
    return PromptStore(tmp_path)


GOOD_PROMPT = "<!-- system -->\nFixed.\n<!-- user -->\nLine: $line\nData: $data\n"


def test_values_render_as_canonical_json(tmp_path: Path) -> None:
    store = _store(tmp_path, GOOD_PROMPT)
    out = store.render(PromptRef("p", 1), {"line": "دفعة", "data": {"b": 2, "a": Decimal("1.50")}})
    assert out.system == "Fixed."
    assert out.user == 'Line: دفعة\nData: {"a":"1.50","b":2}'


@pytest.mark.parametrize(
    ("variables", "message"),
    [
        ({"line": "x"}, r"missing variables \['data'\]"),
        ({"line": "x", "data": 1, "extra": 2}, r"unused \['extra'\]"),
        ({"line": "x", "data": object()}, "JSON-serialisable"),
    ],
)
def test_variables_must_match_the_placeholders(
    tmp_path: Path, variables: dict[str, object], message: str
) -> None:
    with pytest.raises(PromptError, match=message):
        _store(tmp_path, GOOD_PROMPT).render(PromptRef("p", 1), variables)


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("<!-- system -->\nHi $name\n<!-- user -->\n$x", "must not use variables"),
        ("<!-- user -->\n$x\n<!-- system -->\nHi", "system part must come first"),
        ("<!-- system -->\nHi\n", "exactly one"),
        ("<!-- system -->\nHi\n<!-- user -->\nCost $5", "invalid placeholder"),
    ],
)
def test_malformed_prompt_files_are_rejected(tmp_path: Path, text: str, message: str) -> None:
    with pytest.raises(PromptError, match=message):
        _store(tmp_path, text).render(PromptRef("p", 1), {"x": 1})


def test_a_missing_or_badly_named_prompt_is_an_error(tmp_path: Path) -> None:
    store = PromptStore(tmp_path)
    with pytest.raises(PromptError, match="not found"):
        store.render(PromptRef("nope", 1), {})
    with pytest.raises(PromptError, match="bad prompt reference"):
        store.render(PromptRef("../etc", 1), {})


# ---------------------------------------------------------------- fixture keys
BASE = {
    "prompt": PromptRef("p", 1),
    "variables": {"a": 1},
    "schema_name": "Verdict",
    "schema_version": 1,
    "model_class": ModelClass.MID,
}


def test_the_fixture_key_is_stable_and_ignores_dict_order() -> None:
    a = fixture_key(**BASE)  # type: ignore[arg-type]
    b = fixture_key(**(BASE | {"variables": {"a": 1}}))  # type: ignore[arg-type]
    assert a.digest == b.digest and len(a.digest) == 64


@pytest.mark.parametrize(
    "change",
    [
        {"prompt": PromptRef("p", 2)},
        {"variables": {"a": 2}},
        {"schema_name": "Other"},
        {"schema_version": 2},
        {"model_class": ModelClass.SMALL},
        {"repair_of": ("bad", "errors", 1)},
    ],
)
def test_every_part_of_the_request_changes_the_fixture_key(change: dict[str, object]) -> None:
    assert fixture_key(**BASE).digest != fixture_key(**(BASE | change)).digest  # type: ignore[arg-type]


# ---------------------------------------------------------------- money units
def test_micro_dollars_round_up_so_a_reservation_never_undercounts() -> None:
    assert to_micros(Decimal("0.0000001")) == 1
    assert to_micros(Decimal("4.20")) == 4_200_000
    assert from_micros(4_200_000) == Decimal("4.2")


def test_spend_keys_are_per_tenant_and_per_day() -> None:
    import datetime as dt
    import uuid

    t = uuid.UUID(int=1)
    assert spend_key(t, dt.date(2026, 11, 18)) == f"t:{t}:llm:spend:2026-11-18"
