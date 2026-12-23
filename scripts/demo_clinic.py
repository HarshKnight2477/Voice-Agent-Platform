"""Put the demo clinic on the platform: a business with four doctors, a calendar filled for
the coming days, a knowledge base, and a published Clinic Scheduler to call.

  uv run python scripts/demo_clinic.py you@example.com [colleague@example.com ...]
  uv run python scripts/demo_clinic.py you@example.com --fresh-diary

The accounts must exist already; each becomes an owner of the clinic and finds it in the
business menu, top left. Run it again before showing it: the sample bookings move to the
coming days and the agent is brought up to date, and bookings made on calls stay.
--fresh-diary clears those as well.
"""

from __future__ import annotations

import argparse
import asyncio
import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import delete, select, update

from voice_platform.agent_tests.models import AgentTestScenario
from voice_platform.agents import service as agents
from voice_platform.agents.models import Agent, AgentConfiguration
from voice_platform.demo import clinic
from voice_platform.identity.models import User
from voice_platform.infrastructure.database import (
    create_engine,
    create_sessionmaker,
    tenant_transaction,
)
from voice_platform.integrations import service as integrations
from voice_platform.integrations.diary import CalendarSettings
from voice_platform.integrations.models import Booking, Integration
from voice_platform.integrations.native_calendar import NativeCalendar
from voice_platform.integrations.ports import IntegrationError
from voice_platform.knowledge import service as knowledge
from voice_platform.knowledge.models import KnowledgeBase, KnowledgeDocument
from voice_platform.providers.storage.local import LocalFileStore
from voice_platform.shared.config import get_settings
from voice_platform.shared.crypto import SecretBox
from voice_platform.tenancy.models import Membership, Organization
from voice_platform.tenancy.permissions import Role

KB_NAME = "Clinic information"


async def _business(sm: Any, users: list[uuid.UUID]) -> uuid.UUID:
    async with tenant_transaction(sm, org_id=None, user_id=users[0]) as s:
        org_id = await s.scalar(
            select(Organization.id)
            .join(Membership, Membership.organization_id == Organization.id)
            .where(
                Membership.user_id == users[0],
                Organization.name == clinic.NAME,
                Organization.deleted_at.is_(None),
            )
        )
    new = org_id is None
    org_id = org_id or uuid.uuid4()
    async with tenant_transaction(sm, org_id=org_id, user_id=users[0]) as s:
        if new:
            slug = f"demo-clinic-{org_id.hex[:8]}"
            s.add(Organization(id=org_id, name=clinic.NAME, slug=slug, timezone=clinic.TIMEZONE))
            await s.flush()
        members = set(
            await s.scalars(select(Membership.user_id).where(Membership.organization_id == org_id))
        )
        for user in users:
            if user not in members:
                s.add(Membership(organization_id=org_id, user_id=user, role_key=Role.OWNER.value))
    return org_id


async def _knowledge(sm: Any, settings: Any, org: uuid.UUID, user: uuid.UUID) -> uuid.UUID:
    store = LocalFileStore(settings.knowledge_dir)
    data = clinic.KNOWLEDGE.encode()
    async with tenant_transaction(sm, org_id=org, user_id=user) as s:
        kb = await s.scalar(
            select(KnowledgeBase).where(
                KnowledgeBase.name == KB_NAME, KnowledgeBase.deleted_at.is_(None)
            )
        )
        if kb is None:
            kb = await knowledge.create_knowledge_base(
                s, org_id=org, name=KB_NAME, description="Fees, insurance, parking, what to bring"
            )
        old = list(
            await s.scalars(
                select(KnowledgeDocument).where(
                    KnowledgeDocument.knowledge_base_id == kb.id,
                    KnowledgeDocument.deleted_at.is_(None),
                )
            )
        )
        try:
            await knowledge.add_document(
                s, store, org_id=org, user_id=user, kb_id=kb.id, source_type="upload",
                title="About the clinic", data=data, filename="about-the-clinic.md",
                max_bytes=1_000_000, max_documents=50, max_total_bytes=50_000_000,
            )  # fmt: skip
        except knowledge.KnowledgeError as exc:
            if exc.code != "duplicate":
                raise
        else:
            for doc in old:  # an earlier wording of the same page
                await knowledge.delete_document(s, store, doc.id)
        return kb.id


