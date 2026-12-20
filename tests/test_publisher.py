"""Tests for catalog validation, publish-next queue behavior, and CLI."""

from __future__ import annotations

import json
from pathlib import Path

from linkedin_publisher.cli import main
from linkedin_publisher.client import LinkedInClient
from linkedin_publisher.config import LinkedInConfig
from linkedin_publisher.http import HttpResponse
from linkedin_publisher.publisher import load_catalog, load_state, publish_next_from_catalog


class StubPublishTransport:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def request(
        self,
        method: str,
        url: str,
        headers: dict[str, str] | None = None,
        body: bytes | None = None,
        timeout: float = 30.0,
    ) -> HttpResponse:
        self.calls.append((method, url))
        return HttpResponse(
            status_code=201,
            headers={"x-restli-id": "urn:li:share:12345"},
            body=b"",
        )


def test_repo_catalog_json_is_valid() -> None:
    catalog_file = Path(__file__).resolve().parents[1] / "posts" / "catalog.json"
    entries = load_catalog(catalog_file)
    assert len(entries) >= 5
    slugs = {e.slug for e in entries}
    assert "forward-deployed-copilot" in slugs
    assert "market-mlops-phase1" in slugs
    assert "skillforge-ai" in slugs


def test_publish_next_dry_run_does_not_mutate_state(tmp_path: Path) -> None:
    catalog_file = Path(__file__).resolve().parents[1] / "posts" / "catalog.json"
    expected_first = load_catalog(catalog_file)[0].slug
    state_file = tmp_path / "state.json"
    transport = StubPublishTransport()
    client = LinkedInClient(
        LinkedInConfig(person_urn="urn:li:person:navin123"),
        transport=transport,
    )
    outcome = publish_next_from_catalog(
        client=client,
        catalog_path=catalog_file,
        state_path=state_file,
        dry_run=True,
    )
    assert outcome is not None
    entry, result = outcome
    assert entry.slug == expected_first
    assert result.dry_run
    assert not state_file.exists()
    assert transport.calls == []


def test_publish_next_updates_state_and_advances(tmp_path: Path) -> None:
    catalog = tmp_path / "catalog.json"
    catalog.write_text(
        json.dumps(
            {
                "posts": [
                    {
                        "slug": "first-proj",
                        "repo": "r1",
                        "title": "First",
                        "summary": "Summary 1",
                        "repo_url": "https://github.com/SchemedCoder/r1",
                    },
                    {
                        "slug": "second-proj",
                        "repo": "r2",
                        "title": "Second",
                        "summary": "Summary 2",
                        "repo_url": "https://github.com/SchemedCoder/r2",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    state_file = tmp_path / "state.json"
    transport = StubPublishTransport()
    client = LinkedInClient(
        LinkedInConfig(access_token="tok", person_urn="urn:li:person:navin123"),
        transport=transport,
    )

    first = publish_next_from_catalog(client=client, catalog_path=catalog, state_path=state_file)
    assert first is not None and first[0].slug == "first-proj"
    assert "first-proj" in load_state(state_file)["published"]

    second = publish_next_from_catalog(client=client, catalog_path=catalog, state_path=state_file)
    assert second is not None and second[0].slug == "second-proj"

    third = publish_next_from_catalog(client=client, catalog_path=catalog, state_path=state_file)
    assert third is None


def test_cli_validate_catalog_and_dry_run_post_text(capsys: object) -> None:
    catalog_file = Path(__file__).resolve().parents[1] / "posts" / "catalog.json"
    rc = main(["--dotenv", "/nonexistent", "validate-catalog", "--catalog", str(catalog_file)])
    assert rc == 0

    rc2 = main(
        [
            "--dotenv",
            "/nonexistent",
            "post-text",
            "--text",
            "Shipping my MLOps repo!",
            "--dry-run",
        ]
    )
    assert rc2 == 0
