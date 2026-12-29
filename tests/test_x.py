"""Offline unit tests for X (Twitter) API v2 OAuth 2.0 PKCE, thread splitting, and client."""

from __future__ import annotations

import json

import pytest

from linkedin_publisher.http import HttpResponse
from linkedin_publisher.x_client import (
    XAPIError,
    XClient,
    XConfig,
    normalize_x_posts,
    split_into_x_posts,
    strip_urls,
)
from linkedin_publisher.x_oauth import (
    build_x_authorization_url,
    exchange_x_code_for_token,
    generate_pkce_pair,
)


class FakeXTransport:
    def __init__(self, responses: list[HttpResponse]) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[str, str, dict[str, str], bytes | None]] = []

    def request(
        self,
        method: str,
        url: str,
        headers: dict[str, str] | None = None,
        body: bytes | None = None,
        timeout: float = 30.0,
    ) -> HttpResponse:
        self.calls.append((method, url, dict(headers or {}), body))
        return self.responses.pop(0)


def test_pkce_and_authorization_url_include_required_scopes() -> None:
    verifier, challenge = generate_pkce_pair()
    assert len(verifier) >= 43
    assert "=" not in challenge

    url, state, generated_verifier = build_x_authorization_url(client_id="my-x-client")
    assert url.startswith("https://x.com/i/oauth2/authorize?")
    assert "code_challenge_method=S256" in url
    assert "offline.access" in url
    assert "tweet.write" in url
    assert state
    assert generated_verifier


def test_exchange_x_code_uses_basic_auth() -> None:
    tx = FakeXTransport(
        [
            HttpResponse(
                status_code=200,
                headers={"Content-Type": "application/json"},
                body=json.dumps(
                    {
                        "access_token": "x-access",
                        "refresh_token": "x-refresh",
                        "expires_in": 7200,
                        "scope": "tweet.read tweet.write users.read offline.access",
                    }
                ).encode(),
            )
        ]
    )
    bundle = exchange_x_code_for_token(
        client_id="cid",
        client_secret="csec",
        code="auth-code",
        code_verifier="verifier-123",
        transport=tx,
    )
    assert bundle.access_token == "x-access"
    assert bundle.refresh_token == "x-refresh"
    assert tx.calls[0][2]["Authorization"].startswith("Basic ")


def test_strip_urls_and_smart_single_vs_thread_splitting() -> None:
    short = "DuckDB is awesome for local feature pipelines. Read more https://duckdb.org/blog"
    assert strip_urls(short) == "DuckDB is awesome for local feature pipelines. Read more"
    single = split_into_x_posts(short, include_links=False)
    assert len(single) == 1
    assert "http" not in single[0]
    assert len(single[0]) <= 280

    long_text = (
        "One failure mode most GenAI teams skip in evaluation is silent instruction overrides. "
        "When users give clear, lawful prompts in high-stakes domains like legal or finance, "
        "models sometimes alter requirements without flagging any edit.\n\n"
        "Three practical safeguards to add to your LLM pipelines right now: "
        "separate the requested draft from suggested edits using structured outputs, "
        "run regression evals against golden enterprise prompts before swapping model versions, "
        "and keep human approval on sensitive decisions.\n\n"
        "Reference: https://arxiv.org/abs/2612.03914 #GenAI #LLMOps #AIEngineering"
    )
    thread = split_into_x_posts(long_text, max_parts=4, include_links=False)
    assert 2 <= len(thread) <= 4
    assert all(len(p) <= 280 for p in thread)
    assert all("http" not in p for p in thread)
    assert thread[0].endswith(f"1/{len(thread)}")
    assert thread[-1].endswith(f"{len(thread)}/{len(thread)}")


def test_normalize_x_posts_numbers_and_strips_links() -> None:
    parts = normalize_x_posts(
        [
            "Part one insight https://example.com/a",
            "Part two practical takeaway #DataEngineering",
        ],
        include_links=False,
    )
    assert parts == [
        "Part one insight 1/2",
        "Part two practical takeaway #DataEngineering 2/2",
    ]


def test_x_client_refreshes_on_401_and_chains_thread_replies() -> None:
    tx = FakeXTransport(
        [
            HttpResponse(status_code=401, headers={}, body=b'{"title":"Unauthorized"}'),
            HttpResponse(
                status_code=200,
                headers={"Content-Type": "application/json"},
                body=json.dumps(
                    {
                        "access_token": "new-access",
                        "refresh_token": "rotated-refresh",
                        "expires_in": 7200,
                    }
                ).encode(),
            ),
            HttpResponse(
                status_code=201,
                headers={"Content-Type": "application/json"},
                body=json.dumps({"data": {"id": "111"}}).encode(),
            ),
            HttpResponse(
                status_code=201,
                headers={"Content-Type": "application/json"},
                body=json.dumps({"data": {"id": "222"}}).encode(),
            ),
        ]
    )
    cfg = XConfig(
        access_token="stale-access",
        refresh_token="old-refresh",
        client_id="cid",
        client_secret="csec",
    )
    client = XClient(cfg, transport=tx)
    results = client.publish_thread(["Tweet one 1/2", "Tweet two 2/2"])
    assert len(results) == 2
    assert results[0].tweet_id == "111"
    assert results[1].tweet_id == "222"
    assert results[1].payload["reply"]["in_reply_to_tweet_id"] == "111"
    assert client.latest_refresh_token == "rotated-refresh"


def test_x_client_rejects_oversized_post_and_supports_dry_run() -> None:
    client = XClient(XConfig())
    with pytest.raises(XAPIError, match="exceeds 280"):
        client.create_post("x" * 281, dry_run=True)

    dry = client.publish_thread(["One 1/2", "Two 2/2"], dry_run=True)
    assert len(dry) == 2
    assert dry[0].dry_run is True
    assert dry[1].payload["reply"]["in_reply_to_tweet_id"] == "<id-of-part-1>"
