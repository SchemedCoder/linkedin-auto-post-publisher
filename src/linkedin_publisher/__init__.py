"""Official LinkedIn Posts API auto-publisher for GitHub repositories."""

from .client import LinkedInAPIError, LinkedInClient, PostDraft, PublishResult, UserProfile
from .config import ConfigError, LinkedInConfig

__all__ = [
    "ConfigError",
    "LinkedInAPIError",
    "LinkedInClient",
    "LinkedInConfig",
    "PostDraft",
    "PublishResult",
    "UserProfile",
]
