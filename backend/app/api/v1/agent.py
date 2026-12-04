"""The AI assistant. Conversations are private to the user within the active organization.

Sending a message answers with a Server-Sent Events stream (see `app.agent.runner` for the
event types). Errors that can be known up front (no permission, unknown conversation, agent
not configured, a reply already running) are normal HTTP errors before the stream starts.
"""

import json
import uuid
from collections.abc import AsyncIterator

import structlog
from fastapi import APIRouter, Depends, Response, status
from fastapi.responses import StreamingResponse
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent import conversations, llm, runner
from app.api.deps import require_permission
from app.core.config import get_settings
from app.core.errors import AppError
from app.core.redis import redis_client
from app.db.session import SessionLocal, get_db
from app.permissions import catalog
from app.permissions.context import AuthContext
from app.schemas.agent import (
    AgentStatus,
    ConversationCreate,
    ConversationDetail,
    ConversationOut,
    ConversationUpdate,
    MessageCreate,
)
from app.schemas.common import Page, PageParams

log = structlog.get_logger()
router = APIRouter(prefix="/agent", tags=["agent"])
uses_agent = require_permission(catalog.AGENT_USE)

# A reply holds this lock; long enough for max steps at the model timeout, then it expires.
TURN_LOCK_SECONDS = 300


@router.get("/status", response_model=AgentStatus)
async def agent_status(ctx: AuthContext = Depends(uses_agent)):
    s = get_settings()
    enabled = llm.agent_enabled(s)
    return AgentStatus(
        enabled=enabled, model=llm.model_name(s) if enabled else None, max_steps=s.agent_max_steps
    )


@router.get("/conversations", response_model=Page[ConversationOut])
async def list_conversations(
    q: str | None = None,
    page: PageParams = Depends(),
    ctx: AuthContext = Depends(uses_agent),
    db: AsyncSession = Depends(get_db),
):
    return await conversations.list_conversations(db, ctx, page, q)


@router.post("/conversations", response_model=ConversationOut, status_code=201)
async def create_conversation(
    body: ConversationCreate,
    ctx: AuthContext = Depends(uses_agent),
    db: AsyncSession = Depends(get_db),
):
    return await conversations.create(db, ctx, body.title)


@router.get("/conversations/{conversation_id}", response_model=ConversationDetail)
async def get_conversation(
    conversation_id: uuid.UUID,
    ctx: AuthContext = Depends(uses_agent),
    db: AsyncSession = Depends(get_db),
):
    return await conversations.detail(db, ctx, conversation_id)


@router.patch("/conversations/{conversation_id}", response_model=ConversationOut)
async def rename_conversation(
    conversation_id: uuid.UUID,
    body: ConversationUpdate,
    ctx: AuthContext = Depends(uses_agent),
    db: AsyncSession = Depends(get_db),
):
    return await conversations.rename(db, ctx, conversation_id, body.title)


@router.delete("/conversations/{conversation_id}", status_code=204)
async def delete_conversation(
    conversation_id: uuid.UUID,
    ctx: AuthContext = Depends(uses_agent),
    db: AsyncSession = Depends(get_db),
):
    await conversations.delete(db, ctx, conversation_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _sse(event: dict) -> str:
    return f"event: {event['type']}\ndata: {json.dumps(event, default=str)}\n\n"


async def _lock(conversation_id: uuid.UUID) -> str | None:
    """One reply at a time per conversation. Returns the lock key, or None if Redis is down
    (fail open: the lock prevents interleaved answers, it is not a security control)."""
    key = f"agent:turn:{conversation_id}"
    try:
        if not await redis_client().set(key, "1", nx=True, ex=TURN_LOCK_SECONDS):
            raise AppError(
                409, "reply_in_progress", "The assistant is still answering in this conversation"
            )
    except RedisError:
        log.warning("agent_lock_unavailable")
        return None
    return key


async def _unlock(key: str | None) -> None:
    if key:
        try:
            await redis_client().delete(key)
        except RedisError:
            log.warning("agent_unlock_failed")


@router.post("/conversations/{conversation_id}/messages")
async def send_message(
    conversation_id: uuid.UUID,
    body: MessageCreate,
    ctx: AuthContext = Depends(uses_agent),
    db: AsyncSession = Depends(get_db),
):
    await conversations.load(db, ctx, conversation_id)  # 404 before anything streams
    model = llm.chat_model()  # 503 when not configured
    key = await _lock(conversation_id)

    async def stream() -> AsyncIterator[str]:
        try:
            # Its own session: the request's session may close before the stream ends.
            async with SessionLocal() as session:
                turn = await runner.start_turn(session, ctx, conversation_id, body.content, model)
                async for event in turn.events():
                    yield _sse(event)
        finally:
            await _unlock(key)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
