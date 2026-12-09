"""Reads an uploaded file in a process of its own, with limits on time and memory.

A small file can be made to unpack into gigabytes, or to keep a parser busy for hours. Read in
the API's own process, one such upload would stop it for every business.

Run by read_document(): python -m voice_platform.knowledge.reader <content type>
The file comes in on stdin, its sections go out on stdout as JSON.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys

from voice_platform.knowledge.parsing import ParseError, Section, parse

TIME_LIMIT = 60.0  # seconds
MEMORY_LIMIT = 1024**3  # bytes (Linux; elsewhere only the time limit and parse()'s own checks)
MAX_OUTPUT = 20 * 1024**2
TOO_MUCH = "The file is too complicated to read. Try saving it as plain text or a simpler PDF."


async def read_document(
    content_type: str, data: bytes, time_limit: float = TIME_LIMIT
) -> list[Section]:
    """The file's text by section. Raises ParseError with a reason the business can read."""
    try:
        child = await asyncio.to_thread(
            subprocess.run,
            [sys.executable, "-m", "voice_platform.knowledge.reader", content_type],
            input=data,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=_bare_environment(),
            timeout=time_limit,  # then it is killed
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise ParseError(TOO_MUCH) from None
    try:
        answer = json.loads(child.stdout)
    except ValueError:  # it ran out of memory or crashed
        raise ParseError(TOO_MUCH) from None
    if "error" in answer:
        raise ParseError(answer["error"])
    return [Section(heading, text) for heading, text in answer["sections"]]


def _bare_environment() -> dict[str, str]:
    """No keys or passwords: whatever a file manages to do to the parser, they aren't there."""
    keep = ("PATH", "PYTHONPATH", "SYSTEMROOT", "TEMP", "TMP", "LANG", "VIRTUAL_ENV")
    return {k: v for k, v in os.environ.items() if k.upper() in keep} | {"PYTHONUTF8": "1"}


def _limit_memory() -> None:
    if sys.platform != "win32":
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (MEMORY_LIMIT, MEMORY_LIMIT))


def main() -> None:
    _limit_memory()
    try:
        sections = parse(sys.argv[1], sys.stdin.buffer.read())
        answer = json.dumps({"sections": [(s.heading, s.text) for s in sections]})
        if len(answer) > MAX_OUTPUT:
            raise ParseError("The document has too much text. Split it into smaller ones.")
    except ParseError as exc:
        answer = json.dumps({"error": TOO_MUCH if _out_of_memory(exc) else str(exc)})
    sys.stdout.write(answer)


def _out_of_memory(exc: BaseException) -> bool:
    return isinstance(exc.__cause__, MemoryError)


if __name__ == "__main__":
    main()
