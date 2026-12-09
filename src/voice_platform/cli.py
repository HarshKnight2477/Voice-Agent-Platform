"""Operational commands.

  uv run python -m voice_platform.cli db-setup     migrate to the latest schema, then give the
                                                   runtime role LOGIN and its password
  uv run python -m voice_platform.cli db-migrate   migrate only
  uv run python -m voice_platform.cli set-limits BUSINESS_ID [--calls-at-once N]
      [--monthly-minutes N] [--monthly-budget-usd N]
                                                   one business's limits and this month's use.
                                                   Only the limits given change; "default" goes
                                                   back to the platform's, 0 = no monthly limit

All connect with MIGRATION_DATABASE_URL (the owner role). The API never uses that URL.
"""

from __future__ import annotations

import argparse
import asyncio
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any

from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.engine.url import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from voice_platform.infrastructure.database import (
    create_sessionmaker,
    tenant_transaction,
    to_async_url,
)
from voice_platform.infrastructure.db_base import APP_DB_ROLE
from voice_platform.shared.config import Settings, get_settings
from voice_platform.tenancy.models import Organization
from voice_platform.usage.limits import Limits, MonthUsage, month_usage
from voice_platform.usage.models import OrganizationLimits

ROOT = Path(__file__).resolve().parents[2]


def _owner_url(settings: Settings) -> str:
    if settings.migration_database_url is None:
        raise SystemExit("MIGRATION_DATABASE_URL is not set")
    return to_async_url(str(settings.migration_database_url))


def migrate(settings: Settings, url: str | None = None) -> None:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.attributes["database_url"] = url or _owner_url(settings)
    command.upgrade(cfg, "head")


async def configure_app_role(settings: Settings, url: str | None = None) -> None:
    if settings.app_db_password is None:
        raise SystemExit("APP_DB_PASSWORD is not set")
    owner_url = url or _owner_url(settings)
    db_name = make_url(owner_url).database
    engine = create_async_engine(owner_url)
    try:
        async with engine.begin() as conn:
            # The password travels as a bound parameter, then format(%L) quotes it server-side.
            await conn.execute(
                text("SELECT set_config('vp.app_pw', :pw, true)"),
                {"pw": settings.app_db_password.get_secret_value()},
            )
            await conn.execute(
                text(
                    f"""
                    DO $$ BEGIN
                      EXECUTE format('ALTER ROLE {APP_DB_ROLE} LOGIN PASSWORD %L',
                                     current_setting('vp.app_pw'));
                    END $$;
                    """
                )
            )
            await conn.execute(text(f'GRANT CONNECT ON DATABASE "{db_name}" TO {APP_DB_ROLE}'))
    finally:
        await engine.dispose()


async def set_limits(
    settings: Settings,
    org_id: uuid.UUID,
    changes: dict[str, int | Decimal | None],
    url: str | None = None,
) -> tuple[str, MonthUsage]:
    """Change a business's limits (None = back to the default). Returns its name and use."""
    engine = create_async_engine(url or _owner_url(settings))
    try:
        async with tenant_transaction(
            create_sessionmaker(engine), org_id=org_id, user_id=None
        ) as s:
            org = await s.get(Organization, org_id)
            if org is None:
                raise SystemExit(f"No business with id {org_id}")
            if changes:
                await s.merge(OrganizationLimits(organization_id=org_id, **changes))
                await s.flush()
            return org.name, await month_usage(s, org_id, Limits.from_settings(settings))
    finally:
        await engine.dispose()


def _or_default(kind: type[int] | type[Decimal]) -> Any:
    return lambda raw: None if raw == "default" else kind(raw)


async def _two_step_off(settings: Settings, email: str) -> bool:
    from voice_platform.identity.two_step import switch_off_for

    engine = create_async_engine(_owner_url(settings))
    try:
        return await switch_off_for(create_sessionmaker(engine), email)
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(prog="voice_platform.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("db-setup")
    commands.add_parser("db-migrate")
    limits = commands.add_parser("set-limits")
    limits.add_argument("business_id", type=uuid.UUID)
    unset = argparse.SUPPRESS
    limits.add_argument("--calls-at-once", type=_or_default(int), default=unset)
    limits.add_argument("--monthly-minutes", type=_or_default(int), default=unset)
    limits.add_argument("--monthly-budget-usd", type=_or_default(Decimal), default=unset)
    # For somebody who lost both phone and backup codes, after proving who they are otherwise.
    off = commands.add_parser("two-step-off")
    off.add_argument("email")
    args = parser.parse_args()
    settings = get_settings()
    if args.command == "two-step-off":
        done = asyncio.run(_two_step_off(settings, args.email))
        print(
            f"{args.email}: "
            + (
                "two-step sign-in off, signed out everywhere"
                if done
                else "no such account, or two-step sign-in wasn't on"
            )
        )
        return
    if args.command == "set-limits":
        changes = {k: v for k, v in vars(args).items() if k not in ("command", "business_id")}
        name, use = asyncio.run(set_limits(settings, args.business_id, changes))
        print(
            f"{name}: {use.limits.calls_at_once} calls at once; this month "
            f"{use.minutes:.1f} of {use.limits.monthly_minutes or 'unlimited'} minutes, "
            f"${use.cost_usd:.2f} of ${use.limits.monthly_budget_usd or 'unlimited'}"
        )
        return
    migrate(settings)
    if args.command == "db-setup":
        asyncio.run(configure_app_role(settings))
    print(f"{args.command}: done")


if __name__ == "__main__":
    main()
