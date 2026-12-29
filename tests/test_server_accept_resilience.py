"""A client that resets a queued connection must not stop the server from listening."""
import asyncio
import os
import socket
import struct
import time

import uvicorn

from bdf_studio.core.platform_utils import uvicorn_loop_options


async def _next_client_is_served_after_resets() -> bytes:
    async def handle(_reader, writer):
        writer.write(b"ok")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        await asyncio.sleep(0.2)
        # Connect and reset while the loop is busy, so the connections are still queued.
        clients = [socket.create_connection(("127.0.0.1", port), timeout=2.0) for _ in range(3)]
        for client in clients:
            client.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("hh" if os.name == "nt" else "ii", 1, 0))
            client.close()
        time.sleep(0.3)
        await asyncio.sleep(0.3)

        reader, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port), 3.0)
        try:
            return await asyncio.wait_for(reader.read(), 3.0)
        finally:
            writer.close()
    finally:
        server.close()


def test_server_event_loop_keeps_accepting_after_reset_connections():
    factory = uvicorn.Config(app=None, **uvicorn_loop_options()).get_loop_factory()
    loop = factory()
    try:
        assert loop.run_until_complete(_next_client_is_served_after_resets()) == b"ok"
    finally:
        loop.close()
