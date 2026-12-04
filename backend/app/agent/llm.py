"""Which chat model the agent talks to.

Everything else in the agent depends only on LangChain's `BaseChatModel`, so changing provider
or model is a settings change. OpenRouter speaks the OpenAI API, so `ChatOpenAI` reaches it by
pointing `base_url` at OpenRouter.
"""

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from pydantic import SecretStr

from app.core.config import Settings, get_settings
from app.core.errors import AppError

PROVIDERS = ("openrouter", "mock")


def agent_unavailable() -> AppError:
    return AppError(503, "agent_unavailable", "The assistant is not configured on this server yet")


def _key(settings: Settings) -> str | None:
    # An empty OPENROUTER_API_KEY= line in .env means "not set".
    return (settings.openrouter_api_key or "").strip() or None


def agent_enabled(settings: Settings | None = None) -> bool:
    s = settings or get_settings()
    return s.agent_provider == "mock" or (s.agent_provider == "openrouter" and _key(s) is not None)


def model_name(settings: Settings | None = None) -> str:
    s = settings or get_settings()
    return "mock" if s.agent_provider == "mock" else s.agent_model


def chat_model(settings: Settings | None = None) -> BaseChatModel:
    """The configured chat model. Raises 503 `agent_unavailable` when it cannot be built."""
    s = settings or get_settings()
    if s.agent_provider == "mock":
        from app.agent.testing import ScriptedChatModel

        return ScriptedChatModel(
            default=AIMessage(content="The assistant is running in mock mode (no model).")
        )
    key = _key(s)
    if s.agent_provider != "openrouter" or key is None:
        raise agent_unavailable()

    from langchain_openai import ChatOpenAI

    extra_body: dict = {}
    fallback = (s.agent_fallback_model or "").strip()
    if fallback:
        # OpenRouter tries these in order when a model is down or rate-limited.
        extra_body["models"] = [s.agent_model, fallback]
    return ChatOpenAI(
        model=s.agent_model,
        api_key=SecretStr(key),
        base_url=s.openrouter_base_url,
        temperature=s.agent_temperature,
        timeout=s.agent_timeout_seconds,
        max_retries=2,
        extra_body=extra_body or None,
    )
