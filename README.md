# LinkedIn Auto-Post Publisher (Official REST API + GitHub Actions)

Automate showcasing your **GitHub repositories** on your **LinkedIn feed** using LinkedIn's official **OpenID Connect** and **Posts API (`POST /rest/posts`)** — with zero third-party runtime dependencies, strict `--dry-run` previews, and GitHub Actions automation.

> **Important API Scope Note:** LinkedIn's self-serve Developer Portal grants `openid`, `profile`, `email`, and `w_member_social` (publishing posts to your feed). Programmatic editing of profile sections (`Projects`, `Experience`, `Skills`) requires LinkedIn's closed `w_compliance` permission, so this tool focuses on automating **official feed posts** with direct links back to your GitHub portfolio.

---

## Features

- **Zero runtime dependencies** — pure Python 3.11+ standard library (`urllib`, `http.server`, `json`, `argparse`).
- **OAuth 2.0 + OpenID Connect helpers**:
  - `linkedin-publish oauth-login` — one-step local callback listener with CSRF `state` verification.
  - `linkedin-publish auth-url` / `exchange-code` — manual code flow for headless setups.
  - Automatic `refresh_token` retry on HTTP `401` (when `LINKEDIN_REFRESH_TOKEN` is configured).
- **Official Versioned LinkedIn APIs**:
  - `GET https://api.linkedin.com/v2/userinfo` to resolve `urn:li:person:<sub_id>`.
  - `POST https://api.linkedin.com/rest/posts` with `Linkedin-Version: 202611` and `X-Restli-Protocol-Version: 2.0.0`.
  - `POST https://api.linkedin.com/rest/images?action=initializeUpload` + binary upload for optional image attachments.
- **GitHub-to-LinkedIn Automation**:
  - `post-repo`: pulls public repo metadata + README highlights from GitHub API (refuses private repos) and formats a post under LinkedIn's 3,000-character limit.
  - `publish-next`: publishes the next queued item from [`posts/catalog.json`](posts/catalog.json) and tracks published URNs in [`posts/state.json`](posts/state.json).
  - `--dry-run`: validates payloads and previews exact JSON before making any write request.

---

## Setup Guide (5 Minutes)

### 1. Create a LinkedIn Developer App

1. Go to the [LinkedIn Developer Portal](https://developer.linkedin.com/) and click **Create app**.
2. Associate it with a LinkedIn Page (you can create a personal portfolio/project page if needed) and verify the association.
3. Under the **Products** tab, request/add both self-serve products:
   - **Sign In with LinkedIn using OpenID Connect** (`openid`, `profile`)
   - **Share on LinkedIn** (`w_member_social`)
4. Under the **Auth** tab:
   - Copy your **Client ID** and **Client Secret**.
   - Add `http://localhost:8765/callback` under **Authorized redirect URLs for your app**.

### 2. Authorize Locally & Get Your Token

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

cp .env.example .env
# Fill in LINKEDIN_CLIENT_ID and LINKEDIN_CLIENT_SECRET inside .env

linkedin-publish oauth-login
```

Save the printed `LINKEDIN_ACCESS_TOKEN` (and `LINKEDIN_REFRESH_TOKEN` if returned) into `.env` (for local runs) and into **GitHub Repository Secrets** (for GitHub Actions).

Verify your token anytime:

```bash
linkedin-publish whoami
```

### 3. Dry-Run & Publish Locally

```bash
# Validate every entry in posts/catalog.json
linkedin-publish validate-catalog

# Preview the next queued GitHub project post without sending it
linkedin-publish publish-next --dry-run

# Preview a live post generated directly from any public GitHub repo
linkedin-publish post-repo --repo market-mlops-phase1 --owner SchemedCoder --dry-run

# Publish live (remove --dry-run)
linkedin-publish publish-next
```

---

## GitHub Actions Automation

1. Open your repository **Settings → Secrets and variables → Actions**.
2. Add **Secrets**:
   - `LINKEDIN_ACCESS_TOKEN` *(required)*
   - `LINKEDIN_REFRESH_TOKEN` *(optional)*
   - `LINKEDIN_CLIENT_ID` *(optional, needed for refresh)*
   - `LINKEDIN_CLIENT_SECRET` *(optional, needed for refresh)*
   - `LINKEDIN_PERSON_URN` *(optional — auto-resolved via `/v2/userinfo` if omitted)*
3. Optional **Variables**:
   - `GITHUB_OWNER` (defaults to repository owner, e.g. `SchemedCoder`)
   - `LINKEDIN_API_VERSION` (defaults to `202611`)
4. Run **Actions → Publish LinkedIn Project Post → Run workflow** (defaults to `dry_run: true` for safety!).

---

## Twice-Weekly Market Draft & Email Review (No LinkedIn Scraping)

In addition to direct repository showcase posts, [`.github/workflows/draft-linkedin.yml`](.github/workflows/draft-linkedin.yml) runs every **Wednesday & Saturday at 07:00 PM IST (`13:30 UTC`)** to:

1. Read your profile, stack, projects, and tone rules from [`profile/profile.md`](profile/profile.md).
2. Rotate smoothly across your 5 pillars (`data-engineering`, `genai-engineering`, `agentic-ai`, `mlops`, `career-advice`).
3. Collect fresh **public** market signals (Hacker News Algolia API, curated engineering RSS/Atom feeds, and GitHub topic search — **zero LinkedIn scraping**).
4. Draft one grounded LinkedIn post (with 2 alternative hooks and source links), save it under `drafts/`, and record used URLs in `drafts/history.json` so topics never repeat.
5. **Email the draft to you for review** (never auto-posts to LinkedIn). When approved, publish via **Actions → Publish LinkedIn Project Post** (`mode: post-custom`, `dry_run: false`) or copy directly into LinkedIn.

### Required Secrets for Email Review Drafts

Add these under **Settings → Secrets and variables → Actions**:

- `GEMINI_API_KEY` *(or `OPENAI_API_KEY`)* — LLM backend for grounded drafting (if omitted, scheduled runs fall back to a link-digest template).
- `GMAIL_USER` — Gmail address sending the review email.
- `GMAIL_APP_PASSWORD` — Google **App Password** (16 chars, not your regular password).
- `DRAFT_RECIPIENT_EMAIL` — optional override (defaults to `GMAIL_USER`).
- Optional repository **Variable** `LINKEDIN_TOKEN_ISSUED_AT` (`YYYY-MM-DD`) — triggers an automatic email reminder starting at **day 50** of the standard 60-day LinkedIn token lifetime.

### Test Locally

```bash
# Preview a signal-only draft without API keys or sending email
linkedin-publish draft-market-post --llm-provider template --dry-run

# Generate a full draft with Gemini and send review email
GEMINI_API_KEY=... GMAIL_USER=... GMAIL_APP_PASSWORD=... \
  linkedin-publish draft-market-post --pillar agentic-ai --send-email
```

---

## Development

```bash
ruff check src tests
pytest -v
```
