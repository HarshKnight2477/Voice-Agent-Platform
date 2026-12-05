"""Choose the LLMProvider from settings (LLM_PROVIDER). Callers never import a vendor class."""

from __future__ import annotations

import importlib

from voice_platform.runtime.llm import LLMProvider
from voice_platform.shared.config import Settings


class LLMConfigurationError(RuntimeError):
    pass


def build_llm_provider(settings: Settings) -> LLMProvider:
    if settings.llm_provider == "ollama":
        from voice_platform.providers.llm.ollama_provider import OllamaLLMProvider

        return OllamaLLMProvider(settings)
    if settings.llm_provider == "anthropic":
        if not settings.anthropic_api_key:
            raise LLMConfigurationError("LLM_PROVIDER=anthropic needs ANTHROPIC_API_KEY")
        from voice_platform.providers.llm.anthropic_provider import AnthropicLLMProvider

        return AnthropicLLMProvider(settings)
    raise LLMConfigurationError(f"unknown LLM_PROVIDER: {settings.llm_provider}")


_PROVIDER_MODULES = {
    "ollama": "voice_platform.providers.llm.ollama_provider",
    "anthropic": "voice_platform.providers.llm.anthropic_provider",
}


def preload_llm_provider(settings: Settings) -> None:
    """Import the chosen provider and its SDK now, during worker warm-up.

    The SDK import takes over a second and blocks the event loop; done lazily it lands in the
    caller's first turn of each new call process.
    """
    module = _PROVIDER_MODULES.get(settings.llm_provider)
    if module is not None:
        importlib.import_module(module)
