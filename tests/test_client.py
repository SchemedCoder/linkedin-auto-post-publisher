"""Tests for LinkedInClient Posts API, userinfo resolution, image upload, and 401 refresh."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from linkedin_publisher.client import (
    ArticleAttachment,
    LinkedInAPIError,
    LinkedInClient,
    PostDraft,
)
from linkedin_publisher.config import ConfigError, LinkedInConfig
from linkedin_publisher.http import HttpResponse


class RecordingTransport:
    def __init__(self, responses: list[HttpResponse]) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, object]] = []

    def request(
        self,
        method: str,
        url: str,
        headers: dict[str, str] | None = None,
        body: bytes | None = None,
        timeout: float = 30.0,
    ) -> HttpResponse:
        self.calls.append(
            {
                "method": method,
                "url": url,
                "headers": headers or {},
                "body": body,
            }
        )
        return self.responses.pop(0)


def test_config_rejects_bad_version_and_normalizes_urn() -> None:
    cfg = LinkedInConfig(person_urn="782bbtaQ", api_version="202611")
    assert cfg.person_urn == "urn:li:person:782bbtaQ"

    with pytest.raises(ConfigError, match="YYYYMM"):
        LinkedInConfig(api_version="2026-11")


def test_create_text_post_resolves_userinfo_and_sends_version_headers() -> None:
    transport = RecordingTransport(
        [
            HttpResponse(
                status_code=200,
                headers={},
                body=json.dumps({"sub": "navin123", "name": "Navin Tigga"}).encode("utf-8"),
            ),
            HttpResponse(
                status_code=201,
                headers={"X-RestLi-Id": "urn:li:share:999888777"},
                body=b"",
            ),
        ]
    )
    client = LinkedInClient(
        LinkedInConfig(access_token="tok_live", api_version="202611"),
        transport=transport,
    )
    result = client.create_post(PostDraft(commentary="Hello MLOps world!"))

    assert not result.dry_run
    assert result.post_urn == "urn:li:share:999888777"
    assert result.post_url == "https://www.linkedin.com/feed/update/urn:li:share:999888777/"
    assert len(transport.calls) == 2

    post_call = transport.calls[1]
    assert post_call["url"] == "https://api.linkedin.com/rest/posts"
    headers = post_call["headers"]
    assert isinstance(headers, dict)
    assert headers["Linkedin-Version"] == "202611"
    assert headers["X-Restli-Protocol-Version"] == "2.0.0"

    sent_payload = json.loads(bytes(post_call["body"]).decode("utf-8"))
    assert sent_payload["author"] == "urn:li:person:navin123"
    assert sent_payload["visibility"] == "PUBLIC"
    assert sent_payload["lifecycleState"] == "PUBLISHED"


def test_create_post_401_triggers_refresh_and_retries() -> None:
    transport = RecordingTransport(
        [
            HttpResponse(status_code=401, headers={}, body=b'{"message":"expired"}'),
            HttpResponse(
                status_code=200,
                headers={},
                body=json.dumps({"access_token": "tok_new", "expires_in": 3600}).encode("utf-8"),
            ),
            HttpResponse(
                status_code=201,
                headers={"x-restli-id": "urn:li:ugcPost:445566"},
                body=b"",
            ),
        ]
    )
    cfg = LinkedInConfig(
        access_token="tok_old",
        refresh_token="ref_tok",
        client_id="cid",
        client_secret="csec",
        person_urn="urn:li:person:navin123",
    )
    client = LinkedInClient(cfg, transport=transport)
    result = client.create_post(PostDraft(commentary="Retried post"))

    assert result.post_urn == "urn:li:ugcPost:445566"
    assert len(transport.calls) == 3
    assert transport.calls[1]["url"] == "https://www.linkedin.com/oauth/v2/accessToken"
    retry_headers = transport.calls[2]["headers"]
    assert isinstance(retry_headers, dict)
    assert retry_headers["Authorization"] == "Bearer tok_new"


def test_create_image_post_uploads_then_posts(tmp_path: Path) -> None:
    img = tmp_path / "arch.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\nfake")

    transport = RecordingTransport(
        [
            HttpResponse(
                status_code=200,
                headers={},
                body=json.dumps(
                    {
                        "value": {
                            "uploadUrl": "https://www.linkedin.com/dms-uploads/upload-1",
                            "image": "urn:li:image:IMG123",
                        }
                    }
                ).encode("utf-8"),
            ),
            HttpResponse(status_code=201, headers={}, body=b""),
            HttpResponse(status_code=201, headers={"x-restli-id": "urn:li:share:1122"}, body=b""),
        ]
    )
    client = LinkedInClient(
        LinkedInConfig(access_token="tok", person_urn="urn:li:person:navin123"),
        transport=transport,
    )
    result = client.create_post(
        PostDraft(commentary="Architecture diagram", image_path=img, image_alt_text="Pipeline")
    )
    assert result.post_urn == "urn:li:share:1122"
    assert result.payload["content"] == {
        "media": {"id": "urn:li:image:IMG123", "altText": "Pipeline"}
    }


def test_dry_run_makes_no_network_calls() -> None:
    transport = RecordingTransport([])
    client = LinkedInClient(
        LinkedInConfig(person_urn="urn:li:person:navin123"),
        transport=transport,
    )
    result = client.create_post(
        PostDraft(
            commentary="Preview post",
            article=ArticleAttachment(
                source="https://github.com/SchemedCoder/Boston",
                title="Boston Validation API",
                description="FastAPI + Azure Container Apps",
            ),
        ),
        dry_run=True,
    )
    assert result.dry_run
    assert result.post_urn is None
    assert len(transport.calls) == 0
    assert result.payload["content"]["article"]["source"] == "https://github.com/SchemedCoder/Boston"


def test_draft_validation_enforces_limit_and_api_error_surfaces() -> None:
    with pytest.raises(ValueError, match="3000-character"):
        PostDraft(commentary="x" * 3001).validate()

    transport = RecordingTransport(
        [HttpResponse(status_code=403, headers={}, body=b'{"message":"ACCESS_DENIED"}')]
    )
    client = LinkedInClient(
        LinkedInConfig(access_token="tok", person_urn="urn:li:person:navin123"),
        transport=transport,
    )
    with pytest.raises(LinkedInAPIError, match="ACCESS_DENIED"):
        client.create_post(PostDraft(commentary="Should fail"))
