"""Organization members and the user's own notifications."""

from pydantic import Field

from app.agent.registry import ToolDeps
from app.agent.tools import REGISTRY
from app.agent.tools._common import Args, compact, limit_field, listing, page
from app.permissions import catalog
from app.services import members as members_service
from app.services import notifications as notifications_service


@REGISTRY.tool("list_members", permissions=[catalog.MEMBERS_READ])
async def list_members(deps: ToolDeps, args: Args) -> dict:
    """Everyone in the user's organization with their role (owner, admin, recruitment
    manager, scout, coach) and membership status."""
    members = await members_service.list_members(deps.db, deps.ctx)
    return {"members": compact(members)}


class NotificationsArgs(Args):
    unread_only: bool = Field(True)
    limit: int = limit_field()


@REGISTRY.tool("list_my_notifications", permissions=[catalog.ORG_READ])
async def list_my_notifications(deps: ToolDeps, args: NotificationsArgs) -> dict:
    """The user's own recent notifications (newest first)."""
    result = await notifications_service.list_notifications(
        deps.db, deps.ctx.user_id, page(args.limit), unread_only=args.unread_only
    )
    return listing(result)
