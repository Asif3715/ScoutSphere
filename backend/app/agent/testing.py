"""A chat model that replays a script, so agent tests are deterministic and offline.

    model = ScriptedChatModel(script=[
        tool_call("search_players", {"max_age": 21}),
        reply("Found 3 players under 21."),
    ])

Every request it receives is kept in `model.requests`, and the tools it was bound to in
`model.bound_tools` (OpenAI function format), so tests can assert what the agent sent.
"""

import uuid
from collections.abc import Sequence
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import Field


def tool_call(name: str, args: dict[str, Any], call_id: str | None = None) -> AIMessage:
    """A model turn that asks for one tool call."""
    return AIMessage(
        content="",
        tool_calls=[{"name": name, "args": args, "id": call_id or f"call_{uuid.uuid4().hex[:8]}"}],
    )


def reply(text: str) -> AIMessage:
    """A model turn that answers in text."""
    return AIMessage(content=text)


class ScriptedChatModel(BaseChatModel):
    script: list[AIMessage] = Field(default_factory=list)
    # Returned once the script runs out (None: fail loudly instead).
    default: AIMessage | None = None
    requests: list[list[BaseMessage]] = Field(default_factory=list)
    bound_tools: list[dict] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        self.requests.append(list(messages))
        if self.script:
            message = self.script.pop(0)
        elif self.default is not None:
            message = self.default
        else:
            raise AssertionError("ScriptedChatModel: the script ran out")
        return ChatResult(generations=[ChatGeneration(message=message)])

    def bind_tools(self, tools: Sequence[Any], **kwargs: Any) -> "ScriptedChatModel":
        self.bound_tools = [convert_to_openai_tool(t) for t in tools]
        return self
