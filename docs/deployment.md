# Deployment

## Environments
local → staging → production. Each environment has its own Postgres, Redis, file storage,
secrets and LiveKit (development LiveKit, staging, production; regional later).
`APP_ENV` says which one a process is in. Outside `local`/`test` the platform refuses to
start with settings that only make sense on a developer PC (see "Startup checks").

## Processes and images
One Python image (`Dockerfile`) runs every platform process; the command picks the role:

| Role | Command | Notes |
|---|---|---|
| API | default (`uvicorn ... --proxy-headers`) | Port 8000, private. `/health/live`, `/health/ready`. Closes calls whose worker died (every minute). Runs the knowledge and agent-test queues unless `KNOWLEDGE_WORKER_IN_API` / `AGENT_TESTS_WORKER_IN_API` are false. |
| Agent worker | `python -m voice_platform.voice.livekit_worker start` | Registers with LiveKit; health on port 8081. On SIGTERM it takes no new calls and waits up to `WORKER_DRAIN_TIMEOUT_SECONDS` for live ones. |
| Migrations | `python -m voice_platform.cli db-setup` | Brings the schema up to date and sets the app role's password, then exits. Safe to run on every deploy. |

The dashboard has its own image (`web/Dockerfile`, Next.js standalone server, port 3000).
Both images run as an unprivileged user and contain no secrets or `.env` files.

## Hosting on one server (`deploy/`)
`deploy/compose.yaml` runs the whole control plane on one Linux server: Caddy (HTTPS with
automatic certificates), the dashboard, the API, the agent worker, migrations, PostgreSQL and
Redis. Only ports 80 and 443 are open; the rest talk on a private network. Caddy sends `/api`
to the API and everything else to the dashboard, so the browser only ever sees one origin.

1. Rent a Linux server with Docker. Point the dashboard domain's DNS at it.
2. `cp deploy/.env.example deploy/.env` and fill in every value (secrets as hex).
3. `cd deploy && docker compose up -d --build`. Migrations run first; the API and worker
   start only after they succeed.
