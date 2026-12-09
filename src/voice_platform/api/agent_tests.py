"""/api/v1/agents/{id}/tests (scripted caller scenarios) and /test-runs (running them against
a version). Runs happen in the background; the run fills in as each scenario finishes."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from voice_platform.agent_tests.models import AgentTestRun, AgentTestScenario
from voice_platform.agent_tests.scenarios import Expectations, ScenarioIn, starter_scenarios
from voice_platform.agent_tests.worker import enqueue
from voice_platform.agents import service
from voice_platform.agents.config_schema import AgentConfig
from voice_platform.agents.models import AgentConfiguration, AgentVersion
from voice_platform.api.dependencies import (
    AppSettings,
    AuthContext,
    Limiter,
    Meta,
    SessionMaker,
    rate_limit,
    require,
)
from voice_platform.api.errors import AppError
from voice_platform.audit.models import AuditLog
from voice_platform.calls.service import CallSetupError, check_allowance
from voice_platform.infrastructure.database import tenant_transaction
from voice_platform.tenancy.permissions import Permission
from voice_platform.usage.limits import Limits

router = APIRouter(prefix="/api/v1", tags=["agent tests"])

MAX_SCENARIOS = 30


class ScenarioOut(ScenarioIn):
    id: uuid.UUID
    created_at: datetime
    updated_at: datetime


class CheckOut(BaseModel):
    label: str
    passed: bool
    detail: str = ""


class LineOut(BaseModel):
    role: str
    text: str


class ToolUseOut(BaseModel):
    name: str
    outcome: str


class ScenarioResultOut(BaseModel):
    scenario_id: uuid.UUID | None
    name: str
    passed: bool
    outcome: str | None
    lines: list[LineOut]
    tools: list[ToolUseOut]
    checks: list[CheckOut]


class TestRunOut(BaseModel):
    id: uuid.UUID
    agent_version_id: uuid.UUID
    version_number: int
    status: str = Field(description="queued, running, passed, failed or error")
    total: int
    passed: int
    error: str | None
    input_tokens: int
    output_tokens: int
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class TestRunDetail(TestRunOut):
    results: list[ScenarioResultOut]


class TestRunCreate(BaseModel):
    version_id: uuid.UUID | None = Field(
        default=None, description="Version to test. Defaults to the newest version."
    )


class StartersOut(BaseModel):
    added: list[ScenarioOut]


def _scenario_out(sc: AgentTestScenario) -> ScenarioOut:
    return ScenarioOut(
        id=sc.id,
        name=sc.name,
        caller_lines=sc.caller_lines,
        expect=Expectations.model_validate(sc.expect),
        created_at=sc.created_at,
        updated_at=sc.updated_at,
    )


def _run_out(run: AgentTestRun, number: int) -> dict[str, Any]:
    return {
        "id": run.id,
        "agent_version_id": run.agent_version_id,
        "version_number": number,
        "status": run.status,
        "total": run.total,
        "passed": run.passed,
        "error": run.error,
        "input_tokens": run.input_tokens,
        "output_tokens": run.output_tokens,
        "created_at": run.created_at,
        "started_at": run.started_at,
        "finished_at": run.finished_at,
    }


async def _agent(s: AsyncSession, agent_id: uuid.UUID) -> None:
    try:
        await service.get_agent(s, agent_id)
    except service.AgentError as exc:
        raise AppError(exc.status, exc.code, exc.message) from None


async def _scenario(
    s: AsyncSession, agent_id: uuid.UUID, scenario_id: uuid.UUID
) -> AgentTestScenario:
    sc = await s.get(AgentTestScenario, scenario_id)
    if sc is None or sc.agent_id != agent_id:
        raise AppError(404, "not_found", "Test not found.")
    return sc


async def _count(s: AsyncSession, agent_id: uuid.UUID) -> int:
    return int(
        await s.scalar(
            select(func.count())
            .select_from(AgentTestScenario)
            .where(AgentTestScenario.agent_id == agent_id)
        )
        or 0
    )


@router.get("/agents/{agent_id}/tests")
async def list_scenarios(
    agent_id: uuid.UUID, sm: SessionMaker, ctx: AuthContext = require(Permission.AGENTS_READ)
) -> list[ScenarioOut]:
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        await _agent(s, agent_id)
        rows = await s.scalars(
            select(AgentTestScenario)
            .where(AgentTestScenario.agent_id == agent_id)
            .order_by(AgentTestScenario.created_at, AgentTestScenario.id)
        )
        return [_scenario_out(r) for r in rows]


@router.post("/agents/{agent_id}/tests", status_code=status.HTTP_201_CREATED)
async def create_scenario(
    agent_id: uuid.UUID,
    body: ScenarioIn,
    sm: SessionMaker,
    ctx: AuthContext = require(Permission.AGENTS_WRITE),
) -> ScenarioOut:
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        await _agent(s, agent_id)
        if await _count(s, agent_id) >= MAX_SCENARIOS:
            raise AppError(409, "too_many_tests", f"An agent can have {MAX_SCENARIOS} tests.")
        sc = AgentTestScenario(
            organization_id=ctx.organization_id,
            agent_id=agent_id,
            name=body.name,
            caller_lines=body.caller_lines,
            expect=body.expect.model_dump(mode="json"),
        )
        s.add(sc)
        await s.flush()
        await s.refresh(sc)
        return _scenario_out(sc)


@router.put("/agents/{agent_id}/tests/{scenario_id}")
async def update_scenario(
    agent_id: uuid.UUID,
    scenario_id: uuid.UUID,
    body: ScenarioIn,
    sm: SessionMaker,
    ctx: AuthContext = require(Permission.AGENTS_WRITE),
) -> ScenarioOut:
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        sc = await _scenario(s, agent_id, scenario_id)
        sc.name = body.name
        sc.caller_lines = body.caller_lines
        sc.expect = body.expect.model_dump(mode="json")
        await s.flush()
        await s.refresh(sc)
        return _scenario_out(sc)


@router.delete("/agents/{agent_id}/tests/{scenario_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_scenario(
    agent_id: uuid.UUID,
    scenario_id: uuid.UUID,
    sm: SessionMaker,
    ctx: AuthContext = require(Permission.AGENTS_WRITE),
) -> Response:
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        await s.delete(await _scenario(s, agent_id, scenario_id))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/agents/{agent_id}/tests/starters", status_code=status.HTTP_201_CREATED)
async def add_starter_scenarios(
    agent_id: uuid.UUID, sm: SessionMaker, ctx: AuthContext = require(Permission.AGENTS_WRITE)
) -> StartersOut:
    """Tests made from the agent's current setup: one per step-by-step flow, a question it
    should just answer, and (when transfers are set up) a caller asking for a person.
    Tests with the same name are not added twice."""
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        await _agent(s, agent_id)
        draft = await s.get(AgentConfiguration, agent_id)
        if draft is None:
            raise AppError(404, "not_found", "Agent not found.")
        config = AgentConfig.model_validate(draft.config)
        existing = set(
            await s.scalars(
                select(AgentTestScenario.name).where(AgentTestScenario.agent_id == agent_id)
            )
        )
        room = MAX_SCENARIOS - len(existing)
        added = []
        for starter in [x for x in starter_scenarios(config) if x.name not in existing][:room]:
            sc = AgentTestScenario(
                organization_id=ctx.organization_id,
                agent_id=agent_id,
                name=starter.name,
                caller_lines=starter.caller_lines,
                expect=starter.expect.model_dump(mode="json"),
            )
            s.add(sc)
            added.append(sc)
        await s.flush()
        for sc in added:
            await s.refresh(sc)
        return StartersOut(added=[_scenario_out(sc) for sc in added])


@router.post("/agents/{agent_id}/test-runs", status_code=status.HTTP_202_ACCEPTED)
async def start_test_run(
    agent_id: uuid.UUID,
    body: TestRunCreate,
    sm: SessionMaker,
    meta: Meta,
    settings: AppSettings,
    limiter: Limiter,
    ctx: AuthContext = require(Permission.AGENTS_WRITE),
) -> TestRunOut:
    await rate_limit(limiter, f"test_runs:{ctx.organization_id}", limit=30, window_seconds=3600)
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        try:
            await check_allowance(s, ctx.organization_id, Limits.from_settings(settings))
        except CallSetupError as exc:
            raise AppError(exc.status, exc.code, exc.message) from None
        try:
            await service.get_agent(s, agent_id, lock=True)  # one start at a time per agent
        except service.AgentError as exc:
            raise AppError(exc.status, exc.code, exc.message) from None
        if await _count(s, agent_id) == 0:
            raise AppError(409, "no_tests", "Add a test first.")
        busy = await s.scalar(
            select(AgentTestRun.id).where(
                AgentTestRun.agent_id == agent_id,
                AgentTestRun.status.in_(("queued", "running")),
            )
        )
        if busy:
            raise AppError(409, "run_in_progress", "These tests are already running.")
        stmt = select(AgentVersion).where(AgentVersion.agent_id == agent_id)
        version = await s.scalar(
            stmt.where(AgentVersion.id == body.version_id)
            if body.version_id
            else stmt.order_by(AgentVersion.number.desc()).limit(1)
        )
        if version is None:
            raise AppError(409, "no_version", "Save a version of this agent before testing it.")
        run = AgentTestRun(
            organization_id=ctx.organization_id,
            agent_id=agent_id,
            agent_version_id=version.id,
            created_by_user_id=ctx.user_id,
        )
        s.add(run)
        await s.flush()
        enqueue(s, run)
        s.add(
            AuditLog(
                organization_id=ctx.organization_id,
                actor_user_id=ctx.user_id,
                action="agent.tests_started",
                target_type="agent",
                target_id=str(agent_id),
                ip_address=meta.ip,
                request_id=meta.request_id,
                details={"agent_version": version.number, "run_id": str(run.id)},
            )
        )
        await s.flush()
        await s.refresh(run)
        return TestRunOut(**_run_out(run, version.number))


@router.get("/agents/{agent_id}/test-runs")
async def list_test_runs(
    agent_id: uuid.UUID, sm: SessionMaker, ctx: AuthContext = require(Permission.AGENTS_READ)
) -> list[TestRunOut]:
    """The 20 newest runs, newest first."""
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        await _agent(s, agent_id)
        rows = (
            await s.execute(
                select(AgentTestRun, AgentVersion.number)
                .join(AgentVersion, AgentVersion.id == AgentTestRun.agent_version_id)
                .where(AgentTestRun.agent_id == agent_id)
                .order_by(AgentTestRun.created_at.desc())
                .limit(20)
            )
        ).all()
        return [TestRunOut(**_run_out(run, number)) for run, number in rows]


@router.get("/agents/{agent_id}/test-runs/{run_id}")
async def get_test_run(
    agent_id: uuid.UUID,
    run_id: uuid.UUID,
    sm: SessionMaker,
    ctx: AuthContext = require(Permission.AGENTS_READ),
) -> TestRunDetail:
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        row = (
            await s.execute(
                select(AgentTestRun, AgentVersion.number)
                .join(AgentVersion, AgentVersion.id == AgentTestRun.agent_version_id)
                .where(AgentTestRun.id == run_id, AgentTestRun.agent_id == agent_id)
            )
        ).first()
        if row is None:
            raise AppError(404, "not_found", "Test run not found.")
        run, number = row
        return TestRunDetail(
            **_run_out(run, number),
            results=[ScenarioResultOut.model_validate(r) for r in run.results],
        )
