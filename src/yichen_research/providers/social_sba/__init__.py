"""Social media research provider backed by SocialBatchAPI."""

from .adapter import SocialBatchProvider
from .client import SocialBatchClient, SocialBatchError

__all__ = ["SocialBatchClient", "SocialBatchError", "SocialBatchProvider"]
