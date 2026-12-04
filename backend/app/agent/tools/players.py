"""Player tools. Thin wrappers over `app.services.players`: same visibility rules, same
minor-protection redaction, same permission checks as the REST API."""

import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.agent.registry import ToolDeps
from app.agent.tools import REGISTRY
from app.permissions import catalog
from app.repositories.players import PlayerFilters
from app.schemas.common import PageParams
from app.schemas.players import Foot, Position
from app.services import players as players_service


class SearchPlayersArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(None, max_length=100, description="Part of the player's name")
    position: Position | None = Field(None, description="Exact position code, e.g. LB, CM, ST")
    group: Literal["goalkeeper", "defender", "midfielder", "forward"] | None = Field(
        None, description="Broad position group, when no exact position is meant"
    )
    nationality: str | None = Field(None, max_length=60)
    foot: Foot | None = None
    min_age: int | None = Field(None, ge=10, le=50)
    max_age: int | None = Field(None, ge=10, le=50)
    scope: Literal["mine", "network", "all"] = Field(
        "all",
        description="mine = players your organization owns or has in a squad; "
        "network = players other organizations share; all = both",
    )
    limit: int = Field(10, ge=1, le=25)


@REGISTRY.tool("search_players", permissions=[catalog.PLAYERS_READ])
async def search_players(deps: ToolDeps, args: SearchPlayersArgs) -> dict:
    """Search players visible to the user's organization by name, position, age, nationality
    or preferred foot. Returns a short summary per player; use get_player for full details."""
    page = await players_service.list_players(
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
            scope=args.scope,
        ),
        PageParams(page=1, page_size=args.limit),
    )
    return {
        "total": page.total,
        "players": [
            {
                "id": p.id,
                "name": p.full_name,
                "age": p.age,
                "position": p.primary_position,
                "nationality": p.nationality,
                "club": p.current_club.club_name if p.current_club else None,
                "owned_by_my_organization": p.is_owner,
            }
            for p in page.items
        ],
    }


class GetPlayerArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    player_id: uuid.UUID = Field(description="The player's id, as returned by search_players")


@REGISTRY.tool("get_player", permissions=[catalog.PLAYERS_READ])
async def get_player(deps: ToolDeps, args: GetPlayerArgs) -> dict:
    """Full profile of one player: age, positions, physical data, club, visibility and
    biography (hidden for minors your organization does not own)."""
    p = await players_service.get_player(deps.db, deps.ctx, args.player_id)
    return p.model_dump(
        mode="json",
        exclude={"photo_url", "photo_thumb_url", "profile_picture_url", "has_uploaded_photo"},
    )
