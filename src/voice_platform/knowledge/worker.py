"""Standalone document-processing worker (production runs this instead of processing inside
the API: set KNOWLEDGE_WORKER_IN_API=false).

  uv run python -m voice_platform.knowledge.worker
"""

from __future__ import annotations

import asyncio
import contextlib
import signal

from voice_platform.connections.live import LiveEmbedder
from voice_platform.connections.service import LiveServices
from voice_platform.infrastructure import models_registry  # noqa: F401
from voice_platform.infrastructure.database import create_engine, create_sessionmaker
from voice_platform.knowledge.processor import run_worker
from voice_platform.providers.storage.local import LocalFileStore
from voice_platform.shared.config import get_settings
from voice_platform.shared.logging import configure_logging


async def _main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_json)
    engine = create_engine(settings)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):  # not available on Windows
            loop.add_signal_handler(sig, stop.set)
    try:
        sm = create_sessionmaker(engine)
        await run_worker(
            sm,
            LocalFileStore(settings.knowledge_dir),
            LiveEmbedder(LiveServices(sm, settings), settings),
            stop,
        )
    finally:
        await engine.dispose()


if __name__ == "__main__":
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(_main())
