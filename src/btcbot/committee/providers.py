"""The AI provider chosen in the configuration, ready for use."""

from __future__ import annotations

from btcbot.committee.anthropic_provider import KEY_VARIABLE, AnthropicProvider
from btcbot.committee.claude_code_provider import ClaudeCodeProvider
from btcbot.committee.provider import ProviderError
from btcbot.config.models import CommitteeAiConfig


def open_provider(ai: CommitteeAiConfig) -> AnthropicProvider | ClaudeCodeProvider:
    """Raises ``ProviderError`` with the reason if it cannot be used. There is no switch
    to the other provider: that could cost money the user did not agree to."""
    if ai.provider == "claude-code":
        return ClaudeCodeProvider.open(ai.max_subscription_use)
    provider = AnthropicProvider.from_env()
    if provider is None:
        raise ProviderError(f"{KEY_VARIABLE} is not set")
    return provider
