"""Short-lived Copilot token cache with automatic refresh.

A :class:`CopilotTokenManager` owns exactly one GitHub source token and manages
the short-lived Copilot token minted from it: it caches the token, refreshes it
before expiry, serializes concurrent refreshes with a lock, and supports
explicit invalidation after a 401.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Callable, Dict, Optional

from .auth import exchange_github_token
from .headers import INTEGRATION_ID

# Refresh this many seconds before the token actually expires.
REFRESH_SKEW_SECONDS = 5 * 60


@dataclass(frozen=True)
class CopilotToken:
    token: str
    expires_at: float  # epoch seconds
    api_base_url: str
    integration_id: str = INTEGRATION_ID

    def is_usable(self, *, now: Optional[float] = None) -> bool:
        now = time.time() if now is None else now
        return (
            bool(self.token)
            and self.integration_id == INTEGRATION_ID
            and self.expires_at > now + REFRESH_SKEW_SECONDS
        )


class CopilotTokenManager:
    """Caches and refreshes the short-lived Copilot token for one source token."""

    def __init__(
        self,
        source_token: str,
        *,
        exchange: Optional[Callable[[str], dict]] = None,
    ):
        self._source_token = source_token
        self._exchange = exchange or exchange_github_token
        self._cached: Optional[CopilotToken] = None
        self._lock = threading.Lock()

    def get_token(self) -> CopilotToken:
        cached = self._cached
        if cached is not None and cached.is_usable():
            return cached

        with self._lock:
            # Re-check inside the lock: another thread may have refreshed while
            # we waited, so we avoid a redundant exchange (no refresh storm).
            cached = self._cached
            if cached is not None and cached.is_usable():
                return cached
            return self._exchange_and_cache()

    def refresh(self) -> CopilotToken:
        with self._lock:
            return self._exchange_and_cache()

    def invalidate(self) -> None:
        """Drop the cached token, e.g. after an inference request returns 401."""
        with self._lock:
            self._cached = None

    def _exchange_and_cache(self) -> CopilotToken:
        result = self._exchange(self._source_token)
        token = CopilotToken(
            token=result["token"],
            expires_at=float(result["expires_at"]),
            api_base_url=result["api_base_url"],
        )
        self._cached = token
        return token


# One manager per source token so multiple providers/analyses share the cache
# and its refresh lock instead of racing to exchange independently.
_managers: Dict[str, CopilotTokenManager] = {}
_managers_lock = threading.Lock()


def get_token_manager(source_token: str) -> CopilotTokenManager:
    with _managers_lock:
        manager = _managers.get(source_token)
        if manager is None:
            manager = CopilotTokenManager(source_token)
            _managers[source_token] = manager
        return manager
