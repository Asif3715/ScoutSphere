"""Typed agent tools and the one place they are executed.

A tool is an async function `(deps, args) -> result` registered with:

- an argument model (Pydantic): the JSON schema the model sees, and validation of what it sends;
- the permissions it needs: tools the user lacks are never offered, and are refused if asked for;
- a risk level (PRD 4.5): `read` runs immediately; `low` and `sensitive` writes never run from
  model output alone. They come back as `approval_required` for the approval flow.

`execute_tool_call` validates, authorizes, runs and records every call in `agent_executions`,
and always returns a `ToolResult` (it never raises), so a bad call becomes a message the model
can read and correct rather than a crash.
"""

import hashlib
import json
import time
import typing
import uuid
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

import structlog
from pydantic import BaseModel, ValidationError
from pydantic_core import to_jsonable_python
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import AppError
from app.models.agent import AgentExecution
from app.permissions.context import AuthContext

log = structlog.get_logger()


class Risk(StrEnum):
    READ = "read"
    LOW = "low"
    SENSITIVE = "sensitive"


@dataclass(frozen=True)
class ToolDeps:
    """What a tool runs with: the request's session and the user's own context."""

    db: AsyncSession
    ctx: AuthContext
    conversation_id: uuid.UUID | None = None


Handler = Callable[[ToolDeps, Any], Awaitable[Any]]


@dataclass(frozen=True)
class AgentTool:
    name: str
    description: str
    args_model: type[BaseModel]
    handler: Handler
    permissions: tuple[str, ...]
    risk: Risk
    # Writes only: one plain sentence for the approval card ("Add Luka Novak to 'Left backs'").
    summarize: Callable[[Any], str] | None = None

    def allowed_for(self, ctx: AuthContext) -> bool:
        return all(ctx.has(p) for p in self.permissions)

    def openai_schema(self) -> dict:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": clean_schema(self.args_model.model_json_schema()),
            },
        }


@dataclass
class ToolResult:
    status: str  # succeeded | failed | denied | approval_required
    content: str  # what the model reads (JSON or a short error)
    data: Any = None  # structured result for the UI
    error_code: str | None = None
    arguments: dict | None = None  # validated arguments (for approvals)
    execution_id: uuid.UUID | None = None

    @property
    def ok(self) -> bool:
        return self.status == "succeeded"


@dataclass
class ToolRegistry:
    _tools: dict[str, AgentTool] = field(default_factory=dict)

    def add(self, tool: AgentTool) -> AgentTool:
        if tool.name in self._tools:
            raise ValueError(f"Tool {tool.name!r} is registered twice")
        if tool.risk is not Risk.READ and tool.summarize is None:
            raise ValueError(f"Write tool {tool.name!r} needs a summarize() for its approval card")
        self._tools[tool.name] = tool
        return tool

    def tool(
        self,
        name: str,
        *,
        permissions: Iterable[str],
        risk: Risk = Risk.READ,
        summarize: Callable[[Any], str] | None = None,
    ) -> Callable[[Handler], Handler]:
        """Register `async def fn(deps: ToolDeps, args: SomeArgs)`. The docstring is the
        description the model reads, and the `args` annotation is the argument model."""

        def wrap(fn: Handler) -> Handler:
            args_model = typing.get_type_hints(fn).get("args")
            if not (isinstance(args_model, type) and issubclass(args_model, BaseModel)):
                raise TypeError(f"Tool {name!r}: annotate `args` with a Pydantic model")
            description = " ".join((fn.__doc__ or "").split())
            if not description:
                raise ValueError(f"Tool {name!r} needs a docstring: it is the model's description")
            self.add(
                AgentTool(
                    name=name,
                    description=description,
                    args_model=args_model,
                    handler=fn,
                    permissions=tuple(permissions),
                    risk=risk,
                    summarize=summarize,
                )
            )
            return fn

        return wrap

    def get(self, name: str) -> AgentTool | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return sorted(self._tools)

    def for_context(self, ctx: AuthContext) -> list[AgentTool]:
        """Only the tools this user may use. A small model chooses better from fewer tools,
        and a tool it never sees is one it cannot be talked into calling."""
        return [t for t in self._tools.values() if t.allowed_for(ctx)]

    def schemas(self, ctx: AuthContext) -> list[dict]:
        return [t.openai_schema() for t in self.for_context(ctx)]


