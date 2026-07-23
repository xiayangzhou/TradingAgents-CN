"""GitHub Copilot LLM provider for TradingAgents-CN.

Implements the Copilot provider lifecycle: GitHub source token -> short-lived
Copilot token exchange, cached refresh, dynamic API base URL, Copilot IDE
headers, model discovery and transport selection.
"""

from __future__ import annotations

from .client import ChatCopilot, GitHubCopilotClient
from .errors import (
    CopilotEntitlementError,
    CopilotError,
    MissingGitHubTokenError,
    ModelDiscoveryError,
    TokenExchangeError,
    UnsupportedTransportError,
    UntrustedEndpointError,
)
from .token_cache import CopilotToken, CopilotTokenManager, get_token_manager

__all__ = [
    "ChatCopilot",
    "GitHubCopilotClient",
    "CopilotToken",
    "CopilotTokenManager",
    "get_token_manager",
    "CopilotError",
    "MissingGitHubTokenError",
    "TokenExchangeError",
    "CopilotEntitlementError",
    "UntrustedEndpointError",
    "UnsupportedTransportError",
    "ModelDiscoveryError",
]
