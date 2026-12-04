"""Helpers shared by the tool modules."""

import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from pydantic_core import to_jsonable_python

from app.schemas.common import Page, PageParams

# Never sent to the model: images are useless to it, and contact details are personal data the
# user can read in the app itself (the model provider may log prompts).
_DROP = {
    "photo_url",
    "photo_thumb_url",
    "profile_picture_url",
    "has_uploaded_photo",
    "email",
    "contact_email",
    "can_edit",
    "can_review",
}


def compact(obj: Any) -> Any:
    """JSON-ready copy with nulls, empty lists and UI-only fields removed. Keeps tool results
    small, which matters for a small model and a rate-limited free tier."""

    def walk(v: Any) -> Any:
        if isinstance(v, dict):
            return {
                k: walk(x) for k, x in v.items() if k not in _DROP and x is not None and x != []
            }
        if isinstance(v, list):
            return [walk(x) for x in v]
        return v

    return walk(to_jsonable_python(obj))


def page(limit: int) -> PageParams:
    return PageParams(page=1, page_size=limit)


def listing(p: Page, items: list | None = None) -> dict:
    """A page as the model sees it: how many exist, and the ones returned."""
    shown = items if items is not None else p.items
    out: dict[str, Any] = {"total": p.total, "items": compact(shown)}
    if p.total > len(shown):
        out["note"] = f"Showing {len(shown)} of {p.total}. Narrow the filters to see others."
    return out


async def all_items[T](fetch: Callable[[PageParams], Awaitable[Page[T]]], cap: int) -> list[T]:
    """Every item across pages, up to `cap` (analysis tools)."""
    items: list[T] = []
    n = 1
    while len(items) < cap:
        p = await fetch(PageParams(page=n, page_size=100))
        items.extend(p.items)
        if len(items) >= p.total or not p.items:
            break
        n += 1
    return items[:cap]


class Args(BaseModel):
    """Base for tool arguments: unknown fields are an error the model is told about."""

    model_config = ConfigDict(extra="forbid")


def id_field(what: str) -> Any:
    return Field(description=f"The {what}'s id, as returned by another tool")


def limit_field(default: int = 10) -> Any:
    return Field(default, ge=1, le=25, description="How many results to return")


NoArgs = Args
UUID = uuid.UUID
