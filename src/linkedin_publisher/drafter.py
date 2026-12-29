"""LLM-backed LinkedIn draft generator with pillar rotation and history tracking."""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .client import MAX_COMMENTARY_CHARS
from .http import HttpTransport, UrllibTransport
from .signals import PILLAR_LABELS, PILLARS, MarketSignal, normalize_url
from .x_client import normalize_x_posts, split_into_x_posts

DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"
DEFAULT_OPENAI_MODEL = "gpt-4o-mini"
DEFAULT_OPENAI_BASE_URL = "https://api.openai.com/v1"
_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


class DraftError(RuntimeError):
    """Raised when market post drafting or history loading fails."""


@dataclass(frozen=True)
class DraftHistory:
    last_pillar: str | None
    used_urls: list[str]
    drafts: list[dict[str, Any]]

    def to_dict(self) -> dict[str, Any]:
        return {
            "last_pillar": self.last_pillar,
            "used_urls": self.used_urls,
            "drafts": self.drafts,
        }


@dataclass(frozen=True)
class GeneratedDraft:
    date: str
    pillar: str
    title: str
    post_text: str
    hook_alternatives: list[str]
    hashtags: list[str]
    source_urls: list[str]
    provider: str
    signals: list[MarketSignal]
    x_posts: list[str] = field(default_factory=list)

    @property
    def char_count(self) -> int:
        return len(self.post_text)

    @property
    def next_pillar(self) -> str:
        return choose_next_pillar(self.pillar)

    def to_markdown(self) -> str:
        label = PILLAR_LABELS.get(self.pillar, self.pillar)
        next_label = PILLAR_LABELS.get(self.next_pillar, self.next_pillar)
        hooks_md = "\n".join(f"- {h}" for h in self.hook_alternatives) or "- (none)"
        sources_md = "\n".join(f"- {u}" for u in self.source_urls) or "- (none)"
        tags = " ".join(self.hashtags)
        x_section = ""
        if self.x_posts:
            if len(self.x_posts) == 1:
                x_section = f"\n## X (Twitter) Copy (Single Post)\n\n{self.x_posts[0]}\n"
            else:
                parts_md = "\n\n".join(
                    f"**Tweet {idx}/{len(self.x_posts)} ({len(p)}/280):**\n{p}"
                    for idx, p in enumerate(self.x_posts, start=1)
                )
                x_section = f"\n## X (Twitter) Copy (Thread)\n\n{parts_md}\n"
        return (
            f"# LinkedIn Draft — {self.title}\n\n"
            f"- **Date:** {self.date}\n"
            f"- **Pillar:** {label} (`{self.pillar}`)\n"
            f"- **Provider:** `{self.provider}`\n"
            f"- **Characters:** {self.char_count} / {MAX_COMMENTARY_CHARS}\n"
            f"- **Next Scheduled Pillar:** {next_label}\n"
            f"- **Hashtags:** {tags}\n\n"
            f"## Ready-to-Post Copy\n\n"
            f"{self.post_text}\n"
            f"{x_section}\n"
            f"## Alternative Opening Hooks\n\n"
            f"{hooks_md}\n\n"
            f"## Grounded Market Sources\n\n"
            f"{sources_md}\n"
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "date": self.date,
            "pillar": self.pillar,
            "pillar_label": PILLAR_LABELS.get(self.pillar, self.pillar),
            "title": self.title,
            "post_text": self.post_text,
            "char_count": self.char_count,
            "x_posts": self.x_posts,
            "hook_alternatives": self.hook_alternatives,
            "hashtags": self.hashtags,
            "source_urls": self.source_urls,
            "provider": self.provider,
            "next_pillar": self.next_pillar,
        }


def choose_next_pillar(last_pillar: str | None) -> str:
    if last_pillar in PILLARS:
        idx = (PILLARS.index(last_pillar) + 1) % len(PILLARS)
        return PILLARS[idx]
    return PILLARS[0]


