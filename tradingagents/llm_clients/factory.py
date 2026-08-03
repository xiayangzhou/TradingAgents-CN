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
    "azure",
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

    if provider_lower in _OPENAI_COMPATIBLE:
        from .openai_client import OpenAIClient

        return OpenAIClient(model, base_url, provider=provider_lower, **kwargs)

    # 仅支持 GitHub Copilot 与 OpenAI 兼容（含 Azure）提供商。
    raise ValueError(
        f"Unsupported LLM provider: {provider}. "
        f"Supported: 'github_copilot' and OpenAI-compatible providers "
        f"({', '.join(sorted(_OPENAI_COMPATIBLE))})."
    )
