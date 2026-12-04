from fastapi import APIRouter

from app.api.v1 import (
    agent,
    assignments,
    auth,
    clubs,
    competitions,
    health,
    matches,
    media,
    notifications,
    organizations,
    platform,
    player_accounts,
    players,
    recruitment,
    reports,
    scouts,
    shortlists,
    teams,
)

api_router = APIRouter(prefix="/api/v1")
api_router.include_router(health.router)
api_router.include_router(auth.router)
api_router.include_router(organizations.router)
api_router.include_router(clubs.router)
api_router.include_router(platform.router)
api_router.include_router(player_accounts.me)
api_router.include_router(player_accounts.claims)
api_router.include_router(players.router)
api_router.include_router(teams.router)
api_router.include_router(scouts.router)
api_router.include_router(competitions.router)
api_router.include_router(matches.router)
api_router.include_router(notifications.router)
api_router.include_router(assignments.router)
api_router.include_router(reports.router)
api_router.include_router(recruitment.router)
api_router.include_router(shortlists.router)
api_router.include_router(media.router)
api_router.include_router(agent.router)
