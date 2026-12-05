"""A tiny mail catcher for rehearsals: accepts SMTP on 127.0.0.1:2525 and prints each email.

Never use it on a real server: it accepts mail from anyone who can reach it and delivers none.
"""

from __future__ import annotations

import asyncio

HOST, PORT = "127.0.0.1", 2525


async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    async def reply(line: str) -> None:
        writer.write(f"{line}\r\n".encode())
        await writer.drain()

    await reply("220 rehearsal mail catcher")
    while line := (await reader.readline()).decode(errors="replace").rstrip("\r\n"):
        verb = line.split(" ", 1)[0].upper()
        if verb in ("EHLO", "HELO"):
            await reply("250 hello")
        elif verb == "DATA":
            await reply("354 end with a line holding only a dot")
            body: list[str] = []
            while (part := (await reader.readline()).decode(errors="replace")) not in (".\r\n", ""):
                body.append(part.rstrip("\r\n"))
            print("----- email -----\n" + "\n".join(body) + "\n-----------------", flush=True)
            await reply("250 queued")
        elif verb == "QUIT":
            await reply("221 bye")
            break
        else:  # MAIL, RCPT, RSET, NOOP
            await reply("250 ok")
    writer.close()


async def main() -> None:
    server = await asyncio.start_server(handle, HOST, PORT)
    print(f"mail catcher on {HOST}:{PORT}", flush=True)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
