"""Resolve which wire transport a Copilot model uses.

The reference implementation routes by model family:

* GPT / o-series  -> OpenAI Responses API
* Gemini          -> OpenAI Chat Completions API
* Claude          -> Anthropic Messages API
"""

from __future__ import annotations

from typing import Optional

RESPONSES = "responses"
CHAT_COMPLETIONS = "chat"
ANTHROPIC_MESSAGES = "anthropic"


def _family_from_id(model_id: str) -> str:
    mid = (model_id or "").lower()
    if mid.startswith(("gpt-", "o1", "o3", "o4")) or mid in ("gpt-4o", "gpt-4o-mini"):
        return RESPONSES
    if mid.startswith("gemini"):
        return CHAT_COMPLETIONS
    if mid.startswith("claude"):
        return ANTHROPIC_MESSAGES
    # Unknown families default to Responses, matching the GPT/o-series path.
    return RESPONSES


def resolve_copilot_transport(model_id: str, metadata: Optional[dict] = None) -> str:
    """Return the transport for ``model_id``.

    Prefers capability metadata from ``/models`` when available, then falls back
    to model-family heuristics.
    """
    if metadata:
        capabilities = metadata.get("capabilities") or {}
        supports = capabilities.get("supports") or {}
        # Some catalogs expose an explicit transport/type hint.
        hinted = metadata.get("transport") or capabilities.get("type")
        if hinted in (RESPONSES, CHAT_COMPLETIONS, ANTHROPIC_MESSAGES):
            return hinted
        if supports.get("responses"):
            return RESPONSES
    return _family_from_id(model_id)
