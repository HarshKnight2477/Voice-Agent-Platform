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
4. Optional: `docker compose --profile speech up -d` to run the free speech servers here too.

**LiveKit (calls and media).** Use LiveKit Cloud (simplest; pick the region nearest your
callers) or your own LiveKit server on a separate machine, set up with LiveKit's generator
(`docker run --rm -it -v$PWD:/output livekit/generate`), which handles host networking, the
UDP port range, TURN and its own certificates. Put its address in `LIVEKIT_URL`; if browsers
reach it at a different address than this server does, set `LIVEKIT_PUBLIC_URL`.

**Phone numbers.** With LiveKit Cloud, SIP is part of the project. With your own LiveKit,
run LiveKit SIP next to it. Carriers are configured per business in the dashboard either way.

**Deploying a new version.** `docker compose up -d --build`. The worker finishes live calls
before it stops (Docker waits `WORKER_STOP_GRACE`, which must be longer than
`WORKER_DRAIN_TIMEOUT_SECONDS`). Run a second worker while the first drains to keep taking
new calls.

**Known limits of the one-server setup.**
- Knowledge uploads and call recordings live on Docker volumes on this server. Recordings
  made by LiveKit Cloud or a separate LiveKit server need shared file storage (S3-compatible),
  which comes next; until then `RECORDINGS_ENABLED=false`.
- One API and one worker. More servers need the shared file storage above, then any number
  of API and worker containers behind the same database and Redis.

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
- account emails go through SMTP (`EMAIL_PROVIDER=smtp`, `SMTP_HOST`, `SMTP_FROM`);
- `ANTHROPIC_API_KEY` is set when `LLM_PROVIDER=anthropic`;
- knowledge search uses a real embedding model (not the `hashing` test stand-in).
Interactive API docs (`/docs`, `/openapi.json`) are off in production.

## CI (`.github/workflows/ci.yml`)
On every push and pull request: ruff, mypy, every test (unit and integration) against real
PostgreSQL and Redis, the dashboard's lint, types, tests and production build, dependency
vulnerability scans (`pip-audit`, `pnpm audit`), both images built, and the hosted compose
file validated. Images are built but not pushed; publishing to a registry and deploying come
with the chosen hosting provider.

## Environment variables
`.env.example` (development) and `deploy/.env.example` (hosted) list every setting with a
comment. Secrets live only in the git-ignored `.env` files or the host's secret store.
