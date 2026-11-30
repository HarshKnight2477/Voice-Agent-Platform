"""Pure helpers of the LiveKit telephony adapter and the worker."""

from __future__ import annotations

import uuid

from voice_platform.providers.telephony.livekit_provider import _sip_reason


def test_sip_status_maps_to_a_reason() -> None:
    assert _sip_reason(486) == "busy" and _sip_reason(603) == "busy"
    assert _sip_reason(480) == "no_answer" and _sip_reason(408) == "no_answer"
    assert _sip_reason(503) == "failed" and _sip_reason(None) == "failed"


def test_recording_key_has_ids_only() -> None:
    from voice_platform.voice.livekit_worker import recording_key

    class L:
        organization_id = uuid.uuid4()
        call_id = uuid.uuid4()

    key = recording_key(L())  # type: ignore[arg-type]
    assert key == f"{L.organization_id.hex}/{L.call_id.hex}.ogg"
