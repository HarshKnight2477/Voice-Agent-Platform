"""Stand-ins for speech and the model that answer at a fixed, typical speed however many ask.

For load tests of the platform itself (scripts/load_test.py), without this PC's speech
servers and graphics card being the limit. Local development only.

  uv run python scripts/load_stand_ins.py
  sh scripts/linux_worker.sh OLLAMA_BASE_URL=http://host.docker.internal:11600 \
      LOCAL_STT_URL=http://host.docker.internal:11600/v1 \
      LOCAL_TTS_URL=http://host.docker.internal:11600/v1

Also behaves like an online service (OpenAI's API). With a number, it does only that many
requests of a kind at once and answers "429 too many requests" to the rest, like a service on
a small plan: uv run python scripts/load_stand_ins.py 3
"""

from __future__ import annotations

import asyncio
import sys
from collections import Counter
from collections.abc import Awaitable, Callable

import numpy as np
from aiohttp import web

PORT = 11600
AT_ONCE = int(sys.argv[1]) if len(sys.argv) > 1 else 10_000
STT_SECONDS, MODEL_SECONDS, TTS_SECONDS = 0.3, 0.7, 0.2
RATE = 24000
# Three seconds of a wavering tone: loud enough to count as the agent speaking.
_t = np.arange(RATE * 3) / RATE
SPEECH = (6000 * np.sin(2 * np.pi * 220 * _t) * (0.6 + 0.4 * np.sin(2 * np.pi * 3 * _t))).astype(
    np.int16
)


async def transcribe(request: web.Request) -> web.Response:
    await request.read()
    await asyncio.sleep(STT_SECONDS)
    return web.json_response({"text": "What time do you close today?"})


async def speak(request: web.Request) -> web.StreamResponse:
    await request.read()
    await asyncio.sleep(TTS_SECONDS)
    return web.Response(body=SPEECH.tobytes(), content_type="audio/pcm")


async def chat(request: web.Request) -> web.Response:
    await request.read()
    await asyncio.sleep(MODEL_SECONDS)
    return web.json_response(
        {
            "model": "stand-in",
            "message": {"role": "assistant", "content": "We close at eight this evening."},
            "done_reason": "stop",
            "prompt_eval_count": 1500,
            "eval_count": 12,
        }
    )


async def openai_chat(request: web.Request) -> web.Response:
    await request.read()
    await asyncio.sleep(MODEL_SECONDS)
    message = {"role": "assistant", "content": "We close at eight this evening."}
    return web.json_response(
        {
            "choices": [{"message": message, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 1500, "completion_tokens": 12},
        }
    )


busy: Counter[str] = Counter()
answered: Counter[str] = Counter()


@web.middleware
async def small_plan(
    request: web.Request, handler: Callable[[web.Request], Awaitable[web.StreamResponse]]
) -> web.StreamResponse:
    if busy[request.path] >= AT_ONCE:
        answered[f"{request.path} refused"] += 1
        return web.json_response({"error": {"message": "Too many requests"}}, status=429)
    busy[request.path] += 1
    answered[request.path] += 1
    try:
        return await handler(request)
    finally:
        busy[request.path] -= 1


async def counts(request: web.Request) -> web.Response:
    return web.json_response(answered)


async def warm(request: web.Request) -> web.Response:
    return web.json_response({})


def main() -> None:
    app = web.Application(client_max_size=50_000_000, middlewares=[small_plan])
    app.router.add_post("/v1/audio/transcriptions", transcribe)
    app.router.add_post("/v1/audio/speech", speak)
    app.router.add_post("/v1/chat/completions", openai_chat)
    app.router.add_get("/counts", counts)
    app.router.add_post("/api/chat", chat)
    app.router.add_post("/api/generate", warm)
    web.run_app(app, host="127.0.0.1", port=PORT, print=None)


if __name__ == "__main__":
    main()