def load_history(path: str | Path) -> DraftHistory:
    file_path = Path(path)
    if not file_path.is_file():
        return DraftHistory(last_pillar=None, used_urls=[], drafts=[])
    try:
        raw = json.loads(file_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise DraftError(f"Invalid JSON in draft history '{file_path}': {exc}") from exc
    if not isinstance(raw, dict):
        raise DraftError(f"Draft history '{file_path}' must be a JSON object.")
    last_pillar = raw.get("last_pillar")
    used_urls = raw.get("used_urls") or []
    drafts = raw.get("drafts") or []
    if not isinstance(used_urls, list) or not isinstance(drafts, list):
        raise DraftError(f"Draft history '{file_path}' has invalid list fields.")
    return DraftHistory(
        last_pillar=str(last_pillar) if isinstance(last_pillar, str) else None,
        used_urls=[str(u) for u in used_urls],
        drafts=[d for d in drafts if isinstance(d, dict)],
    )


def save_history(path: str | Path, history: DraftHistory) -> None:
    file_path = Path(path)
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_text(json.dumps(history.to_dict(), indent=2) + "\n", encoding="utf-8")


def record_draft(
    history: DraftHistory,
    draft: GeneratedDraft,
    draft_file: str,
    *,
    max_used_urls: int = 200,
    max_entries: int = 100,
) -> DraftHistory:
    merged_urls = list(history.used_urls)
    seen = {normalize_url(u) for u in merged_urls}
    for url in draft.source_urls:
        norm = normalize_url(url)
        if norm and norm not in seen:
            merged_urls.append(url)
            seen.add(norm)
    merged_urls = merged_urls[-max_used_urls:]

    entries = list(history.drafts)
    entries.append(
        {
            "date": draft.date,
            "pillar": draft.pillar,
            "title": draft.title,
            "file": draft_file,
            "source_urls": draft.source_urls,
        }
    )
    entries = entries[-max_entries:]
    return DraftHistory(last_pillar=draft.pillar, used_urls=merged_urls, drafts=entries)


def build_draft_prompt(
    *,
    profile_markdown: str,
    pillar: str,
    signals: Sequence[MarketSignal],
    recent_titles: Sequence[str] = (),
    topic: str | None = None,
) -> str:
    label = PILLAR_LABELS.get(pillar, pillar)
    cleaned_topic = (topic or "").strip()
    topic_block = (
        f"=== REQUESTED TOPIC / ANGLE (PRIORITIZE THIS) ===\n{cleaned_topic}\n\n"
        if cleaned_topic
        else ""
    )
    signal_lines = [
        (
            f"{idx}. [{sig.source}] {sig.title}\n"
            f"   URL: {sig.url}\n"
            f"   Date: {sig.published_at or 'recent'}\n"
            f"   Summary: {sig.summary}"
        )
        for idx, sig in enumerate(signals, start=1)
    ]
    recent_block = "\n".join(f"- {t}" for t in recent_titles[-6:]) or "- (none yet)"
    return (
        "You are ghostwriting ONE authentic LinkedIn post for the engineer below.\n"
        f"Today's content pillar: {label} ({pillar}).\n\n"
        f"{topic_block}"
        "=== AUTHOR PROFILE & VOICE GUIDE ===\n"
        f"{profile_markdown.strip()}\n\n"
        "=== RECENT POST TITLES (DO NOT REPEAT) ===\n"
        f"{recent_block}\n\n"
        "=== FRESH PUBLIC MARKET SIGNALS ===\n"
        + "\n".join(signal_lines)
        + "\n\n"
        "=== STRICT OUTPUT RULES ===\n"
        "Return ONLY valid JSON (no markdown fences) with these exact keys:\n"
        "{\n"
        '  "title": "short 5-9 word internal title",\n'
        '  "post_text": "ready-to-publish LinkedIn post (900-1800 chars, max 2900 chars)",\n'
        '  "hook_alternatives": ["alt hook 1", "alt hook 2"],\n'
        '  "hashtags": ["#Tag1", "#Tag2", "#Tag3", "#Tag4"],\n'
        '  "source_urls": ["exact URLs copied from the signals above"],\n'
        '  "x_posts": ["1 punchy tweet <= 270 chars (NO URLs) OR 2-4 tweet thread items"]\n'
        "}\n"
        "Grounding rules:\n"
        "- Do NOT invent stats, quotes, benchmarks, or URLs.\n"
        "- Only cite URLs that appear verbatim in the signals list above.\n"
        "- Connect the market signal to a practical engineering lesson (and naturally mention one "
        "of the author's real projects only when genuinely relevant).\n"
        "- Include hashtags at the end of post_text as well as in the hashtags array.\n"
        "- For x_posts: use 1 concise tweet when the insight fits cleanly, or 2-4 short thread "
        "tweets when the topic warrants a breakdown; keep every item under 270 chars and omit "
        "URLs (X bills $0.20/tweet with links vs $0.015 without).\n"
    )


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    cleaned = _CODE_FENCE_RE.sub("", raw_text.strip()).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise DraftError("LLM response did not contain a JSON object.")
    try:
        parsed = json.loads(cleaned[start : end + 1])
    except json.JSONDecodeError as exc:
        raise DraftError(f"Failed to parse LLM JSON output: {exc}") from exc
    if not isinstance(parsed, dict):
        raise DraftError("LLM JSON output must be an object.")
    return parsed


def _clamp_post_text(text: str) -> str:
    cleaned = text.strip()
    if len(cleaned) <= MAX_COMMENTARY_CHARS:
        return cleaned
    return cleaned[: MAX_COMMENTARY_CHARS - 3].rstrip() + "..."


def _normalize_draft_payload(
    payload: dict[str, Any],
    *,
    pillar: str,
    signals: Sequence[MarketSignal],
    provider: str,
    today: str,
) -> GeneratedDraft:
    title = str(payload.get("title") or f"{PILLAR_LABELS.get(pillar, pillar)} Update").strip()
    post_text = _clamp_post_text(str(payload.get("post_text") or ""))
    if not post_text:
        raise DraftError("Generated draft is missing 'post_text'.")

    hooks_raw = payload.get("hook_alternatives") or []
    hooks = [str(h).strip() for h in hooks_raw if str(h).strip()][:3]

    tags_raw = payload.get("hashtags") or []
    hashtags = []
    for tag in tags_raw:
        t = str(tag).strip()
        if not t:
            continue
        hashtags.append(t if t.startswith("#") else f"#{t}")

    allowed_urls = {normalize_url(s.url): s.url for s in signals}
    cited_raw = payload.get("source_urls") or []
    source_urls: list[str] = []
    for u in cited_raw:
        norm = normalize_url(str(u))
        if norm in allowed_urls and allowed_urls[norm] not in source_urls:
            source_urls.append(allowed_urls[norm])
    if not source_urls and signals:
        source_urls = [s.url for s in signals[:2]]

    x_raw = payload.get("x_posts") or []
    x_candidates = x_raw if isinstance(x_raw, list) else [str(x_raw)]
    x_posts = normalize_x_posts(
        x_candidates,
        fallback_text=post_text,
        include_links=False,
    )

    return GeneratedDraft(
        date=today,
        pillar=pillar,
        title=title,
        post_text=post_text,
        hook_alternatives=hooks,
        hashtags=hashtags[:5],
        source_urls=source_urls,
        provider=provider,
        signals=list(signals),
        x_posts=x_posts,
    )


_RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})
_GEMINI_FALLBACK_MODEL = "gemini-2.5-flash-lite"


