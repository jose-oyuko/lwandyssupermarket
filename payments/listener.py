"""Forwards Postgres NOTIFY messages to websocket groups (AGENTS.md 10.1, step 4).

Status changes may come from this process or another one (the sweep command), so every
change is announced through the database and this one task relays it. No Redis."""

import asyncio
import json
import logging

import psycopg
from channels.layers import get_channel_layer
from psycopg.conninfo import make_conninfo
from django.db import connections

from .consumers import group_name
from .services import NOTIFY_CHANNEL

log = logging.getLogger(__name__)


def _conninfo():
    db = connections["default"].settings_dict
    return make_conninfo(
        dbname=db["NAME"], user=db["USER"], password=db["PASSWORD"],
        host=db["HOST"] or None, port=str(db["PORT"]) if db["PORT"] else None,
    )


async def forward(payload):
    data = json.loads(payload)
    await get_channel_layer().group_send(
        group_name(data["id"]), {"type": "payment.status", "id": data["id"], "status": data["status"]}
    )


async def listen_forever():
    delay = 1
    while True:
        try:
            async with await psycopg.AsyncConnection.connect(_conninfo(), autocommit=True) as conn:
                await conn.execute(f"LISTEN {NOTIFY_CHANNEL}")
                log.info("Listening for payment changes")
                delay = 1
                async for note in conn.notifies():
                    try:
                        await forward(note.payload)
                    except Exception:
                        log.exception("Could not forward %r", note.payload)
        except asyncio.CancelledError:
            raise
        except Exception:
            # Pages keep working meanwhile: they poll while their socket has no news.
            log.exception("Payment listener lost its connection; retrying in %ss", delay)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30)


class Lifespan:
    """ASGI lifespan app: starts the listener with the server and stops it on shutdown."""

    async def __call__(self, scope, receive, send):
        task = None
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                task = asyncio.create_task(listen_forever())
                await send({"type": "lifespan.startup.complete"})
            elif message["type"] == "lifespan.shutdown":
                if task is not None:
                    task.cancel()
                await send({"type": "lifespan.shutdown.complete"})
                return
