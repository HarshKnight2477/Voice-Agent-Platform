"""Runs the platform on this computer for the website hosted on Vercel. Ctrl+C stops it.

    uv run python scripts/go_online.py --prepare https://your-site.vercel.app   # once
    uv run python scripts/go_online.py --vercel https://this-pc.your-net.ts.net  # once
    uv run python scripts/go_online.py                                           # every time

--vercel writes .env.vercel: paste its text into the environment variables on Vercel.

Starts the Docker services, the API for the internet (port 8100, answers only the website), the
API for this computer (port 8000), and the call worker. A tunnel must bring the internet to
port 8100, for example `tailscale funnel --bg 8100`, which keeps running by itself.
"""

from __future__ import annotations

import argparse
import os
import secrets
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SETTINGS = ROOT / ".env.online"
FOR_VERCEL = ROOT / ".env.vercel"
LOGS = ROOT / ".online"
READY = LOGS / "models.ready"  # made by keep_ready once everything is loaded
KEEP_LOGS = 5
# Calls at the same time, over all businesses, unless the AI services page or .env says otherwise.
CALLS_AT_ONCE = "2"
API = ["-m", "uvicorn", "voice_platform.api.main:create_app", "--factory", "--port"]
LIVEKIT = ("LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET")


def read_settings() -> dict[str, str]:
    lines = SETTINGS.read_text(encoding="utf-8").splitlines() if SETTINGS.exists() else []
    pairs = (line.split("=", 1) for line in lines if "=" in line and not line.startswith("#"))
    return {k.strip(): v.strip() for k, v in pairs}


def prepare(website: str) -> None:
    if not website.startswith("https://"):
        sys.exit("The website's address must start with https://")
    known = read_settings()
    secret = known.get("WEB_PROXY_SECRET") or secrets.token_urlsafe(48)
    SETTINGS.write_text(
        "# For scripts/go_online.py. Private: never commit or share this file.\n"
        f"PUBLIC_APP_URL={website.rstrip('/')}\n"
        f"WEB_PROXY_SECRET={secret}\n"
        "# From cloud.livekit.io, Settings > Keys. Empty = no voice calls over the internet.\n"
        + "".join(f"{name}={known.get(name, '')}\n" for name in LIVEKIT),
        encoding="utf-8",
    )
    print(f"Written: {SETTINGS}")


def write_for_vercel(this_pc: str) -> None:
    known = read_settings()
    if not this_pc.startswith("https://") or not known.get("WEB_PROXY_SECRET"):
        sys.exit("Run --prepare first, and give this PC's address with https://")
    values = {
        "API_ORIGIN": this_pc.rstrip("/"),
        "WEB_PROXY_SECRET": known["WEB_PROXY_SECRET"],
        "LIVEKIT_PUBLIC_URL": known.get("LIVEKIT_URL", ""),
    }
    lines = [f"{name}={value}\n" for name, value in values.items() if value]
    FOR_VERCEL.write_text("".join(lines), encoding="utf-8")
    print(f"Written: {FOR_VERCEL}")


def has_backup_passphrase() -> bool:
    """Makes one the first time. It is never printed: it stays in .env."""
    file = ROOT / ".env"
    lines = file.read_text(encoding="utf-8").splitlines() if file.exists() else []
    if any(line.startswith("BACKUP_PASSPHRASE=") and line.split("=", 1)[1] for line in lines):
        return True
    if not file.exists():
        return False
    with file.open("a", encoding="utf-8") as f:
        f.write(
            "\n# Opens the backups in .backups. Keep a copy somewhere other than this computer:\n"
            "# without it they are useless.\n"
            f"BACKUP_PASSPHRASE={secrets.token_urlsafe(32)}\n"
        )
    print("Made a passphrase for the backups: BACKUP_PASSPHRASE in .env. Keep a copy elsewhere.")
    return True


def keep_old_log(name: str) -> None:
    """The last few runs stay readable: worker.log, worker.1.log (the run before), ..."""
    for n in range(KEEP_LOGS - 1, -1, -1):
        file = LOGS / (f"{name}.{n}.log" if n else f"{name}.log")
        if file.exists():
            file.replace(LOGS / f"{name}.{n + 1}.log")


