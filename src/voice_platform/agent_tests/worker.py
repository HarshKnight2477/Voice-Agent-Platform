"""Runs queued agent test runs, one at a time, outside the request that started them.

Same queue pattern as knowledge processing: an ids-only job table claimed with SKIP LOCKED,
so several runners can share it, and a run whose runner died is picked up again after
STALE_AFTER. The run itself is read and written inside its organization's context.
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from voice_platform.agent_tests.models import AgentTestJob, AgentTestRun, AgentTestScenario
from voice_platform.agent_tests.runner import run_scenario
from voice_platform.agent_tests.scenarios import Expectations
from voice_platform.agents.config_schema import AgentConfig
from voice_platform.agents.models import Agent, AgentVersion
from voice_platform.infrastructure.database import tenant_transaction
from voice_platform.integrations.diary import CalendarSettings
from voice_platform.integrations.resolve import NATIVE_CALENDAR, active_integrations
from voice_platform.knowledge.retrieval import CallKnowledge, KnowledgeRetriever
from voice_platform.runtime.llm import LLMProvider
from voice_platform.runtime.session import SessionIdentity
from voice_platform.shared.logging import get_logger
from voice_platform.usage.spending import Spending

log = get_logger(__name__)

STALE_AFTER = timedelta(minutes=30)
MAX_ATTEMPTS = 2

_CLAIM = text(
    """
    UPDATE agent_test_jobs SET status = 'running', locked_at = now(), attempts = attempts + 1
    WHERE id = (
        SELECT id FROM agent_test_jobs
        WHERE (status = 'queued' AND run_after <= now())
           OR (status = 'running' AND locked_at < now() - make_interval(mins => :stale))
        ORDER BY run_after
        LIMIT 1
        FOR UPDATE SKIP LOCKED
    )
    RETURNING id, organization_id, run_id, attempts
    """
)


@dataclass(frozen=True)
class ClaimedJob:
    id: uuid.UUID
    organization_id: uuid.UUID
    run_id: uuid.UUID
    attempts: int


def enqueue(s: AsyncSession, run: AgentTestRun) -> None:
    s.add(AgentTestJob(organization_id=run.organization_id, run_id=run.id))


async def claim_job(sm: async_sessionmaker[AsyncSession]) -> ClaimedJob | None:
    async with sm() as s, s.begin():
        row = (await s.execute(_CLAIM, {"stale": int(STALE_AFTER.total_seconds() // 60)})).first()
    return ClaimedJob(*row) if row else None


async def _finish_job(sm: async_sessionmaker[AsyncSession], job: ClaimedJob, status: str) -> None:
    async with sm() as s, s.begin():
        await s.execute(
            update(AgentTestJob)
            .where(AgentTestJob.id == job.id)
            .values(status=status, locked_at=None)
        )


async def process_run(
    sm: async_sessionmaker[AsyncSession],
    llm: LLMProvider,
    retriever: KnowledgeRetriever | None,
    job: ClaimedJob,
    spending: Spending | None = None,
) -> str:
    """Runs every scenario of the run's agent and saves results as each one finishes.
    Returns the run's final status."""
    org = job.organization_id
    async with tenant_transaction(sm, org_id=org, user_id=None) as s:
        run = await s.get(AgentTestRun, job.run_id, with_for_update=True)
        if run is None or run.status in ("passed", "failed", "error"):
            return run.status if run else "missing"
        version = await s.get(AgentVersion, run.agent_version_id)
        agent = await s.get(Agent, run.agent_id)
        scenarios = list(
            await s.scalars(
                select(AgentTestScenario)
                .where(AgentTestScenario.agent_id == run.agent_id)
                .order_by(AgentTestScenario.created_at, AgentTestScenario.id)
            )
        )
        run.status, run.started_at, run.results = "running", datetime.now(UTC), []
        run.total, run.passed = len(scenarios), 0
        snapshot = [(sc.id, sc.name, list(sc.caller_lines), dict(sc.expect)) for sc in scenarios]
        if version is None or agent is None:
            run.status, run.error = "error", "The agent version no longer exists."
            run.finished_at = datetime.now(UTC)
            return "error"
        config = AgentConfig.model_validate(version.snapshot["config"])
        identity_base = (org, agent.id, version.id, agent.name)

    knowledge = None
    kb_ids = []
    for raw in config.knowledge_base_ids:
        try:
            kb_ids.append(uuid.UUID(raw))
        except ValueError:
            continue
    if kb_ids and retriever is not None:
        knowledge = CallKnowledge(retriever, org, kb_ids)

    native = next(
        (i for i in await active_integrations(sm, org) if i.provider == NATIVE_CALENDAR), None
    )
    calendar = CalendarSettings.from_dict(native.settings if native else None)

    results, passed, tokens = [], 0, [0, 0]
    for sc_id, name, lines, expect in snapshot:
        try:
            r = await run_scenario(
                config,
                llm,
                name=name,
                caller_lines=lines,
                expect=Expectations.model_validate(expect),
                identity=SessionIdentity(*identity_base, f"test-{job.run_id.hex[:8]}"),
                knowledge=knowledge,
                calendar=calendar,
            )
            entry = r.as_json(sc_id)
            passed += r.passed
            tokens[0] += r.input_tokens
            tokens[1] += r.output_tokens
            if spending is not None:
                await spending.add(org, "agent_tests", thought=r.usage_by_tier)
        except Exception as exc:  # one broken scenario must not stop the others
            log.error("agent_tests.scenario_crashed", run_id=str(job.run_id), error=repr(exc))
            entry = {
                "scenario_id": str(sc_id),
                "name": name,
                "passed": False,
                "outcome": None,
                "lines": [],
                "tools": [],
                "checks": [{"label": "The test ran", "passed": False, "detail": "It crashed."}],
            }
        results.append(entry)
        async with tenant_transaction(sm, org_id=org, user_id=None) as s:
            await s.execute(
                update(AgentTestRun)
                .where(AgentTestRun.id == job.run_id)
                .values(
                    results=list(results),
                    passed=passed,
                    input_tokens=tokens[0],
                    output_tokens=tokens[1],
                )
            )

    status = "passed" if passed == len(snapshot) else "failed"
    async with tenant_transaction(sm, org_id=org, user_id=None) as s:
        await s.execute(
            update(AgentTestRun)
            .where(AgentTestRun.id == job.run_id)
            .values(status=status, finished_at=datetime.now(UTC))
        )
    log.info("agent_tests.run_done", run_id=str(job.run_id), passed=passed, total=len(snapshot))
    return status


