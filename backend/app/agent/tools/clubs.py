"""Club and team tools."""

from typing import Literal

from pydantic import Field

from app.agent.registry import ToolDeps
from app.agent.tools import REGISTRY
from app.agent.tools._common import UUID, Args, compact, id_field, limit_field, listing, page
from app.permissions import catalog
from app.services import clubs as clubs_service
from app.services import teams as teams_service


class SearchClubsArgs(Args):
    name: str | None = Field(None, max_length=100, description="Part of the club's name")
    country: str | None = Field(None, max_length=60)
    scope: Literal["managed", "reference"] = Field(
        "managed",
        description="managed = clubs your organization runs; reference = the shared directory "
        "of other clubs (used for career history and matches)",
    )
    limit: int = limit_field()


@REGISTRY.tool("search_clubs", permissions=[catalog.CLUBS_READ])
async def search_clubs(deps: ToolDeps, args: SearchClubsArgs) -> dict:
    """Find clubs by name or country, either your organization's own clubs or the shared
    reference directory."""
    result = await clubs_service.list_clubs(
        deps.db, deps.ctx, page(args.limit), args.scope, args.name, args.country
    )
    return listing(result)


class ClubIdArgs(Args):
    club_id: UUID = id_field("club")


@REGISTRY.tool("get_club", permissions=[catalog.CLUBS_READ])
async def get_club(deps: ToolDeps, args: ClubIdArgs) -> dict:
    """Details of one club, plus the teams your organization runs under it."""
    club = await clubs_service.get_club(deps.db, deps.ctx, args.club_id)
    teams = await teams_service.list_teams(deps.db, deps.ctx, club_id=args.club_id)
    return {"club": compact(club), "teams": compact(teams)}


class ListTeamsArgs(Args):
    club_id: UUID | None = Field(None, description="Only teams of this club")


@REGISTRY.tool("list_teams", permissions=[catalog.CLUBS_READ])
async def list_teams(deps: ToolDeps, args: ListTeamsArgs) -> dict:
    """Your organization's teams (e.g. First Team, U21) with their club and squad size."""
    teams = await teams_service.list_teams(deps.db, deps.ctx, club_id=args.club_id)
    return {"teams": compact(teams)}


class SquadArgs(Args):
    team_id: UUID = id_field("team")
    include_left: bool = Field(False, description="Also list players who have left the team")


@REGISTRY.tool("get_team_squad", permissions=[catalog.CLUBS_READ, catalog.PLAYERS_READ])
async def get_team_squad(deps: ToolDeps, args: SquadArgs) -> dict:
    """The players registered in one of your teams: position, age, squad number, and counts
    per position group."""
    squad = await teams_service.squad(
        deps.db, deps.ctx, args.team_id, include_left=args.include_left
    )
    return compact(squad)
