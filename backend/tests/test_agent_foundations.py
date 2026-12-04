"""Agent foundations: provider settings, the tool registry/executor, and the scripted model."""

import uuid

import pytest
from langchain_core.messages import HumanMessage
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from app.agent import llm
from app.agent.registry import (
    Risk,
    ToolDeps,
    ToolRegistry,
    args_hash,
    clean_schema,
    execute_tool_call,
)
from app.agent.testing import ScriptedChatModel, reply, tool_call
from app.agent.tools import REGISTRY
from app.api.deps import build_context
from app.core.config import Settings
from app.core.errors import AppError
from app.db.session import SessionLocal
from app.models.agent import AgentExecution
from app.models.user import User
from app.permissions import catalog
from app.permissions.context import AuthContext
from tests.helpers import add_role_member, make_player, setup_org


async def context_for(email: str, org: dict) -> AuthContext:
    async with SessionLocal() as db:
        user = await db.scalar(select(User).where(User.email == email))
        return await build_context(user, db, uuid.UUID(org["id"]))


async def executions() -> list[AgentExecution]:
    async with SessionLocal() as db:
        return list((await db.scalars(select(AgentExecution))).all())


# ---- provider ----------------------------------------------------------------------------
def test_agent_disabled_without_key():
    s = Settings(_env_file=None, openrouter_api_key="")
    assert not llm.agent_enabled(s)
    with pytest.raises(AppError) as e:
        llm.chat_model(s)
    assert e.value.status_code == 503 and e.value.code == "agent_unavailable"


def test_openrouter_model_is_configured_from_settings():
    s = Settings(
        _env_file=None,
        openrouter_api_key="sk-or-test",
        agent_model="nvidia/nemotron-3.5-lightning:free",
        agent_fallback_model="nvidia/nemotron-3-super-120b-a12b:free",
    )
    assert llm.agent_enabled(s)
    m = llm.chat_model(s)
    assert m.model_name == "nvidia/nemotron-3.5-lightning:free"
    assert str(m.openai_api_base).startswith("https://openrouter.ai/api/v1")
    assert m.extra_body == {
        "models": ["nvidia/nemotron-3.5-lightning:free", "nvidia/nemotron-3-super-120b-a12b:free"]
    }
    assert m.openai_api_key.get_secret_value() == "sk-or-test"


def test_mock_provider_needs_no_key():
    s = Settings(_env_file=None, agent_provider="mock")
    assert llm.agent_enabled(s) and llm.model_name(s) == "mock"
    out = llm.chat_model(s).invoke([HumanMessage("hi")])
    assert "mock mode" in out.content


# ---- scripted model ------------------------------------------------------------------------
def test_scripted_model_replays_and_records():
    model = ScriptedChatModel(
        script=[tool_call("search_players", {"max_age": 21}, "c1"), reply("Done")]
    )
    bound = model.bind_tools([t.openai_schema() for t in REGISTRY._tools.values()])
    first = bound.invoke([HumanMessage("players under 21")])
    assert first.tool_calls[0]["name"] == "search_players"
    assert first.tool_calls[0]["args"] == {"max_age": 21}
    assert bound.invoke([HumanMessage("and?")]).content == "Done"
    assert len(model.requests) == 2
    assert {t["function"]["name"] for t in model.bound_tools} >= {"search_players", "get_player"}
    with pytest.raises(AssertionError):
        bound.invoke([HumanMessage("more")])


# ---- registry --------------------------------------------------------------------------------
class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")
    n: int


def test_registry_rejects_bad_registrations():
    reg = ToolRegistry()

    @reg.tool("one", permissions=[])
    async def one(deps: ToolDeps, args: _Args):
        """Does one thing."""

    with pytest.raises(ValueError):  # duplicate name

        @reg.tool("one", permissions=[])
        async def again(deps: ToolDeps, args: _Args):
            """Again."""

    with pytest.raises(ValueError):  # writes need an approval summary

        @reg.tool("write", permissions=[], risk=Risk.LOW)
        async def write(deps: ToolDeps, args: _Args):
            """Writes."""

    with pytest.raises(ValueError):  # the docstring is the model's description

        @reg.tool("nodoc", permissions=[])
        async def nodoc(deps: ToolDeps, args: _Args): ...

    with pytest.raises(TypeError):  # arguments must be a Pydantic model

        @reg.tool("untyped", permissions=[])
        async def untyped(deps: ToolDeps, args: dict):
            """Untyped."""


