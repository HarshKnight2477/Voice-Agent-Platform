from __future__ import annotations

import asyncio
import shutil
from collections import namedtuple
from pathlib import Path

import pytest

from voice_platform import operations
from voice_platform.identity.email import AccountEmail
from voice_platform.operations import problems, run_watch
from voice_platform.shared.config import Settings

Usage = namedtuple("Usage", "total used free")
HOUR = 3600.0
NOW = 1_800_000_000.0


@pytest.fixture
def disk(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    state = {"used": 40}
    monkeypatch.setattr(
        shutil, "disk_usage", lambda _: Usage(100, state["used"], 100 - state["used"])
    )
    return state


def _with_backups(settings: Settings, file: Path) -> Settings:
    return settings.model_copy(
        update={"backup_status_file": str(file), "backup_every_hours": 6, "operator_email": "o@x"}
    )


@pytest.mark.parametrize(("hours", "expected"), [(1, []), (12, []), (14, ["backups_stopped"])])
def test_late_backups(
    settings: Settings, tmp_path: Path, disk: dict[str, int], hours: int, expected: list[str]
) -> None:
    status = tmp_path / "last-success"
    status.write_text(f"{int(NOW - hours * HOUR)}\n", "ascii")
    s = _with_backups(settings, status)
    assert problems(s, running_for=100 * HOUR, now=NOW) == expected


def test_a_new_server_gets_time_for_its_first_backup(
    settings: Settings, tmp_path: Path, disk: dict[str, int]
) -> None:
    s = _with_backups(settings, tmp_path / "none-yet")
    assert problems(s, running_for=2 * HOUR) == []
    assert problems(s, running_for=14 * HOUR) == ["backups_stopped"]


async def test_tells_the_operator_once_and_again_if_it_comes_back(
    settings: Settings, tmp_path: Path, disk: dict[str, int]
) -> None:
    sent: list[AccountEmail] = []

    class Mailer:
        async def send(self, email: AccountEmail) -> None:
            sent.append(email)

    stop = asyncio.Event()
    s = settings.model_copy(update={"operator_email": "o@x", "backup_status_file": ""})
    task = asyncio.create_task(run_watch(s, Mailer(), stop, every_seconds=0.01))
    for used, expected in ((40, 0), (90, 1), (40, 1), (90, 2)):
        disk["used"] = used
        await asyncio.sleep(0.15)
        assert len(sent) == expected
    stop.set()
    await task
    assert sent[0].to == "o@x" and sent[0].kind == "disk_nearly_full"
    assert operations.REMIND_AFTER > HOUR
