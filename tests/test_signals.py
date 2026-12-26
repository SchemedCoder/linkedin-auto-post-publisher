"""Offline unit tests for public market signal collection."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from linkedin_publisher.http import HttpResponse
from linkedin_publisher.signals import (
    collect_market_signals,
    normalize_url,
    parse_feed_xml,
)


class FakeTransport:
    def __init__(self, responses: dict[str, HttpResponse]) -> None:
        self.responses = responses
        self.calls: list[str] = []

    def request(
        self,
        method: str,
        url: str,
        headers: dict[str, str] | None = None,
        body: bytes | None = None,
        timeout: float = 30.0,
    ) -> HttpResponse:
        self.calls.append(url)
        for prefix, resp in self.responses.items():
            if prefix in url:
                return resp
        return HttpResponse(status_code=404, headers={}, body=b"")


def test_normalize_url_strips_utm_and_trailing_slash() -> None:
    raw = "https://Example.com/blog/post/?utm_source=hn&ref=daily&page=2"
    assert normalize_url(raw) == "https://example.com/blog/post?page=2"


def test_parse_feed_xml_handles_rss_and_atom_and_filters_old_items() -> None:
    now = datetime.now(UTC)
    recent_iso = (now - timedelta(days=2)).isoformat().replace("+00:00", "Z")
    old_iso = (now - timedelta(days=30)).isoformat().replace("+00:00", "Z")
    atom = f"""<?xml version="1.0" encoding="utf-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
      <entry>
        <title>Modern RAG Evaluation Patterns</title>
        <link rel="alternate" href="https://example.org/rag-eval"/>
        <updated>{recent_iso}</updated>
        <summary>&lt;p&gt;Practical guide to evaluating RAG pipelines.&lt;/p&gt;</summary>
      </entry>
      <entry>
        <title>Old Entry</title>
        <link rel="alternate" href="https://example.org/old"/>
        <updated>{old_iso}</updated>
        <summary>Should be filtered out.</summary>
      </entry>
    </feed>""".encode()

    signals = parse_feed_xml(
        atom,
        pillar="genai-engineering",
        source_name="Example Atom",
        cutoff=now - timedelta(days=7),
        keywords=("rag",),
    )
    assert len(signals) == 1
    assert signals[0].title == "Modern RAG Evaluation Patterns"
    assert signals[0].url == "https://example.org/rag-eval"
    assert "<p>" not in signals[0].summary


def test_collect_market_signals_deduplicates_and_excludes_used_urls() -> None:
    recent_iso = (datetime.now(UTC) - timedelta(days=1)).isoformat().replace("+00:00", "Z")
    hn_payload = {
        "hits": [
            {
                "objectID": "100",
                "title": "Already Used Story",
                "url": "https://example.com/used?utm_source=test",
                "points": 120,
                "num_comments": 40,
                "created_at": recent_iso,
            },
            {
                "objectID": "101",
                "title": "Production AI Agents in 2026",
                "url": "https://example.com/agents-2026",
                "points": 90,
                "num_comments": 25,
                "created_at": recent_iso,
            },
        ]
    }
    gh_payload = {
        "items": [
            {
                "full_name": "acme/agent-evals",
                "html_url": "https://github.com/acme/agent-evals",
                "description": "Evaluation harness for agentic AI",
                "stargazers_count": 1500,
                "pushed_at": recent_iso,
            }
        ]
    }
    tx = FakeTransport(
        {
            "hn.algolia.com": HttpResponse(
                status_code=200,
                headers={"Content-Type": "application/json"},
                body=json.dumps(hn_payload).encode(),
            ),
            "api.github.com/search/repositories": HttpResponse(
                status_code=200,
                headers={"Content-Type": "application/json"},
                body=json.dumps(gh_payload).encode(),
            ),
        }
    )

    signals = collect_market_signals(
        "agentic-ai",
        days=7,
        max_signals=5,
        exclude_urls=["https://example.com/used"],
        transport=tx,
    )
    urls = [s.url for s in signals]
    assert "https://example.com/used?utm_source=test" not in urls
    assert "https://example.com/agents-2026" in urls
    assert "https://github.com/acme/agent-evals" in urls


def test_collect_market_signals_rejects_unknown_pillar() -> None:
    with pytest.raises(ValueError, match="Unknown pillar"):
        collect_market_signals("crypto")
