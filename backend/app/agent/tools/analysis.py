"""Analysis tools. They read through the same services as everything else and do the
arithmetic on the server, so the model reports numbers instead of guessing them. Every rule of
thumb used is returned with the result, so the answer can say what it is based on."""

from collections import Counter
from datetime import UTC, datetime, timedelta
from functools import partial
from statistics import mean

from pydantic import Field

from app.agent.registry import ToolDeps
from app.agent.tools import REGISTRY
from app.agent.tools._common import UUID, Args, all_items, id_field
from app.domain.football import POSITION_GROUPS, POSITION_TO_GROUP
from app.domain.recruitment import OUT_STAGES, STAGE_ORDER
from app.permissions import catalog
from app.schemas.assignments import AssignmentOut
from app.schemas.recruitment import RequirementSummary
from app.services import assignments as assignments_service
from app.services import recruitment as recruitment_service
from app.services import reports as reports_service
from app.services import scouts as scouts_service
from app.services import teams as teams_service

# A common minimum for a senior matchday squad. Stated in the output as a rule of thumb.
MIN_PER_GROUP = {"goalkeeper": 2, "defender": 6, "midfielder": 6, "forward": 4}
KEY_POSITIONS = ["GK", "CB", "LB", "RB", "CDM", "CM", "CAM", "LW", "RW", "ST"]
STALE_DAYS = 14
ACTIVE_REQUIREMENTS = {"draft", "open", "on_hold"}
ANALYSIS_CAP = 500


def _days(row: dict) -> int:
    return int(row["days_without_change"])


def _reports(row: dict) -> int:
    return int(row["reports"])


class SquadArgs(Args):
    team_id: UUID = id_field("team")


@REGISTRY.tool("analyze_squad", permissions=[catalog.CLUBS_READ, catalog.PLAYERS_READ])
async def analyze_squad(deps: ToolDeps, args: SquadArgs) -> dict:
    """Analyse one of your teams: players per position and group, thin or empty positions,
    age profile and nationalities. Use it to find gaps the club should recruit for."""
    squad = await teams_service.squad(deps.db, deps.ctx, args.team_id)
    players = squad.players
    positions = Counter((p.position or p.primary_position or "unknown") for p in players)
    groups = Counter(
        POSITION_TO_GROUP.get(p.position or p.primary_position or "", "unknown") for p in players
    )
    ages = [p.age for p in players]
    thin_groups = [
        {"group": g, "have": groups.get(g, 0), "suggested_minimum": n}
        for g, n in MIN_PER_GROUP.items()
        if groups.get(g, 0) < n
    ]
    return {
        "team": squad.team.name,
        "players": len(players),
        "by_group": {g: groups.get(g, 0) for g in POSITION_GROUPS},
        "by_position": dict(sorted(positions.items())),
        "empty_key_positions": [p for p in KEY_POSITIONS if positions.get(p, 0) == 0],
        "single_cover_positions": [p for p in KEY_POSITIONS if positions.get(p, 0) == 1],
        "thin_groups": thin_groups,
        "age": {
            "average": round(mean(ages), 1) if ages else None,
            "youngest": min(ages, default=None),
            "oldest": max(ages, default=None),
            "under_21": sum(a < 21 for a in ages),
            "30_and_over": sum(a >= 30 for a in ages),
            "minors": sum(p.is_minor for p in players),
        },
        "nationalities": dict(Counter(p.nationality or "unknown" for p in players).most_common()),
        "rules_of_thumb": f"suggested minimum per group: {MIN_PER_GROUP} (a common senior "
        "squad baseline, not a club setting)",
    }


class PipelineArgs(Args):
    requirement_id: UUID | None = Field(
        None, description="One requirement; leave empty for every active requirement"
    )


