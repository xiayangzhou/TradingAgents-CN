"""Unit tests for the GitHub Copilot provider (Phase 1).

Network calls are faked via injected fake HTTP clients; no real Copilot quota
is consumed and no real tokens are used.
"""

import threading
import time
import unittest

from tradingagents.llm_clients.provider_keys import (
    default_backend_url,
    env_key_for_provider,
    normalize_provider_key,
)
from tradingagents.llm_clients.github_copilot import auth, discovery, endpoints, headers
from tradingagents.llm_clients.github_copilot.errors import (
    TokenExchangeError,
    UntrustedEndpointError,
)
from tradingagents.llm_clients.github_copilot.token_cache import (
    REFRESH_SKEW_SECONDS,
    CopilotToken,
    CopilotTokenManager,
)
from tradingagents.llm_clients.github_copilot.transports import (
    ANTHROPIC_MESSAGES,
    CHAT_COMPLETIONS,
    RESPONSES,
    resolve_copilot_transport,
)


class _FakeResponse:
    def __init__(self, status_code=200, json_data=None, raise_json=False):
        self.status_code = status_code
        self._json = json_data or {}
        self._raise_json = raise_json

    def json(self):
        if self._raise_json:
            raise ValueError("bad json")
        return self._json


class _FakeClient:
    def __init__(self, response):
        # ``response`` may be a single response or a list consumed in order
        # (the last item repeats once exhausted).
        self._responses = response if isinstance(response, list) else [response]
        self._i = 0
        self.calls = 0
        self.last_url = None
        self.last_headers = None

    def get(self, url, headers=None):
        self.calls += 1
        self.last_url = url
        self.last_headers = headers
        resp = self._responses[min(self._i, len(self._responses) - 1)]
        self._i += 1
        return resp

    def close(self):
        pass


class ProviderKeyTests(unittest.TestCase):
    def test_normalization_aliases(self):
        self.assertEqual(normalize_provider_key("github_copilot"), "github_copilot")
        self.assertEqual(normalize_provider_key("github"), "github_copilot")
        self.assertEqual(normalize_provider_key("copilot"), "github_copilot")

    def test_env_key_and_default_url(self):
        self.assertEqual(env_key_for_provider("github_copilot"), "GITHUB_COPILOT_API_KEY")
        self.assertIn("githubcopilot.com", default_backend_url("github_copilot"))


class SourceTokenResolutionTests(unittest.TestCase):
    def setUp(self):
        self._saved = {
            k: __import__("os").environ.pop(k, None)
            for k in ("COPILOT_GITHUB_TOKEN", "GH_TOKEN", "GITHUB_TOKEN", "GITHUB_COPILOT_API_KEY")
        }

    def tearDown(self):
        import os

        for k, v in self._saved.items():
            if v is not None:
                os.environ[k] = v
            else:
                os.environ.pop(k, None)

    def test_explicit_takes_precedence(self):
        import os

        os.environ["COPILOT_GITHUB_TOKEN"] = "env-token"
        self.assertEqual(auth.resolve_github_source_token("explicit"), "explicit")

    def test_priority_order(self):
        import os

        os.environ["GITHUB_COPILOT_API_KEY"] = "legacy"
        os.environ["GITHUB_TOKEN"] = "gh-token"
        self.assertEqual(auth.resolve_github_source_token(), "gh-token")

    def test_placeholder_ignored(self):
        import os

        os.environ["COPILOT_GITHUB_TOKEN"] = "your-token-here"
        self.assertIsNone(auth.resolve_github_source_token())


