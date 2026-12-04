"""One user message, answered: the LangGraph loop and the event stream the UI renders.

    model --(tool calls)--> tools --> model --> ... --> model --(text)--> end

The graph is built per turn around the user's own `AuthContext`, so every tool runs as that
user. After `max_steps` model turns the model is asked to answer with what it has, without
tools. Everything the model says and every tool result is saved as it happens, so a dropped
connection loses at most the step in progress.

Events (see `Turn.events`):
    start       {conversation_id, title}
    token       {text}                                   streamed answer text
    tool_start  {call_id, name, args}
    tool_end    {call_id, name, ok, status, error_code, data}
    done        {message_id}
    error       {code, message}
"""

import json
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Annotated, Any, TypedDict

import openai
import structlog
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    BaseMessage,
    SystemMessage,
    ToolMessage,
)
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent import conversations, llm
from app.agent.prompt import system_prompt
from app.agent.registry import ToolDeps, ToolRegistry, ToolResult, execute_tool_call
from app.agent.tools import REGISTRY
from app.core.config import get_settings
from app.core.errors import AppError
from app.models.agent import AgentConversation
from app.models.organization import Organization
from app.models.user import User
from app.permissions.context import AuthContext

log = structlog.get_logger()

OUT_OF_STEPS = (
    "\n\nYou have used all the tool calls allowed for this question. Answer now with what you "
    "found, and say clearly what you could not check."
)
REPEATED_CALL = json.dumps(
    {
        "error": {
            "code": "repeated_call",
            "message": "You already made this call in this answer. Use that result: an "
            "empty result means there is no such data. Answer now or try something different.",
        }
    }
)
# Arguments that only change how much comes back, not what is asked.
_PAGING_ARGS = {"limit", "order"}


def _call_key(name: str, args: Any) -> str:
    asked = {k: v for k, v in (args or {}).items() if k not in _PAGING_ARGS}
    return name + json.dumps(asked, sort_keys=True, default=str)


EMPTY_ANSWER = "I couldn't put an answer together for that. Could you rephrase the question?"


class AgentState(TypedDict):
    messages: Annotated[list[BaseMessage], add_messages]
    steps: int


