"""Derive the Copilot API base URL from a short-lived token's ``proxy-ep``.

Only hosts under ``githubcopilot.com`` are trusted. This prevents an attacker
who can influence the token payload from redirecting inference traffic to an
arbitrary host (SSRF).
"""

from __future__ import annotations

# Used when the short-lived token carries no ``proxy-ep`` field.
FALLBACK_API_BASE_URL = "https://api.individual.githubcopilot.com"

# The generic endpoint. Treated as "not an explicit override" so that callers
# who leave the default in place still get account-correct dynamic routing.
GENERIC_API_BASE_URL = "https://api.githubcopilot.com"

_TRUSTED_SUFFIX = ".githubcopilot.com"
_TRUSTED_HOST = "githubcopilot.com"


def _is_trusted_host(host: str) -> bool:
    host = host.strip().lower()
    return host == _TRUSTED_HOST or host.endswith(_TRUSTED_SUFFIX)


def validated_api_url(url: str | None) -> str | None:
    """Return ``url`` if it is a trusted githubcopilot.com https endpoint.

    Used for the ``endpoints.api`` field returned by the token exchange. Returns
    ``None`` when the value is missing or fails the allowlist so the caller can
    fall back to ``proxy-ep`` derivation.
    """
    if not url:
        return None
    trimmed = url.strip().rstrip("/")
    host = trimmed.split("://", 1)[-1].split("/", 1)[0].split(":", 1)[0].lower()
    if not _is_trusted_host(host):
        return None
    if trimmed.startswith("http://"):
        trimmed = "https://" + trimmed[len("http://"):]
    elif not trimmed.startswith("https://"):
        trimmed = "https://" + trimmed
    return trimmed


def api_base_url_from_proxy_ep(proxy_ep: str | None) -> str:
    """Convert a ``proxy-ep`` value into a validated API base URL.

    ``proxy.enterprise.githubcopilot.com`` -> ``https://api.enterprise.githubcopilot.com``

    Raises ``UntrustedEndpointError`` if the host is not under githubcopilot.com.
    """
    from .errors import UntrustedEndpointError

    if not proxy_ep:
        return FALLBACK_API_BASE_URL

    host = proxy_ep.strip().lower()
    # Tolerate a scheme or path accidentally being included.
    host = host.split("://", 1)[-1].split("/", 1)[0]

    if not _is_trusted_host(host):
        raise UntrustedEndpointError(
            "Refusing to route Copilot traffic to an untrusted host."
        )

    if host.startswith("proxy."):
        host = "api." + host[len("proxy."):]

    return f"https://{host}"


def normalize_override_base_url(base_url: str | None) -> str | None:
    """Return an explicit base-url override, or ``None`` if it should be derived.

    An empty value or the generic endpoint means "derive from the token".
    A non-generic override is validated against the allowlist unless it is a
    local proxy (opt-in for testing/self-hosted gateways).
    """
    from .errors import UntrustedEndpointError

    if not base_url:
        return None

    trimmed = base_url.rstrip("/")
    if trimmed == GENERIC_API_BASE_URL:
        return None

    host = trimmed.split("://", 1)[-1].split("/", 1)[0].split(":", 1)[0].lower()
    is_local = host in ("localhost", "127.0.0.1") or host.endswith(".local")
    if not is_local and not _is_trusted_host(host):
        raise UntrustedEndpointError(
            "Custom Copilot base URL must be a githubcopilot.com host or a local proxy."
        )
    return trimmed
