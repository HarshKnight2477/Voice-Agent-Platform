"""Restore drill: run the hosted setup on this PC, fill it, back it up, destroy it, and bring it
back on a "new server" from only the repository, the backup file and the passphrase.

  docker build -t voice-platform-app:drill . && docker build -t voice-platform-web:drill web
  uv run python scripts/restore_drill.py           # --keep leaves server 2 running

Everything it makes and destroys is its own: the folder .e2e/drill and the Docker projects
voice-drill-1 and voice-drill-2. Needs ports 80, 443 and 2525 free, and the development
LiveKit and Ollama running (the root compose.yaml). Follows docs/disaster-recovery.md.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
DRILL = ROOT / ".e2e" / "drill"
OFFSITE = DRILL / "offsite"
EMAIL, PASSWORD = "drill-owner@example.com", "a-long-e2e-password-1"
SIP_PASSWORD = "drill-sip-password"
MENU = "Saturday hours are 10 am to 4 pm. The paneer thali costs 240 rupees."

FILL = """
import asyncio, pathlib, sys, uuid
from sqlalchemy import insert, text
import voice_platform.api.main  # every table
from voice_platform.calls.models import Call
from voice_platform.calls.recorder import CallRecorder
from voice_platform.infrastructure.database import create_engine, create_sessionmaker
from voice_platform.infrastructure.database import tenant_transaction
from voice_platform.shared.config import get_settings

async def main(org, agent, version):
    sm = create_sessionmaker(create_engine(get_settings()))
    for n in range(40):
        call = uuid.uuid4()
        async with tenant_transaction(sm, org_id=org, user_id=None) as s:
            await s.execute(insert(Call).values(
                id=call, organization_id=org, agent_id=agent, agent_version_id=version,
                channel="web", direction="test", status="created", room_name=f"drill-{n}"))
        r = CallRecorder(sm, org, call)
        r.mark_started()
        r.event("greeting", number=n)
        key = f"{org}/{call}.ogg"
        r.recording_started(f"EG_drill_{n}", key)
        r.recording_stopped()
        r.end(status="completed", end_reason="caller_hung_up")
        assert await r.close()
        async with tenant_transaction(sm, org_id=org, user_id=None) as s:
            done = await s.execute(text(
                "UPDATE call_recordings SET status = 'ready' WHERE call_id = :c"), {"c": call})
            assert done.rowcount == 1
            await s.execute(text(
                "INSERT INTO call_messages (organization_id, call_id, seq, role, text) VALUES"
                " (:o, :c, 1, 'caller', 'Do you deliver to Pilani?')"), {"o": org, "c": call})
        path = pathlib.Path(get_settings().recordings_dir) / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(uuid.uuid4().bytes * 20000)

asyncio.run(main(*map(uuid.UUID, sys.argv[1:])))
"""

READ_SECRET = """
import asyncio
from sqlalchemy import text
from voice_platform.infrastructure.database import to_async_url
from voice_platform.shared.config import get_settings
from voice_platform.shared.crypto import SecretBox
from sqlalchemy.ext.asyncio import create_async_engine

async def main():
    s = get_settings()
    async with create_async_engine(to_async_url(str(s.migration_database_url))).connect() as c:
        stored = await c.scalar(text("SELECT auth_password_encrypted FROM carriers"))
    print(SecretBox([s.credentials_master_key.get_secret_value()]).decrypt(stored))

