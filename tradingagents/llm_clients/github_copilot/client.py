"""``GitHubCopilotClient`` — the LLM client for the ``github_copilot`` provider.

It wires the token manager, dynamic base URL, IDE headers and transport
selection into a LangChain-compatible chat model. The short-lived Copilot token
is injected per-request via an httpx event hook, so it refreshes automatically
without rebuilding the client, and a single safe retry is performed on 401.
"""

from __future__ import annotations

import asyncio
import os
import warnings
from typing import Any, Optional

import httpx
from pydantic import PrivateAttr

from ..base_client import BaseLLMClient
from ..openai_client import NormalizedChatOpenAI
from .auth import resolve_github_source_token
from .discovery import FALLBACK_COPILOT_MODELS, discover_models
from .endpoints import normalize_override_base_url
from .errors import CopilotError, MissingGitHubTokenError, UnsupportedTransportError
from .headers import build_copilot_headers
from .token_cache import CopilotTokenManager, get_token_manager
from .transports import ANTHROPIC_MESSAGES, RESPONSES, resolve_copilot_transport

# A non-empty placeholder; the real bearer token is set by the auth hook.
_API_KEY_PLACEHOLDER = "copilot-managed-token"

_PASSTHROUGH_KWARGS = ("temperature", "max_tokens", "timeout", "max_retries")


def _is_auth_error(exc: BaseException) -> bool:
    if getattr(exc, "status_code", None) == 401:
        return True
    response = getattr(exc, "response", None)
    if response is not None and getattr(response, "status_code", None) == 401:
        return True
    try:
        import openai

        return isinstance(exc, openai.AuthenticationError)
    except Exception:  # pragma: no cover - openai always present in practice
        return False


class ChatCopilot(NormalizedChatOpenAI):
    """ChatOpenAI configured for Copilot, with a single safe 401 retry."""

    _copilot_manager: Optional[CopilotTokenManager] = PrivateAttr(default=None)

    def _retry_on_auth(self, exc: BaseException) -> bool:
        if self._copilot_manager is not None and _is_auth_error(exc):
            # Drop the stale short-lived token; the next request re-exchanges.
            self._copilot_manager.invalidate()
            return True
        return False

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        try:
            return super()._generate(messages, stop=stop, run_manager=run_manager, **kwargs)
        except Exception as exc:
            if self._retry_on_auth(exc):
                return super()._generate(messages, stop=stop, run_manager=run_manager, **kwargs)
            raise

    async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
        try:
            return await super()._agenerate(messages, stop=stop, run_manager=run_manager, **kwargs)
        except Exception as exc:
            if self._retry_on_auth(exc):
                return await super()._agenerate(messages, stop=stop, run_manager=run_manager, **kwargs)
            raise

    def _stream(self, messages, stop=None, run_manager=None, **kwargs):
        # Only replay if the auth error happens before any chunk is emitted;
        # replaying after partial output could duplicate content or tool calls.
        attempted_refresh = False
        while True:
            iterator = super()._stream(messages, stop=stop, run_manager=run_manager, **kwargs)
            try:
                first = next(iterator)
            except StopIteration:
                return
            except Exception as exc:
                if not attempted_refresh and self._retry_on_auth(exc):
                    attempted_refresh = True
                    continue
                raise
            yield first
            yield from iterator
            return


class GitHubCopilotClient(BaseLLMClient):
    """LLM client for GitHub Copilot models (Phase 1: Responses / Chat)."""

    def __init__(
        self,
        model: str,
        base_url: Optional[str] = None,
        *,
        github_token: Optional[str] = None,
        discovery: Optional[bool] = None,
        **kwargs,
    ):
        super().__init__(model, base_url, **kwargs)
        self.github_token = github_token
        if discovery is None:
            discovery = os.getenv("GITHUB_COPILOT_DISCOVERY_ENABLED", "true").lower() == "true"
        self.discovery_enabled = discovery

    # -- validation -----------------------------------------------------
    def _known_models(self, manager: CopilotTokenManager, api_base_url: str) -> list[str]:
        if self.discovery_enabled:
            try:
                token = manager.get_token()
                return discover_models(api_base_url, token.token)
            except CopilotError:
                pass  # fall through to the static catalog
        return list(FALLBACK_COPILOT_MODELS)

    def validate_model(self) -> bool:
        # The bare ``gpt-5.6`` id does not exist; suffixed ids (``-sol`` etc.) do.
        return self.model != "gpt-5.6"

    # -- construction ---------------------------------------------------
    def get_llm(self) -> Any:
        source_token = resolve_github_source_token(self.github_token)
        if not source_token:
            raise MissingGitHubTokenError(
                "No GitHub token configured. Set COPILOT_GITHUB_TOKEN (or GH_TOKEN / "
                "GITHUB_TOKEN) to a GitHub account with Copilot access."
            )

        manager = get_token_manager(source_token)
        token = manager.get_token()

        override = normalize_override_base_url(self.base_url)
        api_base_url = override or token.api_base_url

        if not self.validate_model():
            warnings.warn(
                "Model 'gpt-5.6' is not a real Copilot model id; use 'gpt-5.6-sol'.",
                RuntimeWarning,
                stacklevel=2,
            )
        elif self.model not in self._known_models(manager, api_base_url):
            warnings.warn(
                f"Model '{self.model}' was not found in the account's Copilot "
                "catalog. Continuing anyway.",
                RuntimeWarning,
                stacklevel=2,
            )

        transport = resolve_copilot_transport(self.model)
        if transport == ANTHROPIC_MESSAGES:
            raise UnsupportedTransportError(
                f"Claude model '{self.model}' needs the Anthropic transport, "
                "which is not implemented yet."
            )
        use_responses_api = transport == RESPONSES

        timeout = self.kwargs.get("timeout", 60)
        http_client = httpx.Client(
            timeout=timeout, event_hooks={"request": [self._make_sync_auth_hook(manager)]}
        )
        http_async_client = httpx.AsyncClient(
            timeout=timeout, event_hooks={"request": [self._make_async_auth_hook(manager)]}
        )

        llm_kwargs: dict[str, Any] = {
            "model": self.model,
            "base_url": api_base_url,
            "api_key": _API_KEY_PLACEHOLDER,
            "use_responses_api": use_responses_api,
            "default_headers": build_copilot_headers(initiator="user"),
            "http_client": http_client,
            "http_async_client": http_async_client,
        }
        for key in _PASSTHROUGH_KWARGS:
            if key in self.kwargs and self.kwargs[key] is not None:
                llm_kwargs[key] = self.kwargs[key]

        llm = ChatCopilot(**llm_kwargs)
        llm._copilot_manager = manager
        return llm

    # -- auth hooks -----------------------------------------------------
    @staticmethod
    def _make_sync_auth_hook(manager: CopilotTokenManager):
        def hook(request: httpx.Request) -> None:
            request.headers["Authorization"] = f"Bearer {manager.get_token().token}"

        return hook

    @staticmethod
    def _make_async_auth_hook(manager: CopilotTokenManager):
        async def hook(request: httpx.Request) -> None:
            token = await asyncio.to_thread(manager.get_token)
            request.headers["Authorization"] = f"Bearer {token.token}"

        return hook
