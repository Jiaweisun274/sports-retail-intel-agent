"""
Provider-agnostic entrypoint. Everything else in the codebase (Streamlit
app, scheduled anomaly scan, tests) imports `ask` from here and never needs
to know or care whether Claude or OpenAI actually answered the question --
both backends implement the same tool-use loop (get_schema / run_sql,
guardrails, reasoning trace) against the same TOOL_DEFINITIONS, just with
each provider's own request/response wire format. See
src/agent/providers/anthropic_provider.py and openai_provider.py.

Switch providers with one .env line: LLM_PROVIDER=anthropic (default) or
LLM_PROVIDER=openai. This exists because during development it's normal to
use whichever API key currently has credit on it, without that choice
leaking into the guardrails, the SQL layer, or the UI.
"""

from __future__ import annotations

import os

from src.agent.types import AgentResult

_PROVIDERS = {"anthropic", "openai"}


def ask(question: str, model: str | None = None, provider: str | None = None) -> AgentResult:
    provider = (provider or os.environ.get("LLM_PROVIDER", "anthropic")).lower().strip()
    if provider not in _PROVIDERS:
        raise ValueError(
            f"Unknown LLM_PROVIDER {provider!r}, expected one of {sorted(_PROVIDERS)}"
        )

    if provider == "anthropic":
        from src.agent.providers.anthropic_provider import ask as _ask
    else:
        from src.agent.providers.openai_provider import ask as _ask

    return _ask(question, model=model)
