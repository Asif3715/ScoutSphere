"""The agent's tool set. Each module registers its tools on `REGISTRY` when imported."""

from app.agent.registry import ToolRegistry

REGISTRY = ToolRegistry()

from app.agent.tools import players  # noqa: E402,F401  (registers on import)

__all__ = ["REGISTRY"]