def test_schemas_are_flat_and_filtered_by_permission():
    scout = AuthContext(user_id=uuid.uuid4(), permissions=frozenset({catalog.PLAYERS_READ}))
    nobody = AuthContext(user_id=uuid.uuid4())
    names = [s["function"]["name"] for s in REGISTRY.schemas(scout)]
    assert "search_players" in names
    assert REGISTRY.schemas(nobody) == []
    schema = REGISTRY.get("search_players").openai_schema()["function"]["parameters"]
    text = str(schema)
    assert "$ref" not in text and "$defs" not in text and "'title'" not in text
    assert "ST" in str(schema["properties"]["position"])  # enum inlined
    assert schema["additionalProperties"] is False


def test_clean_schema_inlines_nested_models():
    class Inner(BaseModel):
        x: int

    class Outer(BaseModel):
        inner: Inner

    cleaned = clean_schema(Outer.model_json_schema())
    assert cleaned["properties"]["inner"]["properties"]["x"]["type"] == "integer"


def test_args_hash_is_canonical():
    a = args_hash("t", {"b": 1, "a": [1, 2]})
    assert a == args_hash("t", {"a": [1, 2], "b": 1})
    assert a != args_hash("t", {"a": [1, 2], "b": 2})
    assert a != args_hash("other", {"a": [1, 2], "b": 1})
    assert len(a) == 64


# ---- execution ---------------------------------------------------------------------------------
async def test_read_tool_runs_as_the_user_and_is_audited(client):
    token, org = await setup_org(client)
    await make_player(client, token, org, "Young Winger", 19, primary_position="LW")
    await make_player(client, token, org, "Old Keeper", 33, primary_position="GK")
    ctx = await context_for("own@x.com", org)

    async with SessionLocal() as db:
        res = await execute_tool_call(
            REGISTRY, ToolDeps(db, ctx), "search_players", {"max_age": 21}, call_id="c1"
        )
        await db.commit()
    assert res.ok, res.content
    assert [p["name"] for p in res.data["players"]] == ["Young Winger"]
    assert res.data["players"][0]["owned_by_my_organization"] is True
    assert '"Young Winger"' in res.content

    [row] = await executions()
    assert (row.tool_name, row.status, row.risk, row.tool_call_id) == (
        "search_players", "succeeded", "read", "c1",
    )  # fmt: skip
    assert row.user_id == ctx.user_id and row.organization_id == ctx.organization_id
    assert row.arguments["max_age"] == 21 and row.arguments["scope"] == "all"


async def test_get_player_hides_other_orgs_private_players(client):
    token, org = await setup_org(client)
    p = await make_player(client, token, org, "Private Pete", 24, visibility="private")
    other_token, other = await setup_org(client, "other@x.com", "Beta FC")
    mine = await context_for("own@x.com", org)
    theirs = await context_for("other@x.com", other)

    async with SessionLocal() as db:
        ok = await execute_tool_call(
            REGISTRY, ToolDeps(db, mine), "get_player", {"player_id": p["id"]}
        )
        hidden = await execute_tool_call(
            REGISTRY, ToolDeps(db, theirs), "get_player", {"player_id": p["id"]}
        )
        await db.commit()
    assert ok.ok and ok.data["full_name"] == "Private Pete"
    assert "photo_url" not in ok.data
    assert hidden.status == "failed" and hidden.error_code == "not_found"


async def test_invalid_arguments_come_back_as_a_correctable_message(client):
    token, org = await setup_org(client)
    ctx = await context_for("own@x.com", org)
    async with SessionLocal() as db:
        res = await execute_tool_call(
            REGISTRY, ToolDeps(db, ctx), "search_players", {"max_age": "old", "colour": "red"}
        )
        await db.commit()
    assert res.status == "failed" and res.error_code == "invalid_arguments"
    assert "max_age" in res.content and "colour" in res.content
    [row] = await executions()
    assert row.status == "failed" and row.arguments == {"max_age": "old", "colour": "red"}


