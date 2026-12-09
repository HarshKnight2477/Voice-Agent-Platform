"""Authenticator-app codes against the published RFC 6238 examples."""

from __future__ import annotations

import base64
from datetime import UTC, datetime

from voice_platform.identity import two_step

# RFC 6238 appendix B, SHA-1: the key is the ASCII "12345678901234567890"; the RFC shows
# 8 digits, apps use the last 6.
RFC_KEY = base64.b32encode(b"12345678901234567890").decode().rstrip("=")
RFC = {59: "94287082", 1111111109: "07081804", 1234567890: "89005924", 2000000000: "69279037"}


def test_codes_match_the_standard() -> None:
    for seconds, eight in RFC.items():
        step = two_step.step_at(datetime.fromtimestamp(seconds, UTC))
        assert two_step.code_for(RFC_KEY, step) == eight[-6:]


def test_one_step_either_side_and_never_twice() -> None:
    key = two_step.new_key()
    assert len(key) == 32 and set(key) <= set("ABCDEFGHIJKLMNOPQRSTUVWXYZ234567")
    now = datetime(2026, 12, 9, 12, 0, 10, tzinfo=UTC)
    step = two_step.step_at(now)
    for offset in (-1, 0, 1):
        code = two_step.code_for(key, step + offset)
        assert two_step.matching_step(key, code, now, None) == step + offset
    assert two_step.matching_step(key, two_step.code_for(key, step - 2), now, None) is None
    assert two_step.matching_step(key, two_step.code_for(key, step + 2), now, None) is None
    # Used once: the same code, or an older one, doesn't work again.
    code = two_step.code_for(key, step)
    assert two_step.matching_step(key, code, now, step) is None
    assert two_step.matching_step(key, two_step.code_for(key, step - 1), now, step) is None
    assert two_step.matching_step(key, two_step.code_for(key, step + 1), now, step) == step + 1
    assert two_step.matching_step(key, "000000", now, None) in (None, step - 1, step, step + 1)


def test_setup_link_and_backup_codes() -> None:
    link = two_step.setup_link("ABC", "asha@cafe.example", "Vaani")
    assert link.startswith("otpauth://totp/Vaani%3Aasha%40cafe.example?secret=ABC&issuer=Vaani")
    codes = {two_step._new_backup_code() for _ in range(200)}
    assert len(codes) == 200
    assert all(len(c) == 11 and c[5] == "-" for c in codes)
    assert two_step._clean(" ABCDE-fghjk ") == "abcdefghjk"
