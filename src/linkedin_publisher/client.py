"""Official LinkedIn REST API client (OpenID userinfo, Images API, Posts API)."""

from __future__ import annotations

import json
import mimetypes
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import ConfigError, LinkedInConfig
from .http import HttpResponse, HttpTransport, UrllibTransport
from .oauth import refresh_access_token

USERINFO_URL = "https://api.linkedin.com/v2/userinfo"
POSTS_URL = "https://api.linkedin.com/rest/posts"
IMAGES_INITIALIZE_URL = "https://api.linkedin.com/rest/images?action=initializeUpload"
MAX_COMMENTARY_CHARS = 3000
VALID_VISIBILITIES = frozenset({"PUBLIC", "CONNECTIONS", "LOGGED_IN"})
ALLOWED_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif"}


class LinkedInAPIError(RuntimeError):
    """Raised when a LinkedIn API call fails."""

    def __init__(self, status_code: int, message: str, payload: Any = None) -> None:
        super().__init__(f"LinkedIn API error ({status_code}): {message}")
        self.status_code = status_code
        self.payload = payload


@dataclass(frozen=True)
class UserProfile:
    sub: str
    name: str
    email: str | None = None
    picture: str | None = None
    locale: str | None = None

    @property
    def person_urn(self) -> str:
        return f"urn:li:person:{self.sub}"


@dataclass(frozen=True)
class ArticleAttachment:
    source: str
    title: str
    description: str = ""
    thumbnail_urn: str | None = None


@dataclass(frozen=True)
class PostDraft:
    commentary: str
    visibility: str = "PUBLIC"
    image_path: Path | None = None
    image_alt_text: str | None = None
    article: ArticleAttachment | None = None
    disable_reshare: bool = False

    def validate(self) -> None:
        text = self.commentary.strip()
        if not text:
            raise ValueError("Post commentary cannot be empty.")
        if len(text) > MAX_COMMENTARY_CHARS:
            raise ValueError(
                f"Post commentary exceeds LinkedIn's {MAX_COMMENTARY_CHARS}-character limit "
                f"({len(text)} chars)."
            )
        if self.visibility not in VALID_VISIBILITIES:
            raise ValueError(
                f"Invalid visibility '{self.visibility}'. Must be one of: "
                f"{', '.join(sorted(VALID_VISIBILITIES))}."
            )
        if self.image_path is not None and self.article is not None:
            raise ValueError("Choose either image_path or article attachment, not both.")
        if self.image_path is not None:
            if not self.image_path.is_file():
                raise ValueError(f"Image file not found: {self.image_path}")
            if self.image_path.suffix.lower() not in ALLOWED_IMAGE_EXTENSIONS:
                raise ValueError(
                    f"Unsupported image extension '{self.image_path.suffix}'. "
                    f"Allowed: {', '.join(sorted(ALLOWED_IMAGE_EXTENSIONS))}."
                )


@dataclass(frozen=True)
class PublishResult:
    post_urn: str | None
    post_url: str | None
    dry_run: bool
    payload: dict[str, Any]
    status_code: int = 201


