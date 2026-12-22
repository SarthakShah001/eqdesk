"""Thin wrapper over the Anthropic SDK: one structured-output call, with usage logged.

The LLM reads and writes text; numbers and grades always come from code.
Off unless llm.enabled is true in settings (API calls cost money).
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from .config import Config, now_ist


class LLMUnavailable(RuntimeError):
    pass


def make_client(cfg: Config):
    if not cfg.get("llm.enabled", False):
        raise LLMUnavailable("LLM is off (set llm.enabled: true in config/settings.yaml or config/local.yaml)")
    try:
        import anthropic
    except ImportError as exc:
        raise LLMUnavailable("anthropic is not installed: pip install -e '.[llm]'") from exc
    # Zero-arg client: reads ANTHROPIC_API_KEY, or an `ant auth login` profile.
    return anthropic.Anthropic()


def _create(client, cfg: Config, **kw):
    """Through the beta endpoint with server-side fallbacks (another model answers if this one declines),
    unless llm.fallbacks is off or the client has no beta surface (test fakes)."""
    if cfg.get("llm.fallbacks", True) and hasattr(client, "beta"):
        return client.beta.messages.create(betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kw)
    return client.messages.create(**kw)


def structured_call(client, cfg: Config, conn: sqlite3.Connection | None, job: str, system: str,
                    user: str, schema: dict[str, Any], max_tokens: int = 16000, model: str | None = None,
                    effort: str | None = None) -> dict[str, Any]:
    """One request whose reply must match `schema`. Raises on refusal, truncation or a schema failure."""
    import anthropic

    model = model or cfg.get("llm.model", "claude-opus-5-6")
    kw = dict(model=model, max_tokens=max_tokens, system=system, messages=[{"role": "user", "content": user}],
              thinking={"type": "adaptive"},
              output_config={"effort": effort or cfg.get("llm.effort", "low"),
                             "format": {"type": "json_schema", "schema": schema}})
    try:
        response = _create(client, cfg, **kw)
        if getattr(response, "stop_reason", None) == "schema_enforcement_failed":
            response = _create(client, cfg, **kw)          # discard and resend once; it can succeed
    except anthropic.RateLimitError as exc:
        raise LLMUnavailable(f"rate limited after retries: {exc.message}") from exc
    except anthropic.AuthenticationError as exc:
        raise LLMUnavailable("Anthropic credentials missing or invalid (ANTHROPIC_API_KEY or `ant auth login`)") from exc
    except anthropic.APIStatusError as exc:
        raise LLMUnavailable(f"API error {exc.status_code}: {exc.message}") from exc
    except anthropic.APIConnectionError as exc:
        raise LLMUnavailable(f"network error: {exc}") from exc

    if conn is not None:
        usage = getattr(response, "usage", None)
        conn.execute(
            "INSERT INTO llm_usage (at, job, model, input_tokens, output_tokens, request_id) VALUES (?,?,?,?,?,?)",
            (now_ist().isoformat(), job, model,
             getattr(usage, "input_tokens", None), getattr(usage, "output_tokens", None),
             getattr(response, "_request_id", None)),
        )
        conn.commit()

    if response.stop_reason == "refusal":
        raise LLMUnavailable("the model declined this request")
    if response.stop_reason == "schema_enforcement_failed":
        raise LLMUnavailable("the reply did not match the expected format twice")
    if response.stop_reason == "max_tokens":
        raise LLMUnavailable("reply hit max_tokens; lower llm.batch_size")
    text = next((b.text for b in response.content if b.type == "text"), None)
    if text is None:
        raise LLMUnavailable("no text in reply")
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise LLMUnavailable(f"reply was not valid JSON: {exc}") from exc