class TokenExchangeParsingTests(unittest.TestCase):
    def test_parse_proxy_ep_and_expiry(self):
        token = "tid=abc;exp=1900000000;proxy-ep=proxy.enterprise.githubcopilot.com;sku=x"
        self.assertEqual(
            auth.parse_proxy_ep(token), "proxy.enterprise.githubcopilot.com"
        )
        self.assertEqual(auth.parse_expiry(token, None), 1900000000)

    def test_expiry_prefers_response_field(self):
        self.assertEqual(auth.parse_expiry("exp=1;", 1900000000), 1900000000)

    def test_missing_expiry_falls_back(self):
        before = int(time.time())
        result = auth.parse_expiry("no-exp-here", None)
        self.assertGreaterEqual(result, before)

    def test_exchange_sends_editor_headers(self):
        response = _FakeResponse(
            200,
            {
                "token": "tid=1;exp=1900000000;proxy-ep=proxy.business.githubcopilot.com",
                "expires_at": 1900000000,
            },
        )
        client = _FakeClient(response)
        result = auth.exchange_github_token("ghu_fake", http_client=client)

        self.assertEqual(client.last_headers["Authorization"], "token ghu_fake")
        self.assertEqual(client.last_headers["X-Github-Api-Version"], headers.GITHUB_API_VERSION)
        self.assertEqual(client.last_headers["Editor-Version"], headers.EDITOR_VERSION)
        self.assertEqual(result["api_base_url"], "https://api.business.githubcopilot.com")

    def test_exchange_401_raises_sanitized(self):
        client = _FakeClient(_FakeResponse(401))
        with self.assertRaises(TokenExchangeError) as ctx:
            auth.exchange_github_token("ghu_secret", http_client=client)
        self.assertNotIn("ghu_secret", str(ctx.exception))

    def test_exchange_retries_transient_5xx(self):
        ok = _FakeResponse(
            200,
            {"token": "tid=1;exp=1900000000;proxy-ep=proxy.individual.githubcopilot.com"},
        )
        client = _FakeClient([_FakeResponse(502), _FakeResponse(502), ok])
        original_sleep = auth.time.sleep
        auth.time.sleep = lambda *_: None
        try:
            result = auth.exchange_github_token("ghu_fake", http_client=client, max_retries=3)
        finally:
            auth.time.sleep = original_sleep
        self.assertEqual(client.calls, 3)
        self.assertTrue(result["token"])

    def test_exchange_prefers_endpoints_api(self):
        response = _FakeResponse(
            200,
            {
                "token": "tid=1;exp=1900000000;proxy-ep=proxy.business.githubcopilot.com",
                "expires_at": 1900000000,
                "endpoints": {"api": "https://api.enterprise.githubcopilot.com"},
            },
        )
        result = auth.exchange_github_token("ghu_fake", http_client=_FakeClient(response))
        # endpoints.api wins over the proxy-ep derivation.
        self.assertEqual(result["api_base_url"], "https://api.enterprise.githubcopilot.com")

    def test_exchange_untrusted_endpoints_api_falls_back(self):
        response = _FakeResponse(
            200,
            {
                "token": "tid=1;exp=1900000000;proxy-ep=proxy.business.githubcopilot.com",
                "endpoints": {"api": "https://evil.example.com"},
            },
        )
        result = auth.exchange_github_token("ghu_fake", http_client=_FakeClient(response))
        self.assertEqual(result["api_base_url"], "https://api.business.githubcopilot.com")


class EndpointTests(unittest.TestCase):
    def test_proxy_ep_to_api_base(self):
        self.assertEqual(
            endpoints.api_base_url_from_proxy_ep("proxy.enterprise.githubcopilot.com"),
            "https://api.enterprise.githubcopilot.com",
        )

    def test_missing_proxy_ep_uses_fallback(self):
        self.assertEqual(
            endpoints.api_base_url_from_proxy_ep(None), endpoints.FALLBACK_API_BASE_URL
        )

    def test_untrusted_host_rejected(self):
        with self.assertRaises(UntrustedEndpointError):
            endpoints.api_base_url_from_proxy_ep("proxy.evil.example.com")

    def test_generic_override_means_derive(self):
        self.assertIsNone(
            endpoints.normalize_override_base_url("https://api.githubcopilot.com")
        )
        self.assertIsNone(endpoints.normalize_override_base_url(""))

    def test_untrusted_override_rejected(self):
        with self.assertRaises(UntrustedEndpointError):
            endpoints.normalize_override_base_url("https://evil.example.com/v1")

    def test_local_override_allowed(self):
        self.assertEqual(
            endpoints.normalize_override_base_url("http://localhost:8080/v1"),
            "http://localhost:8080/v1",
        )


