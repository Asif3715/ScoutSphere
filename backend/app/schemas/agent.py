import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from app.schemas.base import RequestModel


class AgentStatus(BaseModel):
    enabled: bool
    model: str | None
    max_steps: int


class ConversationCreate(RequestModel):
    title: str | None = Field(default=None, max_length=200)


class ConversationUpdate(RequestModel):
    title: str = Field(min_length=1, max_length=200)


class ConversationOut(BaseModel):
    id: uuid.UUID
    title: str | None
    model: str
    created_at: datetime
    last_message_at: datetime


class ToolCallOut(BaseModel):
    id: str
    name: str
    args: dict[str, Any]


class MessageOut(BaseModel):
    id: uuid.UUID
    role: str
    content: str
    tool_calls: list[ToolCallOut] | None = None
    tool_call_id: str | None = None
    tool_name: str | None = None
    # tool turns: parsed result, and whether the call succeeded
    data: Any = None
    ok: bool | None = None
    created_at: datetime


class ConversationDetail(ConversationOut):
    messages: list[MessageOut]


class MessageCreate(RequestModel):
    content: str = Field(min_length=1, max_length=4000)
