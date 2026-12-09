"""Write deploy/.env for a rehearsal of the hosted stack on this PC.

Fresh random secrets every time; LiveKit keys and model names are read from the root .env, so
the rehearsal uses this PC's development LiveKit, Ollama and speech servers. Refuses to
overwrite an existing deploy/.env (it may be a real one) unless --force is given.
"""

from __future__ import annotations

import argparse
import secrets
import sys
from pathlib import Path

from voice_platform.shared.crypto import generate_key

ROOT = Path(__file__).resolve().parents[2]
TARGET = ROOT / "deploy" / ".env"
HOST = "host.docker.internal"


def read_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.lstrip().startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            values[key.strip()] = value.strip()
    return values


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--force", action="store_true", help="overwrite deploy/.env")
    args = parser.parse_args()
    if TARGET.exists() and not args.force:
        sys.exit(f"{TARGET} exists; pass --force to replace it with rehearsal values")
    dev = read_env(ROOT / ".env")

    def secret() -> str:
        return secrets.token_hex(32)

    values = {
        "APP_ENV": "staging",
        "LOG_LEVEL": "INFO",
        "APP_DOMAIN": "localhost",
        "APP_SECRET_KEY": secret(),
        "CREDENTIALS_MASTER_KEY": generate_key(),
        "POSTGRES_USER": "voice",
        "POSTGRES_PASSWORD": secret(),
        "POSTGRES_DB": "voice_platform",
        "APP_DB_PASSWORD": secret(),
        "REDIS_PASSWORD": secret(),
        "BACKUP_PASSPHRASE": secret(),
        "OPERATOR_EMAIL": "operator@example.com",
        "SIGNUP": "open",  # so the browser tests can make accounts
        "EMAIL_PROVIDER": "smtp",
        "SMTP_HOST": HOST,
        "SMTP_PORT": "2525",
        "SMTP_FROM": "Voice Agents <no-reply@localhost>",
        "SMTP_STARTTLS": "false",
        "LIVEKIT_URL": f"http://{HOST}:7880",
        "LIVEKIT_PUBLIC_URL": "wss://livekit.localhost",
        "LIVEKIT_API_KEY": dev["LIVEKIT_API_KEY"],
        "LIVEKIT_API_SECRET": dev["LIVEKIT_API_SECRET"],
        "RECORDINGS_ENABLED": "false",
        "LLM_PROVIDER": "ollama",
        "OLLAMA_BASE_URL": f"http://{HOST}:11434",
        "LLM_MODEL_FAST": dev.get("LLM_MODEL_FAST", ""),
        "LLM_MODEL_BALANCED": dev.get("LLM_MODEL_BALANCED", ""),
        "LLM_MODEL_DEEP": dev.get("LLM_MODEL_DEEP", ""),
        "EMBEDDING_PROVIDER": "ollama",
        "SPEECH_PROVIDER": "local",
        "LOCAL_STT_URL": f"http://{HOST}:8001/v1",
        "LOCAL_STT_MODEL": dev.get("LOCAL_STT_MODEL", "Systran/faster-distil-whisper-small.en"),
        "LOCAL_TTS_URL": f"http://{HOST}:8880/v1",
        "WORKER_IDLE_PROCESSES": "1",
        "WORKER_DRAIN_TIMEOUT_SECONDS": "60",
        "WORKER_STOP_GRACE": "2m",
        "SHOW_COSTS_TO_BUSINESSES": "true",
    }
    lines = ["# Rehearsal values written by deploy/rehearsal/make_env.py. Not for a real server."]
    lines += [f"{k}={v}" for k, v in values.items()]
    TARGET.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote {TARGET}")


if __name__ == "__main__":
    main()
