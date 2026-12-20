"""LinkedIn post formatting utilities enforcing LinkedIn's 3000-character commentary cap."""

from __future__ import annotations

import re
from collections.abc import Sequence

from .client import MAX_COMMENTARY_CHARS
from .github_source import RepoInfo

_TAG_SANITIZE_RE = re.compile(r"[^A-Za-z0-9_]")


def normalize_hashtags(tags: Sequence[str], limit: int = 6) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for raw in tags:
        cleaned = _TAG_SANITIZE_RE.sub("", raw.lstrip("#").strip())
        if not cleaned:
            continue
        key = cleaned.lower()
        if key in seen:
            continue
        seen.add(key)
        result.append(f"#{cleaned}")
        if len(result) >= limit:
            break
    return result


def infer_role_hashtags(text_blob: str, extra_tags: Sequence[str] = ()) -> list[str]:
    lowered = text_blob.lower()
    candidates: list[str] = []
    keyword_map = [
        ("mlops", "MLOps"),
        ("mlflow", "MLflow"),
        ("rag", "RAG"),
        ("agent", "AgenticAI"),
        ("llm", "GenAI"),
        ("fastapi", "FastAPI"),
        ("spark", "PySpark"),
        ("kafka", "ApacheKafka"),
        ("snowflake", "Snowflake"),
        ("duckdb", "DuckDB"),
        ("azure", "Azure"),
        ("docker", "Docker"),
        ("github actions", "GitHubActions"),
        ("python", "Python"),
    ]
    for needle, tag in keyword_map:
        if needle in lowered:
            candidates.append(tag)
    candidates.extend(extra_tags)
    candidates.extend(["AIEngineering", "DataEngineering", "OpenSource"])
    return normalize_hashtags(candidates, limit=6)


def _truncate(text: str, max_len: int) -> str:
    if max_len <= 0:
        return ""
    if len(text) <= max_len:
        return text
    if max_len <= 3:
        return text[:max_len]
    return text[: max_len - 3].rstrip() + "..."


def format_catalog_post(
    *,
    title: str,
    summary: str,
    repo_url: str,
    highlights: Sequence[str] = (),
    hashtags: Sequence[str] = (),
    live_url: str | None = None,
    call_to_action: str = (
        "Code, architecture, and tests are open-source on GitHub — feedback welcome!"
    ),
) -> str:
    clean_tags = normalize_hashtags(hashtags, limit=7)
    footer_lines = [f"GitHub Repo: {repo_url}"]
    if live_url:
        footer_lines.append(f"Live Demo: {live_url}")
    if call_to_action.strip():
        footer_lines.append("")
        footer_lines.append(call_to_action.strip())
    if clean_tags:
        footer_lines.append("")
        footer_lines.append(" ".join(clean_tags))
    footer = "\n".join(footer_lines)

    header = f"Project Spotlight: {title.strip()}"
    budget = MAX_COMMENTARY_CHARS - len(header) - len(footer) - 4  # spacing newlines
    if budget < 40:
        return _truncate(f"{header}\n\n{footer}", MAX_COMMENTARY_CHARS)

    body_parts: list[str] = [summary.strip()]
    if highlights:
        bullet_block = "\n".join(f"• {item.strip()}" for item in highlights if item.strip())
        if bullet_block:
            body_parts.append("Key capabilities:\n" + bullet_block)

    body = "\n\n".join(part for part in body_parts if part)
    if len(body) > budget:
        # First keep full summary and trim highlights if needed
        trimmed_summary = _truncate(summary.strip(), budget)
        body = trimmed_summary

    result = f"{header}\n\n{body}\n\n{footer}"
    return _truncate(result, MAX_COMMENTARY_CHARS)


def _ensure_sentence(text: str) -> str:
    cleaned = text.strip()
    if not cleaned:
        return ""
    return cleaned if cleaned[-1] in ".!?" else f"{cleaned}."


def format_repo_post(repo: RepoInfo, custom_note: str | None = None) -> str:
    summary_parts: list[str] = []
    if custom_note and custom_note.strip():
        summary_parts.append(_ensure_sentence(custom_note))
    if repo.description:
        summary_parts.append(_ensure_sentence(repo.description))
    elif not summary_parts:
        summary_parts.append(f"Shipping updates and production code in {repo.name}.")

    if repo.language:
        summary_parts.append(f"Primary stack: {repo.language}.")

    summary = " ".join(summary_parts)
    blob = f"{repo.name} {repo.description} {' '.join(repo.topics)} {' '.join(repo.highlights)}"
    tags = infer_role_hashtags(blob, extra_tags=repo.topics)

    return format_catalog_post(
        title=repo.name.replace("-", " ").strip(),
        summary=summary,
        repo_url=repo.html_url,
        highlights=repo.highlights,
        hashtags=tags,
        live_url=repo.homepage,
    )
