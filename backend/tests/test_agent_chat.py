"""The assistant end to end with a scripted model: conversations, the streamed tool loop,
persistence, limits and isolation."""

import json
import uuid

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from app.agent import conversations, llm
from app.agent.testing import ScriptedChatModel, reply, tool_call
from app.core.config import get_settings
from app.db.session import SessionLocal
from app.models.agent import AgentConversation, AgentExecution, AgentMessage
from tests.conftest import hdr
from tests.helpers import API, add_role_member, make_player, setup_org

AGENT = f"{API}/agent"


@pytest.fixture
def model(monkeypatch):
    """The model every request in the test talks to. Add turns to `model.script`."""
    m = ScriptedChatModel()
    monkeypatch.setattr(llm, "chat_model", lambda settings=None: m)
    return m


def events(body: str) -> list[dict]:
    out = []
    for block in body.strip().split("\n\n"):
        data = [line[6:] for line in block.splitlines() if line.startswith("data: ")]
        if data:
            out.append(json.loads(data[0]))
    return out


async def new_conversation(client, h) -> dict:
    r = await client.post(f"{AGENT}/conversations", json={}, headers=h)
    assert r.status_code == 201, r.text
    return r.json()


async def ask(client, h, conv, text) -> list[dict]:
    r = await client.post(
        f"{AGENT}/conversations/{conv['id']}/messages", json={"content": text}, headers=h
    )
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("text/event-stream")
    return events(r.text)


async def test_status_reports_configuration(client, monkeypatch):
    token, org = await setup_org(client)
    r = await client.get(f"{AGENT}/status", headers=hdr(token, org))
    assert r.json() == {"enabled": False, "model": None, "max_steps": 8}
    monkeypatch.setattr(get_settings(), "openrouter_api_key", "sk-or-x")
    r = await client.get(f"{AGENT}/status", headers=hdr(token, org))
    assert r.json()["enabled"] is True
    assert r.json()["model"] == "nvidia/nemotron-3.5-lightning:free"


async def test_sending_without_a_model_is_503(client):
    token, org = await setup_org(client)
    h = hdr(token, org)
    conv = await new_conversation(client, h)
    r = await client.post(
        f"{AGENT}/conversations/{conv['id']}/messages", json={"content": "hi"}, headers=h
    )
    assert r.status_code == 503 and r.json()["error"]["code"] == "agent_unavailable"


async def test_a_turn_with_a_tool_call_streams_and_is_saved(client, model):
    token, org = await setup_org(client)
    h = hdr(token, org)
    p = await make_player(client, token, org, "Young Winger", 19, primary_position="LW")
    model.script = [
        tool_call("search_players", {"max_age": 20}, "c1"),
        reply(f"One player: [Young Winger](/players/{p['id']})."),
    ]
    conv = await new_conversation(client, h)
    evs = await ask(client, h, conv, "Which players are under 21?")

    types = [e["type"] for e in evs]
    assert types[0] == "start" and types[-1] == "done"
    assert evs[0]["title"] == "Which players are under 21?"
    start = next(e for e in evs if e["type"] == "tool_start")
    end = next(e for e in evs if e["type"] == "tool_end")
    assert start == {
        "type": "tool_start",
        "call_id": "c1",
        "name": "search_players",
        "args": {"max_age": 20},
    }
    assert end["ok"] is True and end["data"]["players"][0]["name"] == "Young Winger"
    assert "".join(e["text"] for e in evs if e["type"] == "token").startswith("One player")
    assert types.index("tool_end") < types.index("token")

    # the model saw the system prompt, the question, and the tools this user may use
    first = model.requests[0]
    assert isinstance(first[0], SystemMessage) and "Alpha FC" in first[0].content
    assert "read" in first[0].content and "/players/ID" in first[0].content
    assert first[-1].content == "Which players are under 21?"
    assert {t["function"]["name"] for t in model.bound_tools} >= {"search_players", "analyze_squad"}
    second = model.requests[1]
    assert isinstance(second[-1], ToolMessage) and "Young Winger" in second[-1].content

    r = await client.get(f"{AGENT}/conversations/{conv['id']}", headers=h)
    detail = r.json()
    assert detail["title"] == "Which players are under 21?"
    roles = [m["role"] for m in detail["messages"]]
    assert roles == ["user", "assistant", "tool", "assistant"]
    assistant, tool = detail["messages"][1], detail["messages"][2]
    assert assistant["tool_calls"] == [
        {"id": "c1", "name": "search_players", "args": {"max_age": 20}}
    ]
    assert tool["tool_name"] == "search_players" and tool["ok"] is True
    assert tool["data"]["players"][0]["name"] == "Young Winger" and tool["content"] == ""
    assert detail["messages"][3]["content"].startswith("One player")
    assert evs[-1]["message_id"] == detail["messages"][3]["id"]

    async with SessionLocal() as db:
        from sqlalchemy import select

        [ex] = (await db.scalars(select(AgentExecution))).all()
    assert ex.conversation_id == uuid.UUID(conv["id"]) and ex.status == "succeeded"