asyncio.run(main())
"""

# One line per table: how many rows, and a checksum of everything in them.
TABLES = """
SELECT format('SELECT %L, count(*), md5(coalesce(string_agg(t::text, chr(10) ORDER BY t::text),'
  || ' '''')) FROM public.%I t', tablename, tablename)
FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename \\gexec
"""
# What protects one business from another has to come back too.
PROTECTION = """
SELECT relname, relrowsecurity, relforcerowsecurity, relacl FROM pg_class
WHERE relnamespace = 'public'::regnamespace AND relkind IN ('r','S','v') ORDER BY 1;
SELECT tablename, policyname, roles, cmd, qual, with_check FROM pg_policies ORDER BY 1, 2;
SELECT tgrelid::regclass, tgname FROM pg_trigger WHERE NOT tgisinternal ORDER BY 1::text, 2;
SELECT proname, prosecdef, proacl FROM pg_proc WHERE pronamespace = 'public'::regnamespace
  AND proname !~ '(vector|halfvec|sparsevec|ivfflat|hnsw)' ORDER BY 1;
"""

results: list[bool] = []


def check(what: str, ok: bool, detail: str = "") -> None:
    results.append(ok)
    print(f"{'PASS' if ok else 'FAIL'}  {what}{f': {detail}' if detail else ''}", flush=True)


class Server:
    def __init__(self, number: int) -> None:
        self.project = f"voice-drill-{number}"
        self.dir = DRILL / f"server{number}"
        self.deploy = self.dir / "deploy"

    def install(self) -> None:
        """What "git clone" gives a new server, without anybody's .env or backups."""
        skip = shutil.ignore_patterns(".env", "backups")
        shutil.copytree(ROOT / "deploy", self.deploy, ignore=skip)
        shutil.copytree(ROOT / "infra", self.dir / "infra")
        (self.deploy / "backups").mkdir()

    def compose(
        self, *args: str, ok: bool = True, stdin: str | None = None, **env: str
    ) -> subprocess.CompletedProcess[str]:
        files = ("compose.yaml", "rehearsal/compose.rehearsal.yaml")
        command = ["docker", "compose", "-p", self.project]
        command += [x for f in files for x in ("-f", str(self.deploy / f))]
        done = subprocess.run(  # noqa: S603
            [*command, *args],
            input=stdin,
            capture_output=True,
            encoding="utf-8",
            env={**os.environ, **env},
            cwd=self.deploy,
        )
        if ok and done.returncode:
            raise SystemExit(f"{' '.join(args)} failed:\n{done.stdout}\n{done.stderr}")
        return done

    def sql(self, query: str) -> str:
        command = ("exec", "-T", "postgres", "psql", "-XAtq", "-U", "voice", "-d", "voice_platform")
        return self.compose(*command, stdin=query).stdout

    def python(self, code: str, *args: str, owner: bool = False) -> str:
        """In the API's container, or as the database's owner, which the API can't be."""
        where = ("run", "--rm", "-T", "--no-deps", "migrate") if owner else ("exec", "-T", "api")
        return self.compose(*where, "python", "-", *args, stdin=code).stdout.strip()

    def contents(self) -> dict[str, str]:
        files = "cd /files && find . -type f -exec sha256sum {} + | sort -k2"
        owners = "cd /files && find . -mindepth 1 -printf '%p %U %m\\n' | sort"
        shell = ("run", "--rm", "-T", "--no-deps", "--entrypoint", "sh", "backup", "-c")
        return {
            "every row of every table": self.sql(TABLES),
            "row-level security, rights, triggers": self.sql(PROTECTION),
            "uploaded files and recordings": self.compose(*shell, files).stdout,
            "who may read those files": self.compose(*shell, owners).stdout,
        }

    def wait_until_up(self) -> None:
        with httpx.Client(verify=False) as c:  # noqa: S501  (Caddy's own certificate, localhost)
            for _ in range(120):
                try:
                    if all(
                        c.get(f"https://localhost{p}").status_code == 200
                        for p in ("/healthz", "/healthz/calls", "/sign-in")
                    ):
                        return
                except httpx.HTTPError:
                    pass
                time.sleep(1)
        raise SystemExit("the site did not come up")

    def destroy(self) -> None:
        if (self.deploy / ".env").exists():
            self.compose("down", "--volumes", "--timeout", "5")


def write_env(target: Path) -> None:
    spec = importlib.util.spec_from_file_location("make_env", ROOT / "deploy/rehearsal/make_env.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.TARGET = target
    module.main()
    with target.open("a", encoding="utf-8") as f:
        f.write("APP_IMAGE=voice-platform-app:drill\nWEB_IMAGE=voice-platform-web:drill\n")


def emailed_token() -> str:
    """From the link in the newest account email."""
    for _ in range(30):
        mail = (DRILL / "mail.log").read_text("utf-8")
        mail = mail.replace("=\n", "").replace("=3D", "=")  # quoted-printable
        found = re.findall(r"verify-email\?token=([\w-]+)", mail)
        if found:
            return str(found[-1])
        time.sleep(1)
    raise SystemExit("no email came")


def fill(server: Server) -> None:
    with httpx.Client(base_url="https://localhost/api/v1", verify=False, timeout=60) as c:  # noqa: S501

        def post(path: str, **kw: Any) -> Any:
            r = c.post(path, **kw)
            assert r.is_success, f"{path}: {r.status_code} {r.text}"
            return r.json()

        names = {"full_name": "Drill Owner", "organization_name": "Drill Dhaba"}
        me = post("/auth/signup", json={"email": EMAIL, "password": PASSWORD, **names})
        c.headers["x-csrf-token"] = me["csrf_token"]
        c.post("/auth/verify-email", json={"token": emailed_token()}).raise_for_status()
        org = c.get("/organizations/current").json()["id"]
        agent = post("/agents", json={"name": "Asha"})["id"]
        version = post(f"/agents/{agent}/versions", json={})["id"]
        post(f"/agents/{agent}/versions/{version}/publish")
        kb = post("/knowledge-bases", json={"name": "Menu"})["id"]
        doc = post(f"/knowledge-bases/{kb}/documents", files={"file": ("menu.txt", MENU)})["id"]
        for _ in range(60):
            if c.get(f"/knowledge-documents/{doc}").json()["status"] == "ready":
                break
            time.sleep(1)
        carrier = {"name": "Vobiz", "provider": "vobiz", "auth_username": "drill"}
        post("/carriers", json={**carrier, "auth_password": SIP_PASSWORD})
        server.python(FILL, org, agent, version)


def use(server: Server) -> None:
    """The owner comes back after the disaster."""
    with httpx.Client(base_url="https://localhost/api/v1", verify=False, timeout=60) as c:  # noqa: S501
        r = c.post("/auth/login", json={"email": EMAIL, "password": PASSWORD})
        check("the owner signs in with the old password", r.status_code == 200, str(r.status_code))
        c.headers["x-csrf-token"] = r.json()["csrf_token"]
        calls = c.get("/calls").json()["data"]
        check("the calls are there", len(calls) > 0)
        audio = c.get(f"/calls/{calls[0]['id']}/recording/audio")
        check("a recording plays", audio.status_code == 200 and len(audio.content) == 320_000)
        kb = c.get("/knowledge-bases").json()
        kb = (kb["data"] if isinstance(kb, dict) else kb)[0]["id"]
        r = c.post(f"/knowledge-bases/{kb}/search", json={"question": "paneer thali price"})
        check("the agent's documents can be searched", "240 rupees" in r.text, r.text[:80])
        r = c.post("/agents", json={"name": "Made after the restore"})
        check("new things can be saved", r.status_code == 201, str(r.status_code))
    check("stored passwords can be read", server.python(READ_SECRET, owner=True) == SIP_PASSWORD)


def drill() -> None:
    one, two = Server(1), Server(2)
    print("--- server 1: install, fill, back up")
    one.install()
    write_env(one.deploy / ".env")
    one.compose("up", "-d", "--no-build")
    one.wait_until_up()
    fill(one)
    for _ in range(150):
        if (one.deploy / "backups" / "last-success").exists():
            break
        time.sleep(1)
    log = one.compose("logs", "--no-log-prefix", "backup").stdout
    check(
        "a new server backs itself up and tries the restore", "can be restored" in log, log[-400:]
    )

    one.compose("stop", "api", "worker")  # so nothing changes between the copy and the count
    started = time.monotonic()
    one.compose("exec", "-T", "backup", "backup", "now")
    check("backup by hand", True, f"{time.monotonic() - started:.1f} s")
    before = one.contents()
    name = one.compose("exec", "-T", "backup", "backup", "list").stdout.split()[0]
    shutil.copy(one.deploy / "backups" / name, OFFSITE / name)
    env = (one.deploy / ".env").read_text("utf-8")
    passphrase = next(x[18:] for x in env.splitlines() if x.startswith("BACKUP_PASSPHRASE="))
    raw = (OFFSITE / name).read_bytes()
    readable = [w for w in (b"paneer", b"PGDMP", b"APP_SECRET_KEY", EMAIL.encode()) if w in raw]
    check("nothing in the backup file is readable", not readable, f"{len(raw) / 1e6:.1f} MB")

    print("--- server 1 is gone")
    one.destroy()
    shutil.rmtree(one.dir)

    print("--- server 2: only the repository, the backup file and the passphrase")
    started = time.monotonic()
    two.install()
    shutil.copy(OFFSITE / name, two.deploy / "backups" / name)

    def read_env(phrase: str, file: str = name) -> subprocess.CompletedProcess[str]:
        mounts = [
            f"{two.deploy / 'backup' / 'backup.sh'}:/usr/local/bin/backup:ro",
            f"{two.deploy / 'backups'}:/backups",
        ]
        return subprocess.run(  # noqa: S603
            ["docker", "run", "--rm", "-e", "BACKUP_PASSPHRASE", "--entrypoint", "backup"]
            + [x for m in mounts for x in ("-v", m)]
            + ["pgvector/pgvector:pg16", "env", file],
            capture_output=True,
            encoding="utf-8",
            env={**os.environ, "BACKUP_PASSPHRASE": phrase},
        )

    wrong = read_env("not the passphrase")
    check("a wrong passphrase gives nothing", wrong.returncode != 0 and not wrong.stdout)
    (two.deploy / ".env").write_text(read_env(passphrase).stdout, encoding="utf-8", newline="\n")
    check("settings and keys come back", (two.deploy / ".env").read_text("utf-8") == env)
    two.compose("up", "-d", "--wait", "postgres")

    def restore(*args: str) -> subprocess.CompletedProcess[str]:
        return two.compose("run", "--rm", "-T", "backup", "restore", *args, ok=False)

    damaged = bytearray(raw)
    damaged[len(raw) // 2] ^= 0xFF
    for what, data in (("cut short", raw[: len(raw) // 2]), ("damaged", bytes(damaged))):
        bad = two.deploy / "backups" / "voice-20200101T000000Z.tar.gpg"
        bad.write_bytes(data)
        r = restore(bad.name)
        empty = "organizations" not in two.sql("SELECT tablename FROM pg_tables")
        check(f"a backup that was {what} is refused", r.returncode != 0 and empty, r.stderr[-120:])
        bad.unlink()

    r = restore(name)
    check("restore", r.returncode == 0, r.stderr.strip())
    after = two.contents()
    for what, value in before.items():
        lines = len(value.splitlines())
        check(f"same: {what}", lines > 0 and after[what] == value, f"{lines} lines")
        if what.startswith("every row"):
            filled = [x.split("|")[0] for x in value.splitlines() if x.split("|")[1] != "0"]
            check(
                "the drill had real data",
                {"call_messages", "call_recordings"} <= set(filled),
                f"{len(filled)} tables with rows",
            )
        (DRILL / "before.txt").open("a", encoding="utf-8").write(value)
        (DRILL / "after.txt").open("a", encoding="utf-8").write(after[what])
    two.compose("up", "-d", "--no-build")
    two.wait_until_up()
    check("back online, from an empty server", True, f"{time.monotonic() - started:.0f} s")
    use(two)

    print("--- mistakes")
    r = restore(name, "--replace")
    check("no restore while it is running", "in use" in r.stderr, r.stderr[-120:].strip())
    two.compose("stop", "api", "worker", "backup")
    r = restore(name)
    check("no restore over data without --replace", "--replace" in r.stderr and r.returncode != 0)
    r = restore(name, "--replace")
    check("restore over data with --replace", r.returncode == 0, r.stderr.strip())
    left = two.sql("SELECT count(*) FROM agents WHERE name = 'Made after the restore'").strip()
    old = two.sql("SELECT datname FROM pg_database WHERE datname LIKE '%_before_%'").strip()
    check("the replaced data is set aside, not lost", left == "0" and bool(old), old)


def main() -> None:
    keep = "--keep" in sys.argv
    del sys.argv[1:]  # make_env reads them too
    for number in (1, 2):
        Server(number).destroy()
    shutil.rmtree(DRILL, ignore_errors=True)
    OFFSITE.mkdir(parents=True)
    mail = subprocess.Popen(  # noqa: S603
        [sys.executable, str(ROOT / "deploy/rehearsal/smtp_sink.py")],
        stdout=(DRILL / "mail.log").open("w"),
    )
    try:
        drill()
    finally:
        mail.terminate()
        if not keep:
            for number in (1, 2):
                Server(number).destroy()
    print(json.dumps({"passed": sum(results), "of": len(results)}))
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