4. Sign up with `OPERATOR_EMAIL` and confirm it. Turn on two-step sign-in under **Account**
   (the AI services page can't be changed without it). Keep the backup codes away from the
   phone. Lost both: `docker compose run --rm migrate python -m voice_platform.cli two-step-off
   EMAIL`. Open **AI services**: paste a key for each of
   listening, speaking, thinking and document search, test it and use it. Calls work once the
   first three are connected. Who may sign up and calls at once over all businesses are set
   there too (closed by default).
5. Optional, instead of online services: `docker compose --profile speech up -d` runs the free
   speech servers here (slow on an ordinary server).

**LiveKit (calls and media).** Use LiveKit Cloud (simplest; pick the region nearest your
callers) or your own LiveKit server on a separate machine, set up with LiveKit's generator
(`docker run --rm -it -v$PWD:/output livekit/generate`), which handles host networking, the
UDP port range, TURN and its own certificates. Put its address in `LIVEKIT_URL`; if browsers
reach it at a different address than this server does, set `LIVEKIT_PUBLIC_URL`.

**Phone numbers.** With LiveKit Cloud, SIP is part of the project. With your own LiveKit,
run LiveKit SIP next to it. Carriers are configured per business in the dashboard either way.

**Deploying a new version.** `docker compose exec backup backup now`, then
`docker compose up -d --build`. The worker finishes live calls
before it stops (Docker waits `WORKER_STOP_GRACE`, which must be longer than
`WORKER_DRAIN_TIMEOUT_SECONDS`). Run a second worker while the first drains to keep taking
new calls.

**Backups and monitoring.** The `backup` service saves everything to an encrypted file every 6
hours. Copying those files elsewhere, restoring them and what to monitor:
[disaster-recovery.md](disaster-recovery.md).

**Known limits of the one-server setup.**
- Knowledge uploads and call recordings live on Docker volumes on this server. Recordings
  made by LiveKit Cloud or a separate LiveKit server need shared file storage (S3-compatible),
  which comes next; until then `RECORDINGS_ENABLED=false`.
- One API and one worker. More servers need the shared file storage above, then any number
  of API and worker containers behind the same database and Redis.

## How many calls
**One worker** takes `WORKER_MAX_CALLS` calls at once (default: 4 per processor core) and no
new ones while its processor is over 70% busy. Each call is its own process: 40 calls used
about 4 GB of memory in a test. `WORKER_IDLE_PROCESSES` are kept ready, so that many people
can ring in the same moment without waiting for a process to start.

When every worker is full, a new phone caller hears ringing until their carrier gives up
(about 30 s in the test), and a browser test call says the agent didn't pick up. LiveKit logs
"no worker is available". Add a worker before that happens: any number can run at once.

**One business** is limited by these settings, so it can't use up everyone's lines or run up
a bill:

| Setting | Over the limit |
|---|---|
| `CALLS_AT_ONCE_PER_BUSINESS` | Callers hear "all our lines are busy" and the line is hung up; outgoing and test calls are refused |
| `MONTHLY_MINUTES_PER_BUSINESS`, `MONTHLY_BUDGET_USD_PER_BUSINESS` | Outgoing calls, test calls and agent tests stop until next month. Incoming calls are still answered and no live call is cut off. Owners and admins get an email at 80% and 100% |

To see or change one business's limits (`default` goes back to the setting):
`docker compose run --rm migrate python -m voice_platform.cli set-limits BUSINESS_ID --calls-at-once 20 --monthly-minutes 5000`
(the cli commands need the database owner, which only the `migrate` service knows).

**Over all businesses**, `CALLS_AT_ONCE_TOTAL` (or the AI services page): callers over it hear
"lines busy". Keep it below what the workers and your AI services' plans allow, because that
message needs a free worker too. A service that says "too many requests" is asked again for up
to about 3 s before the caller hears an apology.

**Measuring.** Test on the server you will use; numbers from a PC don't carry over. Locally:
start the API with the settings listed in `scripts/load_test.py`, build the image and run the
worker with `scripts/linux_worker.sh`, then `uv run python scripts/load_test.py calls 1 4 8`.
`scripts/load_stand_ins.py` replaces speech and the model with fixed-speed stand-ins, to
measure the platform alone. Results are in the build log, Phase 8.4.

## Rehearsing on a development PC (`deploy/rehearsal/`)
Runs the hosted images with `APP_ENV=staging` (so every startup check applies) on this PC,
borrowing its development LiveKit, Ollama and speech servers and catching account emails
locally. See the comments in `deploy/rehearsal/compose.rehearsal.yaml`. Browser tests run
against it with `WEB_URL=https://localhost PW_IGNORE_HTTPS=1 E2E_MAILBOX=../.e2e/mail.log`.
Stop it with `docker compose -f compose.yaml -f rehearsal/compose.rehearsal.yaml down`
(add `-v` to start from an empty database next time).

## Startup checks
Outside `local`/`test` the API and worker refuse to start unless:
- `APP_SECRET_KEY` is 32+ characters and `CREDENTIALS_MASTER_KEY` is set;
- `COOKIE_SECURE=true` and `PUBLIC_APP_URL` is `https://`;
- the LiveKit address browsers use is `wss://`, the key isn't the development one and the
  secret is 32+ characters;
- account emails go through SMTP (`EMAIL_PROVIDER=smtp`, `SMTP_HOST`, `SMTP_FROM`), and `OPERATOR_EMAIL` is set;
- `ANTHROPIC_API_KEY` is set when `LLM_PROVIDER=anthropic`;
- knowledge search uses a real embedding model (not the `hashing` test stand-in).
Only an A record for the domain, no AAAA: through Docker, IPv6 visitors may all look like one
address and share its request limits.
Interactive API docs (`/docs`, `/openapi.json`) are off in production.

## CI (`.github/workflows/ci.yml`)
On every push and pull request: ruff, mypy, every test (unit and integration) against real
PostgreSQL, Redis and LiveKit, the dashboard's lint, types, tests and production build, dependency
vulnerability scans (`pip-audit`, `pnpm audit`), both images built, and the hosted compose
file validated. Images are built but not pushed; publishing to a registry and deploying come
with the chosen hosting provider.

## Environment variables
`.env.example` (development) and `deploy/.env.example` (hosted) list every setting with a
comment. Secrets live only in the git-ignored `.env` files or the host's secret store.