def _text(content: Any) -> str:
    """Text of a message's content (a string, or a list of content blocks)."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            b.get("text", "") if isinstance(b, dict) and b.get("type") == "text" else ""
            for b in content
        )
    return ""


@dataclass
class Turn:
    db: AsyncSession
    ctx: AuthContext
    conv: AgentConversation
    model: BaseChatModel
    text: str
    registry: ToolRegistry = field(default_factory=lambda: REGISTRY)

    # ---- the graph -------------------------------------------------------------------------
    def _graph(self, system: str, max_steps: int) -> Any:
        tools = self.registry.schemas(self.ctx)
        seen: set[str] = set()  # tool calls already made in this answer
        with_tools = self.model.bind_tools(tools) if tools else self.model

        async def call_model(state: AgentState) -> dict:
            final = state["steps"] >= max_steps or not tools
            prompt = system + (OUT_OF_STEPS if state["steps"] >= max_steps else "")
            runnable = self.model if final else with_tools
            response = await runnable.ainvoke([SystemMessage(prompt), *state["messages"]])
            calls = [] if final else list(getattr(response, "tool_calls", []) or [])
            for call in calls:  # the API needs an id to pair each result with its call
                call["id"] = call.get("id") or f"call_{uuid.uuid4().hex[:12]}"
            content = _text(response.content).strip()
            if not calls and not content:
                content = EMPTY_ANSWER
            message = AIMessage(content=content, tool_calls=calls, id=response.id)
            return {"messages": [message], "steps": state["steps"] + 1}

        async def run_tools(state: AgentState) -> dict:
            write = get_stream_writer()
            last = state["messages"][-1]
            results = []
            for call in getattr(last, "tool_calls", []):
                write(
                    {
                        "type": "tool_start",
                        "call_id": call["id"],
                        "name": call["name"],
                        "args": call["args"],
                    }
                )
                key = _call_key(call["name"], call["args"])
                if key in seen:
                    # Small models loop on the same search. Do not run it again.
                    res = ToolResult(
                        "failed",
                        REPEATED_CALL,
                        error_code="repeated_call",
                    )
                else:
                    seen.add(key)
                    res = await execute_tool_call(
                        self.registry,
                        ToolDeps(self.db, self.ctx, self.conv.id),
                        call["name"],
                        call["args"],
                        call_id=call["id"],
                    )
                write(
                    {
                        "type": "tool_end",
                        "call_id": call["id"],
                        "name": call["name"],
                        "ok": res.ok,
                        "status": res.status,
                        "error_code": res.error_code,
                        "data": res.data if res.ok else None,
                    }
                )
                results.append(
                    ToolMessage(content=res.content, tool_call_id=call["id"], name=call["name"])
                )
            return {"messages": results}

        def route(state: AgentState) -> str:
            last = state["messages"][-1]
            return "tools" if getattr(last, "tool_calls", None) else END

        g = StateGraph(AgentState)
        g.add_node("model", call_model)
        g.add_node("tools", run_tools)
        g.add_edge(START, "model")
        g.add_conditional_edges("model", route, ["tools", END])
        g.add_edge("tools", "model")
        return g.compile()

    async def _system(self) -> str:
        user_name = await self.db.scalar(select(User.full_name).where(User.id == self.ctx.user_id))
        org_name = await self.db.scalar(
            select(Organization.name).where(Organization.id == self.conv.organization_id)
        )
        return system_prompt(
            user_name=user_name or "the user",
            role_key=self.ctx.org_role,
            org_name=org_name or "your organization",
        )

    async def _save(self, message: BaseMessage) -> uuid.UUID:
        if isinstance(message, ToolMessage):
            row = await conversations.add_message(
                self.db,
                self.conv,
                role="tool",
                content=_text(message.content),
                tool_call_id=message.tool_call_id,
                tool_name=message.name,
            )
        else:
            calls = [
                {"id": c["id"], "name": c["name"], "args": c["args"]}
                for c in getattr(message, "tool_calls", [])
            ]
            row = await conversations.add_message(
                self.db,
                self.conv,
                role="assistant",
                content=_text(message.content),
                tool_calls=calls or None,
            )
        return row.id

    # ---- the stream ------------------------------------------------------------------------
    async def events(self) -> AsyncIterator[dict]:
        settings = get_settings()
        await conversations.add_message(self.db, self.conv, role="user", content=self.text)
        if not self.conv.title:
            self.conv.title = conversations.title_from(self.text)
        await self.db.commit()
        yield {"type": "start", "conversation_id": str(self.conv.id), "title": self.conv.title}

        history = await conversations.history(self.db, self.conv)
        graph = self._graph(await self._system(), settings.agent_max_steps)
        last_id: uuid.UUID | None = None
        streamed: set[str | None] = set()
        try:
            async for mode, chunk in graph.astream(
                {"messages": history, "steps": 0},
                config={"recursion_limit": settings.agent_max_steps * 2 + 4},
                stream_mode=["messages", "custom", "updates"],
            ):
                if mode == "messages":
                    msg, meta = chunk
                    if meta.get("langgraph_node") != "model":
                        continue
                    if isinstance(msg, AIMessageChunk):
                        streamed.add(msg.id)
                        if text := _text(msg.content):
                            yield {"type": "token", "text": text}
                    elif isinstance(msg, AIMessage) and msg.id not in streamed:
                        # a model that does not stream: send its answer in one piece
                        if text := _text(msg.content):
                            yield {"type": "token", "text": text}
                elif mode == "custom":
                    yield chunk
                elif mode == "updates":
                    for update in chunk.values():
                        for message in (update or {}).get("messages", []):
                            last_id = await self._save(message)
                    await self.db.commit()
        except Exception as exc:  # reported to the user; never a half-written HTTP response
            await self.db.rollback()
            yield {"type": "error", **_describe(exc)}
            return
        yield {"type": "done", "message_id": str(last_id) if last_id else None}


def _describe(exc: Exception) -> dict:
    if isinstance(exc, openai.RateLimitError):
        return {
            "code": "model_rate_limited",
            "message": "The AI model is busy or the free quota is used up. Try again in a minute.",
        }
    if isinstance(exc, openai.APITimeoutError):
        return {"code": "model_timeout", "message": "The AI model took too long to answer."}
    if isinstance(exc, openai.APIStatusError | openai.APIConnectionError):
        log.warning("agent_model_error", error=str(exc)[:300])
        return {"code": "model_error", "message": "The AI model could not be reached."}
    if isinstance(exc, AppError):
        return {"code": exc.code, "message": exc.message}
    log.exception("agent_turn_failed")
    return {"code": "internal_error", "message": "Something went wrong while answering."}


async def start_turn(
    db: AsyncSession,
    ctx: AuthContext,
    conversation_id: uuid.UUID,
    text: str,
    model: BaseChatModel | None = None,
) -> Turn:
    """Everything that can fail with a proper HTTP status happens here, before streaming."""
    conv = await conversations.load(db, ctx, conversation_id)
    return Turn(db=db, ctx=ctx, conv=conv, model=model or llm.chat_model(), text=text)
