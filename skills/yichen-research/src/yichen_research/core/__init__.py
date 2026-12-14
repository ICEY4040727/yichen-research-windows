"""Core abstractions, provider registry, Agent data normalization, and local state."""

from .interface import (
    NormalizedItem,
    ProviderCapabilities,
    QuoteResult,
    ResearchEnvelope,
    ResearchProvider,
)
from .registry import ProviderRegistry, default_registry

__all__ = [
    "NormalizedItem",
    "ProviderCapabilities",
    "QuoteResult",
    "ResearchEnvelope",
    "ResearchProvider",
    "ProviderRegistry",
    "default_registry",
]
