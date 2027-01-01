# Voice-Agent-Platform
This project is a SaaS platform for creating AI phone employees for businesses.  Businesses can choose an industry template—such as restaurant, hotel, insurance, healthcare, real estate, or automotive—and configure an AI agent for their specific business.

## Overview

Multi-tenant SaaS for creating, testing, deploying and monitoring AI phone agents for small and medium businesses. Built on LiveKit Agents + LiveKit SIP, with an LLM provider (Anthropic) as the reasoning model and PostgreSQL as the database.

**Status:** Phases 1 (foundation) and 2 (agent runtime) complete; Phase 3 (voice) in progress, local voice calls working. See [docs/build-log.md](docs/build-log.md).

- Architecture and design: [docs/](docs/README.md), starting with [docs/phase-0-architecture-report.md](docs/phase-0-architecture-report.md)

## Local development (Windows, PowerShell)

Prerequisites: Docker Desktop, [uv](https://docs.astral.sh/uv/), Python 3.12.

```powershell
Copy-Item .env.example .env        # then replace every change-me value
docker compose up -d --wait        # PostgreSQL (pgvector) + Redis on 127.0.0.1
uv sync                            # install dependencies into .venv
uv run python -m voice_platform.cli db-setup   # migrate + create the restricted app role
uv run uvicorn voice_platform.api.main:create_app --factory --reload
```

Checks: `http://127.0.0.1:8000/health/live` and `http://127.0.0.1:8000/health/ready`.

```powershell
uv run ruff check .; uv run mypy; uv run pytest -m "not integration"   # fast checks
uv run pytest -m integration                                          # needs docker compose up
```

## Talk to an agent locally (free, no API keys)

One-time: install [Ollama](https://ollama.com) and run `ollama pull qwen3:8b`.

```powershell
docker compose --profile speech up -d --wait                              # DB, Redis, LiveKit, Whisper, Kokoro
uv run uvicorn voice_platform.api.main:create_app --factory                # terminal 1: API
uv run python -m voice_platform.voice.livekit_worker dev                   # terminal 2: voice agent worker
uv run python scripts/browser_test_call.py --business "Joe's Diner"       # terminal 3: opens the call page
```

Press **Start call**, allow the microphone, and talk. The transcript prints in terminal 3 when you hang up.
`uv run python scripts/e2e_voice_call.py` runs the same call automatically with a simulated caller. `uv run python scripts/voice_test.py` tries 20 difficult situations (interruptions, noise, silence).

## Connect a phone number (bring your own carrier)

Businesses keep their phone provider (Vobiz, Plivo, Exotel, an office phone system) and point a number at their agent:

1. `POST /api/v1/carriers` with the SIP username/password (or IP addresses) the provider will use to send calls.
2. `POST /api/v1/phone-numbers` with the number in international format (`+91 98000 00001`) and the agent to answer it. The agent must be **published**.
3. In the provider's dashboard, send calls for that number to this platform's SIP address (`sip:<number>@<your SIP host>:5060`) with the same username/password. To use an existing mobile or landline number, set call forwarding on it to the provider's number.

`uv run python scripts/e2e_phone_call.py` places a real SIP call into a local agent and checks the answer (no carrier needed).

**Show a ready-made demo:** `uv run python scripts/demo_clinic.py you@example.com` adds a clinic with four doctors, a filled calendar and a published Clinic Scheduler to your account. Choose Sunrise Family Clinic in the business menu, open the agent and start a test call.

**Call your agent from a softphone on this PC (free):** run `uv run python scripts/demo_softphone_setup.py`, install [MicroSIP](https://www.microsip.org/downloads) (`winget install MicroSIP.MicroSIP`), add an account with **SIP Server empty**, Username `demo`, Domain `127.0.0.1` (the local SIP service doesn't accept registrations, so leaving the server empty stops MicroSIP from trying), then dial `+919800000001`.
`uv run python scripts/e2e_phone_features.py` tests outgoing calls, transfers and recordings the same way (start the recorder first: `docker compose --profile recording up -d`).

To let an agent place calls, give the carrier an `outbound_address` (the provider's SIP host). Then `POST /api/v1/calls/outbound` with the number to call from, who to call and `consent_confirmed: true`. Calls are only placed between 09:00 and 21:00 in the business's time zone. Calls are recorded only when the agent's recording notice is set, so callers always hear it first.
Calls from a real phone need the SIP port reachable from the internet: set `SIP_BIND_IP=0.0.0.0` and `SIP_PUBLIC_IP` to your public IP (with ports 5060 and 10000–10049/UDP forwarded; `SIP_RTP_PORTS` changes that range if another program uses it), or use LiveKit Cloud.

## Give your agent knowledge

Create a knowledge base (`POST /api/v1/knowledge-bases`), add documents (upload a PDF/Word/text/CSV/HTML file, a web page URL, or pasted text), and put the knowledge base id in the agent's `knowledge_base_ids`. Documents are processed in the background; `POST /api/v1/knowledge-bases/{id}/search` shows what the agent would find and `POST /api/v1/knowledge/test` shows what it would say.

For the real (free, multilingual) search model run `ollama pull bge-m3` and set `EMBEDDING_PROVIDER=ollama`; `EMBEDDING_PROVIDER=hashing` works with no download. `uv run python scripts/e2e_knowledge_call.py` tests it over a real SIP call.

## Web app (agent builder)

```powershell
cd web; pnpm install; pnpm dev        # http://localhost:3000 (needs the API on :8000)
pnpm test; pnpm test:e2e              # component tests; browser tests (uses installed Edge)
pnpm api:types                        # regenerate the typed API client after backend changes
```

## Website on Vercel, everything else on this PC

For showing the platform to somebody elsewhere. The website is always online; it works while this PC runs the rest, and says "switched off" otherwise.

1. `uv run python scripts/go_online.py --prepare https://your-site.vercel.app` writes `.env.online` (private, with a new secret). Add the keys of a [LiveKit Cloud](https://cloud.livekit.io) project there for voice calls over the internet.
2. Install [Tailscale](https://tailscale.com/download), sign in, and run `tailscale funnel --bg 8100`. It prints the address of this PC, which stays the same.
3. On Vercel, import the repository with root directory `web` and paste the text of `.env.vercel` as its environment variables. `uv run python scripts/go_online.py --vercel https://this-pc.your-net.ts.net` writes that file (private).
4. Every time: `uv run python scripts/go_online.py`. Ctrl+C takes it offline. It loads the AI model first, allows two calls at once (`CALLS_AT_ONCE_TOTAL`), and keeps encrypted backups in `.backups/`: copy that folder, and `BACKUP_PASSPHRASE` from `.env`, somewhere else. Set the `SMTP_*` settings and `EMAIL_PROVIDER=smtp` in `.env` so alerts, invitations and password resets are really sent.

Only the website can use the API this way. Anyone can create an account, and starts with an empty business; to allow only some people, or nobody new, change it on the AI services page (open it on this PC). The `@example.com` test accounts work on this PC only. No email is sent: password reset links are in `.online/api-internet.log`. Files over 4.5 MB can't be uploaded through Vercel.
