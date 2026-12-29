<div align="center">

# LinkedIn Auto-Post Publisher

### Official LinkedIn REST API &bull; Market-Aware AI Drafting &bull; Zero-Scraping GitHub Actions

<p>
  <a href="https://github.com/SchemedCoder/linkedin-auto-post-publisher/actions/workflows/ci.yml">
    <img src="https://github.com/SchemedCoder/linkedin-auto-post-publisher/actions/workflows/ci.yml/badge.svg" alt="CI Status" />
  </a>
  <img src="https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white" alt="Python 3.11+" />
  <img src="https://img.shields.io/badge/Runtime_Deps-0_(stdlib_only)-2ea44f" alt="Zero Runtime Dependencies" />
  <img src="https://img.shields.io/badge/LinkedIn_API-v202611-0A66C2?logo=linkedin&logoColor=white" alt="LinkedIn API 202611" />
  <img src="https://img.shields.io/badge/Schedule-Wed_%26_Sat_7%3A00_PM_IST-6366F1?logo=githubactions&logoColor=white" alt="Wed & Sat 7 PM IST" />
  <img src="https://img.shields.io/badge/License-MIT-F59E0B" alt="MIT License" />
</p>

<p>
  <strong>End-to-end LinkedIn content automation built on pure Python stdlib.</strong><br/>
  Discovers fresh engineering signals from public feeds, drafts grounded posts in your own voice with Gemini or OpenAI,<br/>
  emails them to you for human review, and publishes via LinkedIn's official <code>POST /rest/posts</code> API.
</p>

<p>
  <a href="#architecture">Architecture</a> &bull;
  <a href="#content-pillars--rotation">Pillars</a> &bull;
  <a href="#quick-start">Quick Start</a> &bull;
  <a href="#cli-reference">CLI Reference</a> &bull;
  <a href="#github-actions-configuration">GitHub Actions</a> &bull;
  <a href="#safety--api-compliance">Compliance</a>
</p>

</div>

---

> [!IMPORTANT]
> **Official APIs Only — Zero LinkedIn Scraping**
> This project never automates LinkedIn logins, cookies, or profile scraping. Market research uses public engineering feeds (Hacker News, RSS/Atom blogs, and GitHub topic search). Publishing uses LinkedIn's self-serve **OpenID Connect** (`openid`, `profile`, `email`) and **Share on LinkedIn** (`w_member_social`) products.
> *Note: Editing profile sections (`Projects`, `Experience`, `Skills`) programmatically requires LinkedIn's closed `w_compliance` permission, so this tool focuses on official feed posts linking back to your GitHub portfolio.*

---

## Highlights at a Glance

<table>
  <tr>
    <td width="33%" valign="top">
      <strong>Zero Runtime Dependencies</strong><br/>
      Pure Python 3.11+ standard library (<code>urllib</code>, <code>smtplib</code>, <code>xml.etree</code>, <code>http.server</code>, <code>argparse</code>). Fast installs, minimal supply-chain surface.
    </td>
    <td width="33%" valign="top">
      <strong>Market-Aware AI Drafting</strong><br/>
      Collects fresh public signals from Hacker News, curated RSS/Atom blogs, and rising GitHub repos — capped at 2 per source with strict URL deduplication.
    </td>
    <td width="33%" valign="top">
      <strong>Human-in-the-Loop Safety</strong><br/>
      Emails polished HTML + plaintext drafts (plus 2 alt hooks &amp; verified source links) for review before publishing. Never posts unreviewed AI output.
    </td>
  </tr>
  <tr>
    <td width="33%" valign="top">
      <strong>Anti-Hallucination Guardrails</strong><br/>
      LLM citations are filtered strictly against collected signal URLs. Posts are clamped to LinkedIn's 3,000-char limit and grounded in <code>profile/profile.md</code>.
    </td>
    <td width="33%" valign="top">
      <strong>Official Versioned APIs</strong><br/>
      Resolves <code>urn:li:person:&lt;id&gt;</code> via <code>/v2/userinfo</code>, publishes to <code>/rest/posts</code> with <code>Linkedin-Version: 202611</code>, and supports image uploads.
    </td>
    <td width="33%" valign="top">
      <strong>60-Day Token Health Alerts</strong><br/>
      Tracks <code>LINKEDIN_TOKEN_ISSUED_AT</code> and injects a warning banner inside review emails starting at Day 50 of LinkedIn's 60-day member token window.
    </td>
  </tr>