# ---- schema shaping ---------------------------------------------------------------------
def clean_schema(schema: dict) -> dict:
    """Pydantic's JSON schema with `$ref`s inlined and titles dropped. Small models follow a
    flat, compact schema far more reliably."""
    defs = schema.get("$defs", {})

    def walk(node: Any) -> Any:
        if isinstance(node, dict):
            if "$ref" in node:
                return walk(defs[node["$ref"].rsplit("/", 1)[-1]])
            return {k: walk(v) for k, v in node.items() if k not in ("title", "$defs")}
        if isinstance(node, list):
            return [walk(v) for v in node]
        return node

    return walk(schema)


def args_hash(tool_name: str, arguments: dict) -> str:
    """Stable hash of a tool call. An approval is bound to it, so the arguments that run are
    exactly the ones the user saw."""
    canonical = json.dumps(
        {"tool": tool_name, "arguments": arguments},
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


def _validation_message(exc: ValidationError) -> str:
    parts = []
    for e in exc.errors()[:8]:
        where = ".".join(str(p) for p in e["loc"]) or "arguments"
        parts.append(f"{where}: {e['msg']}")
    return "Invalid arguments. " + "; ".join(parts) + ". Fix them and call the tool again."


def _to_content(data: Any, limit: int) -> str:
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    if len(text) <= limit:
        return text
    return text[:limit] + f"... [truncated: result was {len(text)} characters; narrow the search]"


def _error(code: str, message: str) -> str:
    return json.dumps({"error": {"code": code, "message": message}})


# ---- execution ------------------------------------------------------------------------
async def execute_tool_call(
    registry: ToolRegistry,
    deps: ToolDeps,
    name: str,
    raw_args: Any,
    *,
    call_id: str | None = None,
) -> ToolResult:
    """Validate, authorize, run (reads only) and record one tool call. Never raises."""
    started = time.perf_counter()
    tool = registry.get(name)
    risk = tool.risk if tool else Risk.READ
    arguments = raw_args if isinstance(raw_args, dict) else None

    def done(result: ToolResult) -> ToolResult:
        row = AgentExecution(
            id=uuid.uuid4(),
            conversation_id=deps.conversation_id,
            user_id=deps.ctx.user_id,
            organization_id=deps.ctx.organization_id,
            tool_call_id=call_id,
            tool_name=name[:80],
            risk=risk.value,
            arguments=result.arguments if result.arguments is not None else arguments,
            status=result.status,
            error_code=result.error_code,
            duration_ms=int((time.perf_counter() - started) * 1000),
        )
        deps.db.add(row)
        result.execution_id = row.id
        return result

    if tool is None or not tool.allowed_for(deps.ctx):
        # A tool the user may not use is reported exactly like one that does not exist.
        available = ", ".join(t.name for t in registry.for_context(deps.ctx))
        msg = f"There is no tool named {name!r}. Available tools: {available or 'none'}."
        return done(ToolResult("failed", _error("unknown_tool", msg), error_code="unknown_tool"))

    try:
        args = tool.args_model.model_validate(raw_args if raw_args is not None else {})
    except ValidationError as exc:
        return done(
            ToolResult(
                "failed",
                _error("invalid_arguments", _validation_message(exc)),
                error_code="invalid_arguments",
            )
        )
    validated = args.model_dump(mode="json")

    if tool.risk is not Risk.READ:
        # Model output is never approval. The caller turns this into an approval card.
        summary = tool.summarize(args) if tool.summarize else name
        return done(
            ToolResult(
                "approval_required",
                _error("approval_required", f"Waiting for the user to approve: {summary}"),
                data={"summary": summary},
                error_code="approval_required",
                arguments=validated,
            )
        )

    try:
        async with deps.db.begin_nested():
            output = await tool.handler(deps, args)
    except AppError as exc:
        status = "denied" if exc.status_code == 403 else "failed"
        return done(
            ToolResult(
                status, _error(exc.code, exc.message), error_code=exc.code, arguments=validated
            )
        )
    except Exception:
        log.exception("agent_tool_error", tool=name)
        return done(
            ToolResult(
                "failed",
                _error("internal_error", "The tool failed unexpectedly. Do not retry it."),
                error_code="internal_error",
                arguments=validated,
            )
        )

    data = to_jsonable_python(output)
    limit = get_settings().agent_tool_result_chars
    return done(ToolResult("succeeded", _to_content(data, limit), data=data, arguments=validated))
