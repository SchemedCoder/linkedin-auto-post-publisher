"""Catalog queue management and GitHub-to-LinkedIn publishing orchestration."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .client import LinkedInClient, PostDraft, PublishResult
from .github_source import fetch_public_repo
from .http import HttpTransport
from .templates import format_catalog_post, format_repo_post


class CatalogError(ValueError):
    """Raised when the post catalog or state file is invalid."""


@dataclass(frozen=True)
class CatalogEntry:
    slug: str
    repo: str
    title: str
    summary: str
    repo_url: str
    highlights: tuple[str, ...] = ()
    hashtags: tuple[str, ...] = ()
    live_url: str | None = None
    visibility: str = "PUBLIC"

    def to_commentary(self) -> str:
        return format_catalog_post(
            title=self.title,
            summary=self.summary,
            repo_url=self.repo_url,
            highlights=self.highlights,
            hashtags=self.hashtags,
            live_url=self.live_url,
        )


def load_catalog(catalog_path: str | Path) -> list[CatalogEntry]:
    path = Path(catalog_path)
    if not path.is_file():
        raise CatalogError(f"Catalog file not found: {path}")
    raw = json.loads(path.read_text(encoding="utf-8"))
    items_raw = raw.get("posts") if isinstance(raw, dict) else raw
    if not isinstance(items_raw, list):
        raise CatalogError("Catalog JSON must contain a list or an object with a 'posts' list.")

    seen_slugs: set[str] = set()
    entries: list[CatalogEntry] = []
    for idx, item in enumerate(items_raw):
        if not isinstance(item, dict):
            raise CatalogError(f"Catalog entry #{idx} must be a JSON object.")
        for required in ("slug", "repo", "title", "summary", "repo_url"):
            if not str(item.get(required, "")).strip():
                raise CatalogError(f"Catalog entry #{idx} is missing required field '{required}'.")
        slug = str(item["slug"]).strip()
        if slug in seen_slugs:
            raise CatalogError(f"Duplicate catalog slug '{slug}'.")
        seen_slugs.add(slug)

        repo_url = str(item["repo_url"]).strip()
        if not repo_url.startswith("https://"):
            raise CatalogError(f"Catalog entry '{slug}' repo_url must start with https://.")

        entry = CatalogEntry(
            slug=slug,
            repo=str(item["repo"]).strip(),
            title=str(item["title"]).strip(),
            summary=str(item["summary"]).strip(),
            repo_url=repo_url,
            highlights=tuple(str(h) for h in item.get("highlights", []) if str(h).strip()),
            hashtags=tuple(str(t) for t in item.get("hashtags", []) if str(t).strip()),
            live_url=(str(item["live_url"]).strip() or None) if item.get("live_url") else None,
            visibility=str(item.get("visibility") or "PUBLIC").strip(),
        )
        # Validate commentary formatting and visibility immediately
        PostDraft(commentary=entry.to_commentary(), visibility=entry.visibility).validate()
        entries.append(entry)
    return entries


def load_state(state_path: str | Path) -> dict[str, Any]:
    path = Path(state_path)
    if not path.is_file():
        return {"published": {}}
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not isinstance(raw.get("published", {}), dict):
        raise CatalogError(f"Invalid state file structure in {path}.")
    return {"published": dict(raw.get("published", {}))}


def save_state(state_path: str | Path, state: dict[str, Any]) -> None:
    path = Path(state_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def publish_next_from_catalog(
    *,
    client: LinkedInClient,
    catalog_path: str | Path,
    state_path: str | Path,
    slug: str | None = None,
    dry_run: bool = False,
) -> tuple[CatalogEntry, PublishResult] | None:
    entries = load_catalog(catalog_path)
    state = load_state(state_path)
    published_map: dict[str, Any] = state["published"]

    selected: CatalogEntry | None = None
    if slug:
        for entry in entries:
            if entry.slug == slug:
                selected = entry
                break
        if selected is None:
            raise CatalogError(f"Catalog slug '{slug}' was not found in {catalog_path}.")
    else:
        for entry in entries:
            if entry.slug not in published_map:
                selected = entry
                break
        if selected is None:
            return None

    draft = PostDraft(commentary=selected.to_commentary(), visibility=selected.visibility)
    result = client.create_post(draft, dry_run=dry_run)
    if not dry_run:
        published_map[selected.slug] = {
            "repo": selected.repo,
            "post_urn": result.post_urn,
            "post_url": result.post_url,
            "published_at": datetime.now(UTC).isoformat(),
        }
        save_state(state_path, state)
    return selected, result


def publish_github_repo(
    *,
    client: LinkedInClient,
    owner: str,
    repo: str,
    note: str | None = None,
    visibility: str = "PUBLIC",
    dry_run: bool = False,
    transport: HttpTransport | None = None,
) -> PublishResult:
    info = fetch_public_repo(
        owner,
        repo,
        github_token=client.config.github_token,
        transport=transport or client.transport,
    )
    commentary = format_repo_post(info, custom_note=note)
    draft = PostDraft(commentary=commentary, visibility=visibility)
    return client.create_post(draft, dry_run=dry_run)
