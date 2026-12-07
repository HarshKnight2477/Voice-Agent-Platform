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
- Transfers (docs /telephony/features/transfers/cold, checked 2026-11-30): TransferSIPParticipant
  sends SIP REFER to the carrier; the carrier connects the caller to the destination and
  LiveKit leaves the call. Errors carry the carrier's SIP status.
- Outbound (docs /telephony/making-calls/outbound-calls): one outbound trunk per business
  number (caller ID) pointing at the carrier's SIP address; CreateSIPParticipant with
  wait_until_answered raises SipCallError with the carrier's status (486/603 busy or declined,
  408/480 no answer). The agent is started first with an explicit agent dispatch, and the
  worker dials, so it is listening the moment the person answers.
- Recordings (docs /transport/media/ingress-egress/egress/composite-recording and
  /transport/self-hosting/egress): an audio-only RoomComposite egress (both sides mixed)
  to an OGG file; the self-hosted egress service writes it to recording storage.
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
    CallNotAnswered,
    InboundNumberSpec,
    InboundRouting,
    OutboundTrunkSpec,
    RecordingInfo,
    TelephonyError,
    WebJoin,
)

MAX_METADATA_BYTES = 4096  # LiveKit allows far more; we only ever send ids


def http_url(ws_url: str) -> str:
    return ws_url.replace("wss://", "https://", 1).replace("ws://", "http://", 1)


