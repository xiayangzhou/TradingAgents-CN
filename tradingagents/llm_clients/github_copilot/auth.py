"""GitHub source-token resolution and Copilot token exchange.

Two distinct credentials are involved:

* GitHub source token (long-lived, e.g. ``ghu_...``) used only to mint Copilot
  tokens. Resolved from the environment / provider config.
* Copilot API token (short-lived, ~30 min) returned by the exchange endpoint
  and used as the ``Authorization`` bearer for inference.
"""

from __future__ import annotations

import os
import re
import time
from typing import Optional

import httpx

from .endpoints import api_base_url_from_proxy_ep, validated_api_url
from .errors import TokenExchangeError
from .headers import build_token_exchange_headers

# Read order matches the reference implementation; the last entry is a legacy
# alias kept for backward compatibility with existing TradingAgents-CN config.
_SOURCE_TOKEN_ENV_VARS = (
    "COPILOT_GITHUB_TOKEN",
    "GH_TOKEN",
    "GITHUB_TOKEN",
    "GITHUB_COPILOT_API_KEY",
)

_TOKEN_EXCHANGE_URL = "https://api.github.com/copilot_internal/v2/token"

_PLACEHOLDER_VALUES = frozenset({"", "your-token-here", "your-api-key", "ghu_xxx"})

_EXP_RE = re.compile(r"(?:^|;)\s*exp=(\d+)")
_PROXY_EP_RE = re.compile(r"(?:^|;)\s*proxy-ep=([^;]+)")


def resolve_github_source_token(explicit: Optional[str] = None) -> Optional[str]:
    """Return the GitHub source token, or ``None`` if none is configured.

    An explicit value (e.g. from a database provider config) takes precedence,
    then the environment variables in :data:`_SOURCE_TOKEN_ENV_VARS`.
    """
    candidates = [explicit] + [os.getenv(name) for name in _SOURCE_TOKEN_ENV_VARS]
    for value in candidates:
        if value and value.strip() and value.strip() not in _PLACEHOLDER_VALUES:
            return value.strip()
    return None


def parse_proxy_ep(token: str) -> Optional[str]:
    """Extract the ``proxy-ep`` field from a short-lived Copilot token."""
    match = _PROXY_EP_RE.search(token or "")
    return match.group(1).strip() if match else None


def parse_expiry(token: str, response_expires_at: Optional[int]) -> int:
    """Return the token expiry as epoch seconds.

    Prefers the server-provided ``expires_at`` and falls back to the ``exp``
    field embedded in the token string. If neither is present, assume a
    conservative short lifetime so the next call refreshes promptly.
    """
    if response_expires_at:
        return int(response_expires_at)
    match = _EXP_RE.search(token or "")
    if match:
        return int(match.group(1))
    # Conservative default: assume the token is already near expiry.
    return int(time.time()) + 5 * 60


def exchange_github_token(
    source_token: str,
    *,
    timeout: float = 30.0,
    http_client: Optional[httpx.Client] = None,
    max_retries: int = 4,
) -> dict:
    """Exchange a GitHub source token for a short-lived Copilot token.

    Returns a dict with ``token``, ``expires_at`` (epoch seconds) and
    ``api_base_url``. Raises :class:`TokenExchangeError` on failure. The raw
    token is never included in raised error messages.

    The exchange endpoint intermittently returns 5xx (e.g. 502) and also
    transient 401/403/429 for otherwise-valid source tokens (e.g. brief
    secondary rate limiting); those are retried with a short exponential
    backoff so a single hiccup doesn't abort a whole analysis.
    """
    headers = build_token_exchange_headers()
    headers["Authorization"] = f"token {source_token}"

    client = http_client or httpx.Client(timeout=timeout)
    try:
        response = None
        for attempt in range(max_retries):
            try:
                response = client.get(_TOKEN_EXCHANGE_URL, headers=headers)
            except httpx.HTTPError as exc:  # network/DNS/TLS
                if attempt + 1 >= max_retries:
                    raise TokenExchangeError(
                        "Network error while exchanging GitHub token for a Copilot token."
                    ) from exc
                time.sleep(0.5 * (2 ** attempt))
                continue

            # Retry transient upstream errors. The token endpoint returns 5xx
            # occasionally, and also intermittently rejects otherwise-valid
            # source tokens with 401/403/429 (brief secondary rate limiting);
            # retry all of those so one hiccup doesn't fail the whole analysis.
            transient = response.status_code in (401, 403, 429) or response.status_code >= 500
            if transient and attempt + 1 < max_retries:
                time.sleep(0.5 * (2 ** attempt))
                continue
            break
    finally:
        if http_client is None:
            client.close()

    if response.status_code in (401, 403):
        raise TokenExchangeError(
            "GitHub token was rejected or lacks Copilot entitlement."
        )
    if response.status_code >= 400:
        raise TokenExchangeError(
            f"Copilot token exchange failed with status {response.status_code}."
        )

    try:
        payload = response.json()
    except ValueError as exc:
        raise TokenExchangeError("Copilot token exchange returned invalid JSON.") from exc

    token = payload.get("token")
    if not token:
        raise TokenExchangeError("Copilot token exchange response contained no token.")

    expires_at = parse_expiry(token, payload.get("expires_at"))

    # Prefer the explicit endpoint advertised by the exchange response; fall
    # back to deriving it from the token's proxy-ep. Both are allowlist-checked.
    endpoints = payload.get("endpoints") or {}
    api_base_url = validated_api_url(endpoints.get("api")) or api_base_url_from_proxy_ep(
        parse_proxy_ep(token)
    )

    return {"token": token, "expires_at": expires_at, "api_base_url": api_base_url}
