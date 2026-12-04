"""Every agent tool runs cleanly against real data, and the analysis tools add up."""

import uuid

from sqlalchemy import select, update

from app.agent.registry import ToolDeps, execute_tool_call
from app.agent.tools import REGISTRY
from app.agent.tools._common import compact
from app.api.deps import build_context
from app.db.session import SessionLocal
from app.models.recruitment import RecruitmentCandidate
from app.models.user import User
from tests.helpers import (
    API,
    REC,
    approved_report,
    make_assignment,
    make_club,
    make_player,
    make_requirement,
    make_team,
    scouting_setup,
)


async def run(email, org, name, args=None):
    async with SessionLocal() as db:
        user = await db.scalar(select(User).where(User.email == email))
        ctx = await build_context(user, db, uuid.UUID(org["id"]))
        res = await execute_tool_call(REGISTRY, ToolDeps(db, ctx), name, args or {})
        await db.commit()
    return res


async def world(client):
    s = await scouting_setup(client)
    club = await make_club(client, s.owner_t, s.org, "Alpha Seniors")
    team = await make_team(client, s.owner_t, s.org, club)
    squad = [("Keeper One", 31, "GK"), ("Back Left", 19, "LB"), ("Mid Field", 24, "CM")]
    for name, age, pos in squad:
        p = await make_player(client, s.owner_t, s.org, name, age, primary_position=pos)
        r = await client.post(
            f"{API}/teams/{team['id']}/players", json={"player_id": p["id"]}, headers=s.owner_h
        )
        assert r.status_code == 201, r.text
    other = await make_player(client, s.owner_t, s.org, "Second Target", 22)
    req = await make_requirement(client, s, priority="high")
    for pid in (s.player["id"], other["id"]):
        r = await client.post(
            f"{REC}/requirements/{req['id']}/candidates", json={"player_id": pid}, headers=s.rm_h
        )
        assert r.status_code == 201, r.text
    await approved_report(client, s, s.player["id"], {"passing": 8, "dribbling": 7, "speed": 6})
    assignment = await make_assignment(client, s)
    r = await client.post(f"{REC}/shortlists", json={"name": "Summer targets"}, headers=s.owner_h)
    shortlist = r.json()
    return s, club, team, other, req, assignment, shortlist


async def test_every_tool_runs_for_the_owner(client):
    s, club, team, other, req, assignment, shortlist = await world(client)
    r = await client.get(f"{API}/scouting-reports", headers=s.owner_h)
    report_id = r.json()["items"][0]["id"]
    args = {
        "search_players": {"max_age": 25},
        "get_player": {"player_id": s.player["id"]},
        "get_player_career": {"player_id": s.player["id"]},
        "compare_players": {
            "player_ids": [s.player["id"], other["id"]],
            "requirement_id": req["id"],
        },
        "search_clubs": {},
        "get_club": {"club_id": club["id"]},
        "list_teams": {},
        "get_team_squad": {"team_id": team["id"]},
        "search_competitions": {},
        "get_competition": {"competition_id": s.comp["id"]},
        "search_matches": {"order": "earliest_first"},
        "get_match": {"match_id": s.match["id"]},
        "search_scouts": {},
        "list_assignments": {},
        "assignment_overview": {},
        "get_assignment": {"assignment_id": assignment["id"]},
        "search_reports": {"status": "approved"},
        "get_report": {"report_id": report_id},
        "list_requirements": {},
        "get_requirement": {"requirement_id": req["id"]},
        "list_candidates": {"requirement_id": req["id"]},
        "find_candidates_for_requirement": {"requirement_id": req["id"]},
        "list_shortlists": {},
        "get_shortlist": {"shortlist_id": shortlist["id"]},
        "list_members": {},
        "list_my_notifications": {"unread_only": False},
        "analyze_squad": {"team_id": team["id"]},
        "pipeline_summary": {},
        "scout_activity": {},
    }
    assert set(args) == set(REGISTRY.names()), "a new tool needs a case here"
    for name, a in args.items():
        res = await run("own@x.com", s.org, name, a)
        assert res.ok, f"{name}: {res.content}"
        text = res.content
        assert "photo_url" not in text and "@x.com" not in text, f"{name} leaks UI/contact data"


async def test_scouts_tools_respect_their_visibility(client):
    s, club, team, other, req, assignment, shortlist = await world(client)
    mine = await run("scout@x.com", s.org, "list_assignments", {"mine": True})
    assert mine.ok and mine.data["total"] == 1
    # a tool outside the scout's role is refused as if it did not exist
    res = await run("scout@x.com", s.org, "list_requirements")
    assert res.error_code == "unknown_tool"


async def test_analyze_squad_finds_gaps(client):
    s, club, team, *_ = await world(client)
    res = await run("own@x.com", s.org, "analyze_squad", {"team_id": team["id"]})
    d = res.data
    assert d["players"] == 3
    assert d["by_group"] == {"goalkeeper": 1, "defender": 1, "midfielder": 1, "forward": 0}
    assert "ST" in d["empty_key_positions"] and "GK" in d["single_cover_positions"]
    assert {g["group"] for g in d["thin_groups"]} == {
        "goalkeeper",
        "defender",
        "midfielder",
        "forward",
    }
    assert d["age"]["youngest"] == 19 and d["age"]["oldest"] == 31
    assert d["age"]["under_21"] == 1 and d["age"]["30_and_over"] == 1
    assert "rule" in d["rules_of_thumb"] or "baseline" in d["rules_of_thumb"]


async def test_pipeline_summary_flags_stuck_candidates(client):
    s, club, team, other, req, *_ = await world(client)
    async with SessionLocal() as db:  # one candidate has not moved for 20 days
        await db.execute(
            update(RecruitmentCandidate)
            .where(RecruitmentCandidate.player_id == uuid.UUID(other["id"]))
            .values(
                updated_at=RecruitmentCandidate.updated_at
                - __import__("datetime").timedelta(days=20)
            )
        )
        await db.commit()
    res = await run("own@x.com", s.org, "pipeline_summary")
    [summary] = res.data["requirements"]
    assert summary["requirement"] == req["title"] and summary["candidates"] == 2
    assert sum(summary["by_stage"].values()) == 2
    stuck = summary["possibly_stuck"]
    assert [c["candidate"] for c in stuck] == ["Second Target"]
    assert stuck[0]["days_without_change"] >= 19
    one = await run("own@x.com", s.org, "pipeline_summary", {"requirement_id": req["id"]})
    assert one.ok and len(one.data["requirements"]) == 1


async def test_scout_activity_counts_reports_and_assignments(client):
    s, *_ = await world(client)
    res = await run("own@x.com", s.org, "scout_activity", {"days": 30})
    [row] = res.data["scouts"]
    assert row["reports"] == 1 and row["by_status"] == {"approved": 1}
    assert row["approval_rate"] == 1.0
    assert row["recommendations"] == {"recommend": 1}
    assert row["open_assignments"] == 1 and row["overdue_assignments"] == 0


async def test_listings_say_when_more_exist(client):
    s, *_ = await world(client)
    res = await run("own@x.com", s.org, "search_players", {"limit": 2})
    assert res.data["total"] == 5 and len(res.data["players"]) == 2
    assert "Showing 2 of 5" in res.data["note"]


def test_compact_drops_empty_and_private_fields():
    out = compact({"a": None, "b": [], "email": "x@y.z", "c": {"photo_url": "u", "d": 1}, "e": 0})
    assert out == {"c": {"d": 1}, "e": 0}
