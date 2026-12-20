"""Tests for LinkedIn OAuth 2.0 URL generation, token exchange, and refresh."""

from __future__ import annotations

import json
import urllib.parse

import pytest

from linkedin_publisher.http import HttpResponse
from linkedin_publisher.oauth import (
    OAuthError,
    build_authorization_url,
    exchange_code_for_token,
    refresh_access_token,
)


class StubTransport:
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
                "body": body.decode("utf-8") if body else None,
            }
        )
        return self.responses.pop(0)


def test_build_authorization_url_encodes_scopes_and_state() -> None:
    url, state = build_authorization_url(
        client_id="cid_123",
        redirect_uri="http://localhost:8765/callback",
        state="fixed_state_abc",
    )
    parsed = urllib.parse.urlparse(url)
    params = urllib.parse.parse_qs(parsed.query)
    assert parsed.scheme == "https"
    assert parsed.netloc == "www.linkedin.com"
    assert parsed.path == "/oauth/v2/authorization"
    assert state == "fixed_state_abc"
    assert params["client_id"] == ["cid_123"]
    assert params["response_type"] == ["code"]
    assert params["state"] == ["fixed_state_abc"]
    assert params["scope"] == ["openid profile w_member_social"]


def test_exchange_code_for_token_success() -> None:
    transport = StubTransport(
        [
            HttpResponse(
                status_code=200,
                headers={"Content-Type": "application/json"},
                body=json.dumps(
                    {
                        "access_token": "tok_abc",
                        "expires_in": 5184000,
                        "refresh_token": "ref_xyz",
                        "refresh_token_expires_in": 31536000,
                        "scope": "openid profile w_member_social",
                    }
                ).encode("utf-8"),
            )
        ]
    )
    bundle = exchange_code_for_token(
        client_id="cid",
        client_secret="sec",
        code="auth_code_1",
        redirect_uri="http://localhost:8765/callback",
        transport=transport,
    )
    assert bundle.access_token == "tok_abc"
    assert bundle.refresh_token == "ref_xyz"
    assert bundle.expires_in == 5184000
    assert len(transport.calls) == 1
    body_params = urllib.parse.parse_qs(str(transport.calls[0]["body"]))
    assert body_params["grant_type"] == ["authorization_code"]
    assert body_params["code"] == ["auth_code_1"]


def test_refresh_access_token_failure_raises_oauth_error() -> None:
    transport = StubTransport(
        [
            HttpResponse(
                status_code=400,
                headers={"Content-Type": "application/json"},
                body=json.dumps(
                    {
                        "error": "invalid_request",
                        "error_description": "refresh token expired",
                    }
                ).encode("utf-8"),
            )
        ]
    )
    with pytest.raises(OAuthError, match="refresh token expired"):
        refresh_access_token(
            client_id="cid",
            client_secret="sec",
            refresh_token="expired_ref",
            transport=transport,
        )
