"""Public market signal collector (Hacker News, RSS/Atom feeds, GitHub Search).

Collects fresh, public engineering and market signals without scraping LinkedIn.
"""

from __future__ import annotations

import html
import re
import time
import urllib.parse
import xml.etree.ElementTree as ET
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any

from .http import HttpTransport, UrllibTransport

PILLARS: tuple[str, ...] = (
    "data-engineering",
    "genai-engineering",
    "agentic-ai",
    "mlops",
    "career-advice",
)

PILLAR_LABELS: dict[str, str] = {
    "data-engineering": "Data Engineering",
    "genai-engineering": "GenAI Engineering",
    "agentic-ai": "Agentic AI",
    "mlops": "MLOps",
    "career-advice": "Career Advice",
}

PILLAR_HN_QUERIES: dict[str, tuple[str, ...]] = {
    "data-engineering": ("data engineering", "iceberg", "duckdb", "databricks", "snowflake"),
    "genai-engineering": ("RAG", "LLM evaluation", "context engineering", "generative AI"),
    "agentic-ai": ("AI agents", "agentic", "MCP server", "multi-agent"),
    "mlops": ("MLOps", "MLflow", "model serving", "feature store", "LLM observability"),
    "career-advice": ("AI engineer career", "data engineer career", "engineering portfolio"),
}

PILLAR_GITHUB_TOPICS: dict[str, str] = {
    "data-engineering": "data-engineering",
    "genai-engineering": "rag",
    "agentic-ai": "ai-agents",
    "mlops": "mlops",
    "career-advice": "llm-engineering",
}

PILLAR_RSS_FEEDS: dict[str, tuple[tuple[str, str], ...]] = {
    "data-engineering": (
        ("Databricks Blog", "https://www.databricks.com/blog/feed"),
        ("DuckDB Blog", "https://duckdb.org/feed.xml"),
    ),
    "genai-engineering": (
        ("Hugging Face Blog", "https://huggingface.co/blog/feed.xml"),
        ("Simon Willison", "https://simonwillison.net/atom/everything/"),
    ),
    "agentic-ai": (
        ("Simon Willison", "https://simonwillison.net/atom/everything/"),
        ("Hugging Face Blog", "https://huggingface.co/blog/feed.xml"),
    ),
    "mlops": (
        ("Hugging Face Blog", "https://huggingface.co/blog/feed.xml"),
        ("Databricks Blog", "https://www.databricks.com/blog/feed"),
    ),
    "career-advice": (
        ("Simon Willison", "https://simonwillison.net/atom/everything/"),
        ("GitHub Blog", "https://github.blog/feed/"),
    ),
}

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_USER_AGENT = "linkedin-auto-post-publisher/0.1 (+https://github.com/SchemedCoder)"


@dataclass(frozen=True)
class MarketSignal:
    pillar: str
    source: str
    title: str
    url: str
    summary: str
    published_at: str | None = None
    score: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "pillar": self.pillar,
            "source": self.source,
            "title": self.title,
            "url": self.url,
            "summary": self.summary,
            "published_at": self.published_at,
            "score": self.score,
        }


def normalize_url(url: str) -> str:
    cleaned = url.strip()
    if not cleaned:
        return ""
    parsed = urllib.parse.urlparse(cleaned)
    query_items = [
        (k, v)
        for k, v in urllib.parse.parse_qsl(parsed.query, keep_blank_values=False)
        if not k.lower().startswith("utm_") and k.lower() not in {"ref", "source"}
    ]
    path = parsed.path.rstrip("/")
    return urllib.parse.urlunparse(
        (
            parsed.scheme.lower(),
            parsed.netloc.lower(),
            path,
            "",
            urllib.parse.urlencode(sorted(query_items)),
            "",
        )
    )


def _strip_html(text: str, max_len: int = 280) -> str:
    unescaped = html.unescape(text or "")
    stripped = _TAG_RE.sub(" ", unescaped)
    compact = _WS_RE.sub(" ", stripped).strip()
    if len(compact) <= max_len:
        return compact
    return compact[: max_len - 3].rstrip() + "..."


def _parse_datetime(raw: str | None) -> datetime | None:
    if not raw:
        return None
    text = raw.strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(text)
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
    except (TypeError, ValueError):
        return None