def _call_gemini(
    prompt: str,
    *,
    api_key: str,
    model: str,
    transport: HttpTransport,
    retry_delays: Sequence[float] = (2.0, 4.0),
) -> dict[str, Any]:
    body = json.dumps(
        {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": 0.65,
                "responseMimeType": "application/json",
            },
        }
    ).encode("utf-8")

    models_to_try = [model]
    if model == DEFAULT_GEMINI_MODEL and _GEMINI_FALLBACK_MODEL != model:
        models_to_try.append(_GEMINI_FALLBACK_MODEL)

    last_error = ""
    for candidate_model in models_to_try:
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{candidate_model}:generateContent"
        )
        attempts = len(retry_delays) + 1
        for attempt in range(attempts):
            resp = transport.request(
                "POST",
                url,
                headers={
                    "Content-Type": "application/json",
                    "x-goog-api-key": api_key,
                },
                body=body,
                timeout=60.0,
            )
            if resp.status_code < 400:
                data = resp.json()
                try:
                    text = data["candidates"][0]["content"]["parts"][0]["text"]
                except (KeyError, IndexError, TypeError) as exc:
                    raise DraftError(f"Unexpected Gemini response structure: {data}") from exc
                return _extract_json_object(str(text))

            last_error = (
                f"Gemini API error ({resp.status_code}) on {candidate_model}: {resp.text[:300]}"
            )
            if resp.status_code not in _RETRYABLE_STATUS_CODES:
                raise DraftError(last_error)
            if attempt < len(retry_delays):
                time.sleep(retry_delays[attempt])

    raise DraftError(last_error or "Gemini API request failed after retries.")