</table>

> **Live Verified Run:** First market-aware post drafted with `gemini:gemini-2.5-flash` ([`drafts/2026-12-26-data-engineering.md`](drafts/2026-12-26-data-engineering.md)) and published live via `POST /rest/posts` (`HTTP 201`) → **[View on LinkedIn](https://www.linkedin.com/feed/update/urn:li:share:7542680859708051456)** (`urn:li:share:7542680859708051456`).

---

## Architecture

This repository powers **two complementary GitHub Actions workflows** sharing one zero-dependency Python package:

```mermaid
flowchart LR
    subgraph W1["1. Market Draft & Email Review (Wed & Sat · 7:00 PM IST)"]
        direction LR
        CRON["Cron Trigger<br/>(30 13 * * 3,6 UTC)"] --> SIG["Public Market Signals<br/>(signals.py)"]
        HN["Hacker News API"] --> SIG
        RSS["Curated RSS / Atom"] --> SIG
        GH["GitHub Topic Search"] --> SIG
        PROF["profile/profile.md<br/>(Voice & Projects)"] --> DRF["Grounded Drafter<br/>(drafter.py)"]
        HIST["drafts/history.json<br/>(Pillar & URL State)"] --> SIG
        HIST --> DRF
        SIG --> DRF
        DRF --> GIT["Commit Draft + History<br/>(drafts/*.md)"]
        DRF --> MAIL["Gmail SMTP Review<br/>(mailer.py + Day-50 Alert)"]
    end

    MAIL -->|"Human approval"| W2

    subgraph W2["2. Official LinkedIn Publisher (Manual / Mon & Thu)"]
        direction LR
        SRC["Approved Copy or<br/>posts/catalog.json"] --> CLI["linkedin-publish CLI<br/>(cli.py)"]
        CLI --> AUTH["OAuth 2.0 + OIDC<br/>(GET /v2/userinfo)"]
        AUTH --> POST["POST /rest/posts<br/>(Linkedin-Version: 202611)"]
        POST --> LIVE["Live LinkedIn Post<br/>(HTTP 201 + x-restli-id)"]
        LIVE --> STATE["Persist URN<br/>(posts/state.json)"]
    end
```

### Publishing & Token Lifecycle Sequence

```mermaid
sequenceDiagram
    participant GH as GitHub Actions
    participant Sig as Public Feeds (HN / RSS / GH)
    participant LLM as Gemini / OpenAI API
    participant Mail as Gmail SMTP
    participant User as Reviewer
    participant LI as LinkedIn REST API

    GH->>Sig: Fetch recent signals (exclude used_urls)
    Sig-->>GH: Ranked, source-diverse MarketSignal list
    GH->>LLM: Profile + voice guide + signals + anti-repeat titles
    LLM-->>GH: Structured JSON (post, hooks, hashtags, source URLs)
    GH->>GH: Validate <= 3000 chars & filter hallucinated URLs
    GH->>Mail: Send HTML + plaintext draft (+ Day-50 token warning)
    Mail-->>User: Review draft & source links
    User->>GH: Approve & trigger Publish workflow (dry_run: false)
    GH->>LI: GET /v2/userinfo (resolve urn:li:person:id)
    LI-->>GH: Member URN
    GH->>LI: POST /rest/posts (w_member_social, v202611)
    LI-->>GH: HTTP 201 + x-restli-id post URN
```

---

## Content Pillars & Rotation

Every scheduled draft rotates automatically across **five core engineering pillars** defined in [`profile/profile.md`](profile/profile.md) and tracked in [`drafts/history.json`](drafts/history.json):

| Order | Pillar ID | Focus Areas | Primary Signal Sources |
| :---: | :--- | :--- | :--- |
| 1 | `data-engineering` | Lakehouse patterns, DuckDB, Spark, Kafka, Snowflake, Databricks, Fabric, data quality | Databricks Blog, DuckDB Blog, Hacker News, GitHub |
| 2 | `genai-engineering` | Production RAG, evals, context engineering, cost/latency tradeoffs, enterprise LLMs | Hugging Face Blog, Simon Willison, Hacker News, GitHub |
| 3 | `agentic-ai` | Multi-agent orchestration, tool calling, MCP, traces, guardrails, reliability | Simon Willison, Hugging Face Blog, Hacker News, GitHub |
| 4 | `mlops` | CI/CD for ML & LLMs, MLflow, feature pipelines, Docker/OIDC deployments, monitoring | Hugging Face Blog, Databricks Blog, Hacker News, GitHub |
| 5 | `career-advice` | Growing in Data/AI/MLOps, building high-signal portfolio projects, engineering craft | Simon Willison, GitHub Blog, Hacker News, GitHub |

---

## Project Structure

```text
linkedin-auto-post-publisher/
├── .github/workflows/
│   ├── ci.yml                     # Ruff lint + offline pytest + catalog validation
│   ├── draft-linkedin.yml         # Wed & Sat 7:00 PM IST market draft + email review
│   └── publish-linkedin.yml       # Official /rest/posts publishing (catalog / repo / custom)
├── profile/
│   └── profile.md                 # Author bio, stack, portfolio projects & voice guardrails
├── drafts/
│   ├── history.json               # Pillar rotation state + deduplicated used URLs
│   └── 2026-12-26-data-engineering.md
├── posts/
│   ├── catalog.json               # Curated GitHub repository showcase queue (7 projects)
│   └── state.json                 # Published catalog post URNs
├── src/linkedin_publisher/
│   ├── cli.py                     # `linkedin-publish` CLI entrypoint
│   ├── client.py                  # /v2/userinfo, /rest/posts & /rest/images client
│   ├── config.py                  # Env/.env loader, URN & YYYYMM version validation
│   ├── drafter.py                 # Gemini / OpenAI-compatible / template draft generator
│   ├── github_source.py           # Public GitHub repo metadata & README extractor
│   ├── http.py                    # Stdlib urllib transport abstraction (mockable)
│   ├── mailer.py                  # Stdlib SMTP HTML/plaintext review mailer + expiry alert
│   ├── oauth.py                   # OAuth 2.0 URL builder, callback server & token refresh
│   ├── publisher.py               # Catalog queue loader & state persistence
│   ├── signals.py                 # HN Algolia, RSS/Atom & GitHub topic signal collector
│   └── templates.py               # GitHub showcase post formatter (<= 3,000 chars)
├── tests/                         # 27 offline unit tests (zero network calls)
├── .env.example
└── pyproject.toml
```

---

## Quick Start

```bash
# 1. Clone & install (zero third-party runtime dependencies)
git clone https://github.com/SchemedCoder/linkedin-auto-post-publisher.git
cd linkedin-auto-post-publisher
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

# 2. Configure local environment
cp .env.example .env

# 3. Preview a market-aware draft locally (no API keys required)
linkedin-publish draft-market-post --llm-provider template --days 14 --dry-run

# 4. Validate your queued GitHub showcase catalog
linkedin-publish validate-catalog
```

<details>
<summary><strong>Step-by-step: LinkedIn Developer App &amp; OAuth 2.0 Token Setup</strong></summary>

1. Open the [LinkedIn Developer Portal](https://developer.linkedin.com/) and create an app linked to a verified LinkedIn Page.
2. Under **Products**, enable both self-serve products:
   - **Sign In with LinkedIn using OpenID Connect** (`openid`, `profile`, `email`)
   - **Share on LinkedIn** (`w_member_social`)
3. Under **Auth**:
   - Copy your **Client ID** and **Client Secret**.
   - Add `http://localhost:8765/callback` under **Authorized redirect URLs for your app**.
4. Generate an access token via either:
   - **Local CLI:** fill `LINKEDIN_CLIENT_ID` and `LINKEDIN_CLIENT_SECRET` in `.env`, then run `linkedin-publish oauth-login`.
   - **Browser (great on mobile):** open **Docs and Tools → OAuth 2.0 tools → Create token**, select `openid`, `profile`, `email`, `w_member_social`, and copy the token.
5. Verify your token anytime:
   ```bash
   linkedin-publish whoami
   ```
   *(You can also check scopes and remaining TTL inside LinkedIn's **Inspect token** tool.)*

</details>

<details>
<summary><strong>Step-by-step: Gemini API Key &amp; Gmail App Password for Review Emails</strong></summary>

- **`GEMINI_API_KEY`** *(free tier available)*: visit [Google AI Studio — API keys](https://aistudio.google.com/apikey) → **Create API key**. *(Or use `OPENAI_API_KEY` from [platform.openai.com/api-keys](https://platform.openai.com/api-keys).)*
- **`GMAIL_APP_PASSWORD`**: enable **2-Step Verification** at [myaccount.google.com/security](https://myaccount.google.com/security), then generate a 16-character App Password at [myaccount.google.com/apppasswords](https://myaccount.google.com/apppasswords).
- Set `GMAIL_USER` to your full Gmail address (and optionally `DRAFT_RECIPIENT_EMAIL` if delivering to a different inbox).

</details>

---

## CLI Reference

| Command | Purpose | Requires Token / Key |
| :--- | :--- | :--- |
| `linkedin-publish oauth-login` | One-step OAuth 2.0 local callback flow with CSRF `state` check | `LINKEDIN_CLIENT_ID`, `LINKEDIN_CLIENT_SECRET` |
| `linkedin-publish auth-url` | Print OAuth 2.0 consent URL for headless setups | `LINKEDIN_CLIENT_ID` |
| `linkedin-publish exchange-code --code <code>` | Exchange authorization code for access/refresh tokens | `LINKEDIN_CLIENT_ID`, `LINKEDIN_CLIENT_SECRET` |
| `linkedin-publish whoami` | Verify token via `/v2/userinfo` &amp; print `urn:li:person:<id>` | `LINKEDIN_ACCESS_TOKEN` |
| `linkedin-publish validate-catalog` | Validate all entries and char counts in `posts/catalog.json` | None |
| `linkedin-publish publish-next [--dry-run]` | Publish next queued project &amp; record URN in `posts/state.json` | `LINKEDIN_ACCESS_TOKEN` |
| `linkedin-publish post-repo --repo <name> [--dry-run]` | Generate &amp; publish a showcase from any public GitHub repo | `LINKEDIN_ACCESS_TOKEN` |
| `linkedin-publish post-text --text "..." [--image ...]` | Publish custom approved copy (optional image &amp; alt text) | `LINKEDIN_ACCESS_TOKEN` |
| `linkedin-publish draft-market-post [--topic ...] [--send-email]` | Gather public signals, draft LinkedIn + X copy &amp; email | `GEMINI_API_KEY` or `OPENAI_API_KEY` *(optional with `--llm-provider template`)* |
| `linkedin-publish x-auth-url` | Print X API v2 OAuth 2.0 PKCE consent URL + verifier | `X_CLIENT_ID` |
| `linkedin-publish x-exchange-code --code ... --verifier ...` | Exchange X auth code for access + refresh tokens | `X_CLIENT_ID`, `X_CLIENT_SECRET` |
| `linkedin-publish x-whoami` | Verify X token via `GET /2/users/me` | `X_ACCESS_TOKEN` or `X_REFRESH_TOKEN` |
| `linkedin-publish post-x (--text ... \| --from-draft-json ...)` | Post single tweet (&le; 280 chars) or 2&ndash;4 part thread (link-free by default) | `X_REFRESH_TOKEN` (+ `X_CLIENT_ID`, `X_CLIENT_SECRET`) |

---

## GitHub Actions Configuration

Configure these under **Settings → Secrets and variables → Actions**:

| Name | Type | Used By | Purpose |
| :--- | :--- | :--- | :--- |
| `LINKEDIN_ACCESS_TOKEN` | Secret | Publish | Bearer token with `openid`, `profile`, `w_member_social` |
| `LINKEDIN_REFRESH_TOKEN` | Secret | Publish | Optional — enables automatic `401` refresh retry |
| `LINKEDIN_CLIENT_ID` / `LINKEDIN_CLIENT_SECRET` | Secret | Publish | Optional — required only when using `LINKEDIN_REFRESH_TOKEN` |
| `LINKEDIN_PERSON_URN` | Secret | Publish | Optional — auto-resolved via `/v2/userinfo` if omitted |
| `GEMINI_API_KEY` | Secret | Draft | Preferred LLM backend (`gemini-2.5-flash` + `2.5-flash-lite` fallback) |
| `OPENAI_API_KEY` | Secret | Draft | Optional alternative LLM backend (any OpenAI-compatible URL) |
| `GMAIL_USER` | Secret | Draft | Gmail SMTP sender address |
| `GMAIL_APP_PASSWORD` | Secret | Draft | 16-char Google App Password (never use account password) |
| `DRAFT_RECIPIENT_EMAIL` | Secret / Var | Draft | Optional — defaults to `GMAIL_USER` |
| `X_CLIENT_ID` / `X_CLIENT_SECRET` | Secret | X Cross-Post | X API v2 OAuth 2.0 confidential client credentials |
| `X_REFRESH_TOKEN` | Secret | X Cross-Post | Single-use OAuth 2.0 refresh token (`offline.access` scope) |
| `GH_SECRETS_TOKEN` | Secret | X Cross-Post | Optional fine-grained PAT (`Actions secrets: write`) to persist rotated `X_REFRESH_TOKEN` |
| `LINKEDIN_TOKEN_ISSUED_AT` | Variable | Draft | Optional `YYYY-MM-DD` — triggers email reminder at Day 50/60 |
| `LINKEDIN_API_VERSION` | Variable | Publish | Optional `YYYYMM` header (defaults to `202611`) |
| `GITHUB_OWNER` | Variable | Both | Defaults to repository owner (`SchemedCoder`) |

> **X API Cost Note (2026):** X API v2 is pay-per-use (`$0.015` per link-free post vs. `$0.20` with a URL). `post-x` strips URLs by default unless you pass `--include-links` or check `x_include_links: true`.

### Active Schedules

| Workflow | Trigger / Schedule | Behavior |
| :--- | :--- | :--- |
| **[`instant-linkedin-post.yml`](.github/workflows/instant-linkedin-post.yml)** | **On-Demand** (`workflow_dispatch` only) | Generates LinkedIn + X copy, optional `publish_now` &amp; `post_to_x`, plus email copy |
| **[`draft-linkedin.yml`](.github/workflows/draft-linkedin.yml)** | **Wed &amp; Sat · 7:00 PM IST** (`30 13 * * 3,6` UTC) + manual | Collects signals → drafts post → commits to `drafts/` → emails for review |
| **[`publish-linkedin.yml`](.github/workflows/publish-linkedin.yml)** | **Mon &amp; Thu · 3:00 PM IST** (`30 9 * * 1,4` UTC) + manual (`dry_run: true` default) | Publishes queued catalog entry, repo showcase, or custom approved copy |
| **[`ci.yml`](.github/workflows/ci.yml)** | Push / PR to `main` | Runs `ruff check src tests`, offline `pytest -v`, and `validate-catalog` |

---

## Safety &amp; API Compliance

- **No LinkedIn scraping** — 100% compliant with LinkedIn's self-serve OAuth 2.0 + Posts API (`POST /rest/posts`).
- **Source diversity &amp; grounding** — max 2 signals per source, excludes previously covered URLs, and strips any URL not returned verbatim by the collector.
- **Safe defaults** — manual publish runs default to `dry_run: true`; scheduled draft runs never auto-post to LinkedIn.
- **Private repo guard** — `post-repo` refuses to summarize or publish private repositories.
- **API version pinning** — explicitly sends `Linkedin-Version: 202611` and `X-Restli-Protocol-Version: 2.0.0` (avoiding deprecated `202601`, which sunsets Jan 15, 2027).

---

## Development

```bash
ruff check src tests
pytest -v
linkedin-publish validate-catalog --catalog posts/catalog.json
```

All **27 unit tests** run completely offline against mocked `HttpTransport` and SMTP stubs.

---

<div align="center">
  <sub>Built by <a href="https://github.com/SchemedCoder">Navin Tigga</a> &bull; <a href="https://www.linkedin.com/in/navintigga/">LinkedIn</a> &bull; Pure Python stdlib &bull; MIT License</sub>
</div>
