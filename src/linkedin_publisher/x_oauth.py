"""X (Twitter) API v2 OAuth 2.0 with PKCE helpers (zero runtime dependencies)."""

from __future__ import annotations

import base64
import hashlib
import secrets
import urllib.parse
from collections.abc import Sequence
from dataclasses import dataclass

from .http import HttpTransport, UrllibTransport

X_AUTHORIZE_URL = "https://x.com/i/oauth2/authorize"
X_TOKEN_URL = "https://api.x.com/2/oauth2/token"
DEFAULT_X_REDIRECT_URI = "http://localhost:8765/callback"
DEFAULT_X_SCOPES: tuple[str, ...] = ("tweet.read", "tweet.write", "users.read", "offline.access")


class XOAuthError(RuntimeError):
    """Raised when X OAuth 2.0 authorization or token exchange fails."""


@dataclass(frozen=True)
class XTokenBundle:
    access_token: str
    refresh_token: str | None = None
    expires_in: int | None = None
    scope: str | None = None
    token_type: str | None = None


def generate_pkce_pair() -> tuple[str, str]:
    """Generate a RFC 7636 PKCE (code_verifier, S256 code_challenge) tuple."""
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def build_x_authorization_url(
    *,
    client_id: str,
    redirect_uri: str = DEFAULT_X_REDIRECT_URI,
    scopes: Sequence[str] = DEFAULT_X_SCOPES,
    state: str | None = None,
    code_challenge: str | None = None,
) -> tuple[str, str, str]:
    """Build X OAuth 2.0 PKCE consent URL.

    Returns (authorization_url, state, code_verifier). When code_challenge is
    supplied directly, code_verifier is returned as an empty string.
    """
    if not client_id.strip():
        raise XOAuthError("X_CLIENT_ID is required to build the authorization URL.")
    csrf_state = state or secrets.token_urlsafe(16)
    if code_challenge is None:
        verifier, challenge = generate_pkce_pair()
    else:
        verifier, challenge = "", code_challenge

    params = urllib.parse.urlencode(
        {
            "response_type": "code",
            "client_id": client_id.strip(),
            "redirect_uri": redirect_uri,
            "scope": " ".join(scopes),
            "state": csrf_state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
    )
    return f"{X_AUTHORIZE_URL}?{params}", csrf_state, verifier


def _basic_auth_header(client_id: str, client_secret: str) -> str:
    raw = f"{client_id.strip()}:{client_secret.strip()}".encode()
    encoded = base64.b64encode(raw).decode("ascii")
    return f"Basic {encoded}"


def _parse_token_response(status_code: int, text: str, data: object) -> XTokenBundle:
    if status_code >= 400:
        raise XOAuthError(f"X token endpoint error ({status_code}): {text[:400]}")
    if not isinstance(data, dict) or not data.get("access_token"):
        raise XOAuthError(f"Unexpected X token response: {text[:400]}")
    expires_raw = data.get("expires_in")
    expires_in = int(expires_raw) if isinstance(expires_raw, (int, float)) else None
    return XTokenBundle(
        access_token=str(data["access_token"]),
        refresh_token=str(data["refresh_token"]) if data.get("refresh_token") else None,
        expires_in=expires_in,
        scope=str(data["scope"]) if data.get("scope") else None,
        token_type=str(data["token_type"]) if data.get("token_type") else None,
    )


def exchange_x_code_for_token(
    *,
    client_id: str,
    client_secret: str,
    code: str,
    code_verifier: str,
    redirect_uri: str = DEFAULT_X_REDIRECT_URI,
    transport: HttpTransport | None = None,
) -> XTokenBundle:
    """Exchange an X OAuth 2.0 authorization code for access and refresh tokens."""
    tx = transport or UrllibTransport()
    body = urllib.parse.urlencode(
        {
            "grant_type": "authorization_code",
            "code": code.strip(),
            "redirect_uri": redirect_uri,
            "code_verifier": code_verifier.strip(),
        }
    ).encode("utf-8")
    resp = tx.request(
        "POST",
        X_TOKEN_URL,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Authorization": _basic_auth_header(client_id, client_secret),
        },
        body=body,
        timeout=30.0,
    )
    try:
        data = resp.json()
    except ValueError:
        data = {}
    return _parse_token_response(resp.status_code, resp.text, data)


def refresh_x_access_token(
    *,
    client_id: str,
    client_secret: str,
    refresh_token: str,
    transport: HttpTransport | None = None,
) -> XTokenBundle:
    """Refresh an X OAuth 2.0 access token (note: X rotates refresh tokens single-use)."""
    tx = transport or UrllibTransport()
    body = urllib.parse.urlencode(
        {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token.strip(),
        }
    ).encode("utf-8")
    resp = tx.request(
        "POST",
        X_TOKEN_URL,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Authorization": _basic_auth_header(client_id, client_secret),
        },
        body=body,
        timeout=30.0,
    )
    try:
        data = resp.json()
    except ValueError:
        data = {}
    return _parse_token_response(resp.status_code, resp.text, data)
