"""Claude through the official SDK. No tools: the model can only answer.

The key comes from ``BTCBOT_ANTHROPIC_API_KEY`` and is never logged or stored. The
address is fixed, so settings of other programs on the machine cannot redirect it.
Retries are done by the committee, because every attempt must be budgeted.
"""

from __future__ import annotations

import os
from typing import Any, cast

import anthropic
import httpx2
from anthropic.types import OutputConfigParam

from btcbot.committee.provider import AiAnswer, AiRequest, AiUsage, ProviderError

KEY_VARIABLE = "BTCBOT_ANTHROPIC_API_KEY"
BASE_URL = "https://api.anthropic.com"


def _wait(e: anthropic.APIStatusError) -> float | None:
    try:
        return max(0.0, float(e.response.headers.get("retry-after", "")))
    except ValueError:
        return None


class AnthropicProvider:
    name = "anthropic"

    def __init__(self, key: str, http_client: httpx2.AsyncClient | None = None) -> None:
        if not key:
            raise ValueError("an API key is required")
        self._client = anthropic.AsyncAnthropic(
            api_key=key, base_url=BASE_URL, max_retries=0, http_client=http_client
        )

    @classmethod
    def from_env(cls) -> AnthropicProvider | None:
        key = os.environ.get(KEY_VARIABLE, "").strip()
        return cls(key) if key else None

    async def aclose(self) -> None:
        await self._client.close()

    async def complete(self, request: AiRequest) -> AiAnswer:
        config = cast(
            OutputConfigParam,
            {
                "effort": request.effort,
                "format": {"type": "json_schema", "schema": request.schema},
            },
        )
        shared: dict[str, Any] = {
            "type": "text",
            "text": request.shared,
            "cache_control": {"type": "ephemeral"},
        }
        try:
            m = await self._client.messages.create(
                model=request.model,
                max_tokens=request.max_output_tokens,
                system=request.system,
                messages=[
                    {
                        "role": "user",
                        "content": [cast(Any, shared), {"type": "text", "text": request.task}],
                    }
                ],
                output_config=config,
                timeout=request.timeout_seconds,
            )
        except anthropic.APITimeoutError as e:
            raise ProviderError("request timed out", retryable=True, timed_out=True) from e
        except anthropic.APIStatusError as e:
            code = e.status_code
            raise ProviderError(
                f"HTTP {code}: {str(e)[:300]}",
                retryable=code in (408, 409, 429) or code >= 500,
                charged=code >= 500,  # a refused request is not billed; else assume it is
                wait_seconds=_wait(e),
            ) from e
        except anthropic.APIConnectionError as e:
            raise ProviderError("connection failed", retryable=True) from e
        except anthropic.AnthropicError as e:
            raise ProviderError(f"{type(e).__name__}: {str(e)[:300]}") from e
        texts = [b.text for b in m.content if b.type == "text"]
        u = m.usage
        return AiAnswer(
            text=texts[-1] if texts else "",
            stop_reason=m.stop_reason,
            model=m.model,
            usage=AiUsage(
                input_tokens=u.input_tokens,
                output_tokens=u.output_tokens,
                cache_read_tokens=u.cache_read_input_tokens or 0,
                cache_write_tokens=u.cache_creation_input_tokens or 0,
            ),
            request_id=m._request_id,
        )
