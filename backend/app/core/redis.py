"""Shared Redis access."""

import asyncio

from redis.asyncio import Redis

from app.core.config import get_settings

_clients: dict[int, Redis] = {}


def redis_client() -> Redis:
    """One client per event loop (connections cannot be shared across loops)."""
    loop = id(asyncio.get_running_loop())
    if loop not in _clients:
        if len(_clients) > 8:  # old loops (tests) are gone; drop their clients
            _clients.clear()
        _clients[loop] = Redis.from_url(get_settings().redis_url, socket_timeout=1)
    return _clients[loop]