async def _mark_error(sm: async_sessionmaker[AsyncSession], job: ClaimedJob) -> None:
    async with tenant_transaction(sm, org_id=job.organization_id, user_id=None) as s:
        await s.execute(
            update(AgentTestRun)
            .where(AgentTestRun.id == job.run_id)
            .values(
                status="error",
                error="The tests couldn't be run. Try again.",
                finished_at=datetime.now(UTC),
            )
        )


async def run_once(
    sm: async_sessionmaker[AsyncSession],
    llm: LLMProvider,
    retriever: KnowledgeRetriever | None,
    spending: Spending | None = None,
) -> bool:
    """Process one run if one is waiting. Returns whether one was found."""
    job = await claim_job(sm)
    if job is None:
        return False
    try:
        await process_run(sm, llm, retriever, job, spending)
        await _finish_job(sm, job, "done")
    except Exception as exc:
        log.error("agent_tests.run_crashed", run_id=str(job.run_id), error=repr(exc))
        if job.attempts >= MAX_ATTEMPTS:
            await _mark_error(sm, job)
            await _finish_job(sm, job, "failed")
        else:
            await _finish_job(sm, job, "queued")
    return True


async def run_worker(
    sm: async_sessionmaker[AsyncSession],
    llm: LLMProvider,
    retriever: KnowledgeRetriever | None,
    stop: asyncio.Event,
    idle_seconds: float = 2.0,
    spending: Spending | None = None,
) -> None:
    log.info("agent_tests.worker_started")
    while not stop.is_set():
        try:
            found = await run_once(sm, llm, retriever, spending)
        except Exception as exc:  # database briefly unavailable, etc.
            log.error("agent_tests.worker_error", error=type(exc).__name__)
            found = False
        if not found:
            try:
                await asyncio.wait_for(stop.wait(), timeout=idle_seconds)
            except TimeoutError:
                pass
