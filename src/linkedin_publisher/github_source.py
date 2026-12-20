"""Public GitHub repository metadata and README summary fetcher."""

from __future__ import annotations

import base64
import re
from dataclasses import dataclass

from .http import HttpTransport, UrllibTransport

GITHUB_API_BASE = "https://api.github.com"
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_HTML_TAG_RE = re.compile(r"<[^>]+>")


class GitHubRepoError(RuntimeError):
    """Raised when a GitHub repository cannot be fetched or is private."""


@dataclass(frozen=True)
class RepoInfo:
    owner: str
    name: str
    html_url: str
    description: str
    language: str | None
    topics: tuple[str, ...]
    homepage: str | None
    stars: int
    default_branch: str
    highlights: tuple[str, ...]


def _extract_readme_highlights(markdown_text: str, max_items: int = 4) -> tuple[str, ...]:
    """Pull concise non-badge bullet highlights or intro lines from a README."""
    highlights: list[str] = []
    in_code_block = False
    for raw_line in markdown_text.splitlines():
        line = raw_line.strip()
        if line.startswith("```"):
            in_code_block = not in_code_block
            continue
        if in_code_block or not line:
            continue
        if line.startswith(("![", "[![", "<", "---", "===", "#")):
            continue
        if line.startswith(("- ", "* ")):
            candidate = line[2:].strip()
        else:
            continue
        candidate = _MD_LINK_RE.sub(r"\1", candidate)
        candidate = _HTML_TAG_RE.sub("", candidate)
        candidate = candidate.replace("**", "").replace("`", "").strip()
        if len(candidate) < 12 or len(candidate) > 180:
            continue
        if candidate not in highlights:
            highlights.append(candidate)
        if len(highlights) >= max_items:
            break
    return tuple(highlights)


def fetch_public_repo(
    owner: str,
    repo: str,
    *,
    github_token: str | None = None,
    transport: HttpTransport | None = None,
) -> RepoInfo:
    client = transport or UrllibTransport()
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "linkedin-auto-post-publisher/0.1.0",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if github_token:
        headers["Authorization"] = f"Bearer {github_token}"

    meta_url = f"{GITHUB_API_BASE}/repos/{owner}/{repo}"
    meta_resp = client.request("GET", meta_url, headers=headers)
    if meta_resp.status_code != 200:
        raise GitHubRepoError(
            f"Could not fetch GitHub repo {owner}/{repo} (HTTP {meta_resp.status_code})."
        )

    meta = meta_resp.json()
    if meta.get("private", False):
        raise GitHubRepoError(
            f"Repository {owner}/{repo} is private; refusing to auto-publish a private repo URL."
        )

    highlights: tuple[str, ...] = ()
    readme_resp = client.request("GET", f"{meta_url}/readme", headers=headers)
    if readme_resp.status_code == 200:
        readme_json = readme_resp.json()
        encoded = readme_json.get("content", "")
        if encoded:
            try:
                decoded = base64.b64decode(encoded).decode("utf-8", errors="replace")
                highlights = _extract_readme_highlights(decoded)
            except ValueError:
                highlights = ()

    homepage_raw = (meta.get("homepage") or "").strip()
    homepage = homepage_raw if homepage_raw.startswith(("http://", "https://")) else None

    return RepoInfo(
        owner=owner,
        name=str(meta.get("name") or repo),
        html_url=str(meta.get("html_url") or f"https://github.com/{owner}/{repo}"),
        description=str(meta.get("description") or "").strip(),
        language=meta.get("language"),
        topics=tuple(str(t) for t in (meta.get("topics") or []) if t),
        homepage=homepage,
        stars=int(meta.get("stargazers_count") or 0),
        default_branch=str(meta.get("default_branch") or "main"),
        highlights=highlights,
    )