async def test_follow_up_questions_see_the_earlier_exchange(client, model):
    token, org = await setup_org(client)
    h = hdr(token, org)
    conv = await new_conversation(client, h)
    model.script = [tool_call("list_teams", {}, "t1"), reply("You have no teams."), reply("Yes.")]
    await ask(client, h, conv, "What teams do we have?")
    await ask(client, h, conv, "Are you sure?")
    replay = model.requests[-1]
    kinds = [type(m).__name__ for m in replay]
    assert kinds == [
        "SystemMessage", "HumanMessage", "AIMessage", "ToolMessage", "AIMessage", "HumanMessage",
    ]  # fmt: skip
    assert replay[2].tool_calls[0]["name"] == "list_teams"
    r = await client.get(f"{AGENT}/conversations/{conv['id']}", headers=h)
    assert r.json()["title"] == "What teams do we have?"  # set once, from the first message


async def test_step_limit_forces_an_answer(client, model, monkeypatch):
    monkeypatch.setattr(get_settings(), "agent_max_steps", 2)
    token, org = await setup_org(client)
    h = hdr(token, org)
    conv = await new_conversation(client, h)
    model.script = [
        tool_call("list_teams", {}, "a"),
        tool_call("list_teams", {}, "b"),
        tool_call("list_teams", {}, "c"),  # asked for a third: refused, answer forced
    ]
    evs = await ask(client, h, conv, "Loop forever")
    assert [e["name"] for e in evs if e["type"] == "tool_start"] == ["list_teams", "list_teams"]
    assert "used all the tool calls" in model.requests[-1][0].content
    r = await client.get(f"{AGENT}/conversations/{conv['id']}", headers=h)
    last = r.json()["messages"][-1]
    assert last["role"] == "assistant" and last["tool_calls"] is None
    assert last["content"].startswith("I couldn't put an answer together")
    assert evs[-1]["type"] == "done"


async def test_bad_tool_calls_are_reported_back_to_the_model(client, model):
    token, org = await setup_org(client)
    h = hdr(token, org)
    conv = await new_conversation(client, h)
    model.script = [
        tool_call("search_players", {"max_age": "young"}, "x"),
        tool_call("delete_everything", {}, "y"),
        reply("Sorry, I could not search."),
    ]
    evs = await ask(client, h, conv, "Find young players")
    ends = [e for e in evs if e["type"] == "tool_end"]
    assert [(e["ok"], e["error_code"]) for e in ends] == [
        (False, "invalid_arguments"), (False, "unknown_tool"),
    ]  # fmt: skip
    assert "max_age" in model.requests[1][-1].content
    r = await client.get(f"{AGENT}/conversations/{conv['id']}", headers=h)
    tools = [m for m in r.json()["messages"] if m["role"] == "tool"]
    assert [t["ok"] for t in tools] == [False, False]


async def test_model_failure_becomes_an_error_event(client, monkeypatch):
    class Broken(ScriptedChatModel):
        def _next(self, messages):
            raise RuntimeError("provider exploded")

    monkeypatch.setattr(llm, "chat_model", lambda settings=None: Broken())
    token, org = await setup_org(client)
    h = hdr(token, org)
    conv = await new_conversation(client, h)
    evs = await ask(client, h, conv, "Hello")
    assert evs[-1] == {
        "type": "error", "code": "internal_error",
        "message": "Something went wrong while answering.",
    }  # fmt: skip
    r = await client.get(f"{AGENT}/conversations/{conv['id']}", headers=h)
    assert [m["role"] for m in r.json()["messages"]] == ["user"]  # the question is kept


async def test_rate_limit_message_is_friendly(client, monkeypatch):
    import httpx
    import openai

    class Limited(ScriptedChatModel):
        def _next(self, messages):
            resp = httpx.Response(429, request=httpx.Request("POST", "https://x"))
            raise openai.RateLimitError("rate limited", response=resp, body=None)

    monkeypatch.setattr(llm, "chat_model", lambda settings=None: Limited())
    token, org = await setup_org(client)
    h = hdr(token, org)
    conv = await new_conversation(client, h)
    evs = await ask(client, h, conv, "Hello")
    assert evs[-1]["code"] == "model_rate_limited"


async def test_one_reply_at_a_time(client, model):
    from app.core.redis import redis_client

    token, org = await setup_org(client)
    h = hdr(token, org)
    conv = await new_conversation(client, h)
    await redis_client().set(f"agent:turn:{conv['id']}", "1")
    r = await client.post(
        f"{AGENT}/conversations/{conv['id']}/messages", json={"content": "hi"}, headers=h
    )
    assert r.status_code == 409 and r.json()["error"]["code"] == "reply_in_progress"
    await redis_client().delete(f"agent:turn:{conv['id']}")
    model.script = [reply("Hello!")]
    assert (await ask(client, h, conv, "hi"))[-1]["type"] == "done"
    assert await redis_client().get(f"agent:turn:{conv['id']}") is None  # released


