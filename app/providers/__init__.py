from app.providers.base import BaseProvider
from app.providers.llm import LLMProvider
from app.providers.mock import MockProvider
from app.providers.models import Finding


def get_provider(provider_type: str = "mock") -> BaseProvider:
    if provider_type == "llm":
        return LLMProvider()
    elif provider_type == "mock":
        return MockProvider()
    else:
        raise ValueError(f"Unknown provider: {provider_type}")


__all__ = ["BaseProvider", "MockProvider", "LLMProvider", "Finding", "get_provider"]
