"""/api/v1/analytics/calls: how the agents are doing over a period.

Counts and averages are worked out in the database from the call records the worker saves
(result, duration, response times, cost). Days are the business's own days, in its time
zone. Test calls are left out unless asked for, so the numbers describe real callers.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field
from sqlalchemy import Select, and_, case, func, or_, select

from voice_platform.agents.models import Agent
from voice_platform.api.calls import costs_visible
from voice_platform.api.dependencies import AppSettings, AuthContext, SessionMaker, require
from voice_platform.calls.models import Call
from voice_platform.infrastructure.database import tenant_transaction
from voice_platform.tenancy.models import Organization
from voice_platform.tenancy.permissions import Permission

router = APIRouter(prefix="/api/v1/analytics", tags=["analytics"])

# Calls where the caller and the agent actually talked.
CONVERSATION_OUTCOMES = ("task_completed", "message_taken", "transferred", "answered")
SUCCESS_OUTCOMES = ("task_completed", "message_taken")
KNOWN_OUTCOMES = (*CONVERSATION_OUTCOMES, "no_conversation")


class CallStats(BaseModel):
    calls: int
    conversations: int = Field(description="Calls where the caller and the agent talked")
    tasks_completed: int
    messages_taken: int
    transferred: int
    answered: int = Field(description="Questions answered, nothing else needed")
    no_conversation: int
    no_result: int = Field(description="Calls with no result saved (older calls, or cut off)")
    failed: int
    success_rate: float | None = Field(
        description="Share of conversations where the agent completed the caller's task or "
        "took a message (0 to 1). None when there were no conversations."
    )
    avg_duration_seconds: float | None
    total_minutes: float
    avg_response_ms: float | None = Field(
        description="Average time from the caller stopping to the agent starting to speak"
    )
    slowest_response_ms: float | None
    cost_usd: float | None = Field(description="Only when costs are shown to this role")
    cost_per_call_usd: float | None
    calls_with_cost: int = Field(description="Calls whose cost was worked out")
    cost_complete: bool | None = Field(
        description="False when some calls have usage with no price set, or no cost saved"
    )


class DayStats(CallStats):
    day: date


class AgentStats(CallStats):
    agent_id: uuid.UUID
    agent_name: str


class CallAnalytics(BaseModel):
    since: datetime
    until: datetime
    timezone: str
    totals: CallStats
    by_day: list[DayStats] = Field(description="Every day of the period, oldest first")
    by_agent: list[AgentStats] = Field(description="Agents with calls, most calls first")


def _count(cond: Any) -> Any:
    return func.coalesce(func.sum(case((cond, 1), else_=0)), 0)


def _aggregates() -> list[Any]:
    seconds = func.extract("epoch", Call.ended_at - Call.started_at)
    return [
        func.count().label("calls"),
        _count(Call.outcome.in_(CONVERSATION_OUTCOMES)).label("conversations"),
        _count(Call.outcome == "task_completed").label("tasks_completed"),
        _count(Call.outcome == "message_taken").label("messages_taken"),
        _count(Call.outcome == "transferred").label("transferred"),
        _count(Call.outcome == "answered").label("answered"),
        _count(Call.outcome == "no_conversation").label("no_conversation"),
        _count(or_(Call.outcome.is_(None), Call.outcome.not_in(KNOWN_OUTCOMES))).label("no_result"),
        _count(Call.status == "failed").label("failed"),
        func.avg(seconds).label("avg_duration_seconds"),
        func.coalesce(func.sum(seconds), 0).label("total_seconds"),
        func.avg(Call.avg_response_ms).label("avg_response_ms"),
        func.max(Call.slowest_response_ms).label("slowest_response_ms"),
        func.sum(Call.cost_usd).label("cost_usd"),
        func.count(Call.cost_usd).label("costed_calls"),
        _count(Call.cost_complete.is_(True)).label("complete_costs"),
    ]


def _stats(row: Any, show_cost: bool) -> dict[str, Any]:
    conversations = int(row.conversations)
    success = int(row.tasks_completed) + int(row.messages_taken)
    costed = int(row.costed_calls)
    cost = float(row.cost_usd) if show_cost and row.cost_usd is not None else None
    return {
        "calls": int(row.calls),
        "conversations": conversations,
        "tasks_completed": int(row.tasks_completed),
        "messages_taken": int(row.messages_taken),
        "transferred": int(row.transferred),
        "answered": int(row.answered),
        "no_conversation": int(row.no_conversation),
        "no_result": int(row.no_result),
        "failed": int(row.failed),
        "success_rate": round(success / conversations, 4) if conversations else None,
        "avg_duration_seconds": _num(row.avg_duration_seconds, 1),
        "total_minutes": round(float(row.total_seconds) / 60, 1),
        "avg_response_ms": _num(row.avg_response_ms, 1),
        "slowest_response_ms": _num(row.slowest_response_ms, 1),
        "cost_usd": round(cost, 6) if cost is not None else (0.0 if show_cost else None),
        "cost_per_call_usd": round(cost / costed, 6) if cost is not None and costed else None,
        "calls_with_cost": costed,
        "cost_complete": (int(row.complete_costs) == int(row.calls)) if show_cost else None,
    }


def _num(v: Any, digits: int) -> float | None:
    return round(float(v), digits) if v is not None else None


def _zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


@router.get("/calls")
async def call_analytics(
    sm: SessionMaker,
    settings: AppSettings,
    ctx: AuthContext = require(Permission.ANALYTICS_READ),
    days: Annotated[
        int, Query(ge=1, le=366, description="Today and the days before it, in local time")
    ] = 30,
    agent_id: Annotated[uuid.UUID | None, Query()] = None,
    include_tests: Annotated[bool, Query(description="Count test calls too")] = False,
) -> CallAnalytics:
    show_cost = costs_visible(ctx, settings)
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        org = await s.get(Organization, ctx.organization_id)
        tz_name = org.timezone if org else "UTC"
        zone = _zone(tz_name)
        now = datetime.now(UTC)
        first_day = now.astimezone(zone).date() - timedelta(days=days - 1)
        since = datetime.combine(first_day, datetime.min.time(), tzinfo=zone).astimezone(UTC)

        where = [Call.created_at >= since, Call.created_at <= now]
        if agent_id:
            where.append(Call.agent_id == agent_id)
        if not include_tests:
            where.append(Call.direction != "test")
        cond = and_(*where)

        totals = (await s.execute(select(*_aggregates()).where(cond))).one()
        local_day = func.date(func.timezone(zone.key, Call.created_at)).label("day")
        by_day: Select[Any] = select(local_day, *_aggregates()).where(cond).group_by(local_day)
        day_rows = {r.day: r for r in (await s.execute(by_day)).all()}
        by_agent = (
            select(Call.agent_id, Agent.name, *_aggregates())
            .join(Agent, Agent.id == Call.agent_id)
            .where(cond)
            .group_by(Call.agent_id, Agent.name)
            .order_by(func.count().desc(), Agent.name)
        )
        agent_rows = (await s.execute(by_agent)).all()

    empty = _stats(_EmptyRow(), show_cost)
    return CallAnalytics(
        since=since,
        until=now,
        timezone=zone.key,
        totals=CallStats(**_stats(totals, show_cost)),
        by_day=[
            DayStats(
                day=d,
                **(_stats(day_rows[d], show_cost) if d in day_rows else empty),
            )
            for d in (first_day + timedelta(days=i) for i in range(days))
        ],
        by_agent=[
            AgentStats(agent_id=r.agent_id, agent_name=r.name, **_stats(r, show_cost))
            for r in agent_rows
        ],
    )


class _EmptyRow:
    """A day with no calls."""

    calls = conversations = tasks_completed = messages_taken = transferred = answered = 0
    no_conversation = no_result = failed = total_seconds = costed_calls = complete_costs = 0
    avg_duration_seconds = avg_response_ms = slowest_response_ms = cost_usd = None
