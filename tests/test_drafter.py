"""Offline unit tests for LinkedIn market draft generation and history rotation."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from linkedin_publisher.drafter import (
    DraftError,
    choose_next_pillar,
    generate_market_draft,
    load_history,
    record_draft,
    save_draft_markdown,
    save_history,
)
from linkedin_publisher.http import HttpResponse
from linkedin_publisher.signals import PILLARS, MarketSignal


class StubTransport:
    def __init__(self, response: HttpResponse) -> None:
        self.response = response
        self.last_url: str | None = None
        self.last_headers: dict[str, str] = {}
        self.last_body: bytes | None = None

    def request(
        self,
        method: str,
        url: str,
        headers: dict[str, str] | None = None,
        body: bytes | None = None,
        timeout: float = 30.0,
    ) -> HttpResponse:
        self.last_url = url
        self.last_headers = dict(headers or {})
        self.last_body = body
        return self.response


def _sample_signals() -> list[MarketSignal]:
    return [
        MarketSignal(
            pillar="mlops",
            source="Hacker News",
            title="MLflow 3 Evaluation Patterns",
            url="https://example.com/mlflow-3",
            summary="Production teams moving eval gates into CI.",
            published_at="2026-12-25",
            score=22.0,
        ),
        MarketSignal(
            pillar="mlops",
            source="GitHub Trending Topic",
            title="acme/ml-gate (900 stars)",
            url="https://github.com/acme/ml-gate",
            summary="Lightweight CI evaluation runner.",
            published_at="2026-12-24",
            score=14.0,
        ),
    ]


def test_choose_next_pillar_rotates_and_wraps() -> None:
    assert choose_next_pillar(None) == PILLARS[0]
    assert choose_next_pillar("data-engineering") == "genai-engineering"
    assert choose_next_pillar(PILLARS[-1]) == PILLARS[0]


def test_generate_market_draft_with_gemini_filters_hallucinated_urls() -> None:
    llm_json = {
        "title": "CI Eval Gates in MLOps",
        "post_text": "Evaluation gates belong in CI, not post-deploy dashboards.\n\n#MLOps #MLflow",
        "hook_alternatives": ["Hook A", "Hook B"],
        "hashtags": ["MLOps", "#MLflow"],
        "source_urls": [
            "https://example.com/mlflow-3",
            "https://hallucinated.example/fake",
        ],
    }
    api_response = {
        "candidates": [{"content": {"parts": [{"text": json.dumps(llm_json)}]}}]
    }
    tx = StubTransport(
        HttpResponse(
            status_code=200,
            headers={"Content-Type": "application/json"},
            body=json.dumps(api_response).encode(),
        )
    )
    draft = generate_market_draft(
        profile_markdown="# Navin\nMLOps engineer.",
        pillar="mlops",
        signals=_sample_signals(),
        provider="gemini",
        gemini_api_key="test-key",
        transport=tx,
        today="2026-12-26",
    )
    assert draft.provider == "gemini:gemini-2.5-flash"
    assert draft.source_urls == ["https://example.com/mlflow-3"]
    assert draft.hashtags == ["#MLOps", "#MLflow"]
    assert tx.last_headers["x-goog-api-key"] == "test-key"


def test_generate_market_draft_template_and_history_roundtrip(tmp_path: Path) -> None:
    draft = generate_market_draft(
        profile_markdown="# Navin",
        pillar="mlops",
        signals=_sample_signals(),
        provider="template",
        today="2026-12-26",
    )
    saved = save_draft_markdown(tmp_path / "drafts", draft)
    assert saved.is_file()
    assert "MLflow 3 Evaluation Patterns" in saved.read_text(encoding="utf-8")

    history_path = tmp_path / "drafts" / "history.json"
    history = load_history(history_path)
    updated = record_draft(history, draft, str(saved))
    save_history(history_path, updated)

    reloaded = load_history(history_path)
    assert reloaded.last_pillar == "mlops"
    assert "https://example.com/mlflow-3" in reloaded.used_urls
    assert len(reloaded.drafts) == 1


def test_generate_market_draft_requires_api_key_in_auto_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(DraftError, match="No LLM API key"):
        generate_market_draft(
            profile_markdown="# Navin",
            pillar="mlops",
            signals=_sample_signals(),
            provider="auto",
        )


def test_topic_is_included_in_prompt_and_same_day_drafts_do_not_overwrite(tmp_path: Path) -> None:
    from linkedin_publisher.cli import _parse_int_days
    from linkedin_publisher.drafter import build_draft_prompt

    prompt = build_draft_prompt(
        profile_markdown="# Navin",
        pillar="mlops",
        signals=_sample_signals(),
        topic="CI regression gates for LLM evals",
    )
    assert "REQUESTED TOPIC / ANGLE" in prompt
    assert "CI regression gates for LLM evals" in prompt

    draft = generate_market_draft(
        profile_markdown="# Navin",
        pillar="mlops",
        signals=_sample_signals(),
        provider="template",
        today="2026-12-29",
    )
    first = save_draft_markdown(tmp_path / "drafts", draft)
    second = save_draft_markdown(tmp_path / "drafts", draft)
    assert first.name == "2026-12-29-mlops.md"
    assert second.name == "2026-12-29-mlops-2.md"

    assert _parse_int_days("7.0") == 7
    assert _parse_int_days("14") == 14


def test_call_gemini_retries_on_503_and_succeeds(monkeypatch: pytest.MonkeyPatch) -> None:
    from linkedin_publisher.drafter import _call_gemini

    class SequenceTransport:
        def __init__(self, responses: list[HttpResponse]) -> None:
            self.responses = list(responses)
            self.urls: list[str] = []

        def request(
            self,
            method: str,
            url: str,
            headers: dict[str, str] | None = None,
            body: bytes | None = None,
            timeout: float = 30.0,
        ) -> HttpResponse:
            self.urls.append(url)
            return self.responses.pop(0)

    monkeypatch.setattr("linkedin_publisher.drafter.time.sleep", lambda _s: None)
    ok_body = {
        "candidates": [
            {
                "content": {
                    "parts": [
                        {
                            "text": json.dumps(
                                {
                                    "title": "Retry Worked",
                                    "post_text": "Recovered cleanly.",
                                }
                            )
                        }
                    ]
                }
            }
        ]
    }
    tx = SequenceTransport(
        [
            HttpResponse(status_code=503, headers={}, body=b'{"error":{"code":503}}'),
            HttpResponse(
                status_code=200,
                headers={"Content-Type": "application/json"},
                body=json.dumps(ok_body).encode(),
            ),
        ]
    )
    parsed = _call_gemini("prompt", api_key="k", model="gemini-2.5-flash", transport=tx)
    assert parsed["title"] == "Retry Worked"
    assert len(tx.urls) == 2


