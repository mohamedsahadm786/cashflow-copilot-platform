"""Build the provider adapters whose API key is configured.

A provider without a key is simply absent: the gateway then skips it within the tier (and
a tier left with none gives `ProviderUnavailable`). Replay mode needs no adapter at all.
"""

from __future__ import annotations

from cashflow.config import Settings
from cashflow.llm.providers import Provider
from cashflow.llm.providers.anthropic import AnthropicProvider
from cashflow.llm.providers.openai import OpenAIProvider
from cashflow.llm.providers.openrouter import OpenRouterProvider


def providers_from_settings(settings: Settings) -> dict[str, Provider]:
    providers: dict[str, Provider] = {}
    if settings.anthropic_api_key is not None:
        providers["anthropic"] = AnthropicProvider(settings.anthropic_api_key.get_secret_value())
    if settings.openai_api_key is not None:
        providers["openai"] = OpenAIProvider(settings.openai_api_key.get_secret_value())
    if settings.openrouter_api_key is not None:
        # ADR-031: used only where models.toml lists it (the `global` tier).
        providers["openrouter"] = OpenRouterProvider(settings.openrouter_api_key.get_secret_value())
    return providers
