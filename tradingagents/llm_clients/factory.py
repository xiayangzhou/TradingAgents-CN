from typing import Optional

from .base_client import BaseLLMClient
from .provider_keys import normalize_provider_key


_PROVIDER_ALIASES = {
    "dashscope": "qwen",
    "alibaba": "qwen",
    "zhipu": "glm",
    "siliconflow": "openai",
}

_OPENAI_COMPATIBLE = {
    "openai",
    "deepseek",
    "qwen",
    "glm",
    "qianfan",
    "openrouter",
    "aihubmix",
    "ollama",
    "custom_openai",
}


def create_llm_client(
    provider: str,
    model: str,
    base_url: Optional[str] = None,
    **kwargs,
) -> BaseLLMClient:
    provider_lower = normalize_provider_key(provider)
    provider_lower = _PROVIDER_ALIASES.get(provider_lower, provider_lower)

    if provider_lower == "github_copilot":
        from .github_copilot import GitHubCopilotClient

        github_token = kwargs.pop("github_token", None) or kwargs.pop("api_key", None)
        discovery = kwargs.pop("discovery", None)
        return GitHubCopilotClient(
            model, base_url, github_token=github_token, discovery=discovery, **kwargs
        )

    # 本项目仅支持 GitHub Copilot。
    raise ValueError(
        f"Unsupported LLM provider: {provider}. Only 'github_copilot' is supported."
    )
