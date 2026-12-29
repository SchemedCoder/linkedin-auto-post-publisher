"""Command-line interface for LinkedIn OAuth setup and automated publishing."""

from __future__ import annotations

import argparse
import json
import os
import sys
import webbrowser
from collections.abc import Sequence
from pathlib import Path

from .client import LinkedInAPIError, LinkedInClient, PostDraft
from .config import ConfigError, LinkedInConfig
from .drafter import (
    DraftError,
    choose_next_pillar,
    generate_market_draft,
    load_history,
    record_draft,
    save_draft_markdown,
    save_history,
)
from .github_source import GitHubRepoError
from .mailer import MailerError, SmtpConfig, send_draft_email
from .oauth import (
    DEFAULT_SCOPES,
    OAuthError,
    build_authorization_url,
    exchange_code_for_token,
    wait_for_oauth_callback,
)
from .publisher import (
    CatalogError,
    load_catalog,
    publish_github_repo,
    publish_next_from_catalog,
)
from .signals import PILLARS, collect_market_signals
from .x_client import (
    DEFAULT_MAX_THREAD_PARTS,
    XAPIError,
    XClient,
    XConfig,
    normalize_x_posts,
    split_into_x_posts,
)
from .x_oauth import (
    DEFAULT_X_REDIRECT_URI,
    DEFAULT_X_SCOPES,
    XOAuthError,
    build_x_authorization_url,
    exchange_x_code_for_token,
)


