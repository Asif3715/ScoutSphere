"""The agent's tool set. Each module registers its tools on `REGISTRY` when imported."""

from app.agent.registry import ToolRegistry

REGISTRY = ToolRegistry()

# Registration happens on import.
from app.agent.tools import (  # noqa: E402,F401
    analysis,
    clubs,
    matches,
    people,
    players,
    recruitment,
    scouting,
)

__all__ = ["REGISTRY"]