@REGISTRY.tool("pipeline_summary", permissions=[catalog.RECRUITMENT_READ])
async def pipeline_summary(deps: ToolDeps, args: PipelineArgs) -> dict:
    """Recruitment pipeline health: candidates per stage for each requirement, and candidates
    that have not moved for two weeks or more (possibly stuck)."""
    reqs: list[RequirementSummary]
    if args.requirement_id:
        reqs = [await recruitment_service.get_requirement(deps.db, deps.ctx, args.requirement_id)]
    else:
        everything = await all_items(
            partial(recruitment_service.list_requirements, deps.db, deps.ctx), cap=200
        )
        reqs = [r for r in everything if r.status in ACTIVE_REQUIREMENTS][:50]
    cutoff = datetime.now(UTC) - timedelta(days=STALE_DAYS)
    out = []
    for req in reqs:
        cands = await all_items(
            partial(recruitment_service.list_candidates, deps.db, deps.ctx, req.id, None),
            cap=ANALYSIS_CAP,
        )
        stages = Counter(c.stage for c in cands)
        stuck = [
            {
                "candidate": c.player_name,
                "player_id": c.player_id,
                "stage": c.stage,
                "days_without_change": (datetime.now(UTC) - c.updated_at).days,
            }
            for c in cands
            if c.stage not in OUT_STAGES and c.stage != "signed" and c.updated_at < cutoff
        ]
        out.append(
            {
                "requirement": req.title,
                "requirement_id": req.id,
                "priority": req.priority,
                "status": req.status,
                "candidates": len(cands),
                "by_stage": {s: stages[s] for s in STAGE_ORDER + OUT_STAGES if stages[s]},
                "signed": stages["signed"],
                "possibly_stuck": sorted(stuck, key=_days, reverse=True)[:10],
            }
        )
    return {
        "requirements": out,
        "rules_of_thumb": f"'possibly stuck' = active candidate unchanged for {STALE_DAYS}+ days",
    }


class ScoutActivityArgs(Args):
    days: int = Field(90, ge=7, le=730, description="Look back this many days")


@REGISTRY.tool(
    "scout_activity",
    permissions=[catalog.SCOUTS_READ, catalog.REPORTS_READ, catalog.ASSIGNMENTS_READ],
)
async def scout_activity(deps: ToolDeps, args: ScoutActivityArgs) -> dict:
    """Productivity per scout over a period: reports written, approved, sent back for
    revision or rejected, recommendations made, and open or overdue assignments."""
    since = (datetime.now(UTC) - timedelta(days=args.days)).date()
    scouts = await all_items(
        partial(scouts_service.list_scouts, deps.db, deps.ctx, active=None), cap=200
    )
    reports = await all_items(
        partial(reports_service.list_reports, deps.db, deps.ctx), cap=ANALYSIS_CAP * 4
    )
    reports = [r for r in reports if r.observed_on >= since]
    open_assignments: list[AssignmentOut] = []
    for status in ("assigned", "accepted", "in_progress"):
        open_assignments += await all_items(
            partial(assignments_service.list_assignments, deps.db, deps.ctx, status=status),
            cap=ANALYSIS_CAP,
        )
    rows = []
    for s in scouts:
        mine = [r for r in reports if r.scout_id == s.id]
        statuses = Counter(r.status for r in mine)
        theirs = [a for a in open_assignments if a.scout_id == s.id]
        reviewed = statuses["approved"] + statuses["revision_requested"] + statuses["rejected"]
        rows.append(
            {
                "scout": s.full_name,
                "scout_id": s.id,
                "active": s.is_active,
                "reports": len(mine),
                "by_status": dict(statuses),
                "approval_rate": round(statuses["approved"] / reviewed, 2) if reviewed else None,
                "recommendations": dict(
                    Counter(r.recommendation for r in mine if r.recommendation)
                ),
                "open_assignments": len(theirs),
                "overdue_assignments": sum(a.is_overdue for a in theirs),
            }
        )
    rows.sort(key=_reports, reverse=True)
    return {
        "period": f"last {args.days} days (by observation date)",
        "scouts": rows,
        "notes": "approval_rate = approved / reports that were reviewed",
    }
