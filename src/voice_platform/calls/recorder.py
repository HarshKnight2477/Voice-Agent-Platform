"""Writes what happens on a call: transcript, timeline, tool audit, caller messages, outcome.

Used by the agent worker (data plane). Each write is a short transaction in the call's
organization context, so row-level security applies to the worker exactly as to the API.

The conversation never waits for these writes. They go into a queue, in order, and one task
saves them. While the database can't be reached the queue is kept and retried, so a short
outage loses nothing from the transcript; `close` gives it a last chance when the call ends.
The exception is `save` (a message for the business): the caller is told it was taken, so it
is written at once and a failure is reported to the agent.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from voice_platform.calls.models import (
    Call,
    CallAlert,
    CallerMessage,
    CallEvent,
    CallMessage,
    CallRecording,
    OpenCall,
    ToolExecution,
    UsageRecord,
)
from voice_platform.infrastructure.database import is_outage, tenant_transaction
from voice_platform.runtime.session import TurnResult
from voice_platform.shared.logging import get_logger
from voice_platform.tools.base import ToolContext
from voice_platform.tools.gateway import ToolExecutionRecord
from voice_platform.usage.costing import CallCost
from voice_platform.usage.models import UsageCheck

log = get_logger(__name__)

MAX_EVENT_DATA_KEYS = 20
# A failed call that isn't a fault of the platform.
NOT_A_FAULT = ("not_answered", "all_lines_busy", "outbound_not_set_up", "never_connected")
RETRY_SECONDS = (0.2, 0.5, 1.0, 2.0)  # then every 2 s until the call is closed

Write = Callable[[AsyncSession], Awaitable[None]]


class CallRecorder:
    """Also serves as the Tool Gateway's AuditSink and take_message's MessageSink."""

    def __init__(
        self, sm: async_sessionmaker[AsyncSession], organization_id: uuid.UUID, call_id: uuid.UUID
    ) -> None:
        self._sm = sm
        self._org = organization_id
        self._call = call_id
        self._msg_seq = 0
        self._event_seq = 0
        self._queue: asyncio.Queue[tuple[str, Write]] = asyncio.Queue()
        self._writer: asyncio.Task[None] | None = None

    def _tx(self) -> Any:
        return tenant_transaction(self._sm, org_id=self._org, user_id=None)

    # ---------------------------------------------------------------- the queue

    def _enqueue(self, what: str, write: Write) -> None:
        self._queue.put_nowait((what, write))
        if self._writer is None or self._writer.done():
            self._writer = asyncio.create_task(self._write_all(), name="call-recorder")

    async def _write_all(self) -> None:
        while True:
            what, write = await self._queue.get()
            try:
                await self._write(what, write)
            finally:
                self._queue.task_done()

    async def _write(self, what: str, write: Write) -> None:
        attempt = 0
        while True:
            try:
                async with self._tx() as s:
                    await write(s)
                if attempt:
                    log.info("recorder.recovered", call_id=str(self._call), what=what)
                return
            except Exception as exc:
                if attempt and isinstance(exc, IntegrityError):
                    return  # the earlier try was saved; only its confirmation was lost
                if not is_outage(exc):
                    log.error(
                        "recorder.write_failed",
                        call_id=str(self._call),
                        what=what,
                        error=type(exc).__name__,
                    )
                    return
                if attempt == 0:
                    log.warning(
                        "recorder.database_unavailable",
                        call_id=str(self._call),
                        what=what,
                        error=type(exc).__name__,
                    )
            await asyncio.sleep(RETRY_SECONDS[min(attempt, len(RETRY_SECONDS) - 1)])
            attempt += 1

    async def flush(self, limit_seconds: float = 10.0) -> bool:
        """Wait until everything so far is saved. False if it wasn't in time."""
        try:
            await asyncio.wait_for(self._queue.join(), limit_seconds)
        except TimeoutError:
            return False
        return True

    async def close(self, limit_seconds: float = 10.0) -> bool:
        """The call is over: save what is still waiting, then stop. Anything unsaved at the
        limit is lost (logged); the call itself is then closed by calls/cleanup.py."""
        saved = await self.flush(limit_seconds)
        if not saved:
            log.error("recorder.unsaved", call_id=str(self._call), waiting=self._queue.qsize() + 1)
        if self._writer is not None:
            self._writer.cancel()
            await asyncio.gather(self._writer, return_exceptions=True)
        return saved

    # ---------------------------------------------------------------- what is recorded

    def _update_call(self, what: str, **values: Any) -> None:
        async def write(s: AsyncSession) -> None:
            await s.execute(update(Call).where(Call.id == self._call).values(**values))

        self._enqueue(what, write)

    def mark_started(self) -> None:
        self._update_call("started", status="in_progress", started_at=datetime.now(UTC))

    def _event_row(self, type_: str, data: dict[str, Any], at: datetime) -> dict[str, Any]:
        self._event_seq += 1
        return {
            "organization_id": self._org,
            "call_id": self._call,
            "seq": self._event_seq,
            "type": type_[:40],
            "data": dict(list(data.items())[:MAX_EVENT_DATA_KEYS]),
            "at": at,
        }

    def _message_row(
        self, role: str, text: str, at: datetime, latency_ms: float | None = None
    ) -> dict[str, Any]:
        self._msg_seq += 1
        return {
            "organization_id": self._org,
            "call_id": self._call,
            "seq": self._msg_seq,
            "role": role,
            "text": text,
            "latency_ms": latency_ms,
            "created_at": at,
        }

    def record_turn(
        self, caller_text: str | None, result: TurnResult, *, turns: int, intent: str | None
    ) -> None:
        # Numbered and timed now, so a late write still lands in the right place.
        now = datetime.now(UTC)
        messages = []
        if caller_text:
            messages.append(self._message_row("caller", caller_text, now))
        if result.say:
            latency = round(result.metrics.total_ms, 1)
            messages.append(self._message_row("agent", result.say, now, latency))
        events = [
            self._event_row(
                str(ev.get("type", "event")), {k: v for k, v in ev.items() if k != "type"}, now
            )
            for ev in result.events
        ]
        usage = result.metrics.usage
        emergency = any(ev.get("type") == "emergency_advice" for ev in result.events)

        async def write(s: AsyncSession) -> None:
            s.add_all([CallMessage(**row) for row in messages])
            s.add_all([CallEvent(**row) for row in events])
            await s.flush()  # a repeat of a saved turn stops here, before adding its tokens
            if emergency:
                await s.execute(self._alert("emergency"))
            await s.execute(
                update(Call)
                .where(Call.id == self._call)
                .values(
                    turns=turns,
                    intent=intent,
                    input_tokens=Call.input_tokens + usage.input_tokens,
                    output_tokens=Call.output_tokens + usage.output_tokens,
                )
            )

        self._enqueue("turn", write)

    def _alert(self, kind: str) -> Any:
        """Somebody has to hear about this call (calls/alerts.py)."""
        return (
            insert(CallAlert)
            .values(call_id=self._call, kind=kind, organization_id=self._org)
            .on_conflict_do_nothing()
        )

    def event(self, type_: str, **data: Any) -> None:
        """A timeline entry outside a turn (transfer, outgoing call, recording)."""
        row = self._event_row(type_, data, datetime.now(UTC))

        async def write(s: AsyncSession) -> None:
            s.add(CallEvent(**row))
            if type_ == "transfer_failed":
                await s.execute(self._alert("transfer_failed"))

        self._enqueue("event", write)

    def recording_started(self, egress_id: str, storage_key: str) -> None:
        async def write(s: AsyncSession) -> None:
            s.add(
                CallRecording(
                    organization_id=self._org,
                    call_id=self._call,
                    egress_id=egress_id,
                    storage_key=storage_key,
                    status="recording",
                )
            )

        self._enqueue("recording_started", write)

    def recording_stopped(self) -> None:
        async def write(s: AsyncSession) -> None:
            await s.execute(
                update(CallRecording)
                .where(CallRecording.call_id == self._call, CallRecording.status == "recording")
                .values(status="processing", updated_at=datetime.now(UTC))
            )

        self._enqueue("recording_stopped", write)

    def end(self, *, status: str, end_reason: str, outcome: str | None = None) -> None:
        ended_at = datetime.now(UTC)

        async def write(s: AsyncSession) -> None:
            await s.execute(
                update(Call)
                .where(Call.id == self._call)
                .values(
                    status=status, end_reason=end_reason[:64], outcome=outcome, ended_at=ended_at
                )
            )
            # Frees the line for the business's next call.
            await s.execute(delete(OpenCall).where(OpenCall.call_id == self._call))
            if status == "failed" and not end_reason.startswith(NOT_A_FAULT):
                await s.execute(self._alert("call_failed"))

        self._enqueue("end", write)

    def save_cost(
        self,
        cost: CallCost,
        *,
        agent_id: uuid.UUID,
        agent_version_id: uuid.UUID,
        avg_response_ms: float | None,
        slowest_response_ms: float | None,
    ) -> None:
        """What the call used and cost, and how quickly the agent answered. Saving twice
        keeps the first usage rows (one per call, kind, provider and model)."""
        rows = [
            {
                "organization_id": self._org,
                "call_id": self._call,
                "agent_id": agent_id,
                "agent_version_id": agent_version_id,
                "kind": p.line.kind,
                "provider": p.line.provider[:40],
                "model": p.line.model[:120],
                "quantity": p.line.quantity,
                "cost_usd": p.cost_usd,
                "price_book_version": cost.price_book_version[:40],
            }
            for p in cost.lines
        ]

        async def write(s: AsyncSession) -> None:
            if rows:
                await s.execute(
                    insert(UsageRecord)
                    .values(rows)
                    .on_conflict_do_nothing(index_elements=["call_id", "kind", "provider", "model"])
                )
            await s.execute(
                update(Call)
                .where(Call.id == self._call)
                .values(
                    cost_usd=cost.total_usd,
                    cost_complete=cost.complete,
                    avg_response_ms=avg_response_ms,
                    slowest_response_ms=slowest_response_ms,
                )
            )
            # Is the month's allowance running out? (usage/alerts.py)
            await s.execute(
                insert(UsageCheck).values(organization_id=self._org).on_conflict_do_nothing()
            )

        self._enqueue("cost", write)

    # AuditSink
    async def record(self, record: ToolExecutionRecord) -> None:
        row = {
            "id": uuid.uuid4(),  # fixed now, so a repeated write can't add a second entry
            "organization_id": self._org,
            "call_id": self._call,
            "agent_version_id": uuid.UUID(record.agent_version_id),
            "tool": record.tool,
            "outcome": record.outcome.value,
            "arguments": record.arguments,
            "error_code": record.error_code,
            "latency_ms": record.latency_ms,
            "attempts": record.attempts,
            "idempotency_key": record.idempotency_key,
            "at": record.at,
        }

        async def write(s: AsyncSession) -> None:
            s.add(ToolExecution(**row))

        self._enqueue("tool_audit", write)

    # MessageSink
    async def save(self, ctx: ToolContext, message: dict[str, str]) -> str:
        async with self._tx() as s:
            row = CallerMessage(
                organization_id=self._org,
                call_id=self._call,
                caller_name=message["caller_name"],
                callback_number=message["callback_number"],
                message=message["message"],
                idempotency_key=message["idempotency_key"],
            )
            s.add(row)
            await s.flush()
            await s.execute(self._alert("message"))
            return str(row.id)[:8]