class LiveKitProvider:
    name = "livekit"

    def __init__(self, settings: Settings) -> None:
        self._url = settings.livekit_url  # how this server reaches LiveKit
        self._browser_url = settings.browser_livekit_url  # how callers' browsers reach it
        self._key = settings.livekit_api_key
        self._secret = settings.livekit_api_secret.get_secret_value()
        self._agent_name = settings.livekit_agent_name
        # Where the egress service sees recording storage (a mounted volume locally).
        self._recordings_prefix = settings.recordings_egress_path.rstrip("/") + "/"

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
            server_url=self._browser_url, token=token, room=room, expires_at=datetime.now(UTC) + ttl
        )

    async def check_reachable(self) -> None:
        async with api.LiveKitAPI(http_url(self._url), self._key, self._secret) as lk:
            await lk.room.list_rooms(api.ListRoomsRequest())

    async def active_rooms(self) -> set[str]:
        async with self._api() as lk:
            found = await lk.room.list_rooms(api.ListRoomsRequest())
        return {room.name for room in found.rooms}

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

    # ------------------------------------------------------------ transfers and outbound

    async def hang_up(self, room: str) -> None:
        try:
            async with self._api() as lk:
                await lk.room.delete_room(api.DeleteRoomRequest(room=room))
        except api.TwirpError as exc:
            if exc.code != "not_found":
                raise TelephonyError(f"could not hang up: {exc.code}") from exc

    async def transfer_call(
        self, *, room: str, participant_identity: str, destination: str, ringing_seconds: int = 30
    ) -> None:
        target = destination if destination.startswith("sip:") else f"tel:{destination}"
        try:
            async with self._api() as lk:
                await lk.sip.transfer_sip_participant(
                    api.TransferSIPParticipantRequest(
                        room_name=room,
                        participant_identity=participant_identity,
                        transfer_to=target,
                        play_dialtone=False,
                        ringing_timeout=_duration(ringing_seconds),
                    )
                )
        except api.SipCallError as exc:
            raise CallNotAnswered(_sip_reason(exc.sip_status_code), exc.sip_status_code) from exc
        except api.TwirpError as exc:
            raise TelephonyError(f"transfer failed: {exc.code}") from exc

    async def provision_outbound_trunk(
        self, spec: OutboundTrunkSpec, existing_trunk_id: str | None = None
    ) -> str:
        info = api.SIPOutboundTrunkInfo(
            name=spec.name[:100],
            address=spec.address,
            numbers=[spec.e164],
            auth_username=spec.auth_username or "",
            auth_password=spec.auth_password or "",
        )
        try:
            async with self._api() as lk:
                if existing_trunk_id:
                    trunk = await lk.sip.update_outbound_trunk(existing_trunk_id, info)
                else:
                    trunk = await lk.sip.create_outbound_trunk(
                        api.CreateSIPOutboundTrunkRequest(trunk=info)
                    )
        except api.TwirpError as exc:
            raise TelephonyError(f"media server rejected the outbound route: {exc.code}") from exc
        return str(trunk.sip_trunk_id)

    async def deprovision_outbound_trunk(self, trunk_id: str) -> None:
        try:
            async with self._api() as lk:
                await lk.sip.delete_trunk(api.DeleteSIPTrunkRequest(sip_trunk_id=trunk_id))
        except api.TwirpError as exc:
            if exc.code != "not_found":
                raise TelephonyError(f"could not remove outbound route: {exc.code}") from exc

    async def dispatch_agent(self, *, room: str, dispatch_metadata: dict[str, Any]) -> None:
        metadata = json.dumps(dispatch_metadata, separators=(",", ":"))
        if len(metadata.encode()) > MAX_METADATA_BYTES:
            raise TelephonyError("dispatch metadata too large; pass ids only")
        try:
            async with self._api() as lk:
                await lk.agent_dispatch.create_dispatch(
                    api.CreateAgentDispatchRequest(
                        agent_name=self._agent_name, room=room, metadata=metadata
                    )
                )
        except api.TwirpError as exc:
            raise TelephonyError(f"could not start the agent: {exc.code}") from exc

    async def place_call(
        self,
        *,
        room: str,
        trunk_id: str,
        to: str,
        participant_identity: str,
        ringing_seconds: int = 30,
    ) -> None:
        try:
            async with self._api() as lk:
                await lk.sip.create_sip_participant(
                    api.CreateSIPParticipantRequest(
                        sip_trunk_id=trunk_id,
                        sip_call_to=to,
                        room_name=room,
                        participant_identity=participant_identity,
                        ringing_timeout=_duration(ringing_seconds),
                        wait_until_answered=True,
                    )
                )
        except api.SipCallError as exc:
            raise CallNotAnswered(_sip_reason(exc.sip_status_code), exc.sip_status_code) from exc
        except api.TwirpError as exc:
            raise CallNotAnswered("failed") from exc

    # ------------------------------------------------------------ recordings

    async def start_recording(self, *, room: str, storage_key: str) -> str:
        try:
            async with self._api() as lk:
                info = await lk.egress.start_room_composite_egress(
                    api.RoomCompositeEgressRequest(
                        room_name=room,
                        audio_only=True,
                        file_outputs=[
                            api.EncodedFileOutput(
                                file_type=api.EncodedFileType.OGG,
                                filepath=f"{self._recordings_prefix}{storage_key}",
                                disable_manifest=True,  # only the audio file
                            )
                        ],
                    )
                )
        except api.TwirpError as exc:
            raise TelephonyError(f"could not start recording: {exc.code}") from exc
        return str(info.egress_id)

    async def stop_recording(self, recording_id: str) -> None:
        try:
            async with self._api() as lk:
                await lk.egress.stop_egress(api.StopEgressRequest(egress_id=recording_id))
        except api.TwirpError as exc:
            # Already finished (e.g. the room closed first) is fine.
            if exc.code not in ("failed_precondition", "not_found"):
                raise TelephonyError(f"could not stop recording: {exc.code}") from exc

    async def recording_status(self, recording_id: str) -> RecordingInfo:
        try:
            async with self._api() as lk:
                res = await lk.egress.list_egress(api.ListEgressRequest(egress_id=recording_id))
        except api.TwirpError as exc:
            raise TelephonyError(f"could not read recording status: {exc.code}") from exc
        if not res.items:
            return RecordingInfo(status="failed", error="recording not found")
        info = res.items[0]
        s = api.EgressStatus
        if info.status in (s.EGRESS_STARTING, s.EGRESS_ACTIVE):
            return RecordingInfo(status="recording")
        if info.status == s.EGRESS_ENDING:
            return RecordingInfo(status="processing")
        if info.status == s.EGRESS_COMPLETE and info.file_results:
            f = info.file_results[0]
            return RecordingInfo(
                status="ready", duration_seconds=f.duration / 1e9, size_bytes=int(f.size)
            )
        return RecordingInfo(status="failed", error=(info.error or "recording failed")[:300])


def _sip_reason(status: int | None) -> str:
    if status in (486, 600, 603):
        return "busy"
    if status in (408, 480, 487):
        return "no_answer"
    return "failed"


def _duration(seconds: int) -> Any:
    from google.protobuf.duration_pb2 import Duration

    return Duration(seconds=seconds)
