"""LiveKit implementation of the TelephonyProvider port.

APIs used (checked against docs.livekit.io on 2026-11-26; livekit-api 1.2, the version
livekit-agents 1.9 requires):
- AccessToken().with_identity().with_grants(VideoGrants(...)).with_room_config(
      RoomConfiguration(agents=[RoomAgentDispatch(agent_name=..., metadata=...)])).with_ttl()
  Dispatch through the token happens only when the room is first created, so every test
  call gets a fresh room name.
- LiveKitAPI(url, key, secret).room.list_rooms(ListRoomsRequest()) for a reachability check.
- Phone numbers (docs.livekit.io/telephony/accepting-calls/*, checked 2026-11-30): one
  inbound trunk per number (`SIPInboundTrunkInfo(numbers=[e164], auth_username/password,
  allowed_addresses)`) and one dispatch rule bound to it (`SIPDispatchRuleCallee(randomize=True)`
  so every caller gets their own room, named after the *business* number rather than the
  caller's, with `room_config.agents` dispatching the worker). Changes use the update/replace
  APIs rather than delete-and-recreate, as the docs advise for trunks that carry calls.
Dispatch metadata carries ids only (never config or secrets); it is signed inside the token
or stored in the dispatch rule, so only this server can choose what a room runs.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

from livekit import api

from voice_platform.shared.config import Settings
from voice_platform.telephony.ports import (
    InboundNumberSpec,
    InboundRouting,
    TelephonyError,
    WebJoin,
)

MAX_METADATA_BYTES = 4096  # LiveKit allows far more; we only ever send ids


def http_url(ws_url: str) -> str:
    return ws_url.replace("wss://", "https://", 1).replace("ws://", "http://", 1)


class LiveKitProvider:
    name = "livekit"

    def __init__(self, settings: Settings) -> None:
        self._url = settings.livekit_url
        self._key = settings.livekit_api_key
        self._secret = settings.livekit_api_secret.get_secret_value()
        self._agent_name = settings.livekit_agent_name

    def issue_web_join(
        self,
        *,
        room: str,
        participant_identity: str,
        dispatch_metadata: dict[str, Any],
        ttl: timedelta,
    ) -> WebJoin:
        metadata = json.dumps(dispatch_metadata, separators=(",", ":"))
        if len(metadata.encode()) > MAX_METADATA_BYTES:
            raise ValueError("dispatch metadata too large; pass ids only")
        token = (
            api.AccessToken(self._key, self._secret)
            .with_identity(participant_identity)
            .with_ttl(ttl)
            .with_grants(
                api.VideoGrants(
                    room_join=True,
                    room=room,
                    can_publish=True,
                    can_subscribe=True,
                    can_publish_data=True,
                )
            )
            .with_room_config(
                api.RoomConfiguration(
                    agents=[api.RoomAgentDispatch(agent_name=self._agent_name, metadata=metadata)]
                )
            )
            .to_jwt()
        )
        return WebJoin(
            server_url=self._url, token=token, room=room, expires_at=datetime.now(UTC) + ttl
        )

    async def check_reachable(self) -> None:
        async with api.LiveKitAPI(http_url(self._url), self._key, self._secret) as lk:
            await lk.room.list_rooms(api.ListRoomsRequest())

    # ------------------------------------------------------------------ phone numbers

    def _api(self) -> api.LiveKitAPI:
        return api.LiveKitAPI(http_url(self._url), self._key, self._secret)

    def _trunk(self, spec: InboundNumberSpec) -> api.SIPInboundTrunkInfo:
        return api.SIPInboundTrunkInfo(
            name=spec.name[:100],
            numbers=[spec.e164],
            auth_username=spec.auth_username or "",
            auth_password=spec.auth_password or "",
            allowed_addresses=list(spec.allowed_addresses),
            # Platform-wide ceiling; the agent's own limit ends calls earlier and politely.
            max_call_duration=_duration(spec.max_call_seconds),
        )

    def _rule(self, spec: InboundNumberSpec, trunk_id: str) -> api.SIPDispatchRuleInfo:
        metadata = json.dumps(spec.dispatch_metadata, separators=(",", ":"))
        if len(metadata.encode()) > MAX_METADATA_BYTES:
            raise TelephonyError("dispatch metadata too large; pass ids only")
        return api.SIPDispatchRuleInfo(
            name=spec.name[:100],
            trunk_ids=[trunk_id],
            rule=api.SIPDispatchRule(
                dispatch_rule_callee=api.SIPDispatchRuleCallee(room_prefix="call-", randomize=True)
            ),
            room_config=api.RoomConfiguration(
                agents=[api.RoomAgentDispatch(agent_name=self._agent_name, metadata=metadata)]
            ),
        )

    async def provision_inbound_number(
        self, spec: InboundNumberSpec, existing: InboundRouting | None = None
    ) -> InboundRouting:
        if not (spec.auth_username and spec.auth_password) and not spec.allowed_addresses:
            raise TelephonyError("a carrier needs a username and password or allowed addresses")
        try:
            async with self._api() as lk:
                if existing is not None:
                    trunk = await lk.sip.update_inbound_trunk(existing.trunk_id, self._trunk(spec))
                    rule = await lk.sip.update_dispatch_rule(
                        existing.dispatch_rule_id, self._rule(spec, trunk.sip_trunk_id)
                    )
                else:
                    trunk = await lk.sip.create_inbound_trunk(
                        api.CreateSIPInboundTrunkRequest(trunk=self._trunk(spec))
                    )
                    try:
                        rule = await lk.sip.create_dispatch_rule(
                            api.CreateSIPDispatchRuleRequest(
                                dispatch_rule=self._rule(spec, trunk.sip_trunk_id)
                            )
                        )
                    except Exception:
                        # Don't leave a trunk without a rule behind.
                        await lk.sip.delete_trunk(
                            api.DeleteSIPTrunkRequest(sip_trunk_id=trunk.sip_trunk_id)
                        )
                        raise
        except api.TwirpError as exc:
            raise TelephonyError(f"media server rejected the number: {exc.code}") from exc
        return InboundRouting(
            trunk_id=trunk.sip_trunk_id, dispatch_rule_id=rule.sip_dispatch_rule_id
        )

    async def deprovision_inbound_number(self, routing: InboundRouting) -> None:
        async with self._api() as lk:
            for coro in (
                lk.sip.delete_dispatch_rule(
                    api.DeleteSIPDispatchRuleRequest(sip_dispatch_rule_id=routing.dispatch_rule_id)
                ),
                lk.sip.delete_trunk(api.DeleteSIPTrunkRequest(sip_trunk_id=routing.trunk_id)),
            ):
                try:
                    await coro
                except api.TwirpError as exc:
                    if exc.code != "not_found":
                        raise TelephonyError(f"could not remove routing: {exc.code}") from exc


def _duration(seconds: int) -> Any:
    from google.protobuf.duration_pb2 import Duration

    return Duration(seconds=seconds)
