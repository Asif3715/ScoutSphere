"""Recruitment tools: requirements, the candidate pipeline and shortlists."""

from typing import Literal

from pydantic import Field

from app.agent.registry import ToolDeps
from app.agent.tools import REGISTRY
from app.agent.tools._common import UUID, Args, compact, id_field, limit_field, listing, page
from app.permissions import catalog
from app.services import recruitment as recruitment_service
from app.services import shortlists as shortlists_service

Stage = Literal[
    "discovered", "under_evaluation", "shortlisted", "scout_assigned", "report_submitted",
    "under_review", "trial_proposed", "negotiation", "signed", "rejected", "archived",
]  # fmt: skip


class ListRequirementsArgs(Args):
    status: Literal["draft", "open", "on_hold", "fulfilled", "cancelled"] | None = None
    priority: Literal["low", "medium", "high", "urgent"] | None = None
    title: str | None = Field(None, max_length=100, description="Part of the title")
    limit: int = limit_field()


@REGISTRY.tool("list_requirements", permissions=[catalog.RECRUITMENT_READ])
async def list_requirements(deps: ToolDeps, args: ListRequirementsArgs) -> dict:
    """Your organization's recruitment requirements (positions the club wants to fill) with
    priority, status and number of candidates."""
    result = await recruitment_service.list_requirements(
        deps.db,
        deps.ctx,
        page(args.limit),
        status=args.status,
        priority=args.priority,
        q=args.title,
    )
    return listing(result)


class RequirementIdArgs(Args):
    requirement_id: UUID = id_field("requirement")


@REGISTRY.tool("get_requirement", permissions=[catalog.RECRUITMENT_READ])
async def get_requirement(deps: ToolDeps, args: RequirementIdArgs) -> dict:
    """One requirement's criteria: position, age range, nationality, foot, minimum
    appearances, minimum attribute ratings, budget and instructions."""
    return compact(
        await recruitment_service.get_requirement(deps.db, deps.ctx, args.requirement_id)
    )


class ListCandidatesArgs(Args):
    requirement_id: UUID = id_field("requirement")
    stage: Stage | None = None
    limit: int = limit_field(25)


@REGISTRY.tool("list_candidates", permissions=[catalog.RECRUITMENT_READ])
async def list_candidates(deps: ToolDeps, args: ListCandidatesArgs) -> dict:
    """Players in a requirement's pipeline with their stage (discovered ... signed, or
    rejected / archived), notes and linked assignment."""
    result = await recruitment_service.list_candidates(
        deps.db, deps.ctx, args.requirement_id, args.stage, page(args.limit)
    )
    return listing(result)


class MatchesArgs(Args):
    requirement_id: UUID = id_field("requirement")
    limit: int = limit_field()


@REGISTRY.tool("find_candidates_for_requirement", permissions=[catalog.RECRUITMENT_READ])
async def find_candidates_for_requirement(deps: ToolDeps, args: MatchesArgs) -> dict:
    """Players not yet in the pipeline who fit a requirement, with which criteria each one
    meets and how many approved reports back the ratings."""
    result = await recruitment_service.requirement_matches(
        deps.db, deps.ctx, args.requirement_id, page(args.limit)
    )
    return listing(result)


class ListShortlistsArgs(Args):
    scope: Literal["all", "mine", "shared"] = Field(
        "all", description="mine = created by the user; shared = shared with the user"
    )
    name: str | None = Field(None, max_length=100)
    limit: int = limit_field()


@REGISTRY.tool("list_shortlists", permissions=[catalog.RECRUITMENT_READ])
async def list_shortlists(deps: ToolDeps, args: ListShortlistsArgs) -> dict:
    """Shortlists the user can see, with priority, linked requirement and player count."""
    result = await shortlists_service.list_shortlists(
        deps.db, deps.ctx, page(args.limit), args.scope, args.name
    )
    return listing(result)


class ShortlistIdArgs(Args):
    shortlist_id: UUID = id_field("shortlist")


@REGISTRY.tool("get_shortlist", permissions=[catalog.RECRUITMENT_READ])
async def get_shortlist(deps: ToolDeps, args: ShortlistIdArgs) -> dict:
    """One shortlist with its players, their notes and priority."""
    return compact(await shortlists_service.get_shortlist(deps.db, deps.ctx, args.shortlist_id))
