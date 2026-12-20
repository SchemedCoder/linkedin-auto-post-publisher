"""LinkedIn OAuth 2.0 + OpenID Connect helpers (Authorization Code & Refresh Token flows)."""

from __future__ import annotations

import html
import http.server
import secrets
import threading
import urllib.parse
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from .http import HttpTransport, UrllibTransport

AUTHORIZATION_ENDPOINT = "https://www.linkedin.com/oauth/v2/authorization"
TOKEN_ENDPOINT = "https://www.linkedin.com/oauth/v2/accessToken"
DEFAULT_SCOPES: tuple[str, ...] = ("openid", "profile", "w_member_social")


class OAuthError(RuntimeError):
    """Raised when LinkedIn OAuth authorization or token exchange fails."""


@dataclass(frozen=True)
class TokenBundle:
    access_token: str
    expires_in: int
    refresh_token: str | None = None
    refresh_token_expires_in: int | None = None
    scope: str | None = None
    id_token: str | None = None

    @classmethod
    def from_payload(cls, payload: dict[str, Any]) -> TokenBundle:
        token = payload.get("access_token")
        if not token or not isinstance(token, str):
            raise OAuthError("Token response did not include an access_token.")
        return cls(
            access_token=token,
            expires_in=int(payload.get("expires_in", 0)),
            refresh_token=payload.get("refresh_token"),
            refresh_token_expires_in=(
                int(payload["refresh_token_expires_in"])
                if payload.get("refresh_token_expires_in") is not None
                else None
            ),
            scope=payload.get("scope"),
            id_token=payload.get("id_token"),
        )


def build_authorization_url(
    client_id: str,
    redirect_uri: str,
    scopes: Sequence[str] = DEFAULT_SCOPES,
    state: str | None = None,
) -> tuple[str, str]:
    if not client_id.strip():
        raise OAuthError("client_id is required to build a LinkedIn authorization URL.")
    if not redirect_uri.strip():
        raise OAuthError("redirect_uri is required to build a LinkedIn authorization URL.")

    csrf_state = state or secrets.token_urlsafe(24)
    scope_str = " ".join(s.strip() for s in scopes if s.strip())
    if not scope_str:
        raise OAuthError("At least one OAuth scope is required.")

    query = urllib.parse.urlencode(
        {
            "response_type": "code",
            "client_id": client_id.strip(),
            "redirect_uri": redirect_uri.strip(),
            "state": csrf_state,
            "scope": scope_str,
        }
    )
    return f"{AUTHORIZATION_ENDPOINT}?{query}", csrf_state


def _post_token_form(transport: HttpTransport, params: dict[str, str]) -> TokenBundle:
    encoded = urllib.parse.urlencode(params).encode("utf-8")
    response = transport.request(
        method="POST",
        url=TOKEN_ENDPOINT,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
        },
        body=encoded,
    )
    try:
        payload = response.json()
    except ValueError as exc:
        raise OAuthError(
            f"LinkedIn OAuth endpoint returned non-JSON HTTP {response.status_code}."
        ) from exc

    if response.status_code != 200:
        err = payload.get("error", "oauth_error")
        desc = payload.get("error_description") or response.text
        raise OAuthError(f"LinkedIn OAuth failed ({response.status_code} {err}): {desc}")

    return TokenBundle.from_payload(payload)


def exchange_code_for_token(
    client_id: str,
    client_secret: str,
    code: str,
    redirect_uri: str,
    transport: HttpTransport | None = None,
) -> TokenBundle:
    if not all([client_id.strip(), client_secret.strip(), code.strip(), redirect_uri.strip()]):
        raise OAuthError(
            "client_id, client_secret, code, and redirect_uri are required for code exchange."
        )
    client = transport or UrllibTransport()
    return _post_token_form(
        client,
        {
            "grant_type": "authorization_code",
            "code": code.strip(),
            "redirect_uri": redirect_uri.strip(),
            "client_id": client_id.strip(),
            "client_secret": client_secret.strip(),
        },
    )


def refresh_access_token(
    client_id: str,
    client_secret: str,
    refresh_token: str,
    transport: HttpTransport | None = None,
) -> TokenBundle:
    if not all([client_id.strip(), client_secret.strip(), refresh_token.strip()]):
        raise OAuthError(
            "client_id, client_secret, and refresh_token are required to refresh access tokens."
        )
    client = transport or UrllibTransport()
    return _post_token_form(
        client,
        {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token.strip(),
            "client_id": client_id.strip(),
            "client_secret": client_secret.strip(),
        },
    )


def wait_for_oauth_callback(
    redirect_uri: str,
    expected_state: str,
    timeout_seconds: float = 180.0,
) -> str:
    """Run an ephemeral loopback HTTP server to receive the LinkedIn OAuth redirect code."""
    parsed = urllib.parse.urlparse(redirect_uri)
    host = parsed.hostname or "localhost"
    if host not in {"localhost", "127.0.0.1"}:
        raise OAuthError(
            f"Local callback server only supports localhost/127.0.0.1 redirect URIs, got '{host}'."
        )
    port = parsed.port or 8765
    expected_path = parsed.path or "/"

    captured: dict[str, str] = {}
    done_event = threading.Event()

    class _CallbackHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            req_url = urllib.parse.urlparse(self.path)
            if req_url.path != expected_path:
                self.send_response(404)
                self.end_headers()
                return

            params = urllib.parse.parse_qs(req_url.query)
            if "error" in params:
                err = params.get("error", ["unknown"])[0]
                desc = params.get("error_description", [""])[0]
                captured["error"] = f"{err}: {desc}".strip(": ")
                err_html = html.escape(captured["error"])
                self._write_html(
                    400,
                    f"<h2>LinkedIn Authorization Failed</h2><p>{err_html}</p>",
                )
                done_event.set()
                return

            state_vals = params.get("state", [])
            code_vals = params.get("code", [])
            received_state = state_vals[0] if state_vals else ""
            if not secrets.compare_digest(received_state, expected_state):
                captured["error"] = "State mismatch (possible CSRF)."
                self._write_html(400, "<h2>State Mismatch</h2><p>Authorization aborted.</p>")
                done_event.set()
                return

            if not code_vals or not code_vals[0]:
                captured["error"] = "Missing authorization code in callback."
                self._write_html(400, "<h2>Missing Code</h2><p>No authorization code found.</p>")
                done_event.set()
                return

            captured["code"] = code_vals[0]
            self._write_html(
                200,
                "<h2>LinkedIn Authorization Successful</h2>"
                "<p>You can close this tab and return to your terminal.</p>",
            )
            done_event.set()

        def _write_html(self, status: int, body: str) -> None:
            data = f"<!doctype html><html><body>{body}</body></html>".encode()
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    server = http.server.HTTPServer((host, port), _CallbackHandler)
    server.timeout = 0.5
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        if not done_event.wait(timeout=timeout_seconds):
            raise OAuthError(f"Timed out after {int(timeout_seconds)}s waiting for OAuth callback.")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)

    if "error" in captured:
        raise OAuthError(captured["error"])
    return captured["code"]
