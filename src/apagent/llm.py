from typing import Any, cast

from langchain.chat_models import init_chat_model
from langchain_core.language_models import BaseChatModel
from langchain_core.rate_limiters import InMemoryRateLimiter
from langchain_core.runnables import Runnable
from pydantic import BaseModel

from apagent.claude_code import ClaudeCodeModel
from apagent.config import Settings

# Room for a 20-page invoice; the API's own default would cut long line lists short.
MAX_OUTPUT_TOKENS = 16_000


def build_rate_limiter(requests_per_minute: float) -> InMemoryRateLimiter:
    """Keep requests under the provider's rate limit (no bursts)."""
    return InMemoryRateLimiter(
        requests_per_second=requests_per_minute / 60,
        check_every_n_seconds=0.1,
        max_bucket_size=1,
    )


def get_chat_model(settings: Settings) -> BaseChatModel:
    # No temperature: current Claude models reject sampling parameters.
    kwargs: dict[str, Any] = {
        "max_tokens": MAX_OUTPUT_TOKENS,
        "max_retries": 5,
        "rate_limiter": build_rate_limiter(settings.requests_per_minute),
    }
    if settings.model.startswith("anthropic:"):
        if settings.anthropic_api_key is None:
            raise RuntimeError("ANTHROPIC_API_KEY is not set (see .env.example)")
        kwargs["api_key"] = settings.anthropic_api_key.get_secret_value()
    return cast(BaseChatModel, init_chat_model(settings.model, **kwargs))


def get_structured_model(settings: Settings, schema: type[BaseModel]) -> Runnable[Any, Any]:
    """A model that answers with `schema`.

    `anthropic:<model>` calls the API with a key. `claude_code:<model>` runs the locally
    signed-in Claude Code instead, for development and evals on one's own machine.
    """
    provider, _, name = settings.model.partition(":")
    if provider == "claude_code":
        return ClaudeCodeModel(name).with_structured_output(schema)
    return get_chat_model(settings).with_structured_output(schema)
