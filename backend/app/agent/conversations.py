"""Agent conversations: private to one user inside one organization.

Stored messages are conversation memory only. They are replayed to the model as context, but
records are always re-read through tools, never trusted from an old message (PRD 4.7).
"""

import json
import uuid
from datetime import UTC, datetime
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.llm import model_name
from app.core.errors import AppError
from app.models.agent import AgentConversation, AgentMessage
from app.permissions import catalog
from app.permissions.context import AuthContext
from app.schemas.agent import ConversationDetail, ConversationOut, MessageOut
from app.schemas.common import Page, PageParams

NOT_FOUND = AppError(404, "not_found", "Conversation not found")
# How much past conversation is replayed to the model, and how much of each old tool result.
HISTORY_MESSAGES = 40
OLD_TOOL_RESULT_CHARS = 1500
TITLE_CHARS = 80


def _require(ctx: AuthContext) -> uuid.UUID:
    org_id = ctx.require_org()
    ctx.require(catalog.AGENT_USE)
    return org_id


async def load(db: AsyncSession, ctx: AuthContext, conversation_id: uuid.UUID) -> AgentConversation:
    """The caller's own conversation in the active organization; anything else is 404."""
    org_id = _require(ctx)
    conv = await db.scalar(
        select(AgentConversation).where(
            AgentConversation.id == conversation_id,
            AgentConversation.user_id == ctx.user_id,
            AgentConversation.organization_id == org_id,
        )
    )
    if conv is None:
        raise NOT_FOUND
    return conv


def _out(c: AgentConversation) -> ConversationOut:
    return ConversationOut(
        id=c.id,
        title=c.title,
        model=c.model,
        created_at=c.created_at,
        last_message_at=c.last_message_at,
    )


async def create(db: AsyncSession, ctx: AuthContext, title: str | None) -> ConversationOut:
    org_id = _require(ctx)
    conv = AgentConversation(
        user_id=ctx.user_id, organization_id=org_id, title=title, model=model_name()
    )
    db.add(conv)
    await db.commit()
    await db.refresh(conv)
    return _out(conv)


async def list_conversations(
    db: AsyncSession, ctx: AuthContext, page: PageParams, q: str | None = None
) -> Page[ConversationOut]:
    org_id = _require(ctx)
    stmt = select(AgentConversation).where(
        AgentConversation.user_id == ctx.user_id, AgentConversation.organization_id == org_id
    )
    if q:
        from app.repositories.clubs import escape_like

        stmt = stmt.where(AgentConversation.title.ilike(f"%{escape_like(q)}%", escape="\\"))
    total = await db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = await db.scalars(
        stmt.order_by(AgentConversation.last_message_at.desc(), AgentConversation.id)
        .offset(page.offset)
        .limit(page.page_size)
    )
    return Page(
        items=[_out(c) for c in rows], total=total, page=page.page, page_size=page.page_size
    )


def _parse_tool_content(content: str) -> tuple[Any, bool]:
    try:
        data = json.loads(content)
    except ValueError:
        return content, True
    failed = isinstance(data, dict) and set(data) == {"error"}
    return data, not failed


def message_out(m: AgentMessage) -> MessageOut:
    data, ok = _parse_tool_content(m.content) if m.role == "tool" else (None, None)
    return MessageOut(
        id=m.id,
        role=m.role,
        content="" if m.role == "tool" else m.content,
        tool_calls=m.tool_calls,
        tool_call_id=m.tool_call_id,
        tool_name=m.tool_name,
        data=data,
        ok=ok,
        created_at=m.created_at,
    )


async def detail(
    db: AsyncSession, ctx: AuthContext, conversation_id: uuid.UUID
) -> ConversationDetail:
    conv = await load(db, ctx, conversation_id)
    rows = await db.scalars(
        select(AgentMessage)
        .where(AgentMessage.conversation_id == conv.id)
        .order_by(AgentMessage.seq)
    )
    return ConversationDetail(**_out(conv).model_dump(), messages=[message_out(m) for m in rows])


async def rename(
    db: AsyncSession, ctx: AuthContext, conversation_id: uuid.UUID, title: str
) -> ConversationOut:
    conv = await load(db, ctx, conversation_id)
    conv.title = title
    await db.commit()
    return _out(conv)


async def delete(db: AsyncSession, ctx: AuthContext, conversation_id: uuid.UUID) -> None:
    conv = await load(db, ctx, conversation_id)
    await db.delete(conv)  # messages cascade; the execution audit trail is kept
    await db.commit()


# ---- used by the runner -------------------------------------------------------------------
def title_from(text: str) -> str:
    line = " ".join(text.split())
    return line if len(line) <= TITLE_CHARS else line[: TITLE_CHARS - 1].rstrip() + "…"


async def add_message(db: AsyncSession, conv: AgentConversation, **fields: Any) -> AgentMessage:
    msg = AgentMessage(conversation_id=conv.id, **fields)
    db.add(msg)
    conv.last_message_at = datetime.now(UTC)
    await db.flush()
    return msg


async def history(db: AsyncSession, conv: AgentConversation) -> list[BaseMessage]:
    """The recent conversation as LangChain messages, ready to send to the model.

    - starts at a user message (never mid-exchange);
    - older tool results are shortened (the model can call the tool again for fresh data);
    - a tool call that never got a result (an interrupted turn) gets a stub, since the API
      rejects an assistant tool call with no matching tool message.
    """
    rows = list(
        (
            await db.scalars(
                select(AgentMessage)
                .where(AgentMessage.conversation_id == conv.id)
                .order_by(AgentMessage.seq.desc())
                .limit(HISTORY_MESSAGES)
            )
        ).all()
    )[::-1]
    while rows and rows[0].role != "user":
        rows.pop(0)

    out: list[BaseMessage] = []
    pending: list[str] = []  # tool call ids still waiting for a result

    def close_pending() -> None:
        for call_id in pending:
            out.append(
                ToolMessage(
                    content='{"error":{"code":"not_run","message":"This call was not run."}}',
                    tool_call_id=call_id,
                )
            )
        pending.clear()

    for m in rows:
        if m.role == "tool":
            if m.tool_call_id in pending:
                pending.remove(m.tool_call_id)
                content = m.content
                if len(content) > OLD_TOOL_RESULT_CHARS:
                    content = content[:OLD_TOOL_RESULT_CHARS] + "... [older result shortened]"
                out.append(ToolMessage(content=content, tool_call_id=m.tool_call_id))
            continue
        close_pending()
        if m.role == "user":
            out.append(HumanMessage(content=m.content))
        else:
            calls = m.tool_calls or []
            out.append(AIMessage(content=m.content, tool_calls=calls))
            pending.extend(c["id"] for c in calls)
    close_pending()
    return out