class TokenCacheTests(unittest.TestCase):
    def _future(self, seconds):
        return time.time() + seconds

    def test_usable_within_refresh_window(self):
        fresh = CopilotToken("t", self._future(REFRESH_SKEW_SECONDS + 60), "https://api.individual.githubcopilot.com")
        stale = CopilotToken("t", self._future(REFRESH_SKEW_SECONDS - 60), "https://api.individual.githubcopilot.com")
        self.assertTrue(fresh.is_usable())
        self.assertFalse(stale.is_usable())

    def test_get_token_caches(self):
        calls = {"n": 0}

        def fake_exchange(source):
            calls["n"] += 1
            return {"token": "t", "expires_at": self._future(3600), "api_base_url": "https://api.individual.githubcopilot.com"}

        manager = CopilotTokenManager("ghu_fake", exchange=fake_exchange)
        manager.get_token()
        manager.get_token()
        self.assertEqual(calls["n"], 1)

    def test_invalidate_forces_reexchange(self):
        calls = {"n": 0}

        def fake_exchange(source):
            calls["n"] += 1
            return {"token": "t", "expires_at": self._future(3600), "api_base_url": "https://api.individual.githubcopilot.com"}

        manager = CopilotTokenManager("ghu_fake", exchange=fake_exchange)
        manager.get_token()
        manager.invalidate()
        manager.get_token()
        self.assertEqual(calls["n"], 2)

    def test_concurrent_refresh_exchanges_once(self):
        calls = {"n": 0}

        def slow_exchange(source):
            calls["n"] += 1
            time.sleep(0.05)
            return {"token": "t", "expires_at": self._future(3600), "api_base_url": "https://api.individual.githubcopilot.com"}

        manager = CopilotTokenManager("ghu_fake", exchange=slow_exchange)
        threads = [threading.Thread(target=manager.get_token) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(calls["n"], 1)


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        discovery.invalidate_cache()

    def test_discovery_filters_and_keeps_suffix(self):
        response = _FakeResponse(
            200,
            {
                "data": [
                    {"id": "gpt-5.6-sol"},
                    {"id": "gpt-4o"},
                    {"id": "text-embedding-3-large"},
                    {"id": "internal-router"},
                ]
            },
        )
        client = _FakeClient(response)
        models = discovery.discover_models(
            "https://api.enterprise.githubcopilot.com", "short-token", http_client=client, use_cache=False
        )
        self.assertIn("gpt-5.6-sol", models)
        self.assertIn("gpt-4o", models)
        self.assertNotIn("text-embedding-3-large", models)
        self.assertNotIn("internal-router", models)

    def test_discovery_sets_bearer_and_ide_headers(self):
        response = _FakeResponse(200, {"data": []})
        client = _FakeClient(response)
        discovery.discover_models(
            "https://api.enterprise.githubcopilot.com", "short-token", http_client=client, use_cache=False
        )
        self.assertEqual(client.last_headers["Authorization"], "Bearer short-token")
        self.assertEqual(client.last_headers["Copilot-Integration-Id"], headers.INTEGRATION_ID)


class HeaderTests(unittest.TestCase):
    def test_base_headers(self):
        h = headers.build_copilot_headers(initiator="user")
        self.assertEqual(h["Copilot-Integration-Id"], "vscode-chat")
        self.assertEqual(h["x-initiator"], "user")
        self.assertNotIn("Copilot-Vision-Request", h)

    def test_agent_initiator_and_vision(self):
        h = headers.build_copilot_headers(initiator="agent", has_images=True)
        self.assertEqual(h["x-initiator"], "agent")
        self.assertEqual(h["Copilot-Vision-Request"], "true")

    def test_extra_cannot_override_protected(self):
        h = headers.build_copilot_headers(
            extra={"Authorization": "Bearer evil", "Copilot-Integration-Id": "spoof", "X-Trace": "ok"}
        )
        self.assertNotIn("Authorization", h)
        self.assertEqual(h["Copilot-Integration-Id"], "vscode-chat")
        self.assertEqual(h["X-Trace"], "ok")


class TransportTests(unittest.TestCase):
    def test_gpt_uses_responses(self):
        self.assertEqual(resolve_copilot_transport("gpt-5.6-sol"), RESPONSES)
        self.assertEqual(resolve_copilot_transport("o4-mini"), RESPONSES)

    def test_gemini_uses_chat(self):
        self.assertEqual(resolve_copilot_transport("gemini-2.5-pro"), CHAT_COMPLETIONS)

    def test_claude_uses_anthropic(self):
        self.assertEqual(resolve_copilot_transport("claude-sonnet-4"), ANTHROPIC_MESSAGES)

    def test_metadata_hint_wins(self):
        self.assertEqual(
            resolve_copilot_transport("gemini-2.5-pro", {"transport": RESPONSES}), RESPONSES
        )


class ValidateModelTests(unittest.TestCase):
    def test_bare_gpt56_rejected_suffixed_ok(self):
        from tradingagents.llm_clients.github_copilot import GitHubCopilotClient

        self.assertFalse(GitHubCopilotClient("gpt-5.6").validate_model())
        self.assertTrue(GitHubCopilotClient("gpt-5.6-sol").validate_model())


if __name__ == "__main__":
    unittest.main()