def _parse_int_days(raw: str) -> int:
    try:
        value = float(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid int value: {raw!r}") from exc
    if not value.is_integer() or value < 1:
        raise argparse.ArgumentTypeError(f"days must be a positive integer, got {raw!r}")
    return int(value)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="linkedin-publish",
        description="Official LinkedIn Posts API (OAuth 2.0 + /rest/posts) publisher.",
    )
    parser.add_argument(
        "--dotenv",
        default=".env",
        help="Path to optional .env file (default: .env).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    auth_url_p = sub.add_parser("auth-url", help="Print the LinkedIn OAuth 2.0 consent URL.")
    auth_url_p.add_argument(
        "--scopes",
        nargs="+",
        default=list(DEFAULT_SCOPES),
        help="OAuth scopes (default: openid profile w_member_social).",
    )

    ex_p = sub.add_parser("exchange-code", help="Exchange an OAuth authorization code for tokens.")
    ex_p.add_argument("--code", required=True, help="Authorization code returned by LinkedIn.")

    login_p = sub.add_parser(
        "oauth-login",
        help="Run a local callback server to complete LinkedIn OAuth 2.0 in one step.",
    )
    login_p.add_argument(
        "--no-browser",
        action="store_true",
        help="Do not open browser automatically.",
    )
    login_p.add_argument("--timeout", type=float, default=180.0, help="Callback wait timeout (s).")
    login_p.add_argument(
        "--scopes",
        nargs="+",
        default=list(DEFAULT_SCOPES),
        help="OAuth scopes (default: openid profile w_member_social).",
    )

    sub.add_parser("whoami", help="Verify LinkedIn token via /v2/userinfo and print person URN.")

    text_p = sub.add_parser("post-text", help="Publish a custom post (with optional image).")
    text_p.add_argument("--text", required=True, help="Post commentary text (<= 3000 chars).")
    text_p.add_argument("--image", default=None, help="Optional path to .png/.jpg/.gif image.")
    text_p.add_argument("--alt-text", default=None, help="Optional image alt text.")
    text_p.add_argument(
        "--visibility",
        default="PUBLIC",
        choices=("PUBLIC", "CONNECTIONS", "LOGGED_IN"),
    )
    text_p.add_argument("--dry-run", action="store_true", help="Preview payload without posting.")

    repo_p = sub.add_parser(
        "post-repo",
        help="Generate and publish a post from a public GitHub repo.",
    )
    repo_p.add_argument("--repo", required=True, help="GitHub repository name.")
    repo_p.add_argument(
        "--owner",
        default=None,
        help="GitHub owner (default: GITHUB_OWNER or SchemedCoder).",
    )
    repo_p.add_argument("--note", default=None, help="Optional intro note prepended to post.")
    repo_p.add_argument(
        "--visibility",
        default="PUBLIC",
        choices=("PUBLIC", "CONNECTIONS", "LOGGED_IN"),
    )
    repo_p.add_argument("--dry-run", action="store_true", help="Preview payload without posting.")

    next_p = sub.add_parser(
        "publish-next",
        help="Publish the next queued project from catalog.json.",
    )
    next_p.add_argument("--catalog", default="posts/catalog.json", help="Path to catalog JSON.")
    next_p.add_argument("--state", default="posts/state.json", help="Path to state JSON.")
    next_p.add_argument("--slug", default=None, help="Specific catalog slug to publish.")
    next_p.add_argument("--dry-run", action="store_true", help="Preview payload without posting.")

    val_p = sub.add_parser(
        "validate-catalog",
        help="Validate posts/catalog.json formatting and limits.",
    )
    val_p.add_argument("--catalog", default="posts/catalog.json", help="Path to catalog JSON.")

    draft_p = sub.add_parser(
        "draft-market-post",
        help="Collect public market signals, draft a LinkedIn post, and optionally email it.",
    )
    draft_p.add_argument(
        "--profile",
        default="profile/profile.md",
        help="Path to profile & voice markdown file.",
    )
    draft_p.add_argument(
        "--history",
        default="drafts/history.json",
        help="Path to draft history JSON (pillar rotation & deduplication).",
    )
    draft_p.add_argument(
        "--out-dir",
        default="drafts",
        help="Directory to write generated markdown drafts.",
    )
    draft_p.add_argument(
        "--pillar",
        default=None,
        choices=PILLARS,
        help="Optional pillar override (default: auto-rotate).",
    )
    draft_p.add_argument(
        "--topic",
        default=None,
        help="Optional custom topic or angle to prioritize in the generated post.",
    )
    draft_p.add_argument(
        "--days",
        type=_parse_int_days,
        default=7,
        help="Lookback window in days for public market signals (default: 7).",
    )
    draft_p.add_argument(
        "--max-signals",
        type=int,
        default=6,
        help="Maximum market signals to pass to the drafter (default: 6).",
    )
    draft_p.add_argument(
        "--llm-provider",
        default="auto",
        choices=("auto", "gemini", "openai", "template"),
        help="Draft generator backend (default: auto).",
    )
    draft_p.add_argument(
        "--send-email",
        action="store_true",
        help="Email the generated draft for review via SMTP.",
    )
    draft_p.add_argument(
        "--repo-url",
        default=None,
        help="Repository URL included in email instructions.",
    )
    draft_p.add_argument(
        "--output-json",
        default=None,
        help="Optional path to write the generated draft JSON output.",
    )
    draft_p.add_argument(
        "--summary-file",
        default=None,
        help="Optional markdown file (e.g. $GITHUB_STEP_SUMMARY) to append the draft to.",
    )
    draft_p.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview draft JSON without saving files or sending email.",
    )

    x_auth_p = sub.add_parser(
        "x-auth-url",
        help="Print the X (Twitter) OAuth 2.0 PKCE consent URL.",
    )
    x_auth_p.add_argument(
        "--scopes",
        nargs="+",
        default=list(DEFAULT_X_SCOPES),
        help="X OAuth 2.0 scopes (default: tweet.read tweet.write users.read offline.access).",
    )

    x_ex_p = sub.add_parser(
        "x-exchange-code",
        help="Exchange an X OAuth 2.0 authorization code for access and refresh tokens.",
    )
    x_ex_p.add_argument("--code", required=True, help="Authorization code from X redirect URL.")
    x_ex_p.add_argument("--verifier", required=True, help="PKCE code_verifier from x-auth-url.")

    sub.add_parser("x-whoami", help="Verify X credentials via GET /2/users/me.")

    x_post_p = sub.add_parser(
        "post-x",
        help="Post a single tweet (<= 280 chars) or smart thread to X (Twitter) API v2.",
    )
    x_post_p.add_argument("--text", default=None, help="Raw text to condense or split into posts.")
    x_post_p.add_argument(
        "--from-draft-json",
        default=None,
        help="Path to JSON output from draft-market-post (uses x_posts).",
    )
    x_post_p.add_argument(
        "--max-parts",
        type=int,
        default=DEFAULT_MAX_THREAD_PARTS,
        help=f"Maximum tweets in an auto-split thread (default: {DEFAULT_MAX_THREAD_PARTS}).",
    )
    x_post_p.add_argument(
        "--include-links",
        action="store_true",
        help="Keep URLs in X posts ($0.20/tweet vs $0.015 without links).",
    )
    x_post_p.add_argument(
        "--write-refresh-token",
        default=None,
        help="Optional file path to save the rotated X_REFRESH_TOKEN without logging it.",
    )
    x_post_p.add_argument("--dry-run", action="store_true", help="Preview tweets without posting.")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    try:
        config = LinkedInConfig.from_env(dotenv_path=args.dotenv)

        if args.command == "validate-catalog":
            entries = load_catalog(args.catalog)
            print(f"Validated {len(entries)} catalog entries in {args.catalog}.")
            for entry in entries:
                print(f"  - {entry.slug}: {len(entry.to_commentary())} chars -> {entry.repo_url}")
            return 0

        if args.command == "auth-url":
            if not config.client_id:
                raise ConfigError("LINKEDIN_CLIENT_ID is required for auth-url.")
            url, state = build_authorization_url(
                client_id=config.client_id,
                redirect_uri=config.redirect_uri,
                scopes=args.scopes,
            )
            print(f"Authorization URL:\n{url}\n\nState (verify on callback): {state}")
            return 0

        if args.command == "exchange-code":
            if not config.client_id or not config.client_secret:
                raise ConfigError("LINKEDIN_CLIENT_ID and LINKEDIN_CLIENT_SECRET are required.")
            bundle = exchange_code_for_token(
                client_id=config.client_id,
                client_secret=config.client_secret,
                code=args.code,
                redirect_uri=config.redirect_uri,
            )
            print(
                json.dumps(
                    {
                        "access_token": bundle.access_token,
                        "expires_in": bundle.expires_in,
                        "refresh_token": bundle.refresh_token,
                        "refresh_token_expires_in": bundle.refresh_token_expires_in,
                        "scope": bundle.scope,
                    },
                    indent=2,
                )
            )
            return 0

        if args.command == "oauth-login":
            if not config.client_id or not config.client_secret:
                raise ConfigError("LINKEDIN_CLIENT_ID and LINKEDIN_CLIENT_SECRET are required.")
            url, state = build_authorization_url(
                client_id=config.client_id,
                redirect_uri=config.redirect_uri,
                scopes=args.scopes,
            )
            print(f"Open this URL in your browser to authorize:\n{url}\n")
            if not args.no_browser:
                webbrowser.open(url)
            code = wait_for_oauth_callback(
                redirect_uri=config.redirect_uri,
                expected_state=state,
                timeout_seconds=args.timeout,
            )
            bundle = exchange_code_for_token(
                client_id=config.client_id,
                client_secret=config.client_secret,
                code=code,
                redirect_uri=config.redirect_uri,
            )
            tmp_cfg = LinkedInConfig(
                access_token=bundle.access_token,
                api_version=config.api_version,
            )
            profile = LinkedInClient(tmp_cfg).get_userinfo()
            print("Authenticated successfully!")
            print(f"Name: {profile.name}")
            print(f"Person URN: {profile.person_urn}")
            print(f"LINKEDIN_ACCESS_TOKEN={bundle.access_token}")
            if bundle.refresh_token:
                print(f"LINKEDIN_REFRESH_TOKEN={bundle.refresh_token}")
            return 0

        if args.command == "draft-market-post":
            profile_path = Path(args.profile)
            if not profile_path.is_file():
                raise DraftError(f"Profile guide not found: '{profile_path}'.")
            profile_md = profile_path.read_text(encoding="utf-8")
            history = load_history(args.history)
            pillar = args.pillar or choose_next_pillar(history.last_pillar)
            recent_titles = [
                str(item.get("title") or "")
                for item in history.drafts
                if item.get("title")
            ]
            signals = collect_market_signals(
                pillar,
                days=args.days,
                max_signals=args.max_signals,
                exclude_urls=history.used_urls,
                github_token=config.github_token,
            )
            draft = generate_market_draft(
                profile_markdown=profile_md,
                pillar=pillar,
                signals=signals,
                recent_titles=recent_titles,
                topic=args.topic,
                provider=args.llm_provider,
            )
            draft_path: str | None = None
            email_sent = False
            if not args.dry_run:
                saved = save_draft_markdown(args.out_dir, draft)
                draft_path = str(saved)
                updated_history = record_draft(history, draft, draft_path)
                save_history(args.history, updated_history)
                if args.send_email:
                    smtp_cfg = SmtpConfig.from_env()
                    send_draft_email(
                        draft,
                        smtp_cfg,
                        repo_url=args.repo_url,
                        token_issued_at=os.environ.get("LINKEDIN_TOKEN_ISSUED_AT"),
                    )
                    email_sent = True

            if args.summary_file:
                summary_path = Path(args.summary_file)
                with summary_path.open("a", encoding="utf-8") as fh:
                    fh.write(draft.to_markdown() + "\n")

            output = draft.to_dict()
            output["dry_run"] = args.dry_run
            output["draft_file"] = draft_path
            output["email_sent"] = email_sent
            serialized = json.dumps(output, indent=2)
            if args.output_json:
                out_json_path = Path(args.output_json)
                out_json_path.parent.mkdir(parents=True, exist_ok=True)
                out_json_path.write_text(serialized + "\n", encoding="utf-8")
            print(serialized)
            return 0

        if args.command == "x-auth-url":
            x_cfg = XConfig.from_env()
            if not x_cfg.client_id:
                raise ConfigError("X_CLIENT_ID is required for x-auth-url.")
            redirect_uri = os.environ.get("X_REDIRECT_URI", "").strip() or DEFAULT_X_REDIRECT_URI
            url, state, verifier = build_x_authorization_url(
                client_id=x_cfg.client_id,
                redirect_uri=redirect_uri,
                scopes=args.scopes,
            )
            print(
                f"X Authorization URL:\n{url}\n\n"
                f"State (verify on callback): {state}\n"
                f"PKCE code_verifier (keep for x-exchange-code): {verifier}"
            )
            return 0

        if args.command == "x-exchange-code":
            x_cfg = XConfig.from_env()
            if not x_cfg.client_id or not x_cfg.client_secret:
                raise ConfigError("X_CLIENT_ID and X_CLIENT_SECRET are required.")
            redirect_uri = os.environ.get("X_REDIRECT_URI", "").strip() or DEFAULT_X_REDIRECT_URI
            bundle = exchange_x_code_for_token(
                client_id=x_cfg.client_id,
                client_secret=x_cfg.client_secret,
                code=args.code,
                code_verifier=args.verifier,
                redirect_uri=redirect_uri,
            )
            print(
                json.dumps(
                    {
                        "access_token": bundle.access_token,
                        "refresh_token": bundle.refresh_token,
                        "expires_in": bundle.expires_in,
                        "scope": bundle.scope,
                    },
                    indent=2,
                )
            )
            return 0

        if args.command == "x-whoami":
            x_client = XClient(XConfig.from_env())
            print(json.dumps(x_client.get_me(), indent=2))
            return 0

        if args.command == "post-x":
            if bool(args.text) == bool(args.from_draft_json):
                raise ConfigError("Provide exactly one of --text or --from-draft-json.")
            if args.from_draft_json:
                draft_data = json.loads(Path(args.from_draft_json).read_text(encoding="utf-8"))
                raw_x = draft_data.get("x_posts") or []
                candidates = raw_x if isinstance(raw_x, list) else [str(raw_x)]
                posts = normalize_x_posts(
                    candidates,
                    fallback_text=str(draft_data.get("post_text") or ""),
                    max_parts=args.max_parts,
                    include_links=args.include_links,
                )
            else:
                posts = split_into_x_posts(
                    args.text,
                    max_parts=args.max_parts,
                    include_links=args.include_links,
                )

            x_cfg = XConfig.from_env()
            old_refresh = x_cfg.refresh_token
            x_client = XClient(x_cfg)
            results = x_client.publish_thread(posts, dry_run=args.dry_run)
            refresh_rotated = bool(
                x_client.latest_refresh_token and x_client.latest_refresh_token != old_refresh
            )
            if args.write_refresh_token and refresh_rotated and x_client.latest_refresh_token:
                token_path = Path(args.write_refresh_token)
                token_path.parent.mkdir(parents=True, exist_ok=True)
                token_path.write_text(x_client.latest_refresh_token, encoding="utf-8")

            print(
                json.dumps(
                    {
                        "dry_run": args.dry_run,
                        "count": len(results),
                        "refresh_token_rotated": refresh_rotated,
                        "results": [
                            {
                                "text": r.text,
                                "char_count": len(r.text),
                                "status_code": r.status_code,
                                "tweet_id": r.tweet_id,
                                "tweet_url": r.tweet_url,
                                "payload": r.payload,
                            }
                            for r in results
                        ],
                    },
                    indent=2,
                )
            )
            return 0

        client = LinkedInClient(config)

        if args.command == "whoami":
            profile = client.get_userinfo()
            print(
                json.dumps(
                    {
                        "name": profile.name,
                        "person_urn": profile.person_urn,
                        "email": profile.email,
                        "locale": profile.locale,
                    },
                    indent=2,
                )
            )
            return 0

        if args.command == "post-text":
            draft = PostDraft(
                commentary=args.text,
                visibility=args.visibility,
                image_path=Path(args.image) if args.image else None,
                image_alt_text=args.alt_text,
            )
            result = client.create_post(draft, dry_run=args.dry_run)
            print(
                json.dumps(
                    {
                        "dry_run": result.dry_run,
                        "status_code": result.status_code,
                        "post_urn": result.post_urn,
                        "post_url": result.post_url,
                        "payload": result.payload,
                    },
                    indent=2,
                )
            )
            return 0

        if args.command == "post-repo":
            owner = args.owner or config.github_owner
            result = publish_github_repo(
                client=client,
                owner=owner,
                repo=args.repo,
                note=args.note,
                visibility=args.visibility,
                dry_run=args.dry_run,
            )
            print(
                json.dumps(
                    {
                        "dry_run": result.dry_run,
                        "status_code": result.status_code,
                        "post_urn": result.post_urn,
                        "post_url": result.post_url,
                        "payload": result.payload,
                    },
                    indent=2,
                )
            )
            return 0

        if args.command == "publish-next":
            outcome = publish_next_from_catalog(
                client=client,
                catalog_path=args.catalog,
                state_path=args.state,
                slug=args.slug,
                dry_run=args.dry_run,
            )
            if outcome is None:
                print("All catalog entries have already been published.")
                return 0
            entry, result = outcome
            print(
                json.dumps(
                    {
                        "slug": entry.slug,
                        "repo": entry.repo,
                        "dry_run": result.dry_run,
                        "status_code": result.status_code,
                        "post_urn": result.post_urn,
                        "post_url": result.post_url,
                        "payload": result.payload,
                    },
                    indent=2,
                )
            )
            return 0

    except (
        ConfigError,
        OAuthError,
        LinkedInAPIError,
        GitHubRepoError,
        CatalogError,
        DraftError,
        MailerError,
        XOAuthError,
        XAPIError,
        ValueError,
    ) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
