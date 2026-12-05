"""Rehearsal only: relay a local TCP port to another host.

The PC's development LiveKit offers media at 127.0.0.1 (its --node-ip). Inside the worker
container 127.0.0.1 is the container itself, so this listens there and passes WebRTC-over-TCP
on to the PC. Not needed with LiveKit Cloud or a real LiveKit server.

    python tcp_relay.py LISTEN_PORT TARGET_HOST TARGET_PORT
"""

from __future__ import annotations

import asyncio
import sys


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    except (ConnectionError, OSError):
        pass
    finally:
        writer.close()


async def main(listen_port: int, target_host: str, target_port: int) -> None:
    async def handle(client_r: asyncio.StreamReader, client_w: asyncio.StreamWriter) -> None:
        try:
            target_r, target_w = await asyncio.open_connection(target_host, target_port)
        except OSError as exc:
            print(f"relay: cannot reach {target_host}:{target_port}: {exc}", flush=True)
            client_w.close()
            return
        await asyncio.gather(_pipe(client_r, target_w), _pipe(target_r, client_w))

    server = await asyncio.start_server(handle, "127.0.0.1", listen_port)
    print(f"relay: 127.0.0.1:{listen_port} -> {target_host}:{target_port}", flush=True)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main(int(sys.argv[1]), sys.argv[2], int(sys.argv[3])))
