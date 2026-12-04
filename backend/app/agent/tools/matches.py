"""Competition and match tools."""

from datetime import date
from typing import Literal

from pydantic import Field

from app.agent.registry import ToolDeps
from app.agent.tools import REGISTRY
from app.agent.tools._common import UUID, Args, compact, id_field, limit_field, listing, page
from app.permissions import catalog
from app.schemas.matches import MatchFilters
from app.services import competitions as competitions_service
from app.services import matches as matches_service


class SearchCompetitionsArgs(Args):
    name: str | None = Field(None, max_length=100)
    country: str | None = Field(None, max_length=60)
    limit: int = limit_field()


@REGISTRY.tool("search_competitions", permissions=[catalog.MATCHES_READ])
async def search_competitions(deps: ToolDeps, args: SearchCompetitionsArgs) -> dict:
    """Find competitions (leagues, cups, youth leagues) by name or country."""
    result = await competitions_service.list_competitions(
        deps.db, deps.ctx, page(args.limit), q=args.name, country=args.country
    )
    return listing(result)


class CompetitionIdArgs(Args):
    competition_id: UUID = id_field("competition")


@REGISTRY.tool("get_competition", permissions=[catalog.MATCHES_READ])
async def get_competition(deps: ToolDeps, args: CompetitionIdArgs) -> dict:
    """One competition with its seasons."""
    return compact(
        await competitions_service.get_competition(deps.db, deps.ctx, args.competition_id)
    )


class SearchMatchesArgs(Args):
    competition_id: UUID | None = None
    season_id: UUID | None = None
    club_id: UUID | None = Field(None, description="Matches this club played (home or away)")
    status: Literal["scheduled", "live", "finished", "postponed", "cancelled"] | None = None
    date_from: date | None = Field(None, description="YYYY-MM-DD, inclusive")
    date_to: date | None = Field(None, description="YYYY-MM-DD, inclusive")
    order: Literal["latest_first", "earliest_first"] = "latest_first"
    limit: int = limit_field()


@REGISTRY.tool("search_matches", permissions=[catalog.MATCHES_READ])
async def search_matches(deps: ToolDeps, args: SearchMatchesArgs) -> dict:
    """Find matches by competition, season, club, status or date range. For upcoming
    fixtures use status=scheduled, date_from=today and order=earliest_first."""
    result = await matches_service.list_matches(
        deps.db,
        deps.ctx,
        MatchFilters(
            competition_id=args.competition_id,
            season_id=args.season_id,
            club_id=args.club_id,
            status=args.status,
            date_from=args.date_from,
            date_to=args.date_to,
            sort="kickoff_asc" if args.order == "earliest_first" else "kickoff_desc",
        ),
        page(args.limit),
    )
    return listing(result)


class MatchIdArgs(Args):
    match_id: UUID = id_field("match")


@REGISTRY.tool("get_match", permissions=[catalog.MATCHES_READ])
async def get_match(deps: ToolDeps, args: MatchIdArgs) -> dict:
    """One match: teams, kick-off, venue, score, events (goals, cards) and team statistics."""
    return compact(await matches_service.get_match(deps.db, deps.ctx, args.match_id))