class LinkedInClient:
    """Thin, strict client for LinkedIn OIDC userinfo, Images API, and /rest/posts."""

    def __init__(
        self,
        config: LinkedInConfig,
        transport: HttpTransport | None = None,
    ) -> None:
        self.config = config
        self.transport = transport or UrllibTransport()
        self._access_token: str | None = config.access_token

    def _rest_headers(
        self,
        token: str,
        content_type: str | None = "application/json",
    ) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {token}",
            "X-Restli-Protocol-Version": "2.0.0",
            "Linkedin-Version": self.config.api_version,
            "Accept": "application/json",
        }
        if content_type:
            headers["Content-Type"] = content_type
        return headers

    def ensure_access_token(self, force_refresh: bool = False) -> str:
        if self._access_token and not force_refresh:
            return self._access_token
        if self.config.can_refresh:
            bundle = refresh_access_token(
                client_id=self.config.client_id or "",
                client_secret=self.config.client_secret or "",
                refresh_token=self.config.refresh_token or "",
                transport=self.transport,
            )
            self._access_token = bundle.access_token
            return self._access_token
        raise ConfigError(
            "Missing LinkedIn credentials. Set LINKEDIN_ACCESS_TOKEN (or "
            "LINKEDIN_REFRESH_TOKEN + LINKEDIN_CLIENT_ID + LINKEDIN_CLIENT_SECRET)."
        )

    def _request_with_refresh(
        self,
        method: str,
        url: str,
        *,
        headers_builder: Any,
        body: bytes | None = None,
    ) -> HttpResponse:
        token = self.ensure_access_token()
        response = self.transport.request(
            method=method,
            url=url,
            headers=headers_builder(token),
            body=body,
        )
        if response.status_code == 401 and self.config.can_refresh:
            token = self.ensure_access_token(force_refresh=True)
            response = self.transport.request(
                method=method,
                url=url,
                headers=headers_builder(token),
                body=body,
            )
        return response

    @staticmethod
    def _parse_error(response: HttpResponse) -> tuple[str, Any]:
        try:
            payload = response.json()
            if isinstance(payload, dict):
                msg = str(
                    payload.get("message")
                    or payload.get("error_description")
                    or payload.get("error")
                    or response.text
                )
                return msg, payload
            return response.text, payload
        except ValueError:
            return response.text, None

    def get_userinfo(self) -> UserProfile:
        response = self._request_with_refresh(
            "GET",
            USERINFO_URL,
            headers_builder=lambda tok: {
                "Authorization": f"Bearer {tok}",
                "Accept": "application/json",
            },
        )
        if response.status_code != 200:
            msg, payload = self._parse_error(response)
            raise LinkedInAPIError(response.status_code, msg, payload)

        data = response.json()
        sub = data.get("sub")
        if not sub:
            raise LinkedInAPIError(200, "userinfo response missing 'sub' member ID.", data)
        locale_val = data.get("locale")
        if isinstance(locale_val, dict):
            lang = locale_val.get("language", "")
            country = locale_val.get("country", "")
            locale_str = f"{lang}-{country}".strip("-") or None
        else:
            locale_str = str(locale_val) if locale_val else None

        return UserProfile(
            sub=str(sub),
            name=str(data.get("name", "")),
            email=data.get("email"),
            picture=data.get("picture"),
            locale=locale_str,
        )

    def resolve_author_urn(self) -> str:
        if self.config.person_urn:
            return self.config.person_urn
        return self.get_userinfo().person_urn

    def upload_image(self, owner_urn: str, image_path: Path) -> str:
        init_body = json.dumps({"initializeUploadRequest": {"owner": owner_urn}}).encode("utf-8")
        init_resp = self._request_with_refresh(
            "POST",
            IMAGES_INITIALIZE_URL,
            headers_builder=lambda tok: self._rest_headers(tok),
            body=init_body,
        )
        if init_resp.status_code not in (200, 201):
            msg, payload = self._parse_error(init_resp)
            raise LinkedInAPIError(init_resp.status_code, msg, payload)

        init_data = init_resp.json().get("value", {})
        upload_url = init_data.get("uploadUrl")
        image_urn = init_data.get("image")
        if not upload_url or not image_urn:
            raise LinkedInAPIError(
                init_resp.status_code,
                "initializeUpload response missing uploadUrl or image URN.",
                init_resp.json(),
            )

        mime_type, _ = mimetypes.guess_type(str(image_path))
        image_bytes = image_path.read_bytes()
        put_resp = self.transport.request(
            method="PUT",
            url=upload_url,
            headers={"Content-Type": mime_type or "application/octet-stream"},
            body=image_bytes,
            timeout=60.0,
        )
        if put_resp.status_code not in (200, 201):
            msg, payload = self._parse_error(put_resp)
            raise LinkedInAPIError(
                put_resp.status_code,
                f"Image binary upload failed: {msg}",
                payload,
            )

        return str(image_urn)

    def build_post_payload(
        self,
        author_urn: str,
        draft: PostDraft,
        uploaded_image_urn: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "author": author_urn,
            "commentary": draft.commentary.strip(),
            "visibility": draft.visibility,
            "distribution": {
                "feedDistribution": "MAIN_FEED",
                "targetEntities": [],
                "thirdPartyDistributionChannels": [],
            },
            "lifecycleState": "PUBLISHED",
            "isReshareDisabledByAuthor": draft.disable_reshare,
        }
        if uploaded_image_urn is not None:
            media_obj: dict[str, Any] = {"id": uploaded_image_urn}
            if draft.image_alt_text:
                media_obj["altText"] = draft.image_alt_text.strip()
            payload["content"] = {"media": media_obj}
        elif draft.article is not None:
            article_obj: dict[str, Any] = {
                "source": draft.article.source,
                "title": draft.article.title,
                "description": draft.article.description,
            }
            if draft.article.thumbnail_urn:
                article_obj["thumbnail"] = draft.article.thumbnail_urn
            payload["content"] = {"article": article_obj}
        return payload

    def create_post(self, draft: PostDraft, dry_run: bool = False) -> PublishResult:
        draft.validate()

        if dry_run:
            author_urn = self.config.person_urn
            if author_urn is None and (self._access_token or self.config.can_refresh):
                author_urn = self.resolve_author_urn()
            author_urn = author_urn or "urn:li:person:<RESOLVED_AT_RUNTIME>"
            simulated_img = (
                "urn:li:image:<UPLOADED_AT_RUNTIME>" if draft.image_path is not None else None
            )
            payload = self.build_post_payload(author_urn, draft, uploaded_image_urn=simulated_img)
            return PublishResult(
                post_urn=None,
                post_url=None,
                dry_run=True,
                payload=payload,
                status_code=0,
            )

        author_urn = self.resolve_author_urn()
        uploaded_image_urn = (
            self.upload_image(author_urn, draft.image_path)
            if draft.image_path is not None
            else None
        )
        payload = self.build_post_payload(author_urn, draft, uploaded_image_urn=uploaded_image_urn)
        body = json.dumps(payload).encode("utf-8")

        response = self._request_with_refresh(
            "POST",
            POSTS_URL,
            headers_builder=lambda tok: self._rest_headers(tok),
            body=body,
        )
        if response.status_code not in (200, 201):
            msg, err_payload = self._parse_error(response)
            raise LinkedInAPIError(response.status_code, msg, err_payload)

        post_urn = response.header("x-restli-id")
        post_url = f"https://www.linkedin.com/feed/update/{post_urn}/" if post_urn else None
        return PublishResult(
            post_urn=post_urn,
            post_url=post_url,
            dry_run=False,
            payload=payload,
            status_code=response.status_code,
        )
