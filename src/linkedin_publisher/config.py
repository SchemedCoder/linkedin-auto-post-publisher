"""Environment configuration and validation for LinkedIn publishing."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

DEFAULT_API_VERSION = "202611"
DEFAULT_REDIRECT_URI = "http://localhost:8765/callback"
DEFAULT_GITHUB_OWNER = "SchemedCoder"
_VERSION_RE = re.compile(r"^\d{6}$")


class ConfigError(ValueError):
    """Raised when configuration values are missing or invalid."""


def normalize_person_urn(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    if cleaned.startswith("urn:li:person:"):
        return cleaned
    if cleaned.startswith("urn:"):
        raise ConfigError(
            f"Unsupported author URN '{cleaned}'. Expected 'urn:li:person:<id>' or bare member ID."
        )
    return f"urn:li:person:{cleaned}"


def load_dotenv(path: str | Path = ".env") -> dict[str, str]:
    """Load simple KEY=VALUE lines from a .env file without overriding existing env vars."""
    env_path = Path(path)
    loaded: dict[str, str] = {}
    if not env_path.is_file():
        return loaded

    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value
            loaded[key] = value
    return loaded


@dataclass(frozen=True)
class LinkedInConfig:
    access_token: str | None = None
    refresh_token: str | None = None
    client_id: str | None = None
    client_secret: str | None = None
    redirect_uri: str = DEFAULT_REDIRECT_URI
    person_urn: str | None = None
    api_version: str = DEFAULT_API_VERSION
    github_owner: str = DEFAULT_GITHUB_OWNER
    github_token: str | None = None

    def __post_init__(self) -> None:
        if not _VERSION_RE.match(self.api_version):
            raise ConfigError(
                f"LINKEDIN_API_VERSION must be YYYYMM (e.g. '202611'), got '{self.api_version}'."
            )
        normalized_urn = normalize_person_urn(self.person_urn)
        object.__setattr__(self, "person_urn", normalized_urn)

    @classmethod
    def from_env(cls, dotenv_path: str | Path | None = ".env") -> LinkedInConfig:
        if dotenv_path is not None:
            load_dotenv(dotenv_path)

        def _opt(name: str) -> str | None:
            val = os.environ.get(name, "").strip()
            return val or None

        return cls(
            access_token=_opt("LINKEDIN_ACCESS_TOKEN"),
            refresh_token=_opt("LINKEDIN_REFRESH_TOKEN"),
            client_id=_opt("LINKEDIN_CLIENT_ID"),
            client_secret=_opt("LINKEDIN_CLIENT_SECRET"),
            redirect_uri=_opt("LINKEDIN_REDIRECT_URI") or DEFAULT_REDIRECT_URI,
            person_urn=_opt("LINKEDIN_PERSON_URN"),
            api_version=_opt("LINKEDIN_API_VERSION") or DEFAULT_API_VERSION,
            github_owner=_opt("GITHUB_OWNER") or DEFAULT_GITHUB_OWNER,
            github_token=_opt("GITHUB_TOKEN"),
        )

    @property
    def can_refresh(self) -> bool:
        return bool(self.refresh_token and self.client_id and self.client_secret)
