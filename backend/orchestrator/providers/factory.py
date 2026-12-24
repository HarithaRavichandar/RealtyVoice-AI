"""Factory for configured LLM providers."""

from backend import config as app_config
from backend.config import LLM_PROVIDER
from .base import BaseLLMProvider
from .failover_provider import FailoverLLMProvider
from .gemini_provider import GeminiProvider
from .groq_provider import GroqProvider


class ProviderConfigurationError(RuntimeError):
    """Raised when the configured LLM provider is unsupported."""


def _build_single_provider(name: str) -> BaseLLMProvider:
    norm = (name or "").strip().lower()
    if norm == "gemini":
        return GeminiProvider()
    if norm == "groq":
        return GroqProvider()
    raise ProviderConfigurationError(f"Unsupported LLM provider: {name!r}")


def create_llm_provider() -> BaseLLMProvider:
    """Create the configured primary LLM provider with optional automatic fallback."""
    if LLM_PROVIDER != app_config.LLM_PROVIDER:
        return _build_single_provider(LLM_PROVIDER)
    primary_name = getattr(app_config, "LLM_PRIMARY_PROVIDER", LLM_PROVIDER)
    fallback_name = getattr(app_config, "LLM_FALLBACK_PROVIDER", "groq")
    fallback_enabled = getattr(app_config, "LLM_FALLBACK_ENABLED", True)

    if primary_name == "gemini" and not getattr(app_config, "GEMINI_API_KEY", "").strip():
        # Retain working Groq-only operation when Gemini credentials are unavailable.
        return GroqProvider()

    primary = _build_single_provider(primary_name)
    if not fallback_enabled or not fallback_name or fallback_name == primary_name:
        return primary

    if fallback_name == "groq" and not getattr(app_config, "GROQ_API_KEY", "").strip():
        return primary
    if fallback_name == "gemini" and not getattr(app_config, "GEMINI_API_KEY", "").strip():
        return primary

    fallback = _build_single_provider(fallback_name)
    return FailoverLLMProvider(
        primary=primary,
        fallback=fallback,
        primary_name=primary_name,
        fallback_name=fallback_name,
    )


__all__ = [
    "ProviderConfigurationError",
    "create_llm_provider",
]
