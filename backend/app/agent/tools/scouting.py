"""Scout, assignment and scouting report tools."""

from typing import Literal

from pydantic import Field

from app.agent.registry import ToolDeps
from app.agent.tools import REGISTRY
from app.agent.tools._common import UUID, Args, compact, id_field, limit_field, listing, page
from app.permissions import catalog
from app.schemas.players import Position
from app.services import assignments as assignments_service
from app.services import reports as reports_service
from app.services import scouts as scouts_service

AssignmentStatus = Literal[
    "draft", "assigned", "accepted", "in_progress", "submitted",
    "under_review", "approved", "rejected", "cancelled",
]  # fmt: skip
ReportStatus = Literal["draft", "submitted", "revision_requested", "approved", "rejected"]
Recommendation = Literal["strongly_recommend", "recommend", "monitor", "not_recommended"]


class SearchScoutsArgs(Args):
    name: str | None = Field(None, max_length=100)
    position: Position | None = Field(None, description="Scouts specialised in this position")
    region: str | None = Field(None, max_length=60)
    include_inactive: bool = False
    limit: int = limit_field()


@REGISTRY.tool("search_scouts", permissions=[catalog.SCOUTS_READ])
async def search_scouts(deps: ToolDeps, args: SearchScoutsArgs) -> dict:
    """Your organization's scouts with their experience and specialisations (positions, age
    groups, regions)."""
    result = await scouts_service.list_scouts(
        deps.db,
        deps.ctx,
        page(args.limit),
        q=args.name,
        position=args.position,
        region=args.region,
        active=None if args.include_inactive else True,
    )
    return listing(result)


class ListAssignmentsArgs(Args):
    status: AssignmentStatus | None = None
    scout_id: UUID | None = Field(None, description="Only this scout's assignments")
    mine: bool = Field(False, description="Only assignments given to the user (as a scout)")
    overdue: bool = Field(False, description="Only open assignments past their deadline")
    limit: int = limit_field()


@REGISTRY.tool("list_assignments", permissions=[catalog.ASSIGNMENTS_READ])
async def list_assignments(deps: ToolDeps, args: ListAssignmentsArgs) -> dict:
    """Scouting assignments visible to the user (a scout sees their own), soonest deadline
    first, with status, target (match, competition or player) and report count."""
    result = await assignments_service.list_assignments(
        deps.db,
        deps.ctx,
        page(args.limit),
        status=args.status,
        scout_id=args.scout_id,
        overdue=args.overdue,
        mine=args.mine,
    )
    return listing(result)


@REGISTRY.tool("assignment_overview", permissions=[catalog.ASSIGNMENTS_READ])
async def assignment_overview(deps: ToolDeps, args: Args) -> dict:
    """Counts of assignments by status, how many are overdue, and how many are due within
    48 hours."""
    return compact(await assignments_service.summary(deps.db, deps.ctx))


class AssignmentIdArgs(Args):
    assignment_id: UUID = id_field("assignment")


@REGISTRY.tool("get_assignment", permissions=[catalog.ASSIGNMENTS_READ])
async def get_assignment(deps: ToolDeps, args: AssignmentIdArgs) -> dict:
    """One assignment with its instructions, criteria, deadline and status history."""
    return compact(await assignments_service.get_assignment(deps.db, deps.ctx, args.assignment_id))


class SearchReportsArgs(Args):
    player_id: UUID | None = None
    scout_id: UUID | None = None
    match_id: UUID | None = None
    status: ReportStatus | None = Field(
        None, description="approved = reviewed and accepted; use it for reliable opinions"
    )
    recommendation: Recommendation | None = None
    mine: bool = Field(False, description="Only reports the user wrote")
    limit: int = limit_field()


@REGISTRY.tool("search_reports", permissions=[catalog.REPORTS_READ])
async def search_reports(deps: ToolDeps, args: SearchReportsArgs) -> dict:
    """Scouting reports visible to the user, newest observation first: player, scout, match,
    recommendation and status. Use get_report for ratings and written observations."""
    result = await reports_service.list_reports(
        deps.db,
        deps.ctx,
        page(args.limit),
        status=args.status,
        player_id=args.player_id,
        scout_id=args.scout_id,
        match_id=args.match_id,
        recommendation=args.recommendation,
        mine=args.mine,
    )
    return listing(result)


class ReportIdArgs(Args):
    report_id: UUID = id_field("report")


@REGISTRY.tool("get_report", permissions=[catalog.REPORTS_READ])
async def get_report(deps: ToolDeps, args: ReportIdArgs) -> dict:
    """One scouting report: ratings (1-10 per attribute), strengths, weaknesses, development
    areas, observations, recommendation and review history. This is the scout's opinion."""
    return compact(await reports_service.get_report(deps.db, deps.ctx, args.report_id))
