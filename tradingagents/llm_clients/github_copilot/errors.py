"""Sanitized error types for the GitHub Copilot provider.

None of these errors must ever carry a raw token, an ``Authorization`` header
or a full HTTP response body. Callers may surface ``str(error)`` directly to a
user-facing layer, so messages are kept generic and secret-free.
"""

from __future__ import annotations


class CopilotError(Exception):
    """Base class for all GitHub Copilot provider errors."""


class MissingGitHubTokenError(CopilotError):
    """No GitHub source token could be resolved from config or environment."""


class TokenExchangeError(CopilotError):
    """Exchanging the GitHub source token for a Copilot token failed."""


class CopilotEntitlementError(CopilotError):
    """The account is not entitled to Copilot or to the requested model."""


class UntrustedEndpointError(CopilotError):
    """A derived API base URL failed the hostname allowlist check."""


class UnsupportedTransportError(CopilotError):
    """The requested model uses a transport that is not implemented yet."""


class ModelDiscoveryError(CopilotError):
    """Querying the account model catalog failed."""