def _call_openai_compatible(
    prompt: str,
    *,
    api_key: str,
    model: str,
    base_url: str,
    transport: HttpTransport,
) -> dict[str, Any]:
    url = f"{base_url.rstrip('/')}/chat/completions"
    body = json.dumps(
        {
            "model": model,
            "temperature": 0.65,
            "response_format": {"type": "json_object"},
            "messages": [
                {
                    "role": "system",
                    "content": "You return only valid JSON matching the requested schema.",
                },
                {"role": "user", "content": prompt},
            ],
        }
    ).encode("utf-8")
    resp = transport.request(
        "POST",
        url,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        body=body,
        timeout=60.0,
    )
    if resp.status_code >= 400:
        raise DraftError(f"OpenAI-compatible API error ({resp.status_code}): {resp.text[:300]}")
    data = resp.json()
    try:
        text = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise DraftError(f"Unexpected OpenAI-compatible response structure: {data}") from exc
    return _extract_json_object(str(text))


def _build_template_draft(
    *,
    pillar: str,
    signals: Sequence[MarketSignal],
    today: str,
) -> GeneratedDraft:
    label = PILLAR_LABELS.get(pillar, pillar)
    top = signals[:3]
    bullets = "\n".join(f"- {s.title} ({s.source}): {s.url}" for s in top)
    tag_map = {
        "data-engineering": ["#DataEngineering", "#Lakehouse", "#Python", "#CloudData"],
        "genai-engineering": ["#GenAI", "#RAG", "#AIEngineering", "#LLMs"],
        "agentic-ai": ["#AgenticAI", "#AIAgents", "#AIEngineering", "#LLMOps"],
        "mlops": ["#MLOps", "#MLflow", "#CICD", "#ProductionAI"],
        "career-advice": ["#DataEngineering", "#AIEngineering", "#TechCareers", "#BuildInPublic"],
    }
    tags = tag_map.get(pillar, ["#DataEngineering", "#GenAI", "#MLOps"])
    post_text = _clamp_post_text(
        f"A few {label} signals worth paying attention to this week:\n\n"
        f"{bullets}\n\n"
        f"Draft note: Configure GEMINI_API_KEY or OPENAI_API_KEY to turn these signals into a "
        f"tailored narrative in your voice.\n\n"
        f"What stood out most in your stack this week?\n\n"
        + " ".join(tags)
    )
    return GeneratedDraft(
        date=today,
        pillar=pillar,
        title=f"{label} Weekly Signal Digest",
        post_text=post_text,
        hook_alternatives=[
            f"Three {label} updates that caught my eye this week:",
            f"What builders in {label} are talking about right now:",
        ],
        hashtags=tags,
        source_urls=[s.url for s in top],
        provider="template",
        signals=list(signals),
        x_posts=split_into_x_posts(post_text, include_links=False),
    )