async def test_conversations_are_private(client, model):
    token, org = await setup_org(client)
    h = hdr(token, org)
    colleague = hdr(await add_role_member(client, org, "scout@x.com", "scout"), org)
    other_t, other = await setup_org(client, "other@x.com", "Beta FC")
    conv = await new_conversation(client, h)

    for headers in (colleague, hdr(other_t, other), hdr(token, other)):
        r = await client.get(f"{AGENT}/conversations/{conv['id']}", headers=headers)
        assert r.status_code in (403, 404), r.text
        r = await client.post(
            f"{AGENT}/conversations/{conv['id']}/messages", json={"content": "x"}, headers=headers
        )
        assert r.status_code in (403, 404)
    assert (await client.get(f"{AGENT}/conversations", headers=colleague)).json()["total"] == 0
    assert (await client.get(f"{AGENT}/conversations", headers=h)).json()["total"] == 1


async def test_rename_search_and_delete_keep_the_audit_trail(client, model):
    token, org = await setup_org(client)
    h = hdr(token, org)
    conv = await new_conversation(client, h)
    model.script = [tool_call("list_teams", {}, "t"), reply("None.")]
    await ask(client, h, conv, "Teams?")
    r = await client.patch(
        f"{AGENT}/conversations/{conv['id']}", json={"title": "Squad planning"}, headers=h
    )
    assert r.json()["title"] == "Squad planning"
    r = await client.get(f"{AGENT}/conversations?q=squad", headers=h)
    assert [c["title"] for c in r.json()["items"]] == ["Squad planning"]
    assert (await client.get(f"{AGENT}/conversations?q=nothing", headers=h)).json()["total"] == 0

    assert (
        await client.delete(f"{AGENT}/conversations/{conv['id']}", headers=h)
    ).status_code == 204
    assert (await client.get(f"{AGENT}/conversations/{conv['id']}", headers=h)).status_code == 404
    async with SessionLocal() as db:
        from sqlalchemy import func, select

        assert await db.scalar(select(func.count()).select_from(AgentMessage)) == 0
        [ex] = (await db.scalars(select(AgentExecution))).all()
    assert ex.conversation_id is None and ex.tool_name == "list_teams"


async def test_message_length_is_limited(client, model):
    token, org = await setup_org(client)
    h = hdr(token, org)
    conv = await new_conversation(client, h)
    r = await client.post(
        f"{AGENT}/conversations/{conv['id']}/messages", json={"content": "x" * 4001}, headers=h
    )
    assert r.status_code == 422
    r = await client.post(
        f"{AGENT}/conversations/{conv['id']}/messages", json={"content": "   "}, headers=h
    )
    assert r.status_code == 422


async def test_history_repairs_interrupted_turns(client):
    token, org = await setup_org(client)
    h = hdr(token, org)
    conv = await new_conversation(client, h)
    async with SessionLocal() as db:
        c = await db.get(AgentConversation, uuid.UUID(conv["id"]))
        add = conversations.add_message
        await add(db, c, role="tool", content="orphan", tool_call_id="z", tool_name="x")
        await add(db, c, role="user", content="first")
        calls = [
            {"id": "k1", "name": "list_teams", "args": {}},
            {"id": "k2", "name": "list_teams", "args": {}},
        ]
        await add(db, c, role="assistant", content="", tool_calls=calls)
        await add(db, c, role="tool", content="x" * 3000, tool_call_id="k1", tool_name="list_teams")
        await add(db, c, role="user", content="second")
        await db.commit()
        msgs = await conversations.history(db, c)
    assert [type(m).__name__ for m in msgs] == [
        "HumanMessage", "AIMessage", "ToolMessage", "ToolMessage", "HumanMessage",
    ]  # fmt: skip
    assert isinstance(msgs[0], HumanMessage) and msgs[0].content == "first"
    assert isinstance(msgs[1], AIMessage)
    assert msgs[2].tool_call_id == "k1" and "shortened" in msgs[2].content
    assert len(msgs[2].content) < 1600
    assert msgs[3].tool_call_id == "k2" and "not_run" in msgs[3].content


def test_titles_are_one_short_line():
    assert conversations.title_from("  Find\n left backs  ") == "Find left backs"
    long = conversations.title_from("word " * 40)
    assert len(long) == 80 and long.endswith("…")


async def test_repeated_calls_are_not_run_again(client, model):
    token, org = await setup_org(client)
    h = hdr(token, org)
    conv = await new_conversation(client, h)
    model.script = [
        tool_call("search_players", {"name": "Zed", "limit": 5}, "r1"),
        tool_call("search_players", {"name": "Zed", "limit": 10}, "r2"),  # only the limit changed
        tool_call("search_players", {"name": "Amy"}, "r3"),  # a different question: runs
        reply("Nobody called Zed."),
    ]
    evs = await ask(client, h, conv, "Find Zed")
    ends = {e["call_id"]: e for e in evs if e["type"] == "tool_end"}
    assert ends["r1"]["ok"] and ends["r3"]["ok"]
    assert ends["r2"]["error_code"] == "repeated_call"
    assert "repeated_call" in model.requests[2][-1].content
    async with SessionLocal() as db:
        from sqlalchemy import select

        rows = (await db.scalars(select(AgentExecution))).all()
    assert len(rows) == 2  # the repeat never reached the executor
