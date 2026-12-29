"""X (Twitter) API v2 client with smart single-post / thread splitting."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from .http import HttpTransport, UrllibTransport
from .x_oauth import refresh_x_access_token

X_API_BASE = "https://api.x.com/2"
MAX_X_POST_CHARS = 280
DEFAULT_MAX_THREAD_PARTS = 4
_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_WS_RE = re.compile(r"[ \t]+")
_MULTI_NL_RE = re.compile(r"\n{3,}")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")


class XAPIError(RuntimeError):
    """Raised when an X API v2 call fails or returns unexpected output."""


@dataclass(frozen=True)
class XConfig:
    access_token: str | None = None
    refresh_token: str | None = None
    client_id: str | None = None
    client_secret: str | None = None

    @classmethod
    def from_env(cls) -> XConfig:
        def _opt(name: str) -> str | None:
            val = os.environ.get(name, "").strip()
            return val or None

        return cls(
            access_token=_opt("X_ACCESS_TOKEN"),
            refresh_token=_opt("X_REFRESH_TOKEN"),
            client_id=_opt("X_CLIENT_ID"),
            client_secret=_opt("X_CLIENT_SECRET"),
        )

    @property
    def can_refresh(self) -> bool:
        return bool(self.refresh_token and self.client_id and self.client_secret)


@dataclass(frozen=True)
class XPostResult:
    text: str
    dry_run: bool
    status_code: int | None
    tweet_id: str | None
    tweet_url: str | None
    payload: dict[str, Any]


def strip_urls(text: str) -> str:
    """Remove http(s) URLs so X posts qualify for the $0.015 link-free rate."""
    cleaned = _URL_RE.sub("", text)
    cleaned = _WS_RE.sub(" ", cleaned)
    cleaned = "\n".join(line.strip() for line in cleaned.splitlines())
    cleaned = _MULTI_NL_RE.sub("\n\n", cleaned)
    return cleaned.strip()


def _truncate_word_safe(text: str, limit: int) -> str:
    cleaned = text.strip()
    if len(cleaned) <= limit:
        return cleaned
    if limit <= 3:
        return cleaned[:limit]
    cut = cleaned[: limit - 3]
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip(" ,;:-") + "..."


def _pack_chunks(units: Sequence[str], max_len: int) -> list[str]:
    chunks: list[str] = []
    current = ""
    for raw_unit in units:
        unit = raw_unit.strip()
        if not unit:
            continue
        if len(unit) > max_len:
            words = unit.split()
            buf = ""
            for word in words:
                candidate = f"{buf} {word}".strip() if buf else word
                if len(candidate) <= max_len:
                    buf = candidate
                else:
                    if buf:
                        chunks.append(buf)
                    buf = word[:max_len]
            if buf:
                unit = buf
            else:
                continue

        candidate = f"{current}\n\n{unit}".strip() if current else unit
        if len(candidate) <= max_len:
            current = candidate
        else:
            if current:
                chunks.append(current)
            current = unit
    if current:
        chunks.append(current)
    return chunks


def split_into_x_posts(
    text: str,
    *,
    max_chars: int = MAX_X_POST_CHARS,
    max_parts: int = DEFAULT_MAX_THREAD_PARTS,
    include_links: bool = False,
) -> list[str]:
    """Convert text into either 1 punchy X post or a numbered thread (<= 280 chars each)."""
    cleaned = text.strip() if include_links else strip_urls(text)
    if not cleaned:
        return []
    if len(cleaned) <= max_chars:
        return [cleaned]

    # Reserve room for " 1/4" thread numbering suffix on multi-part posts.
    reserve = 6
    body_limit = max(40, max_chars - reserve)

    paragraphs = [p.strip() for p in re.split(r"\n{2,}", cleaned) if p.strip()]
    units: list[str] = []
    for para in paragraphs:
        if len(para) <= body_limit:
            units.append(para)
        else:
            sentences = _SENTENCE_SPLIT_RE.split(para)
            units.extend(s.strip() for s in sentences if s.strip())

    raw_chunks = _pack_chunks(units, body_limit)
    if not raw_chunks:
        return [_truncate_word_safe(cleaned, max_chars)]

    if len(raw_chunks) > max_parts:
        kept = raw_chunks[:max_parts]
        kept[-1] = _truncate_word_safe(kept[-1], body_limit)
        raw_chunks = kept

    if len(raw_chunks) == 1:
        return [raw_chunks[0]]

    total = len(raw_chunks)
    return [f"{part} {idx}/{total}" for idx, part in enumerate(raw_chunks, start=1)]


def normalize_x_posts(
    candidates: Sequence[str],
    *,
    fallback_text: str = "",
    max_chars: int = MAX_X_POST_CHARS,
    max_parts: int = DEFAULT_MAX_THREAD_PARTS,
    include_links: bool = False,
) -> list[str]:
    """Clean LLM-supplied X post(s) or fall back to splitting the LinkedIn copy."""
    cleaned_parts: list[str] = []
    for raw in candidates:
        part = str(raw).strip() if include_links else strip_urls(str(raw))
        if part:
            cleaned_parts.append(part)

    if not cleaned_parts:
        return split_into_x_posts(
            fallback_text,
            max_chars=max_chars,
            max_parts=max_parts,
            include_links=include_links,
        )

    if len(cleaned_parts) == 1:
        return split_into_x_posts(
            cleaned_parts[0],
            max_chars=max_chars,
            max_parts=max_parts,
            include_links=include_links,
        )

    limited = cleaned_parts[:max_parts]
    total = len(limited)
    out: list[str] = []
    for idx, part in enumerate(limited, start=1):
        suffix = f" {idx}/{total}"
        if re.search(rf"\b{idx}/{total}\b", part):
            out.append(_truncate_word_safe(part, max_chars))
        else:
            out.append(f"{_truncate_word_safe(part, max_chars - len(suffix))}{suffix}")
    return out


class XClient:
    """Minimal official X API v2 client with automatic OAuth 2.0 refresh rotation."""

    def __init__(self, config: XConfig, transport: HttpTransport | None = None) -> None:
        self.config = config
        self.transport = transport or UrllibTransport()
        self._access_token = config.access_token
        self.latest_refresh_token = config.refresh_token

    def _refresh(self) -> str:
        if (
            not self.latest_refresh_token
            or not self.config.client_id
            or not self.config.client_secret
        ):
            raise XAPIError(
                "Cannot refresh X access token: X_REFRESH_TOKEN, X_CLIENT_ID, and "
                "X_CLIENT_SECRET are required."
            )
        bundle = refresh_x_access_token(
            client_id=self.config.client_id,
            client_secret=self.config.client_secret,
            refresh_token=self.latest_refresh_token,
            transport=self.transport,
        )
        self._access_token = bundle.access_token
        if bundle.refresh_token:
            self.latest_refresh_token = bundle.refresh_token
        return bundle.access_token

    def _ensure_token(self) -> str:
        if self._access_token:
            return self._access_token
        if self.config.can_refresh:
            return self._refresh()
        raise XAPIError(
            "X credentials missing. Set X_ACCESS_TOKEN or "
            "(X_REFRESH_TOKEN + X_CLIENT_ID + X_CLIENT_SECRET)."
        )

    def _request_with_refresh(
        self,
        method: str,
        path: str,
        *,
        payload: dict[str, Any] | None = None,
    ) -> tuple[int, dict[str, Any], str]:
        token = self._ensure_token()
        url = f"{X_API_BASE}{path}"
        body = json.dumps(payload).encode("utf-8") if payload is not None else None

        for attempt in range(2):
            headers = {"Authorization": f"Bearer {token}"}
            if body is not None:
                headers["Content-Type"] = "application/json"
            resp = self.transport.request(method, url, headers=headers, body=body, timeout=30.0)
            if resp.status_code == 401 and attempt == 0 and self.latest_refresh_token:
                token = self._refresh()
                continue
            try:
                data = resp.json()
            except ValueError:
                data = {}
            if not isinstance(data, dict):
                data = {}
            return resp.status_code, data, resp.text

        raise XAPIError("X API authentication failed after token refresh.")

    def get_me(self) -> dict[str, Any]:
        status, data, text = self._request_with_refresh("GET", "/users/me")
        if status >= 400:
            raise XAPIError(f"X API /users/me error ({status}): {text[:400]}")
        user = data.get("data")
        if not isinstance(user, dict):
            raise XAPIError(f"Unexpected /users/me response: {text[:400]}")
        return user

    def create_post(
        self,
        text: str,
        *,
        reply_to_id: str | None = None,
        dry_run: bool = False,
    ) -> XPostResult:
        cleaned = text.strip()
        if not cleaned:
            raise XAPIError("X post text cannot be empty.")
        if len(cleaned) > MAX_X_POST_CHARS:
            raise XAPIError(
                f"X post exceeds {MAX_X_POST_CHARS} characters ({len(cleaned)} chars)."
            )
        payload: dict[str, Any] = {"text": cleaned}
        if reply_to_id:
            payload["reply"] = {"in_reply_to_tweet_id": reply_to_id}

        if dry_run:
            return XPostResult(
                text=cleaned,
                dry_run=True,
                status_code=None,
                tweet_id=None,
                tweet_url=None,
                payload=payload,
            )

        status, data, raw = self._request_with_refresh("POST", "/tweets", payload=payload)
        if status >= 400:
            raise XAPIError(f"X API POST /tweets error ({status}): {raw[:400]}")
        created = data.get("data") if isinstance(data, dict) else None
        tweet_id = str(created.get("id") or "").strip() if isinstance(created, dict) else None
        tweet_url = f"https://x.com/i/web/status/{tweet_id}" if tweet_id else None
        return XPostResult(
            text=cleaned,
            dry_run=False,
            status_code=status,
            tweet_id=tweet_id or None,
            tweet_url=tweet_url,
            payload=payload,
        )

    def publish_thread(
        self,
        posts: Sequence[str],
        *,
        dry_run: bool = False,
    ) -> list[XPostResult]:
        if not posts:
            raise XAPIError("Cannot publish empty X thread.")
        results: list[XPostResult] = []
        parent_id: str | None = None
        for idx, text in enumerate(posts):
            res = self.create_post(
                text,
                reply_to_id=parent_id if not dry_run else (f"<id-of-part-{idx}>" if idx else None),
                dry_run=dry_run,
            )
            results.append(res)
            if not dry_run:
                if not res.tweet_id:
                    raise XAPIError("X API did not return tweet id for thread chaining.")
                parent_id = res.tweet_id
        return results