def generate_market_draft(
    *,
    profile_markdown: str,
    pillar: str,
    signals: Sequence[MarketSignal],
    recent_titles: Sequence[str] = (),
    topic: str | None = None,
    provider: str = "auto",
    gemini_api_key: str | None = None,
    gemini_model: str | None = None,
    openai_api_key: str | None = None,
    openai_model: str | None = None,
    openai_base_url: str | None = None,
    transport: HttpTransport | None = None,
    today: str | None = None,
) -> GeneratedDraft:
    """Generate a grounded LinkedIn draft from public market signals and profile context."""
    if not signals:
        raise DraftError(f"No market signals collected for pillar '{pillar}'.")

    date_str = today or datetime.now(UTC).date().isoformat()
    tx = transport or UrllibTransport()

    g_key = gemini_api_key if gemini_api_key is not None else os.environ.get("GEMINI_API_KEY", "")
    g_key = g_key.strip()
    o_key = openai_api_key if openai_api_key is not None else os.environ.get("OPENAI_API_KEY", "")
    o_key = o_key.strip()

    chosen = provider.strip().lower()
    if chosen == "auto":
        if g_key:
            chosen = "gemini"
        elif o_key:
            chosen = "openai"
        else:
            raise DraftError(
                "No LLM API key found. Set GEMINI_API_KEY or OPENAI_API_KEY "
                "(or pass --llm-provider template for a signal-only digest)."
            )

    if chosen == "template":
        return _build_template_draft(pillar=pillar, signals=signals, today=date_str)

    prompt = build_draft_prompt(
        profile_markdown=profile_markdown,
        pillar=pillar,
        signals=signals,
        recent_titles=recent_titles,
        topic=topic,
    )

    if chosen == "gemini":
        if not g_key:
            raise DraftError("GEMINI_API_KEY is required when --llm-provider gemini.")
        model = (gemini_model or os.environ.get("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL).strip()
        payload = _call_gemini(prompt, api_key=g_key, model=model, transport=tx)
        return _normalize_draft_payload(
            payload,
            pillar=pillar,
            signals=signals,
            provider=f"gemini:{model}",
            today=date_str,
        )

    if chosen == "openai":
        if not o_key:
            raise DraftError("OPENAI_API_KEY is required when --llm-provider openai.")
        model = (openai_model or os.environ.get("OPENAI_MODEL") or DEFAULT_OPENAI_MODEL).strip()
        base_url = (
            openai_base_url or os.environ.get("OPENAI_BASE_URL") or DEFAULT_OPENAI_BASE_URL
        ).strip()
        payload = _call_openai_compatible(
            prompt,
            api_key=o_key,
            model=model,
            base_url=base_url,
            transport=tx,
        )
        return _normalize_draft_payload(
            payload,
            pillar=pillar,
            signals=signals,
            provider=f"openai:{model}",
            today=date_str,
        )

    raise DraftError(
        f"Unsupported llm provider '{provider}'. Expected auto, gemini, openai, or template."
    )


def save_draft_markdown(out_dir: str | Path, draft: GeneratedDraft) -> Path:
    directory = Path(out_dir)
    directory.mkdir(parents=True, exist_ok=True)
    base = f"{draft.date}-{draft.pillar}"
    path = directory / f"{base}.md"
    counter = 2
    while path.exists():
        path = directory / f"{base}-{counter}.md"
        counter += 1
    path.write_text(draft.to_markdown(), encoding="utf-8")
    return path
