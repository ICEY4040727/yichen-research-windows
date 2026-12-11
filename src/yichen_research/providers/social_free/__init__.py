"""Tier-1 zero-config free social media provider (17 platforms, stdlib-only)."""

from .adapter import SocialFreeProvider
from .catalog import (
    ALL_SOCIAL_PLATFORMS,
    CN_PLATFORMS,
    FUNCTION_CODES,
    GLOBAL_PLATFORMS,
    PLATFORM_FUNCTION_MATRIX,
    detect_platform_from_url,
    normalize_platform,
)

__all__ = [
    "ALL_SOCIAL_PLATFORMS",
    "CN_PLATFORMS",
    "FUNCTION_CODES",
    "GLOBAL_PLATFORMS",
    "PLATFORM_FUNCTION_MATRIX",
    "SocialFreeProvider",
    "detect_platform_from_url",
    "normalize_platform",
]