async def _calendar(sm: Any, settings: Any, org: uuid.UUID, user: uuid.UUID, fresh: bool) -> int:
    box = SecretBox.from_settings(settings)
    wanted = clinic.calendar()
    async with tenant_transaction(sm, org_id=org, user_id=user) as s:
        row = await s.scalar(
            select(Integration).where(
                Integration.provider == "native_calendar", Integration.deleted_at.is_(None)
            )
        )
        if row is None:
            await integrations.connect(
                s, box, org_id=org, provider="native_calendar", display_name=None, secrets={},
                settings=wanted,
            )  # fmt: skip
        else:
            await integrations.update(s, box, row.id, settings=wanted, secrets=None, enabled=True)
        old = delete(Booking).where(Booking.organization_id == org)
        await s.execute(old if fresh else old.where(Booking.source == "demo"))
    calendar = NativeCalendar(sm, org, clinic.config(), CalendarSettings.from_dict(wanted))
    made = 0
    first = calendar.diary.now() + timedelta(minutes=clinic.calendar()["min_notice_minutes"])
    for request in clinic.bookings():
        if request.starts_at <= first:
            continue
        try:
            await calendar.book(request)
            made += 1
        except IntegrationError as exc:
            if exc.kind != "conflict":  # taken by a caller on an earlier demo
                raise
    async with tenant_transaction(sm, org_id=org, user_id=user) as s:
        await s.execute(
            update(Booking).where(Booking.idempotency_key.like("demo-%")).values(source="demo")
        )
    return made


async def _agent(sm: Any, org: uuid.UUID, user: uuid.UUID, kb: uuid.UUID) -> uuid.UUID:
    config = clinic.config([str(kb)])
    async with tenant_transaction(sm, org_id=org, user_id=user) as s:
        agent = await s.scalar(
            select(Agent).where(Agent.name == clinic.AGENT_NAME, Agent.status == "active")
        )
        if agent is None:
            agent, _ = await agents.create_agent(
                s, org_id=org, user_id=user, name=clinic.AGENT_NAME,
                template_key="healthcare_scheduler", business_name=clinic.NAME,
                timezone=clinic.TIMEZONE,
            )  # fmt: skip
        draft = await s.get(AgentConfiguration, agent.id)
        assert draft is not None
        changed = draft.config != config.model_dump(mode="json")
        if changed or agent.published_version_id is None:
            await agents.save_draft(
                s, agent_id=agent.id, user_id=user, config=config,
                expected_revision=draft.revision,
            )  # fmt: skip
            version = await agents.create_version(
                s, agent_id=agent.id, user_id=user, change_note="Demo clinic"
            )
            await agents.publish_version(
                s,
                agent_id=agent.id,
                version_id=version.id,
                gate=agents.SchemaPublishGate(),
                trace_id="demo-clinic",
            )
        await s.execute(delete(AgentTestScenario).where(AgentTestScenario.agent_id == agent.id))
        for raw in clinic.SCENARIOS:
            s.add(AgentTestScenario(organization_id=org, agent_id=agent.id, **raw))
            await s.flush()  # keeps their order
        return agent.id


async def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0] if __doc__ else "")
    p.add_argument("email", nargs="+")
    p.add_argument("--fresh-diary", action="store_true", help="also clear bookings from calls")
    args = p.parse_args()
    settings = get_settings()
    engine = create_engine(settings)
    sm = create_sessionmaker(engine)
    try:
        async with sm() as s:
            found = {
                u.email: u.id
                for u in await s.scalars(
                    select(User).where(User.email.in_([e.lower() for e in args.email]))
                )
            }
        missing = [e for e in args.email if e.lower() not in found]
        if missing:
            raise SystemExit(f"No account for {', '.join(missing)}. Sign up first.")
        users = [found[e.lower()] for e in args.email]
        org = await _business(sm, users)
        kb = await _knowledge(sm, settings, org, users[0])
        made = await _calendar(sm, settings, org, users[0], args.fresh_diary)
        agent = await _agent(sm, org, users[0], kb)
    finally:
        await engine.dispose()
    print(f"{clinic.NAME} is ready: {made} sample bookings in the calendar.")
    print(f"Agent: /agents/{agent}  (choose {clinic.NAME} in the business menu, top left)")


if __name__ == "__main__":
    asyncio.run(main())
