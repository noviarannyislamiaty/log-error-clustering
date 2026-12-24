"""Incident summaries: deterministic offline mode plus an optional LLM adapter.

The offline summarizer turns the structured incident context into a short,
reproducible paragraph (same input -> same text), so it can be unit-tested.
:class:`LLMSummarizer` posts the same facts to an OpenAI-compatible
``/chat/completions`` endpoint via ``httpx`` when an API key is configured,
and falls back to the offline text on any error.
"""
from __future__ import annotations

import json
import os
from typing import Optional

import httpx


def _fmt_time(iso: str) -> str:
    return iso[11:16] if len(iso) >= 16 else iso


class OfflineSummarizer:
    name = "offline"

    def summarize(self, ctx: dict) -> str:
        svcs = ctx.get("services", [])
        first = ctx.get("first_service", "")
        parts = [f"Between {_fmt_time(ctx['start'])} and {_fmt_time(ctx['end'])} UTC "
                 f"({ctx.get('duration_min', 0)} min) error rates spiked on "
                 f"{len(svcs)} service{'s' if len(svcs) != 1 else ''}: {', '.join(svcs)}."]
        if len(svcs) > 1:
            parts.append(f"{first} alerted first, which makes it the most likely origin; "
                         f"the other services followed within the correlation window.")
        errs = ctx.get("errors_by_service", {})
        if errs:
            worst = sorted(errs.items(), key=lambda kv: (-kv[1], kv[0]))
            parts.append("Error volume: " + ", ".join(f"{s} {n}" for s, n in worst) + ".")
        tbs = ctx.get("top_tracebacks") or []
        if tbs:
            t = tbs[0]
            parts.append(f"Dominant traceback: {t['exc_type']} at {t['top_frame']} ({t['count']}x)"
                         + (f", e.g. \"{t['example']}\"." if t.get("example") else "."))
        tpls = ctx.get("top_error_templates") or []
        non_tb = [t for t in tpls if not t["template"].startswith("Job ")]
        if non_tb:
            t = non_tb[0]
            parts.append(f"Top error message on {t['service']}: \"{t['template']}\" ({t['count']}x).")
        before, during = ctx.get("gateway_p95_ms_before"), ctx.get("gateway_p95_ms_during")
        if before and during and during > 1.5 * before:
            parts.append(f"Gateway p95 latency rose from {before:.0f} ms to {during:.0f} ms.")
        return " ".join(parts)


class LLMSummarizer:
    """OpenAI-compatible chat-completions adapter (optional, not required for the demo)."""

    name = "llm"

    def __init__(self, api_key: Optional[str] = None, base_url: Optional[str] = None,
                 model: Optional[str] = None, client: Optional[httpx.Client] = None, timeout: float = 30.0):
        self.api_key = api_key or os.environ.get("LOGCLUST_LLM_API_KEY", "")
        self.base_url = (base_url or os.environ.get("LOGCLUST_LLM_BASE_URL", "https://api.openai.com/v1")).rstrip("/")
        self.model = model or os.environ.get("LOGCLUST_LLM_MODEL", "gpt-4o-mini")
        self.client = client or httpx.Client(timeout=timeout)
        self.fallback = OfflineSummarizer()
        self.last_error: Optional[str] = None

    def build_messages(self, ctx: dict) -> list:
        return [
            {"role": "system", "content": "You are an SRE assistant. Write a 3-4 sentence incident summary "
                                          "for an on-call engineer. Use only the facts provided; do not guess."},
            {"role": "user", "content": "Incident facts (JSON):\n" + json.dumps(ctx, sort_keys=True, default=str)},
        ]

    def summarize(self, ctx: dict) -> str:
        if not self.api_key:
            self.last_error = "no api key"
            return self.fallback.summarize(ctx)
        try:
            resp = self.client.post(f"{self.base_url}/chat/completions",
                                    headers={"Authorization": f"Bearer {self.api_key}"},
                                    json={"model": self.model, "temperature": 0,
                                          "messages": self.build_messages(ctx)})
            resp.raise_for_status()
            text = resp.json()["choices"][0]["message"]["content"].strip()
            if not text:
                raise ValueError("empty completion")
            self.last_error = None
            return text
        except (httpx.HTTPError, KeyError, IndexError, ValueError, TypeError) as exc:
            self.last_error = str(exc)
            return self.fallback.summarize(ctx)


def get_summarizer(mode: str = "offline"):
    if mode == "offline":
        return OfflineSummarizer()
    if mode == "llm":
        return LLMSummarizer()
    raise ValueError(f"unknown summarizer mode {mode!r}")
