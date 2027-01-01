"""Control-plane API application factory.

Run locally:  uv run uvicorn voice_platform.api.main:create_app --factory --reload
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from starlette.middleware.cors import CORSMiddleware

from voice_platform import __version__
from voice_platform.agent_tests.worker import run_worker as run_tests_worker
from voice_platform.api import (
    agent_tests,
    agents,
    analytics,
    auth,
    bookings,
    caller_messages,
    calls,
    health,
    integrations,
    knowledge,
    members,
    organizations,
    platform,
    telephony,
    tools,
    two_step,
    usage,
    voices,
)
from voice_platform.api.dependencies import CSRF_HEADER, SESSION_COOKIE
from voice_platform.api.errors import install_error_handlers
from voice_platform.calls.alerts import CallAlerts, run_call_alerts
from voice_platform.calls.cleanup import run_cleanup
from voice_platform.calls.retention import run_retention
from voice_platform.connections.live import LiveEmbedder, LiveLLM, LiveRetriever
from voice_platform.connections.service import LiveServices
from voice_platform.identity.email import build_email_sender
from voice_platform.infrastructure.database import create_engine, create_sessionmaker
from voice_platform.infrastructure.health import LiveDependencyChecker
from voice_platform.infrastructure.redis import create_redis
from voice_platform.knowledge.processor import run_worker
from voice_platform.operations import run_watch
from voice_platform.providers.storage.local import LocalFileStore
from voice_platform.providers.telephony.livekit_provider import LiveKitProvider
from voice_platform.shared.config import Environment, Settings, get_settings
from voice_platform.shared.http_security import (
    BodyLimitMiddleware,
    RateLimitMiddleware,
    SecurityHeadersMiddleware,
    WebsiteOnlyMiddleware,
)
from voice_platform.shared.logging import configure_logging, get_logger
from voice_platform.shared.rate_limit import RedisRateLimiter
from voice_platform.shared.request_context import REQUEST_ID_HEADER, RequestContextMiddleware
from voice_platform.usage.alerts import run_usage_alerts
from voice_platform.usage.limits import Limits
from voice_platform.usage.spending import Spending

log = get_logger(__name__)


def build_routes(app: FastAPI) -> None:
    """Routers and error handlers, shared by the real app and the test app."""
    install_error_handlers(app)
    app.include_router(health.router)
    app.include_router(auth.router)
    app.include_router(two_step.router)
    app.include_router(organizations.router)
    app.include_router(members.router)
    app.include_router(agents.router)
    app.include_router(agent_tests.router)
    app.include_router(calls.router)
    app.include_router(caller_messages.router)
    app.include_router(analytics.router)
    app.include_router(telephony.router)
    app.include_router(knowledge.router)
    app.include_router(voices.router)
    app.include_router(integrations.router)
    app.include_router(bookings.router)
    app.include_router(tools.router)
    app.include_router(usage.router)
    app.include_router(platform.router)


def install_middleware(app: FastAPI, settings: Settings) -> None:
    """In effect: request id -> security headers -> CORS -> rate limit -> size limit."""
    app.add_middleware(
        BodyLimitMiddleware,
        max_bytes=2 * 1024**2,
        max_upload_bytes=(settings.knowledge_max_upload_mb + 1) * 1024**2,
    )
    app.add_middleware(
        RateLimitMiddleware,
        per_minute=settings.api_rate_limit_per_minute,
        cookie_name=SESSION_COOKIE,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.allowed_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE"],
        allow_headers=["content-type", CSRF_HEADER, REQUEST_ID_HEADER],
        expose_headers=[REQUEST_ID_HEADER, "retry-after"],
        max_age=600,
    )
    app.add_middleware(
        SecurityHeadersMiddleware,
        hsts=settings.app_env in (Environment.STAGING, Environment.PRODUCTION),
    )
    app.add_middleware(RequestContextMiddleware)
    if settings.web_proxy_secret:  # outermost: nothing else runs for anybody but the website
        app.add_middleware(
            WebsiteOnlyMiddleware, secret=settings.web_proxy_secret.get_secret_value()
        )


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level, settings.log_json)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = create_engine(settings)
        redis = create_redis(settings)
        app.state.sessionmaker = create_sessionmaker(engine)
        app.state.dependency_checker = LiveDependencyChecker(engine, redis)
        app.state.rate_limiter = RedisRateLimiter(redis)
        app.state.email_sender = build_email_sender(settings)
        app.state.telephony = LiveKitProvider(settings)
        app.state.knowledge_store = LocalFileStore(settings.knowledge_dir)
        services = app.state.services = LiveServices(app.state.sessionmaker, settings)
        app.state.knowledge_retriever = LiveRetriever(app.state.sessionmaker, services, settings)
        app.state.llm_provider = LiveLLM(services, settings)
        app.state.spending = Spending(app.state.sessionmaker, services, settings)
        stop = asyncio.Event()
        worker = (
            asyncio.create_task(
                run_worker(
                    app.state.sessionmaker,
                    app.state.knowledge_store,
                    LiveEmbedder(services, settings),
                    stop,
                )
            )
            if settings.knowledge_worker_in_api
            else None
        )
        tests_worker = (
            asyncio.create_task(
                run_tests_worker(
                    app.state.sessionmaker,
                    app.state.llm_provider,
                    app.state.knowledge_retriever,
                    stop,
                    spending=app.state.spending,
                )
            )
            if settings.agent_tests_worker_in_api
            else None
        )
        cleanup = asyncio.create_task(
            run_cleanup(app.state.sessionmaker, app.state.telephony, stop)
        )
        alerts = asyncio.create_task(
            run_usage_alerts(
                app.state.sessionmaker,
                app.state.email_sender,
                Limits.from_settings(settings),
                settings.public_app_url.rstrip("/"),
                stop,
            )
        )
        call_alerts = asyncio.create_task(
            run_call_alerts(
                CallAlerts(
                    app.state.sessionmaker,
                    app.state.email_sender,
                    settings.public_app_url,
                    settings.operator_email,
                ),
                stop,
            )
        )
        retention = asyncio.create_task(
            run_retention(app.state.sessionmaker, settings.recordings_dir, stop)
        )
        watch = (
            asyncio.create_task(
                run_watch(settings, app.state.email_sender, stop, app.state.sessionmaker)
            )
            if settings.operator_email
            else None
        )
        log.info("app.started", env=settings.app_env.value, version=__version__)
        try:
            yield
        finally:
            stop.set()
            for task in (worker, tests_worker, cleanup, alerts, call_alerts, retention, watch):
                if task is not None:
                    await task
            await redis.aclose()
            await engine.dispose()
            log.info("app.stopped")

    app = FastAPI(
        title="Voice Agent Platform API",
        version=__version__,
        lifespan=lifespan,
        # Interactive docs only outside production.
        docs_url=None if settings.is_production else "/docs",
        redoc_url=None,
        openapi_url=None if settings.is_production else "/openapi.json",
    )
    install_middleware(app, settings)
    build_routes(app)
    return app