def _local_name(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[-1].lower()
    return tag.lower()


def parse_feed_xml(
    xml_bytes: bytes,
    *,
    pillar: str,
    source_name: str,
    cutoff: datetime,
    keywords: Sequence[str] = (),
) -> list[MarketSignal]:
    """Parse RSS 2.0 or Atom XML bytes into MarketSignal entries filtered by cutoff date."""
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        return []

    lowered_kw = tuple(k.lower() for k in keywords if k.strip())
    signals: list[MarketSignal] = []

    for elem in root.iter():
        lname = _local_name(elem.tag)
        if lname not in {"item", "entry"}:
            continue

        title = ""
        link = ""
        summary = ""
        published_raw: str | None = None

        for child in elem:
            cname = _local_name(child.tag)
            if cname == "title" and not title:
                title = _strip_html(child.text or "", max_len=180)
            elif cname == "link" and not link:
                href = (child.attrib.get("href") or "").strip()
                rel = (child.attrib.get("rel") or "alternate").strip().lower()
                if href and rel in {"alternate", ""}:
                    link = href
                elif (child.text or "").strip():
                    link = (child.text or "").strip()
            elif cname in {"description", "summary", "content"} and not summary:
                summary = _strip_html(child.text or "", max_len=280)
            elif cname in {"pubdate", "published", "updated"} and not published_raw:
                published_raw = (child.text or "").strip()

        if not title or not link.startswith(("http://", "https://")):
            continue

        dt = _parse_datetime(published_raw)
        if dt is not None and dt < cutoff:
            continue

        haystack = f"{title} {summary}".lower()
        keyword_hits = sum(1 for kw in lowered_kw if kw in haystack) if lowered_kw else 1
        recency_bonus = 0.0
        if dt is not None:
            age_days = max(0.0, (datetime.now(UTC) - dt).total_seconds() / 86400.0)
            recency_bonus = max(0.0, 14.0 - age_days)

        score = round(10.0 + keyword_hits * 5.0 + recency_bonus, 2)
        signals.append(
            MarketSignal(
                pillar=pillar,
                source=source_name,
                title=title,
                url=link,
                summary=summary or title,
                published_at=dt.date().isoformat() if dt is not None else None,
                score=score,
            )
        )

    return signals


def fetch_hn_signals(
    pillar: str,
    *,
    days: int = 7,
    transport: HttpTransport | None = None,
    max_per_query: int = 6,
) -> list[MarketSignal]:
    """Fetch recent Hacker News stories matching the pillar's queries."""
    tx = transport or UrllibTransport()
    cutoff_ts = int(time.time()) - max(1, days) * 86400
    queries = PILLAR_HN_QUERIES.get(pillar, (pillar,))
    results: list[MarketSignal] = []

    for query in queries[:3]:
        params = urllib.parse.urlencode(
            {
                "query": query,
                "tags": "story",
                "numericFilters": f"created_at_i>{cutoff_ts}",
                "hitsPerPage": str(max_per_query),
            }
        )
        url = f"https://hn.algolia.com/api/v1/search_by_date?{params}"
        try:
            resp = tx.request("GET", url, headers={"User-Agent": _USER_AGENT}, timeout=15.0)
        except OSError:
            continue
        if resp.status_code != 200:
            continue
        try:
            payload = resp.json()
        except ValueError:
            continue
        hits = payload.get("hits") if isinstance(payload, dict) else None
        if not isinstance(hits, list):
            continue

        for hit in hits:
            if not isinstance(hit, Mapping):
                continue
            title = _strip_html(str(hit.get("title") or ""), max_len=180)
            obj_id = str(hit.get("objectID") or "").strip()
            story_url = str(hit.get("url") or "").strip()
            if not story_url.startswith(("http://", "https://")) and obj_id:
                story_url = f"https://news.ycombinator.com/item?id={obj_id}"
            if not title or not story_url:
                continue
            points = int(hit.get("points") or 0)
            comments = int(hit.get("num_comments") or 0)
            created_at = str(hit.get("created_at") or "").strip()
            dt = _parse_datetime(created_at)
            score = round(5.0 + min(points, 300) * 0.15 + min(comments, 200) * 0.1, 2)
            summary = f"HN discussion ({points} pts, {comments} comments) matching '{query}'."
            results.append(
                MarketSignal(
                    pillar=pillar,
                    source="Hacker News",
                    title=title,
                    url=story_url,
                    summary=summary,
                    published_at=dt.date().isoformat() if dt is not None else None,
                    score=score,
                )
            )
    return results


def fetch_rss_signals(
    pillar: str,
    *,
    days: int = 10,
    transport: HttpTransport | None = None,
) -> list[MarketSignal]:
    """Fetch recent entries from curated public RSS/Atom engineering feeds."""
    tx = transport or UrllibTransport()
    cutoff = datetime.now(UTC) - timedelta(days=max(1, days))
    feeds = PILLAR_RSS_FEEDS.get(pillar, ())
    keywords = PILLAR_HN_QUERIES.get(pillar, ())
    collected: list[MarketSignal] = []

    for source_name, feed_url in feeds:
        try:
            resp = tx.request("GET", feed_url, headers={"User-Agent": _USER_AGENT}, timeout=15.0)
        except OSError:
            continue
        if resp.status_code != 200 or not resp.body:
            continue
        collected.extend(
            parse_feed_xml(
                resp.body,
                pillar=pillar,
                source_name=source_name,
                cutoff=cutoff,
                keywords=keywords,
            )
        )
    return collected


def fetch_github_trending_signals(
    pillar: str,
    *,
    days: int = 14,
    transport: HttpTransport | None = None,
    github_token: str | None = None,
    limit: int = 4,
) -> list[MarketSignal]:
    """Fetch recently active popular public GitHub repositories for the pillar topic."""
    tx = transport or UrllibTransport()
    topic = PILLAR_GITHUB_TOPICS.get(pillar, "ai")
    since = (datetime.now(UTC) - timedelta(days=max(1, days))).date().isoformat()
    q = f"topic:{topic} created:>={since} stars:>15"
    params = urllib.parse.urlencode(
        {
            "q": q,
            "sort": "stars",
            "order": "desc",
            "per_page": str(limit),
        }
    )
    url = f"https://api.github.com/search/repositories?{params}"
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": _USER_AGENT,
    }
    if github_token:
        headers["Authorization"] = f"Bearer {github_token}"

    try:
        resp = tx.request("GET", url, headers=headers, timeout=15.0)
    except OSError:
        return []
    if resp.status_code != 200:
        return []
    try:
        payload = resp.json()
    except ValueError:
        return []
    items = payload.get("items") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        return []

    signals: list[MarketSignal] = []
    for item in items:
        if not isinstance(item, Mapping):
            continue
        full_name = str(item.get("full_name") or "").strip()
        html_url = str(item.get("html_url") or "").strip()
        desc = _strip_html(str(item.get("description") or ""), max_len=240)
        stars = int(item.get("stargazers_count") or 0)
        created = str(item.get("created_at") or item.get("pushed_at") or "").strip()
        dt = _parse_datetime(created)
        if not full_name or not html_url.startswith(("http://", "https://")):
            continue
        signals.append(
            MarketSignal(
                pillar=pillar,
                source="GitHub Trending Topic",
                title=f"{full_name} ({stars:,} stars)",
                url=html_url,
                summary=desc or f"Active repository in topic '{topic}'.",
                published_at=dt.date().isoformat() if dt is not None else None,
                score=round(6.0 + min(stars, 5000) * 0.003, 2),
            )
        )
    return signals


