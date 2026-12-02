"""/api/v1/tools: what an agent can be allowed to do, for the builder's Capabilities step."""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import select

from voice_platform.api.dependencies import AuthContext, SessionMaker, require
from voice_platform.infrastructure.database import tenant_transaction
from voice_platform.integrations.catalog import PROVIDERS
from voice_platform.integrations.models import Integration
from voice_platform.tenancy.permissions import Permission
from voice_platform.tools.catalog import PLATFORM_TOOLS

router = APIRouter(prefix="/api/v1", tags=["tools"])

# What each tool needs before it can work, in plain words.
_NEEDS = {
    "send_confirmation": "sms_or_email",
}


class ToolOut(BaseModel):
    name: str
    description: str
    scopes: list[str]
    changes_data: bool
    asks_caller_first: bool
    source: str  # platform | custom_api | mcp_server
    ready: bool  # everything it needs is connected
    needs: str | None  # what to connect if not ready


@router.get("/tools")
async def list_tools(
    sm: SessionMaker, ctx: AuthContext = require(Permission.AGENTS_READ)
) -> list[ToolOut]:
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        integrations = list(
            await s.scalars(
                select(Integration).where(
                    Integration.deleted_at.is_(None), Integration.status == "active"
                )
            )
        )
    capabilities = {
        c for i in integrations if (p := PROVIDERS.get(i.provider)) for c in p.capabilities
    }
    out = []
    for t in PLATFORM_TOOLS:
        if t.internal:
            continue
        need = _NEEDS.get(t.name)
        ready = need is None or bool({"sms", "email"} & capabilities)
        out.append(
            ToolOut(
                name=t.name,
                description=t.description,
                scopes=sorted(t.required_scopes),
                changes_data=t.side_effect.value != "none",
                asks_caller_first=t.requires_confirmation,
                source="platform",
                ready=ready,
                needs=None if ready else "Connect SMS or email under Integrations.",
            )
        )
    for i in integrations:
        if i.provider == "custom_api":
            for a in i.settings.get("actions", []):
                out.append(
                    ToolOut(
                        name=a["name"],
                        description=a.get("description", ""),
                        scopes=[],
                        changes_data=bool(a.get("changes_data")),
                        asks_caller_first=bool(a.get("changes_data")),
                        source="custom_api",
                        ready=True,
                        needs=None,
                    )
                )
        elif i.provider == "mcp_server":
            read_only = set(i.settings.get("read_only_tools", []))
            for name in i.settings.get("allowed_tools", []):
                out.append(
                    ToolOut(
                        name=name,
                        description=f"From {i.display_name}",
                        scopes=[],
                        changes_data=name not in read_only,
                        asks_caller_first=name not in read_only,
                        source="mcp_server",
                        ready=True,
                        needs=None,
                    )
                )
    return out
