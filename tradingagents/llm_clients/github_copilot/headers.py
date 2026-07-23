"""Copilot IDE-style request headers.

These mirror the headers used by the reference OpenClaw implementation so the
Copilot proxy recognizes the caller as a supported editor integration. Security
critical headers (``Authorization``) are never set here; the token manager
injects those per-request.
"""

from __future__ import annotations

from typing import Dict, Optional

# Sent when exchanging the GitHub source token for a Copilot token.
GITHUB_API_VERSION = "2025-04-01"
EDITOR_VERSION = "vscode/1.107.0"
EDITOR_PLUGIN_VERSION = "copilot-chat/0.35.0"
USER_AGENT = "GitHubCopilotChat/0.35.0"
INTEGRATION_ID = "vscode-chat"

# Security-critical headers that a caller must never be allowed to override.
_PROTECTED_HEADERS = frozenset({"authorization", "copilot-integration-id"})


def build_token_exchange_headers() -> Dict[str, str]:
    """Headers for ``GET /copilot_internal/v2/token``."""
    return {
        "Accept": "application/json",
        "X-Github-Api-Version": GITHUB_API_VERSION,
        "Editor-Version": EDITOR_VERSION,
        "Editor-Plugin-Version": EDITOR_PLUGIN_VERSION,
        "User-Agent": USER_AGENT,
    }


def build_copilot_headers(
    *,
    initiator: str = "user",
    has_images: bool = False,
    extra: Optional[Dict[str, str]] = None,
) -> Dict[str, str]:
    """Base + dynamic headers for inference and model-discovery requests.

    ``initiator`` is ``"user"`` for a new user message and ``"agent"`` for a
    tool-result follow-up. Caller-supplied ``extra`` headers are merged first so
    provider-controlled and security-critical headers always win.
    """
    if initiator not in ("user", "agent"):
        raise ValueError("initiator must be 'user' or 'agent'")

    headers: Dict[str, str] = {}
    if extra:
        for key, value in extra.items():
            if key.lower() in _PROTECTED_HEADERS:
                continue
            headers[key] = value

    headers.update(
        {
            "Accept-Encoding": "identity",
            "Editor-Version": EDITOR_VERSION,
            "Editor-Plugin-Version": EDITOR_PLUGIN_VERSION,
            "User-Agent": USER_AGENT,
            "Copilot-Integration-Id": INTEGRATION_ID,
            "Openai-Organization": "github-copilot",
            "x-initiator": initiator,
        }
    )
    if has_images:
        headers["Copilot-Vision-Request"] = "true"
    return headers