def in_use(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def wait_until_up(port: int, headers: dict[str, str], process: subprocess.Popen[bytes]) -> bool:
    request = urllib.request.Request(f"http://127.0.0.1:{port}/health/ready", headers=headers)
    for _ in range(60):
        if process.poll() is not None:
            return False
        try:
            with urllib.request.urlopen(request, timeout=3) as answer:  # noqa: S310
                return bool(answer.status == 200)
        except OSError:
            time.sleep(1)
    return False


def main() -> None:
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("--prepare", metavar="WEBSITE", help="write .env.online, then stop")
    args.add_argument("--vercel", metavar="THIS_PC", help="write .env.vercel, then stop")
    given = args.parse_args()
    if given.prepare or given.vercel:
        if given.prepare:
            prepare(given.prepare)
        if given.vercel:
            write_for_vercel(given.vercel)
        return

    online = read_settings()
    if not online.get("WEB_PROXY_SECRET") or not online.get("PUBLIC_APP_URL"):
        sys.exit("Run it once with --prepare https://your-site.vercel.app first.")
    for port in (8000, 8100):
        if in_use(port):
            sys.exit(
                f"Port {port} is already in use. Stop the API that is running, then try again."
            )

    print("Starting the Docker services...")
    profiles = ["--profile", "speech"]
    if has_backup_passphrase():
        profiles += ["--profile", "backup"]
    docker = ["docker", "compose", *profiles, "up", "-d", "--wait"]
    if subprocess.run(docker, cwd=ROOT, check=False).returncode:  # noqa: S603
        sys.exit("Docker didn't start the services. Open Docker Desktop, wait, and try again.")

    migrate = [sys.executable, "-m", "voice_platform.cli", "db-setup"]
    if subprocess.run(migrate, cwd=ROOT, check=False).returncode:  # noqa: S603
        sys.exit("The database couldn't be brought up to date.")

    calls = {k: online[k] for k in LIVEKIT if online.get(k)}
    if 0 < len(calls) < len(LIVEKIT):
        sys.exit(f"Fill in all of {', '.join(LIVEKIT)} in .env.online, or none.")
    if not calls:
        print("No LiveKit Cloud keys in .env.online: voice calls work on this computer only.")
    # Ten times the usual tries, so a demo doesn't end in "Too many attempts".
    usual = {"CALLS_AT_ONCE_TOTAL": CALLS_AT_ONCE, "BACKUP_STATUS_FILE": ".backups/last-success"}
    dotenv = (ROOT / ".env").read_text(encoding="utf-8") if (ROOT / ".env").exists() else ""
    here = (
        {k: v for k, v in usual.items() if f"\n{k}=" not in f"\n{dotenv}"}
        | os.environ
        | calls
        | {"SIGN_IN_TRIES_FACTOR": "10"}
    )
    internet = here | {
        "PUBLIC_APP_URL": online["PUBLIC_APP_URL"],
        "WEB_PROXY_SECRET": online["WEB_PROXY_SECRET"],
        "COOKIE_SECURE": "true",
        # Anyone can make an account, unless the AI services page says "listed" or "closed".
        "SIGNUP": "open",
        # The test accounts' password is in the code: they work on this computer only.
        "REFUSED_EMAIL_DOMAINS": '["example.com", "online-check.dev"]',
        # The API for this computer already does these jobs.
        "KNOWLEDGE_WORKER_IN_API": "false",
        "AGENT_TESTS_WORKER_IN_API": "false",
    }
    parts = {
        "api": ([*API, "8000"], here),
        "api-internet": ([*API, "8100"], internet),
        "worker": (["-m", "voice_platform.voice.livekit_worker", "start"], here),
    }
    LOGS.mkdir(exist_ok=True)
    READY.unlink(missing_ok=True)
    running: dict[str, subprocess.Popen[bytes]] = {}
    try:
        for name, (command, env) in parts.items():
            keep_old_log(name)
            with (LOGS / f"{name}.log").open("wb") as log:
                running[name] = subprocess.Popen(  # noqa: S603
                    [sys.executable, *command],
                    cwd=ROOT,
                    env=env,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                )
        secret = {"x-web-proxy-secret": online["WEB_PROXY_SECRET"]}
        for name, port, headers in (("api", 8000, {}), ("api-internet", 8100, secret)):
            if not wait_until_up(port, headers, running[name]):
                sys.exit(f"{name} didn't start. See {LOGS / f'{name}.log'}")
        print("Loading the AI model and voices (up to two minutes)...")
        keep_old_log("models")
        running["models"] = subprocess.Popen(  # noqa: S603
            [sys.executable, "-m", "voice_platform.voice.keep_ready", str(READY)],
            cwd=ROOT,
            env=here,
            stdout=(LOGS / "models.log").open("wb"),
            stderr=subprocess.STDOUT,
        )
        for _ in range(150):
            if READY.exists() or running["models"].poll() is not None:
                break
            time.sleep(1)
        if not READY.exists():
            print("Not loaded yet, so the first call may be slow. See .online/models.log")
        print(f"\nOnline: {online['PUBLIC_APP_URL']}\nKeep this window open. Ctrl+C stops it.")
        while True:
            for name, process in running.items():
                if name != "models" and process.poll() is not None:
                    sys.exit(f"{name} stopped by itself. See {LOGS / f'{name}.log'}")
            time.sleep(2)
    except KeyboardInterrupt:
        print("Stopping...")
    finally:
        for process in running.values():
            process.terminate()
        for process in running.values():
            process.wait(timeout=30)


if __name__ == "__main__":
    main()
