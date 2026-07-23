"""Dynamic model discovery against ``GET ${api_base_url}/models``.

Discovery lets the provider follow the account's real Copilot entitlement
instead of a hard-coded list. Results are cached briefly and fall back to a
small static catalog with real model IDs when discovery is unavailable.
"""

from __future__ import annotations

import time
from typing import Dict, List, Optional, Tuple

import httpx

from .errors import ModelDiscoveryError
from .headers import build_copilot_headers

# Used only when discovery cannot run (no token, offline, request failed, or the
# user disabled it). These must be real IDs; note the ``-sol`` suffix.
FALLBACK_COPILOT_MODELS: List[str] = [
    "gpt-5.6-sol",
    "gpt-4o",
]

_DISCOVERY_TTL_SECONDS = 10 * 60

# Cache keyed by API base URL: (expires_at, model_ids).
_cache: Dict[str, Tuple[float, List[str]]] = {}


def _is_chat_model(entry: dict) -> bool:
    model_id = (entry.get("id") or "").lower()
    if not model_id:
        return False
    # Exclude embeddings and internal/router pseudo-models.
    if "embedding" in model_id or model_id.endswith("-router"):
        return False
    model_type = (entry.get("model_type") or entry.get("object") or "").lower()
    if model_type in ("embedding", "embeddings"):
        return False
    if entry.get("model_picker_enabled") is False and entry.get("capabilities") is None:
        return False
    return True


def discover_models(
    api_base_url: str,
    token: str,
    *,
    timeout: float = 30.0,
    http_client: Optional[httpx.Client] = None,
    use_cache: bool = True,
) -> List[str]:
    """Return the chat-capable model IDs the account may use.

    Raises :class:`ModelDiscoveryError` on failure. Original model IDs are
    preserved verbatim (``-sol``/``-terra``/``-luna`` suffixes are kept).
    """
    now = time.time()
    if use_cache:
        cached = _cache.get(api_base_url)
        if cached and cached[0] > now:
            return list(cached[1])

    headers = build_copilot_headers(initiator="user")
    headers["Authorization"] = f"Bearer {token}"
    headers["Accept"] = "application/json"

    client = http_client or httpx.Client(timeout=timeout)
    try:
        response = client.get(f"{api_base_url.rstrip('/')}/models", headers=headers)
    except httpx.HTTPError as exc:
        raise ModelDiscoveryError("Network error while listing Copilot models.") from exc
    finally:
        if http_client is None:
            client.close()

    if response.status_code >= 400:
        raise ModelDiscoveryError(
            f"Copilot model discovery failed with status {response.status_code}."
        )

    try:
        payload = response.json()
    except ValueError as exc:
        raise ModelDiscoveryError("Copilot model discovery returned invalid JSON.") from exc

    entries = payload.get("data") if isinstance(payload, dict) else payload
    model_ids = [e["id"] for e in (entries or []) if _is_chat_model(e)]

    if use_cache:
        _cache[api_base_url] = (now + _DISCOVERY_TTL_SECONDS, list(model_ids))
    return model_ids


def invalidate_cache(api_base_url: Optional[str] = None) -> None:
    if api_base_url is None:
        _cache.clear()
    else:
        _cache.pop(api_base_url, None)
