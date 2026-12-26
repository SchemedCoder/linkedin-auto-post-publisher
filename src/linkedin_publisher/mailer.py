"""Email draft review sender backed by Python's stdlib smtplib."""

from __future__ import annotations

import html
import os
import smtplib
import ssl
from dataclasses import dataclass
from datetime import UTC, date, datetime
from email.message import EmailMessage

from .client import MAX_COMMENTARY_CHARS
from .drafter import GeneratedDraft
from .signals import PILLAR_LABELS

DEFAULT_SMTP_HOST = "smtp.gmail.com"
DEFAULT_SMTP_PORT = 465
TOKEN_LIFETIME_DAYS = 60
TOKEN_WARN_DAYS = 50


class MailerError(RuntimeError):
    """Raised when email configuration is incomplete or SMTP delivery fails."""


@dataclass(frozen=True)
class SmtpConfig:
    host: str = DEFAULT_SMTP_HOST
    port: int = DEFAULT_SMTP_PORT
    username: str = ""
    password: str = ""
    recipient: str = ""
    use_ssl: bool = True

    @classmethod
    def from_env(cls) -> SmtpConfig:
        username = (os.environ.get("SMTP_USER") or os.environ.get("GMAIL_USER") or "").strip()
        password = (
            os.environ.get("SMTP_PASSWORD") or os.environ.get("GMAIL_APP_PASSWORD") or ""
        ).strip()
        recipient = (os.environ.get("DRAFT_RECIPIENT_EMAIL") or username).strip()
        host = (os.environ.get("SMTP_HOST") or DEFAULT_SMTP_HOST).strip()
        port_raw = (os.environ.get("SMTP_PORT") or str(DEFAULT_SMTP_PORT)).strip()
        try:
            port = int(port_raw)
        except ValueError as exc:
            raise MailerError(f"SMTP_PORT must be an integer, got '{port_raw}'.") from exc
        use_ssl = port == 465
        return cls(
            host=host,
            port=port,
            username=username,
            password=password,
            recipient=recipient,
            use_ssl=use_ssl,
        )

    def validate(self) -> None:
        missing = []
        if not self.username:
            missing.append("GMAIL_USER (or SMTP_USER)")
        if not self.password:
            missing.append("GMAIL_APP_PASSWORD (or SMTP_PASSWORD)")
        if not self.recipient:
            missing.append("DRAFT_RECIPIENT_EMAIL")
        if missing:
            raise MailerError(f"Missing email configuration: {', '.join(missing)}.")


def build_token_reminder(
    issued_at: str | None,
    *,
    today: date | None = None,
) -> str | None:
    """Return a 60-day LinkedIn token expiry warning when issued_at is >= 50 days ago."""
    raw = (issued_at or "").strip()
    if not raw:
        return None
    try:
        issued_date = date.fromisoformat(raw)
    except ValueError:
        return None
    current = today or datetime.now(UTC).date()
    age_days = (current - issued_date).days
    if age_days < TOKEN_WARN_DAYS:
        return None
    remaining = max(0, TOKEN_LIFETIME_DAYS - age_days)
    return (
        f"LinkedIn token reminder: token issued on {issued_date.isoformat()} is {age_days} days "
        f"old (~{remaining} days left of standard 60-day lifetime). Regenerate it in LinkedIn "
        f"Developer Portal -> OAuth 2.0 tools and update your repository secret."
    )


