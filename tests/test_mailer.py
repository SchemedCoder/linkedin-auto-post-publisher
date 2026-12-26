"""Offline unit tests for SMTP draft review mailer and 60-day token reminders."""

from __future__ import annotations

from datetime import date
from unittest.mock import MagicMock, patch

import pytest

from linkedin_publisher.drafter import GeneratedDraft
from linkedin_publisher.mailer import (
    MailerError,
    SmtpConfig,
    build_draft_email,
    build_token_reminder,
    send_draft_email,
)


def _sample_draft() -> GeneratedDraft:
    return GeneratedDraft(
        date="2026-12-26",
        pillar="agentic-ai",
        title="Tool-Call Traces in Production Agents",
        post_text="Agents break silently without traces.\n\nWhat do you log first?\n\n#AgenticAI",
        hook_alternatives=["Alt hook 1", "Alt hook 2"],
        hashtags=["#AgenticAI"],
        source_urls=["https://example.com/agents"],
        provider="gemini:gemini-2.5-flash",
        signals=[],
    )


def test_build_token_reminder_triggers_at_day_50() -> None:
    assert build_token_reminder("2026-12-01", today=date(2026, 12, 26)) is None
    warning = build_token_reminder("2026-11-01", today=date(2026, 12, 26))
    assert warning is not None
    assert "55 days old" in warning
    assert "5 days left" in warning


def test_build_draft_email_includes_plain_html_and_reminder() -> None:
    msg = build_draft_email(
        _sample_draft(),
        sender="navin@example.com",
        recipient="navin@example.com",
        repo_url="https://github.com/SchemedCoder/linkedin-auto-post-publisher",
        token_issued_at="2026-10-30",
    )
    assert msg["Subject"].startswith("[LinkedIn Draft] Agentic AI")
    plain = msg.get_body(preferencelist=("plain",)).get_content()
    html_part = msg.get_body(preferencelist=("html",)).get_content()
    assert "Agents break silently without traces." in plain
    assert "Token Expiry Reminder" in html_part
    assert "https://example.com/agents" in html_part


def test_send_draft_email_uses_smtp_ssl_and_validates_config() -> None:
    with pytest.raises(MailerError, match="Missing email configuration"):
        send_draft_email(_sample_draft(), SmtpConfig())

    cfg = SmtpConfig(
        host="smtp.gmail.com",
        port=465,
        username="sender@gmail.com",
        password="app-password",
        recipient="dest@gmail.com",
        use_ssl=True,
    )
    mock_smtp = MagicMock()
    with patch("linkedin_publisher.mailer.smtplib.SMTP_SSL") as ssl_cls:
        ssl_cls.return_value.__enter__.return_value = mock_smtp
        send_draft_email(_sample_draft(), cfg)
        mock_smtp.login.assert_called_once_with("sender@gmail.com", "app-password")
        mock_smtp.send_message.assert_called_once()