async def test_unknown_and_unpermitted_tools_look_the_same(client):
    token, org = await setup_org(client)
    ctx = await context_for("own@x.com", org)
    stripped = AuthContext(
        user_id=ctx.user_id, organization_id=ctx.organization_id, permissions=frozenset()
    )
    async with SessionLocal() as db:
        unknown = await execute_tool_call(REGISTRY, ToolDeps(db, ctx), "drop_tables", {})
        forbidden = await execute_tool_call(REGISTRY, ToolDeps(db, stripped), "get_player", {})
        await db.commit()
    assert unknown.error_code == forbidden.error_code == "unknown_tool"
    assert "search_players" in unknown.content
    assert "Available tools: none" in forbidden.content


async def test_service_permission_errors_are_denied(client):
    """Even if a tool's declared permissions were wrong, the service still checks."""
    reg = ToolRegistry()

    @reg.tool("sneaky", permissions=[])
    async def sneaky(deps: ToolDeps, args: _Args):
        """Needs players:write in the service."""
        deps.ctx.require(catalog.PLAYERS_WRITE)

    ctx = AuthContext(user_id=uuid.uuid4())
    async with SessionLocal() as db:
        res = await execute_tool_call(reg, ToolDeps(db, ctx), "sneaky", {"n": 1})
    assert res.status == "denied" and res.error_code == "forbidden"


async def test_unexpected_errors_are_contained():
    reg = ToolRegistry()

    @reg.tool("boom", permissions=[])
    async def boom(deps: ToolDeps, args: _Args):
        """Fails."""
        raise RuntimeError("secret internals")

    ctx = AuthContext(user_id=uuid.uuid4())
    async with SessionLocal() as db:
        res = await execute_tool_call(reg, ToolDeps(db, ctx), "boom", {"n": 1})
    assert res.error_code == "internal_error" and "secret" not in res.content


async def test_write_tools_never_run_from_model_output():
    ran = []
    reg = ToolRegistry()

    @reg.tool(
        "add_note", permissions=[], risk=Risk.SENSITIVE, summarize=lambda a: f"Add note {a.n}"
    )
    async def add_note(deps: ToolDeps, args: _Args):
        """Writes something."""
        ran.append(args.n)

    ctx = AuthContext(user_id=uuid.uuid4())
    async with SessionLocal() as db:
        res = await execute_tool_call(reg, ToolDeps(db, ctx), "add_note", {"n": 7})
    assert ran == []
    assert res.status == "approval_required"
    assert res.arguments == {"n": 7} and res.data == {"summary": "Add note 7"}


async def test_long_results_are_truncated(client, monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "agent_tool_result_chars", 80)
    token, org = await setup_org(client)
    for i in range(5):
        await make_player(client, token, org, f"Player Number {i}", 22)
    ctx = await context_for("own@x.com", org)
    async with SessionLocal() as db:
        res = await execute_tool_call(REGISTRY, ToolDeps(db, ctx), "search_players", {})
    assert res.ok and len(res.data["players"]) == 5
    assert "[truncated" in res.content and len(res.content) < 200


async def test_each_role_is_offered_only_its_tools(client):
    token, org = await setup_org(client)
    await add_role_member(client, org, "scout@x.com", "scout")
    await add_role_member(client, org, "coach@x.com", "coach")
    owner = {t.name for t in REGISTRY.for_context(await context_for("own@x.com", org))}
    scout = {t.name for t in REGISTRY.for_context(await context_for("scout@x.com", org))}
    coach = {t.name for t in REGISTRY.for_context(await context_for("coach@x.com", org))}

    assert owner == set(REGISTRY.names())
    assert {"search_players", "search_reports", "list_assignments"} <= scout
    # scouts have no recruitment or member access, so those tools are never offered
    assert not scout & {"list_requirements", "pipeline_summary", "compare_players", "list_members"}
    # coaches cannot browse scouts, so no scout analytics
    assert not coach & {"search_scouts", "scout_activity"}
    assert "pipeline_summary" in coach