def collect_market_signals(
    pillar: str,
    *,
    days: int = 7,
    max_signals: int = 6,
    exclude_urls: Iterable[str] = (),
    transport: HttpTransport | None = None,
    github_token: str | None = None,
) -> list[MarketSignal]:
    """Gather, deduplicate, filter, and rank public market signals for a pillar."""
    if pillar not in PILLARS:
        raise ValueError(f"Unknown pillar '{pillar}'. Expected one of: {', '.join(PILLARS)}.")

    tx = transport or UrllibTransport()
    seen_urls = {normalize_url(u) for u in exclude_urls if u}
    seen_titles: set[str] = set()

    raw: list[MarketSignal] = []
    raw.extend(fetch_hn_signals(pillar, days=days, transport=tx))
    raw.extend(fetch_rss_signals(pillar, days=max(days, 10), transport=tx))
    raw.extend(
        fetch_github_trending_signals(
            pillar,
            days=max(days, 14),
            transport=tx,
            github_token=github_token,
        )
    )

    ranked = sorted(raw, key=lambda s: (s.score, s.published_at or ""), reverse=True)
    selected: list[MarketSignal] = []
    overflow: list[MarketSignal] = []
    per_source: dict[str, int] = {}
    for sig in ranked:
        norm = normalize_url(sig.url)
        title_key = sig.title.lower().strip()
        if not norm or norm in seen_urls or title_key in seen_titles:
            continue
        seen_urls.add(norm)
        seen_titles.add(title_key)
        count = per_source.get(sig.source, 0)
        if count < 2:
            selected.append(sig)
            per_source[sig.source] = count + 1
            if len(selected) >= max_signals:
                break
        else:
            overflow.append(sig)

    for sig in overflow:
        if len(selected) >= max_signals:
            break
        selected.append(sig)
    return selected