def build_draft_email(
    draft: GeneratedDraft,
    *,
    sender: str,
    recipient: str,
    repo_url: str | None = None,
    token_issued_at: str | None = None,
) -> EmailMessage:
    pillar_label = PILLAR_LABELS.get(draft.pillar, draft.pillar)
    next_label = PILLAR_LABELS.get(draft.next_pillar, draft.next_pillar)
    reminder = build_token_reminder(token_issued_at)

    actions_url = (
        f"{repo_url.rstrip('/')}/actions/workflows/publish-linkedin.yml"
        if repo_url
        else "https://github.com/SchemedCoder/linkedin-auto-post-publisher/actions/workflows/publish-linkedin.yml"
    )

    hooks_text = "\n".join(f"  - {h}" for h in draft.hook_alternatives) or "  - (none)"
    sources_text = "\n".join(f"  - {u}" for u in draft.source_urls) or "  - (none)"
    reminder_text = f"\n\n⚠️ {reminder}\n" if reminder else ""

    plain = (
        f"LinkedIn Draft Ready for Review ({draft.date})\n"
        f"Pillar: {pillar_label} | Chars: {draft.char_count}/{MAX_COMMENTARY_CHARS} | "
        f"Next: {next_label}\n"
        f"Generator: {draft.provider}"
        f"{reminder_text}\n\n"
        f"--- READY-TO-POST COPY ---\n\n"
        f"{draft.post_text}\n\n"
        f"--- ALTERNATIVE HOOKS ---\n{hooks_text}\n\n"
        f"--- MARKET SOURCES ---\n{sources_text}\n\n"
        f"--- HOW TO PUBLISH ---\n"
        f"1. Open: {actions_url}\n"
        f"2. Run workflow -> mode: post-custom -> paste approved copy -> dry_run: false\n"
        f"   (Or copy the text directly into LinkedIn.)\n"
    )

    reminder_html = (
        f'<div style="background:#fff7ed;border:1px solid #fdba74;border-radius:8px;'
        f'padding:12px 14px;margin:16px 0;color:#9a3412;font-size:14px;">'
        f"<strong>Token Expiry Reminder:</strong> {html.escape(reminder)}</div>"
        if reminder
        else ""
    )
    hooks_html = "".join(
        f'<li style="margin-bottom:6px;">{html.escape(h)}</li>' for h in draft.hook_alternatives
    )
    sources_html = "".join(
        f'<li style="margin-bottom:6px;"><a href="{html.escape(u)}" '
        f'style="color:#0a66c2;">{html.escape(u)}</a></li>'
        for u in draft.source_urls
    )
    post_html = html.escape(draft.post_text).replace("\n", "<br>")

    html_body = (
        '<html><body style="font-family:-apple-system,Segoe UI,Roboto,Arial,sans-serif;'
        'color:#1f2937;max-width:680px;margin:0 auto;padding:20px;line-height:1.5;">'
        f'<h2 style="margin:0 0 6px;color:#0a66c2;">LinkedIn Draft: {html.escape(draft.title)}</h2>'
        f'<p style="margin:0 0 16px;color:#6b7280;font-size:13px;">'
        f"<strong>Date:</strong> {html.escape(draft.date)} &bull; "
        f"<strong>Pillar:</strong> {html.escape(pillar_label)} &bull; "
        f"<strong>Length:</strong> {draft.char_count}/{MAX_COMMENTARY_CHARS} chars &bull; "
        f"<strong>Next:</strong> {html.escape(next_label)}</p>"
        f"{reminder_html}"
        '<div style="background:#f9fafb;border:1px solid #e5e7eb;border-radius:10px;'
        f'padding:18px 20px;font-size:15px;white-space:normal;">{post_html}</div>'
        '<h3 style="margin:20px 0 8px;font-size:15px;">Alternative Opening Hooks</h3>'
        f'<ul style="margin:0 0 16px;padding-left:20px;font-size:14px;">{hooks_html}</ul>'
        '<h3 style="margin:16px 0 8px;font-size:15px;">Grounded Market Sources</h3>'
        f'<ul style="margin:0 0 20px;padding-left:20px;font-size:14px;">{sources_html}</ul>'
        '<div style="border-top:1px solid #e5e7eb;padding-top:14px;font-size:13px;color:#4b5563;">'
        f'<strong>Publish when approved:</strong> <a href="{html.escape(actions_url)}" '
        'style="color:#0a66c2;">Open Publish LinkedIn Workflow</a> '
        '(choose <code>mode: post-custom</code>, paste the text, set <code>dry_run: false</code>) '
        "or copy straight into LinkedIn.</div>"
        "</body></html>"
    )

    msg = EmailMessage()
    msg["Subject"] = f"[LinkedIn Draft] {pillar_label} — {draft.title} ({draft.date})"
    msg["From"] = sender
    msg["To"] = recipient
    msg.set_content(plain)
    msg.add_alternative(html_body, subtype="html")
    return msg


def send_draft_email(
    draft: GeneratedDraft,
    config: SmtpConfig,
    *,
    repo_url: str | None = None,
    token_issued_at: str | None = None,
) -> None:
    config.validate()
    msg = build_draft_email(
        draft,
        sender=config.username,
        recipient=config.recipient,
        repo_url=repo_url,
        token_issued_at=token_issued_at,
    )
    context = ssl.create_default_context()
    try:
        if config.use_ssl:
            with smtplib.SMTP_SSL(config.host, config.port, context=context, timeout=30) as smtp:
                smtp.login(config.username, config.password)
                smtp.send_message(msg)
        else:
            with smtplib.SMTP(config.host, config.port, timeout=30) as smtp:
                smtp.starttls(context=context)
                smtp.login(config.username, config.password)
                smtp.send_message(msg)
    except (OSError, smtplib.SMTPException) as exc:
        raise MailerError(
            f"Failed to send draft email via {config.host}:{config.port}: {exc}"
        ) from exc
