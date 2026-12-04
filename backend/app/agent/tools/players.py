"""Player tools. Thin wrappers over the player services: same visibility rules, same
minor-protection redaction, same permission checks as the REST API."""

from typing import Literal

from pydantic import Field

from app.agent.registry import ToolDeps
from app.agent.tools import REGISTRY
from app.agent.tools._common import UUID, Args, compact, id_field, limit_field, page
from app.permissions import catalog
from app.repositories.players import PlayerFilters
from app.schemas.players import Foot, Position
from app.services import comparison, player_records
from app.services import players as players_service


class SearchPlayersArgs(Args):
    name: str | None = Field(None, max_length=100, description="Part of the player's name")
    position: Position | None = Field(None, description="Exact position code, e.g. LB, CM, ST")
    group: Literal["goalkeeper", "defender", "midfielder", "forward"] | None = Field(
        None, description="Broad position group, when no exact position is meant"
    )
    nationality: str | None = Field(None, max_length=60)
    foot: Foot | None = None
    min_age: int | None = Field(None, ge=10, le=50, description="Inclusive")
    max_age: int | None = Field(None, ge=10, le=50, description="Inclusive (under 21 = 20)")
    club_id: UUID | None = Field(None, description="Only players currently at this club")
    team_id: UUID | None = Field(None, description="Only players in this team of yours")
    scope: Literal["mine", "network", "all"] = Field(
        "all",
        description="mine = players your organization owns or has in a squad; "
        "network = players other organizations share; all = both",
    )
    limit: int = limit_field()


@REGISTRY.tool("search_players", permissions=[catalog.PLAYERS_READ])
async def search_players(deps: ToolDeps, args: SearchPlayersArgs) -> dict:
    """Search players visible to the user's organization by name, position, age, nationality,
    foot, club or team. Returns a short summary per player; use get_player for details."""
    result = await players_service.list_players(
        deps.db,
        deps.ctx,
        PlayerFilters(
            q=args.name,
            position=args.position,
            group=args.group,
            nationality=args.nationality,
            foot=args.foot,
            min_age=args.min_age,
            max_age=args.max_age,
            club_id=args.club_id,
            team_id=args.team_id,
            scope=args.scope,
        ),
        page(args.limit),
    )
    players = [
        {
            "id": p.id,
            "name": p.full_name,
            "age": p.age,
            "position": p.primary_position,
            "nationality": p.nationality,
            "club": p.current_club.club_name if p.current_club else None,
            "owned_by_my_organization": p.is_owner,
        }
        for p in result.items
    ]
    out = {"total": result.total, "players": compact(players)}
    if result.total > len(players):
        out["note"] = f"Showing {len(players)} of {result.total}. Narrow the filters."
    return out


class PlayerIdArgs(Args):
    player_id: UUID = id_field("player")


@REGISTRY.tool("get_player", permissions=[catalog.PLAYERS_READ])
async def get_player(deps: ToolDeps, args: PlayerIdArgs) -> dict:
    """Full profile of one player: age, positions, height, weight, foot, club, visibility,
    whether open to offers, and biography (hidden for minors your organization does not own)."""
    return compact(await players_service.get_player(deps.db, deps.ctx, args.player_id))


@REGISTRY.tool("get_player_career", permissions=[catalog.PLAYERS_READ])
async def get_player_career(deps: ToolDeps, args: PlayerIdArgs) -> dict:
    """A player's career history: clubs, dates, loan or permanent, and recorded appearances,
    goals and assists per spell. These are recorded facts, not scout opinion."""
    spells = await player_records.list_career(deps.db, deps.ctx, args.player_id)
    return {"spells": compact(spells)}


class CompareArgs(Args):
    player_ids: list[UUID] = Field(min_length=2, max_length=5, description="2 to 5 player ids")
    requirement_id: UUID | None = Field(
        None, description="Optional: also check each player against this requirement"
    )


@REGISTRY.tool("compare_players", permissions=[catalog.PLAYERS_READ, catalog.RECRUITMENT_READ])
async def compare_players(deps: ToolDeps, args: CompareArgs) -> dict:
    """Compare 2 to 5 players side by side: profile, recorded career statistics, and the
    average ratings from your organization's approved scouting reports (kept separate: ratings
    are opinion, statistics are fact). With a requirement, shows which criteria each meets."""
    out = await comparison.compare_players(deps.db, deps.ctx, args.player_ids, args.requirement_id)
    return compact(out)
