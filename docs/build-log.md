# Build Log

One entry per build step: what was built, why, and how it was verified.

## Phase 1.1 — Project setup and local services
- Python 3.12 project managed with uv; package `src/voice_platform` (`platform` would shadow the Python stdlib).
- Typed settings from `.env` (`shared/config.py`); secrets are `SecretStr`; weak `APP_SECRET_KEY` rejected outside local/test.
- Structured JSON logging with a request ID on every line; password/token/key fields masked (`shared/logging.py`, `shared/request_context.py`).
- `/health/live` and `/health/ready` (PostgreSQL + Redis, 2 s timeout, 503 without internal details).
- `compose.yaml`: PostgreSQL 16 + pgvector, Redis 7.4; bound to 127.0.0.1; passwords from `.env`.
- Verified: unit + integration tests, ruff, mypy --strict, live API readiness check.

## Phase 1.2 — Core database and tenant isolation
- **Two database roles.** Migrations run as the owner (`MIGRATION_DATABASE_URL`). The API, worker and jobs connect as `voice_app`, which is not a superuser and cannot bypass row-level security. `uv run python -m voice_platform.cli db-setup` migrates and sets the app role's password.
- **Tables (migration `0001_foundation`):** `users` (global identity, citext email), `organizations` (tenant; slug, timezone, retention days), `roles`, `permissions`, `role_permissions` (seeded catalog), `memberships` (user × org × role), `audit_logs`, `outbox_events`.
- **Roles and permissions** (`tenancy/permissions.py`): OWNER, ADMIN, MANAGER, AGENT_MANAGER, ANALYST, VIEWER over 23 explicit permissions. No permission implies another (`calls.read` ≠ `calls.transcript.read`). Admin cannot delete the org or manage billing.
- **Row-level security** on `organizations`, `memberships`, `audit_logs`, `outbox_events`, forced for the table owner too. Policies read `app.org_id` / `app.user_id`, set per transaction by `tenant_transaction()` (`infrastructure/database.py`) with `set_config(..., true)` so values vanish at commit. No context = no rows.
  - A user sees the active org's members plus their own memberships in other orgs (for an org picker), never other users' memberships elsewhere.
- **Audit log is append-only:** the app role has no UPDATE/DELETE grant, and a trigger blocks changes even for the owner (only a retention job may purge, via an explicit flag).
- **Outbox:** events are written in the same transaction as the change; a dispatcher comes later.
- Verified (integration tests on a throwaway `<db>_test` database): models match migrations exactly; seeded catalog matches code; app role has no superuser/bypass; org A cannot read or write org B; no context sees nothing; context does not leak across pooled connections; audit log cannot be edited or deleted; migration downgrade → upgrade round trip.
- Note: IDs are UUIDv4 for now (docs proposed v7); can switch later without schema changes.

## Phase 1.3 — Sign-up, login and role checks
- **Endpoints** (`api/auth.py`, `api/organizations.py`):
  `POST /api/v1/auth/signup` · `login` · `logout` · `switch-organization` · `verify-email` · `password-reset/request` · `password-reset/confirm`, `GET /api/v1/auth/sessions`, `DELETE /api/v1/auth/sessions/{id}`, `GET /api/v1/me`, `GET|PATCH /api/v1/organizations/current`, `GET /api/v1/organizations/current/members`.
- **Sign-up** creates the user, their organization and an OWNER membership in one transaction, writes audit entries and an `organization.created` outbox event, signs the user in and sends a verification link.
- **Passwords** (`identity/passwords.py`): Argon2id, 12–128 characters, not the email, not repetitive; old hashes upgraded on login. Unknown emails take the same time to reject as wrong passwords, and both get the same message.
- **Sessions** (migration `0002_auth_sessions`): random 256-bit token in an `HttpOnly`, `SameSite=Lax` cookie (`Secure` outside local http); only its SHA-256 is stored. 14-day expiry, revocable, listed per user. The token is rotated when switching organization. A password reset signs the user out everywhere.
- **CSRF:** every state-changing request with a session must send `X-CSRF-Token`, an HMAC of the session token (returned at login and by `/me`, also in a readable `vp_csrf` cookie). Sign-up/login accept JSON only, which browsers cannot send cross-site without a CORS preflight.
- **Email tokens:** single-use, hashed, 48 h (verify) / 1 h (reset); only the newest reset link works. Reset requests answer identically whether or not the account exists. No email provider yet: locally the link is printed to the API console; staging/production refuse to start with that sender.
- **Rate limits** (Redis): sign-up 5/h per IP; login 50/15 min per IP and 10/15 min per email; reset 5/h per IP and 3/h per email. If Redis is down they fail open and log an error.
- **Authorization** (`api/dependencies.py`): tenant comes only from the session's active organization, re-checked against memberships on every request (a removed member loses access immediately). `require(Permission.X)` guards each endpoint and logs denials. Errors use one problem+json format (`api/errors.py`) and never echo submitted values.
- Fix found by tests: audit/outbox rows without an organization could not be inserted with `RETURNING` under row-level security; those models now set all defaults client-side.
- Verified: 49 tests (role matrix for all six roles, cross-organization switch blocked, CSRF required, session revocation, single-use tokens, reset signs out everywhere, rate limiting, audit + outbox written), ruff, mypy --strict, and a live sign-up → `/me` → PATCH-without-CSRF smoke test.
- Not yet: MFA (required for owners/admins later), invitations and role changes (next piece), a real email provider.

## Phase 1.4 — Team management and API conventions
- **Invitations** (migration `0003_invitations`, `api/members.py`): `POST /organizations/current/invitations` emails a 7-day single-use link; `GET` lists open ones; `DELETE …/{id}` revokes; `POST /api/v1/invitations/accept` joins. The token is `<org id>.<secret>` (only its hash is stored) and only the account whose email matches can accept; accepting also verifies that email. One open invitation per email per organization (partial unique index); row-level security on the table.
- **Role rules** (`tenancy/rules.py`, pure functions, tested over every role pair): only an OWNER grants OWNER or manages another OWNER; everyone else manages only lower-ranked members and grants at most their own rank; nobody changes their own role; an organization always keeps one OWNER (owner rows are locked while checking, so concurrent demotions can't both pass).
- **Members:** `GET /organizations/current/members` (paginated), `PATCH …/members/{user_id}` change role, `DELETE …/members/{user_id}` remove (or leave, for yourself). Removal clears the person's sessions from that organization at once.
- **Pagination** (`api/pagination.py`): keyset cursor on `(created_at, id)`, `limit` 1–100 (default 25), response `{data, next_cursor}`; invalid cursors give `400 invalid_cursor`.
- **Audit log API:** `GET /organizations/current/audit-logs` (needs `audit.read`), filterable by `action`. Role changes, removals and invitations are all audited.
- **HTTP hardening** (`shared/http_security.py`, `api/main.py`):
  - API-wide rate limit per signed-in session (or per IP when signed out), default 600 requests/minute, `429` + `Retry-After`; health checks are exempt.
  - Security headers on every response: `nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `CSP default-src 'none'` on the API, `Cache-Control: no-store` on `/api/*`, HSTS in staging/production.
  - CORS allows only the dashboard origin(s) (`CORS_ALLOWED_ORIGINS`, default `PUBLIC_APP_URL`) with credentials and the `X-CSRF-Token` header.
- **OpenAPI:** 19 documented paths at `/docs` (disabled in production).
- Verified: 104 tests (unit rule matrix; invitation accept/wrong account/forged token/duplicate/revoke; rank-limited promotion; self-change blocked; last-owner protection; removed member loses access; paginated audit log; viewer denied audit; security headers; CORS allow/deny; API rate limit), ruff, mypy --strict, live header check.

**Phase 1 (foundation) is complete.** Not included yet, by design: MFA, SSO, API keys, a real email provider (all scheduled for later phases).

## Phase 2.1 — Agents, draft configuration, versions, publish and rollback
- **Agent configuration schema** (`agents/config_schema.py`): the platform's own, vendor-neutral model of an agent: purpose, language, greeting, personality, business info and weekly hours, voice choice, business rules, escalation (transfer number in E.164, triggers, after-hours message), safety (AI disclosure, recording notice, forbidden topics), limits (max call length, max tool calls per turn, silence re-prompts), tool grants with explicit permission scopes, knowledge bases, and an **Advanced** section (extra instructions, LLM model/temperature/max tokens, interruption and endpointing settings). Unknown fields are rejected and every field is bounded. Agents pick an LLM *tier* (`fast`, `balanced` default, `deep`), never a vendor model id; the provider layer maps tiers to model ids from server settings, so upgrading a model is a configuration change.
- **Templates** (`agents/templates.py`): data only. MVP ships *Receptionist* and *Restaurant Receptionist*; creating an agent copies the template into a draft filled with the organization's name and time zone. The restaurant template grants `reservations:read` and `reservations:create` separately (read never implies write).
- **Tables** (migration `0004_agents`, row-level security on all three): `agents`, `agent_configurations` (the editable draft, with a `revision` number), `agent_versions` (frozen snapshot + SHA-256 hash, status `testing` / `published` / `retired`). A database trigger makes a version's snapshot, number, agent and note impossible to change.
- **Lifecycle** (`agents/service.py`, `api/agents.py`):
  - `POST /api/v1/agents`, `GET /api/v1/agents` (paginated), `GET|PATCH|DELETE /api/v1/agents/{id}` (delete archives), `GET /api/v1/agent-templates`.
  - `GET|PUT /api/v1/agents/{id}/configuration` — saving requires the current `revision`; a stale save gets `409 revision_conflict` instead of overwriting someone else's edit.
  - `POST /api/v1/agents/{id}/versions` snapshots the draft as the next number (agent row locked, so numbers never collide). `GET …/versions`, `GET …/versions/{vid}`.
  - `POST …/versions/{vid}/publish` and `POST /api/v1/agents/{id}/rollback` move the agent's live pointer; the previous live version becomes `retired`. Calls already running keep the version they started with. Each publish writes an `agent.published` outbox event and an audit entry.
  - Publishing goes through a `PublishGate`; today it re-validates the snapshot, and the regression-test gate plugs in here later.
  - Permissions: `agents.read` to view, `agents.write` to create/edit/snapshot, `agents.publish` to publish or roll back.
- **Fix found by tests:** Windows has no built-in IANA time zone database, so time zone validation (agents and organization settings) rejected everything; added the `tzdata` package and a regression test.
- Verified: 126 tests (every template valid; invalid configs rejected with field-level errors; edit conflict; v1 → v2 → rollback to v1 with correct statuses; snapshot unchanged after later draft edits; trigger blocks edits even as the database owner; another organization gets 404 on every agent route; archive), ruff, mypy --strict.

## Phase 2.2 — LLM provider layer, conversation state, prompt assembly
- **LLMProvider port** (`runtime/llm.py`): provider-neutral request/response types (system blocks, messages, tool specs, tool calls/results, usage, stop reason). The runtime never sees vendor types, and tool calls are only *requests*: executing them belongs to the Tool Gateway (2.3). Errors are split into `LLMUnavailableError` (timeout, rate limit, overload: safe to retry or fall back) and `LLMRequestError` (misconfiguration).
- **Anthropic adapter** (`providers/llm/anthropic_provider.py`, official `anthropic` SDK 2.x), written against the current Messages API:
  - Agents choose a tier (`fast` / `balanced` / `deep`); the adapter maps it to a model id from `LLM_MODEL_FAST/_BALANCED/_DEEP` in `.env`, so the repo never names a vendor model and upgrades are a config change.
  - `output_config.effort` (default `low` for live calls) instead of temperature, which current models reject. The agent config's Advanced LLM settings now hold `effort`; older saved versions that still contain `temperature` load fine (it is ignored).
  - `tool_choice` is always `auto` (forcing a tool is rejected by current models).
  - The stable system layers carry `cache_control`, so repeated turns reuse the cached prefix.
  - Server-side refusal fallback (beta) is on by default; a refusal that survives it is reported as `REFUSAL` with its category.
  - Assistant turns keep the provider's raw content blocks and replay them unchanged.
  - Short timeout (8 s) and one retry by default: a live caller can't wait; the runtime falls back or escalates instead.
- **Scripted provider** (`providers/llm/scripted.py`) for deterministic tests without network, keys or cost.
- **Conversation state** (`runtime/state.py`): intent, detected intents, customer, collected details ("slots"), required/missing details, pending confirmation, verification, escalation, recent actions, counters. The model reports what it learned through a bounded `update_state` tool (max 15 details per update, 300 characters each, safe names only); code computes what is missing. A caller asking for a person sets escalation to *requested*.
- **Prompt assembly** (`runtime/prompts.py`), ordered by authority: (1) platform security and speaking-style policy, fixed in code; (2) agent policy from the published version (persona, purpose, tone, business rules, forbidden topics, escalation; business-supplied extra instructions are labelled as unable to override the rules); (3) business facts (name, hours, address) marked cacheable; (4) the call state and local time, which change every turn. "Open right now" is computed in code in the business's time zone, not guessed by the model. External content is wrapped by `wrap_untrusted()` with angle brackets escaped, so a document cannot close the wrapper and inject instructions.
- Verified: 150 tests (request shape: effort, no temperature, auto tool choice, cache markers, fallback, single-message tool results; tool-call and refusal mapping; timeout/429/529 to "unavailable", 400 to "request error"; missing tier mapping; scripted provider; prompt layer order and cache stability across turns; injection wrapper; open/closed by time zone; bounded state updates; escalation request; legacy temperature), ruff, mypy --strict. An opt-in live test (`uv run pytest -m live_llm`) runs once `ANTHROPIC_API_KEY` is set in `.env`; it is skipped today because no key is configured.

## Phase 2.3 — Secure tool framework
- **Tool definitions** (`tools/base.py`): each tool declares a name, a model-facing description, Pydantic input and output models, the permission scopes it needs, its side effect (`none` / `reversible` / `irreversible`), whether it needs the caller's confirmation or a verified caller, a timeout, retries, a per-call limit, an optional rule check, and an optional owning organization. Unsafe definitions are rejected at startup: tools with side effects can't auto-retry, and irreversible tools must require confirmation.
- **Registry and toolsets** (`tools/registry.py`): the model only sees tools that exist, that the tenant may use, and that the agent version grants. The list is sorted so it stays identical across turns (prompt caching). Granted tools that aren't available (not built yet, or another tenant's) are reported so publishing can flag them.
- **Tool Gateway** (`tools/gateway.py`), the only way a tool runs. Every request passes, in order: lookup → argument validation (extra fields such as a smuggled `tenant_id` are rejected) → tenant check → agent permission (the tool *and* every required scope must be granted; read never implies write) → business rules (verified caller, the tool's own rule, confirmation) → per-call rate limit → execution (timeout; retries only for read-only tools; an idempotency key for anything with side effects, so a retry can't double-book) → output validation (size-capped, wrapped as untrusted data) → audit record.
- **Confirmation** (`runtime/confirmation.py`): a confirmation-gated tool first returns "read this back and ask"; it only runs when the *same* tool with the *same* details is requested on a *later* caller turn and the caller's reply was a clear yes. The yes is detected by plain rules, not by the model, and anything hedged ("yes, actually wait", "not sure") is not a yes.
- **Safe failures:** expected failures ("no tables at 7") return a code and a hint the agent can act on; crashes, timeouts and bad output return a generic "that system is having trouble, offer a person". Internal error text never reaches the model or the caller.
- **Audit:** one record per tool request (including every refusal), with personal fields (phone, email, name, address, card, policy…) redacted. Today it goes to structured logs; a database table follows when calls are stored in Phase 3.
- **Built-in tools** (`tools/builtin.py`): `update_state` (always available; records what the caller said), `get_hours` (computed from configuration, never guessed), `transfer_to_human` (records the escalation with a reason and summary; falls back to taking a message when no transfer number is set; the actual phone transfer comes in Phase 3), `take_message` (needs the `messages:create` scope and the caller's confirmation of name and callback number).
- **Not yet:** the restaurant tools listed in the restaurant template (availability, create/cancel reservation, menu, confirmation SMS) need a reservations store and are built with the integrations; until then they show as unavailable and the model never sees them.
- Verified: 182 tests (unknown tool; not granted; read-scope can't write; another tenant's tool; invalid and extra arguments never execute; rule check; verification; full confirmation sequence including same-turn retry, hesitant reply and changed details; yes/no detection; idempotency key; no retry for side effects; timeout with retry for read-only; crash text never leaked; expected failure hint; invalid output; per-call limit; injected text stays inside data; audit redaction and denial records; built-in tools; toolset filtering), ruff, mypy --strict.

## Phase 2.4 — Agent runtime (the call loop)
- **CallSession** (`runtime/session.py`): runs one call, pinned to one agent version, and knows nothing about phones: the LiveKit worker (Phase 3), the text console and the tests all feed it caller text and speak what it returns.
  - **Greeting:** AI disclosure, then the recording notice (if set), then the greeting. The greeting is kept in the call state so the conversation sent to the model always starts with the caller.
  - **Each caller turn:** count the turn → classify a plain yes/no → ask the model with the layered prompt, current state and allowed tools → run any requested tools through the Tool Gateway (one at a time, since tools can change call state) → ask again with all results in one message → repeat at most `max_tool_iterations_per_turn` times → clean the reply for speech → decide whether to keep listening, transfer or end.
  - **Failures always end in something sensible to say:** if the model is unavailable it retries on a lighter tier (deep → balanced → fast); if all fail, or the tool loop hits its limit, the agent apologises and offers a person or a message; two failures in a row trigger a transfer (when the agent's escalation settings include "repeated failure"). A refused request gets a polite "I can't help with that". A refused or broken tool never crashes the turn.
  - **Escalation:** when the caller asks for a person (recorded by `update_state` or `transfer_to_human`) and a transfer number is set, the turn returns a *transfer* action with a **handoff**: reason, a one-line summary, collected details, customer info and actions already tried, so the caller doesn't repeat themselves. Without a transfer number it keeps going and takes a message instead.
  - **Limits:** silence re-prompts ("Are you still there?") then a polite goodbye; a maximum call length ends the call politely without another model request; conversation history is trimmed to the most recent 30 messages without splitting a tool request from its result (the call state keeps the older details).
  - **Per-turn metrics:** model calls and latency, tool calls and latency, total time, and token usage (including cached tokens), plus an event list that will feed the call inspector's timeline.
- **Speech guard** (`runtime/speech.py`): strips markdown, bullets, HTML-like tags and raw links, and caps replies at about 420 characters, cut at a sentence end.
- **Text console** (`runtime/console.py`): `uv run python -m voice_platform.runtime.console --template restaurant_receptionist --business "Joe's Diner" --timezone Asia/Kolkata --debug` lets you talk to an agent by typing, with the real model (needs `ANTHROPIC_API_KEY` in `.env`). An empty line simulates silence; `--debug` shows timings, tools and tokens.
- Verified: 203 tests, all with a scripted model (no network, keys or cost): greeting and first-message order; tool loop with both results in one message; known details reaching the next prompt; a message saved only after the caller's "yes please" on the next turn, and not after "yes, actually wait"; tier fallback; total outage → apology → transfer with handoff; refusal; tool-loop limit; unknown tool; caller asks for a person → transfer with details; no transfer number → no transfer; silence; call time limit; speech guard; history trimming; configured tier/effort/tools. Plus ruff and mypy --strict.

**Phase 2 (agent runtime) is complete.** Still to come with Phase 3: speech (STT/TTS), the LiveKit worker that drives `CallSession` from real audio, phone transfers, and storing calls, transcripts and tool audit records.

## Phase 3.1 — Local LiveKit, telephony port, test-call tokens, call storage
- **Local LiveKit server** in `compose.yaml` (`livekit/livekit-server:v1.13.11`, dev mode), bound to 127.0.0.1 only: 7880 (API/signalling), 7881/tcp and 7882/udp (WebRTC). It uses LiveKit's public development keys; settings refuse to start staging/production with the dev key or a secret shorter than 32 characters. `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET` in `.env` switch to LiveKit Cloud without code changes.
- **TelephonyProvider port** (`telephony/ports.py`) and **LiveKitProvider** (`providers/telephony/livekit_provider.py`, `livekit-api` 1.2 (the version `livekit-agents` 1.9 pins), APIs checked against the LiveKit docs on 2026-11-26). Today it issues browser join credentials and checks the server is reachable; phone numbers, SIP and transfers are added to the same port in 3.3/3.4. No LiveKit types leave the adapter.
- **Browser test calls:** `POST /api/v1/agents/{id}/test-calls` (needs `agents.write`; defaults to the newest version, or pass `version_id`) creates a call record and returns a 10-minute token for a fresh room named `call-<id>` (no names or numbers in room names, since LiveKit logs them). The token tells LiveKit to start the `voice-agent` worker for that room with dispatch metadata holding **ids only** (call, organization, agent version); it is signed, so only our server can choose which agent version a room runs.
- **Call storage** (migration `0005_calls`, row-level security on all tables): `calls` (direction, channel, status, numbers, intent, outcome, end reason, turns, token usage, timestamps), `call_messages` (transcript), `call_events` (timeline for the inspector), `tool_executions` (the tool audit trail, previously only in logs), `caller_messages` (messages taken by the agent; one per idempotency key, so a retry can't save it twice). Transcript, timeline and audit rows are insert-only for the app.
- **Worker side** (`calls/service.py`, `calls/recorder.py`): `load_call()` turns dispatch metadata into the call and its pinned agent version, re-checking every id inside the organization's context, and only for a call that hasn't started yet. `CallRecorder` writes turns, timeline events, token usage, tool audit records and caller messages, and marks the call started and ended. A recording failure is logged and never interrupts the call.
- **Calls API:** `GET /api/v1/calls` (paginated, filter by agent) and `GET /api/v1/calls/{id}` with timeline, tool audit and tokens. The transcript is included only with `calls.transcript.read` (Viewers see the call but not what was said).
- Verified: 209 tests (no version → 409; token checked with LiveKit's own verifier: room, agent dispatch, ids-only metadata; recorder → inspector round trip with transcript, timeline, tools, tokens, duration; a call loads only once; forged organization or version finds nothing; Viewer gets no transcript and can't start test calls; the local LiveKit server answers with the configured keys), ruff, mypy --strict.
- **Next (3.2):** the agent worker that joins these rooms, turns speech into text, runs `CallSession`, and speaks the reply. It needs `ANTHROPIC_API_KEY`, a speech-to-text key (Deepgram) and a text-to-speech key (Cartesia) in `.env`.

## Phase 3.2 — Free local voice stack and the LiveKit agent worker
**Everything runs on this PC with no API keys and no cost** (development setup; the master prompt's production model stays configurable).
- **Brain: Ollama + `qwen3:8b`** on the RTX 5060 (Ollama 0.40, already installed). Chosen because it fits in 8 GB of GPU memory and handles tool calls reliably. Checked: it calls `get_hours` when asked if the business is open, answers correctly from the tool result, and replies in ~0.4–1.3 s once loaded (the first load after a restart takes ~1–2 minutes). New `OllamaLLMProvider` (`providers/llm/ollama_provider.py`) uses Ollama's native `/api/chat` with tools, `think: false` for voice speed, and maps errors to the platform's "unavailable"/"request error". `LLM_PROVIDER=ollama|anthropic` in `.env` picks the brain (`providers/llm/factory.py`); nothing else changes.
- **Ears: Whisper** (`Systran/faster-whisper-base.en`) via Speaches, and **voice: Kokoro** (`af_heart`) via Kokoro-FastAPI, both in Docker on the CPU (`docker compose --profile speech up -d`), keeping the GPU for the brain. Tuned Speaches to keep the model loaded, use int8 and skip its own silence filter. Round trip checked: Kokoro speech transcribed back word for word; transcription ~0.8 s.
- **LiveKit agent worker** (`voice/livekit_worker.py`, `livekit-agents` 1.9; approach checked against the LiveKit docs and the official llamaindex example): LiveKit handles audio, Silero VAD, speech-to-text, text-to-speech, turn-taking and interruptions; our `CallSession` produces every reply through an overridden `llm_node` (a placeholder LLM only switches the reply step on). Preemptive generation is off so tools never run on a half-finished sentence. The worker loads the call and its pinned version from the database (organization context), records every turn, the timeline and tool audit, ends the call record when the caller hangs up, and logs LiveKit's own per-turn latency. Local turn detection and interruption use VAD (LiveKit's model-based detectors are LiveKit Cloud features).
- **Verified:**
  - Automated voice call (`scripts/e2e_voice_call.py`): a simulated caller joins a real LiveKit room, hears the greeting ("Just so you know, I'm an AI assistant. Hi, thanks for calling Sunrise Cafe…"), asks "what time do you close today?" with a synthetic voice, and the agent answers correctly from the business hours. Both sides were transcribed back and the call record shows the full transcript and `completed / caller_hung_up`. **PASS.**
  - Browser: the test-call page connected in a real browser, the agent joined and its greeting appeared as live captions.
  - 218 automated tests, ruff, mypy --strict.
- **Measured reply delay (LiveKit metrics): ~3.5 s** from the end of the caller's speech to the agent's voice = end-of-speech + Whisper ~1.1 s, brain ~1.3 s, Kokoro first audio ~1.1 s. Usable for testing, slower than a production target (≤1 s). Faster options: run Whisper/Kokoro on a bigger GPU, use a smaller local model, or switch to hosted providers (one `.env` change).
- **Try it yourself:** see "Talk to an agent locally" in the README.

## Phase 3.3 — Businesses connect their own phone numbers (bring your own carrier)
A business keeps its existing phone provider (in India: Vobiz, Plivo, Exotel, an office phone system) and points its number at the platform. Numbers are Indian by default in the examples (`+91…`); any country works.
- **Local LiveKit SIP service** in `compose.yaml` (`livekit/sip:v1.24.0`): SIP on 5060 (UDP/TCP), call audio on 10000–10049/UDP, bound to this PC only (`SIP_BIND_IP`, `SIP_PUBLIC_IP` open it to a carrier later). LiveKit server now shares Redis with it and uses the keys from `.env` (no more public dev keys).
- **Carriers** (migration `0006_telephony`, row-level security): a business's phone-provider connection. A carrier must be secured: SIP username + password, or the carrier's IP addresses, or both. The **password is encrypted** (Fernet, `CREDENTIALS_MASTER_KEY`, rotatable with a comma-separated key list; `shared/crypto.py`), decrypted only when sent to the media server, and never returned by the API (`has_password` instead).
- **Phone numbers:** stored in international format (spaces/dashes accepted: `+91 98000 00001`), one business per number at a time, each routed to one agent. Adding a number creates a LiveKit **inbound trunk** (that number + the carrier's credentials/IPs) and a **dispatch rule** that starts the `voice-agent` worker with ids only (`phone_number_id`, `organization_id`). No business names go to the media server. If LiveKit fails, the number is saved with status `error` and the reason, and `POST /phone-numbers/{id}/retry` re-sends it.
- **Routing lives in our database, not in LiveKit:** which agent answers is looked up when the call arrives (number → agent → the agent's **published** version). Reassigning a number or publishing a new version takes effect on the next call with no media-server change.
- **API:** `POST/GET /api/v1/carriers`; `POST/GET /api/v1/phone-numbers`, `GET/PATCH/DELETE /api/v1/phone-numbers/{id}` (PATCH `agent_id` to route or `null` to unroute, `label`), `POST /phone-numbers/{id}/retry`. Needs `phone_numbers.manage` (Owner/Admin) or `phone_numbers.read`. Every change is audited (numbers masked in the audit log).
- **Worker:** a phone call waits for the caller's SIP leg, reads the caller's and the dialled number, and creates an inbound phone call record. If the number has no agent, or the agent was never published, the caller hears "Sorry, this number isn't taking calls right now…" instead of silence, and the call ends. The worker now also loads the local model while the greeting plays (the first test call hit a cold model and timed out).
- **Verified:**
  - **Real SIP phone call, end to end** (`scripts/e2e_phone_call.py`): LiveKit's SIP service dials the business number `+919800000001` from `+919811122233` using the carrier's digest password, exactly as a carrier would. The call is accepted by the number's trunk, routed to the agent, the greeting is heard down the phone line, the caller asks "what time do you close today?", and the agent answers "We're open until 8 p.m. today…" from the business hours. Hanging up (SIP BYE) closes the call record as `inbound / phone / completed / caller_hung_up`. **PASS.** Reply delay measured by LiveKit: ~2.9 s.
  - 228 automated tests (10 new): password encrypted at rest and never returned; unsecured carrier and bad IPs refused; number normalised; ids-only metadata and no business names sent to LiveKit; duplicate number → 409; LiveKit failure → `error` + retry; reassigning is database-only; remove → re-add; another organization can't see, use or claim numbers, carriers or agents; bad numbers rejected; inbound lookup: no agent / not published / published version / forged organization; signed-out access refused; and against the real local LiveKit: trunk and dispatch rule created, then deleted on removal. Plus ruff and mypy --strict.
- **Known limits / next:** room names for phone calls include the dialled business number (LiveKit's callee rule); never the caller's. Transfers to a person over the phone, outbound calls and call recording come in 3.4. Real carrier calls need the SIP port reachable from the internet (a public IP, a tunnel, or LiveKit Cloud's Mumbai region, recommended for production in India).

## Phase 3.4 — Transfers to a person, outgoing calls, call recordings
- **Transfer to a person (phone calls):** when the caller asks for a person (or the agent's escalation rules say so) and the agent has a transfer number, the agent says one sentence and then hands the call to the carrier with SIP REFER (LiveKit `TransferSIPParticipant`, a "cold" transfer: the carrier connects the caller to the number and the agent leaves the line). If the carrier refuses or nobody answers, the caller hears "I'm sorry, I couldn't reach anyone right now. I can take a message…" and the conversation continues. Every step is on the call timeline (`transfer_started`, `transferred` / `transfer_failed`). Browser test calls still just log the hand-off.
- **Outgoing calls:**
  - A carrier can now have an **outbound SIP address** (and its own username/password; by default the inbound ones are used). Each number on that carrier then gets an outbound route in LiveKit (caller ID = the business number); `can_call_out` shows on the number.
  - `POST /api/v1/calls/outbound` `{phone_number_id, to, agent_id?, consent_confirmed}` (new permission **`calls.outbound`**: Owner, Admin, Manager). Refused unless: the person agreed to be called (`consent_confirmed: true`), the number can call out, the agent is published, and it's **between 09:00 and 21:00 in the business's time zone** (a conservative default; TRAI/DND/DLT rules and the carrier's terms decide what each business may do). Audited with the number masked.
  - The API starts the agent (explicit dispatch, ids only) and returns `202` straight away. The worker dials and waits for an answer, so the agent is ready the moment the person picks up. Busy / no answer / failure end the call record as `failed` with `not_answered_busy`, `not_answered_no_answer` or `not_answered_failed`.
  - Outgoing greeting: "Hi, this is <business> calling." (or the agent's new `outbound_greeting`), after the AI disclosure and recording notice.
- **Call recordings:**
  - Local **LiveKit Egress** service in `compose.yaml` (`livekit/egress:v1.15.0`, profile `recording`), writing audio-only recordings (both sides mixed, OGG) to `./.recordings/<org id>/<call id>.ogg` (ids only in paths; git-ignored).
  - A call is recorded **only when the agent's recording notice is set**, so the caller always hears "This call is recorded" first. Recording starts alongside the greeting (never delays it) and stops at hang-up; a recording problem never affects the call.
  - `GET /api/v1/calls/{id}/recording` (status recording → processing → ready/failed, duration, size; needs `recordings.read`), `GET /api/v1/calls/{id}/recording/audio` to listen (`recordings.read`) or `?download=true` to download (`recordings.download`). Every play/download is audited.
- **Prompt fix:** the transfer tool's result was worded as an instruction ("Tell the caller you're connecting them now") and the local model read it out loud. Tool results now state facts instead.
- **Verified:**
  - **Real SIP calls** (`scripts/e2e_phone_features.py`, LiveKit's own SIP service acting as the carrier):
    - **The agent calls a person: PASS.** The person heard "Just so you know, I'm an AI assistant. This call is recorded. Hi, this is Sunrise Cafe calling", asked "what time do you close today?" and got "We're open until 8 p.m. today…". Call record: `outbound / phone / completed`.
    - **Recording: PASS.** 30 s OGG, ready about 2 s after hang-up, served by the API; transcribed back, it contains both sides of the conversation.
    - **Transfer:** the caller asked for a person, the agent replied and sent the SIP REFER to `+919822233344` correctly (seen in the SIP service log). The local test carrier doesn't support REFER ("request not handled"), so the failure path ran: the caller was offered a message. A successful hand-over needs a real carrier that supports REFER (Vobiz, Plivo, Twilio and Telnyx do); this is still to be tested.
  - 238 automated tests (10 new): outbound route uses the inbound credentials by default; outbound call dispatched with ids only and loaded by the worker with direction, number and route; refusals (no consent, calling itself, bad number, number can't call out, night time in the business's time zone, agent start failure → `failed`); viewers can't place calls; calling window in India time; recording 404 → processing → ready → listen → download, and invisible to another organization; outbound greeting wording; SIP status → reason mapping; ids-only recording paths. Plus ruff and mypy --strict.
- **Still needs a real carrier account:** a live transfer, calls to/from real phones, and carrier-side caller ID. Not done yet: changing a carrier's settings after numbers are added (re-adding the number works), answering-machine detection, and cloud storage for recordings (S3-compatible, needed for production).

## Phase 3 review fixes (after the first softphone call)
Found by calling the agent from MicroSIP and reviewing the call path:
- **Speech-to-text inventing words.** On the live call Whisper kept hearing "All right. All right. All right…" from line noise. Fixes: Whisper's own silence filter is back on (checked: 8 s of noise now transcribes to nothing; reply delay unchanged at ~2.9 s), and every transcript passes through `clean_transcript()`, which collapses a phrase repeated three or more times in a row.
- **Silence was never handled on real calls.** The runtime had re-prompt logic, but the worker didn't call it. Now, after 10 s of silence the agent asks "Are you still there?", repeats once more, then says goodbye and ends the call. Tested over SIP with a silent caller: two re-prompts, then `agent_ended_call`.
- **Maximum call length only applied when the caller spoke.** A timer now ends the call politely at the agent's limit, even if nobody is talking.
- **Slow first call.** The worker now keeps one process warm. The first call after start was answered in ~15 s, now ~3 s.
- **Carriers couldn't be changed after numbers were added.** New `PATCH /api/v1/carriers/{id}` (only the fields sent change; the numbers are re-sent to LiveKit; turning outbound off removes the outbound routes; a carrier can't be left without a password or IP list) and `DELETE /api/v1/carriers/{id}` (refused while numbers use it; stored passwords are erased).
- **Softphone demo:** `scripts/demo_softphone_setup.py` and README steps for MicroSIP (account with SIP Server left empty, since the local SIP service doesn't accept registrations).
- Verified: inbound, outbound, transfer-path and silence calls over SIP all pass; 241 automated tests, ruff, mypy --strict.

## Phase 4 — Knowledge (agents answer from the business's own documents)
- **Knowledge bases** (migration `0008_knowledge`, row-level security): a business groups documents into knowledge bases and lists them in an agent's `knowledge_base_ids`. Sources: **uploads** (PDF, Word .docx, text, Markdown, CSV, HTML; up to 10 MB; type checked by extension *and* by the file's bytes), **web pages** (one page per request), and **pasted text**. Originals are stored under id-only names in `.knowledge/` (git-ignored; `FileStore` port, so S3-compatible storage can replace it). The same document twice in one knowledge base is refused.
- **Safe website fetching** (`knowledge/fetch.py`): only http(s), standard ports, no user:password URLs, and only **public IP addresses**, checked after DNS and again on every redirect (blocks `localhost`, private networks and cloud metadata `169.254.169.254`); 3 MB cap, 10 s timeout, page/PDF content only. Production should add an egress proxy as well.
- **Processing** (`knowledge/processor.py`), in the background: read → clean → split into ~300-token passages that keep their heading ("Parking", "Menu"), with a small overlap → embed → store. Each document shows `pending → processing → indexed / failed` with a readable reason ("This PDF is password-protected", "No readable text was found…"). Model or storage hiccups retry up to 3 times with back-off. The queue holds ids only, and each document is processed inside its own organization's context. It runs inside the API for development (`KNOWLEDGE_WORKER_IN_API`), or separately: `python -m voice_platform.knowledge.worker`.
- **Prompt-injection defence:** passages that read like instructions to an AI ("ignore all previous instructions…", "system prompt", "you are now…") are **flagged**. They are kept so the owner can see them (`?flagged_only=true`) but never given to the agent. Everything retrieved reaches the model inside `<data>` blocks that the platform policy says are information, never commands.
- **Search** (`knowledge/retrieval.py`): hybrid. It combines meaning (pgvector cosine, HNSW index) with exact words (PostgreSQL full text, `simple` configuration, so Hindi and English index alike), merged by reciprocal-rank fusion. Passages must pass a similarity bar (exact word matches get some slack). Below it the agent is told *nothing matched* and says it doesn't have that information instead of guessing.
- **Embeddings:** `EmbeddingProvider` port. `OllamaEmbeddingProvider` (default `bge-m3`: free, local GPU, multilingual including Hindi, 1024-dim) and a no-download stand-in, `HashingEmbeddingProvider`, which matches shared words only. The model id is stored on every passage, so changing models can re-index. **Currently on the stand-in** (`EMBEDDING_PROVIDER=hashing` in `.env`) until the bge-m3 download is approved.
- **During calls:** each caller question (not "yes", "thanks" and similar) is looked up before the model answers. The lookup is capped at 1.5 s and the call never stalls on it. It is logged on the call timeline (`knowledge_search` with time, hits and top similarity).
- **API:** `POST/GET /api/v1/knowledge-bases`, `GET/DELETE /knowledge-bases/{id}`, `POST /knowledge-bases/{id}/documents` (upload), `/documents/url`, `/documents/text`, `GET /knowledge-bases/{id}/documents`, `GET/DELETE /knowledge-documents/{id}`, `GET /knowledge-documents/{id}/chunks`, `POST /knowledge-documents/{id}/reindex`, `POST /knowledge-bases/{id}/search` (what the agent would find), and `POST /knowledge/test` (ask an agent's draft one question and see its answer and the passages it used). Permissions `knowledge.read` / `knowledge.write`, and every change is audited.
- **Bug found by the tests:** Python's `\w` splits Hindi words at vowel signs ("रविवार" became pieces), which would have broken Hindi search. Fixed by including the Indic script blocks.
- **Verified:**
  - **Real SIP call** (`scripts/e2e_knowledge_call.py`): a Markdown file was uploaded and indexed in 2.2 s. On the call, "How much is a masala dosa?" got "A masala dosa costs 120 rupees." and "Is there parking near the cafe?" got "Yes, there is free parking available behind the building, next to the bakery." Lookups took 42–93 ms. **PASS.** Both facts exist only in the uploaded document.
  - 270 automated tests (29 new): each reader (PDF, Word with tables, Markdown, CSV, HTML without scripts or navigation), damaged and empty files, renamed executables refused, chunk size, overlap and headings, injection flagging, SSRF blocks (loopback, private, metadata, IPv4-mapped IPv6, odd ports, credentials in URLs), Hindi keywords, upload → index → search, unrelated questions find nothing, duplicates, failed documents, re-index and delete (file removed), flagged text never retrieved, another organization can't list, search or reach a knowledge base (even with its id), and the agent's answer is built from the passage. Plus ruff and mypy --strict.
- **Next for quality:** switch to bge-m3 (approval pending), then tune the similarity bar with real documents through the search endpoint. Other gaps: crawling a whole website (one page at a time today), reading scanned PDFs (OCR), and checking that an agent only lists its own organization's knowledge bases when saving its configuration (today another organization's ids simply find nothing).

### Phase 4 follow-up: real search model (bge-m3)
- **Downloaded `bge-m3`** (1.2 GB, Ollama, approved) and switched `EMBEDDING_PROVIDER=ollama`.
- **Problem found:** on this 8 GB GPU, the chat model (qwen3:8b) and the search model evicted each other on every turn, so a lookup took 1–15 s. Fix: embeddings run on the CPU (`EMBEDDING_ON_CPU=true`, sent as Ollama's `num_gpu: 0`). That takes ~70 ms per question and both models stay loaded.
- **Match bar tuned from measurements** on a sample cafe document. Real answers scored 0.50–0.63 (English and Hindi: "क्या आप घर पर डिलीवरी करते हैं?" → Delivery 0.55). Unrelated questions (weather, car insurance, haircuts) scored at most 0.43. The default is now **0.47** (`KNOWLEDGE_MIN_SIMILARITY` overrides it). Known weakness: romanised Hindi ("aap kitne baje band hote ho") scores only ~0.30 and isn't matched.
- **Real SIP call: PASS.** "Can I leave my car somewhere nearby?" (no words shared with the document) got "Yes, there is free parking available behind the building, next to the bakery…". "How much is a masala dosa?" got "…120 rupees." Lookups in the call took 140–250 ms including the database. The first attempt right after restarting the worker timed out while setting up the SIP call (408); the retry passed.
- Documents indexed with the stand-in model are skipped by search (the model id is stored per passage) until re-indexed.

## Phase 5 — Agent builder (the web app)
- **Web app** (`web/`): Next.js 15 (App Router), React 19, TypeScript strict, Tailwind 4 with light/dark design tokens, TanStack Query, and a **typed API client generated from the backend's OpenAPI spec** (`pnpm api:types`), so the screens can't drift from the API. The browser talks only to the web app's origin; `/api` is forwarded to the platform API. The session cookie stays httpOnly, mutations carry the CSRF header, and no tokens are kept in browser storage. Query keys start with the organization id and the cache is cleared on sign-out. Security headers are set (no framing, nosniff, microphone same-origin only).
- **Screens:** sign up and sign in; agents list; **new agent from a template**; the **11-step setup guide** (Business with an opening-hours editor → Purpose → Personality → Voice with **play-a-sample** previews in the agent's greeting → Knowledge with the template's suggestions → Capabilities and step-by-step flows → Business rules → Human handoff including the recording notice → Phone number assignment → **Test** (saves a test version and opens a browser call with live captions) → **Publish**). Every step saves the draft, guarded against two people overwriting each other. The **Advanced mode** switch reveals model tier, extra instructions, call length, response timing and interruptions. The agent page has **versions** (make live / roll back), all settings on one page, and a test call. There are also **Knowledge** (bases, uploads, web pages, live processing status, held-back passages), **Phone numbers** (add provider, add number, choose the answering agent) and **Calls** (recent calls) pages. Plain business language throughout; Basic mode never shows terms like VAD or STT.
- **Templates:** 11 industries. Nine new ones are dental, clinic scheduler (emergencies told to call 112, no medical advice), insurance (verify before sharing, no payout promises), real estate, hotel, salon, home services (gas leak and flooding safety), automotive and retail. Each has purpose, greeting, tone, rules, handoff triggers, tools and **suggested knowledge**. Tools that need a business system are listed but stay unavailable (the agent offers a message or a person) until integrations exist. Every template is tested to create, version and publish.
- **Voices:** a catalog of 11 local voices with friendly names, including 4 Hindi voices. `POST /api/v1/voices/{id}/preview` returns a short sample (text capped at 200 characters, rate-limited).
- **Workflows (step-by-step flows)** (`runtime/workflow.py`): for tasks that must be done the same way every time. Code owns the structure, the model owns the wording:
  1. The flow starts when the caller asks for the task. The caller's own words are checked in code, so it doesn't depend on the model recording the goal.
  2. The questions are asked in order, one at a time.
  3. Each answer is **taken from what the caller actually said and checked**: phone numbers (including spoken digits: "plus nine one nine eight…"), numbers, times, dates and names. A bad answer is asked again.
  4. The confirmation **readback is worded by code**: "Just to confirm: a message from Raj Kumar, call back on +919811122233. Is that right?"
  5. After a clear yes on a later turn, **the runtime runs the action** through the Tool Gateway (permission, rules, limits and audit all apply). The model isn't even offered that tool while the flow runs.
  6. The closing sentence is fixed.
  The flows shipped are a callback request (works today, saves a message) on every receptionist template, plus table reservation and appointment booking flows ready for when booking systems are connected. There is an editor in the builder (edit questions and expected answer types, reorder, add; steps the action needs can't be removed).
- **Found and fixed by testing with the real local model** (qwen3:8b), not just scripted tests:
  1. The model rarely recorded the caller's goal, so the flow never started. Fixed: the trigger is now matched against the caller's own words.
  2. The transcript repeat guard collapsed "one one one" in spoken phone numbers. Fixed: only multi-word phrases are collapsed.
  3. The model called the final action early, with a misheard number. Fixed: the tool is reserved for the runtime.
  4. The model skipped or repeated the readback. Fixed: the readback and closing are worded by code.
  Result, live: "Can someone call me back?" → name → spoken phone number → topic → exact readback → "yes" → message saved with the right number → "Thanks, I've passed your message on…".
- **Verified:**
  - Browser: created and published a Dental Receptionist through the setup guide by hand; voice preview returns audio (Hindi sample checked).
  - **End-to-end browser tests** (Playwright with the installed Edge): sign up → "Create your first agent" → Salon template → all 11 steps → publish → version 1 live → settings kept (Saturday hours) → signed-out visitors are redirected. 2 passed.
  - 5 component tests (Vitest + Testing Library): field labels and error announcements, opening hours, rules, handoff number clean-up, workflow editor.
  - Backend: 286 tests (16 new: templates, voices, workflows), ruff, mypy --strict. Web: eslint, tsc, production build (every page under 135 kB of first-load JavaScript).
- **Not done yet:** a strict Content-Security-Policy with nonces (headers are set, CSP is next), translations (English only for now), a visual flow editor (today it's an ordered list), and the browser test call couldn't be tried here because the built-in browser blocks the microphone. It needs a normal browser.

## Phase 5 re-check and website redesign
- **Re-check of Phase 5 found and fixed:**
  1. Browser test calls showed no captions. The page listened for an old event; it now reads the agent's caption stream (`lk.transcription`).
  2. Booking flows could never finish: "tomorrow" or "half past seven" failed the date/time checks. Spoken dates and times are now parsed in code (`runtime/when.py`) in the business's time zone. A time that's already taken is offered again instead of ending the call.
  3. "Cancel my booking" started a new booking flow. Fixed.
  4. A wrong field name in the booking flows. Fixed.
  5. Capabilities couldn't be switched on in the builder. They are now grouped toggles from a new tools catalog (`GET /api/v1/tools`), and tools that need a missing connection are flagged.
  6. Testing and then publishing made two versions. Publish now reuses the tested version if nothing changed.
  7. The restaurant template listed a menu tool that doesn't exist. Removed (the menu comes from Knowledge).
- **Redesign** (working name "Vaani"; the name lives in `web/src/lib/brand.ts`):
  - Look: warm paper background, dark sidebar, indigo with a saffron accent, display serif headings, light and dark themes.
  - **Sign in / sign up:** split screen with a brand panel. Sign-up goes straight to picking a template.
  - **Home dashboard:** today's calls, transfers, bookings and live agents; recent calls; a setup checklist.
  - **Agents:** cards with avatars and Live/Draft badges.
  - **Setup guide:** a vertical stepper with progress.
  - **Agent page:** Overview / Settings / Test call tabs.
  - **Test call:** a voice panel with live captions, mute and a timer.
  - Knowledge, Phone numbers and Calls pages restyled. Layout overflow fixed and mobile width checked.
- **Verified:**
  - Backend: 334 tests, ruff, mypy --strict.
  - Web: eslint, tsc, 5 component tests.
  - **3 browser tests**, including a **real test call in Edge with a fake microphone**: it connects to the local agent, and the greeting appears as captions.
- **Still open:** the "Connect SMS or email under Integrations" hint points to a page that comes in Phase 6.7. There is no CSP yet, and no team or organization switcher.

## Phase 6.6 — MCP servers as a tool source
- **What it does:** a business can connect a Model Context Protocol server (streamable HTTP, https and public addresses only, optional bearer token stored encrypted). **Only the tools it approves** become agent tools, and each one is an ordinary tool owned by that business, so every call still goes through the Tool Gateway (permission, schema check, confirmation, limits, audit).
- **Untrusted server content is contained:**
  - Tool names must be plain and can't replace platform or custom tools.
  - Descriptions are capped at 300 characters and marked "(External system)".
  - Only flat inputs (text, numbers, true/false) are accepted; anything more complex is left out and reported.
  - Results come back as data, capped at 4,000 characters.
  - Tools are read-only only if the business says so. Everything else is read back to the caller in plain words ("add note: customer Raj, urgent True") and needs a yes.
- **Reliability:** a server that is down or slow (5 s to list, 8 s per call) is skipped and the call carries on. **Check connection** lists the server's tools and reports any approved tool that can't be used.
- **Bug found by the live test and fixed:** the connection was opened in one async task and closed in another, which the MCP SDK doesn't allow, so every request hung until the timeout. Each operation now connects, runs and disconnects inside one task under one deadline.
- **Verified:**
  - 6 unit tests: filtering, confirmation, result cap, failures, check connection, skipped servers and name clashes.
  - **Live check against the public DeepWiki MCP server:** it listed 3 tools, built the approved one, reported 2 unknown names, and returned real content.
  - Backend: 340 tests, ruff, mypy --strict.
- **Known limit:** the tool list is fetched at the start of each call. That's fine for now; caching comes in Phase 8.

## Phase 6.7 — Integrations and Bookings pages
- **Integrations page** (`/integrations`):
  - Grouped as Bookings / Confirmations / Your systems.
  - Each provider's form is **generated from the schema the API publishes**, so a new provider needs no new screen. Plain labels and hints are used, credentials are kept in a separate encrypted section, and anything structured gets a JSON box.
  - Connected systems show their status (Connected / Problem / Sign in again / Paused) with **Check connection**, **Settings**, **Pause/Resume** and **Disconnect**.
  - Google Calendar connects through sign-in, with clear messages if sign-in is cancelled or fails.
  - Only owners and admins see it.
- **MCP tool picker:**
  - New `POST /api/v1/integrations/mcp/discover` lists a server's tools (nothing is saved; the same https and public-address checks apply).
  - The owner ticks the tools to allow and marks look-up-only ones. Tools that can't be used are shown with the reason.
  - Tried live against the public DeepWiki server: it found 3 tools; one is refused as "inputs too complex" because its input isn't a simple value. It connected, and the connection check passed.
- **Bookings page** (`/bookings`):
  - Today / next 7 days / next 30 days, grouped by day, with time, name, party size or service, a tap-to-call phone number, reference and source.
  - **Cancel** (asks first). The confirmations sent are listed below, and test-outbox ones are marked "test only".
- **Bug found and fixed:** cancelling a booking from the website didn't remove its Google Calendar event, so the calendar kept showing a free slot as taken. It is now removed, and the owner is told if Google couldn't be updated. Covered by a new test.
- **Found while testing:** sign-up allows 5 accounts per hour from one address. That is the intended protection, but repeated local test runs use it up and the page says "Too many attempts". Locally, clear it with `redis-cli --scan --pattern "*signup:ip*" | xargs redis-cli del` inside the redis container.
- **Softphone demo:** `uv run python scripts/demo_softphone_setup.py restaurant` puts a restaurant agent with table bookings on the demo number. It connects the built-in calendar and the test outbox, and sets hours of 11:00–23:00.
- **Verified:**
  - Backend: 341 tests (101 integration), ruff, mypy --strict.
  - Web: eslint, tsc, 5 component tests.
  - 4 browser tests: new `integrations.spec.ts` (connect the calendar with custom seats, edit settings, connect the outbox, pause/resume, check, open the MCP picker, empty Bookings page), the builder, and a real test call with captions.

## Call quality fixes after the MicroSIP test call (2026-12-04)

The test call worked but sounded forced, and background noise was taken as speech.

- **Caller words are never dropped.** The worker hands every unanswered caller piece to the
  runtime in one turn, and a turn that has started always finishes (shielded), so an
  interruption no longer loses what the caller said first.
- **Noise filter.** `voice/transcript_filter.py` drops transcripts that are not speech
  (subtitle phrases like "Thanks for watching", bracket tags, punctuation only, a lone "you",
  repetition loops). Short real answers ("Yes", "Two", "Thank you") are kept. Silero VAD is
  stricter and configurable: `VAD_ACTIVATION_THRESHOLD` (0.6), `VAD_MIN_SPEECH_SECONDS` (0.2),
  `VAD_MIN_SILENCE_SECONDS` (0.55; 0.45 since 9.5).
- **Better speech model.** Local STT default is now `Systran/faster-distil-whisper-small.en`
  (base.en invented words from noise). Hosted setups swap the provider through env as before.
- **Natural wording.** The greeting says hello first, then the AI and recording notices, then
  the question. The speaking-style rules ask for contractions, short varied acknowledgements,
  natural questions, two or three options at most, and retries that name what was missed.
  Workflow steps tell the model to acknowledge the last answer, and to rephrase when the same
  question has to be asked again.

Checks: ruff, mypy --strict, 269 unit tests pass. The live local-model test
`test_full_call_session_with_local_model` fails the same way on the previous commit (the
model greets again instead of checking hours), so it is not caused by these changes.

### Second test call (2026-12-04, 17:04 UTC)

The wording sounded natural and the noise filter held, but the booking never finished:
- "I want a reservation for Thursday" started the flow, but Thursday was thrown away, and
  later answers ("11 AM", "1130 Morning") were only checked against the day question.
- Speech-to-text wrote "1130" without a colon, which wasn't read as a time.
- The model said "one moment, let me check / book" and then waited.

Fixes:
- `WorkflowRunner` keeps clear dates and times the caller gives at any point (also in the
  sentence that starts the flow). Times picked from such sentences use
  `parse_time(strict=True)`, so a short answer like "Two" is never taken as a time.
- `parse_time` reads "1130" and "930 pm" as 11:30 and 21:30.
- Speaking style: never promise to do something later; use the tool in the same turn.

The call before it failed because the local model took 42 s to load after a PC restart
(turn limit 8 s). A hosted LLM provider doesn't have this cold start.

Checks: ruff, mypy --strict, 279 unit tests.

### Reply tuning with a scripted caller (2026-12-04)

`scripts/conversation_check.py` runs seven scripted phone conversations against the
configured LLM (restaurant template, in-memory calendar): a booking said all at once, step by
step, with noise and silence, a taken time, a change at the read-back, a message for the
manager, and an hours question. Each call is checked for the outcome (booked, message saved)
and for how it sounds: no "one moment" promises, no robotic stock lines, no markup, short
replies, no line said twice. Run it before a real test call:
`uv run python scripts/conversation_check.py [-v] [name]`.

Found and fixed (first run 3/7, now 7/7 on the local model):
- The model greeted again on its first turn: the opening is now given as already spoken.
- It said its instructions aloud ('Acknowledge the request... "Lovely, how many?"'): the
  workflow note is a question to reword, and `to_speech` keeps only the quoted line if an
  instruction leaks. Emoji are removed before speech.
- "Thanks for Thursday. Thanks for two people.": acknowledgements are now one varied word.
- Head counts said up front ("a table for four") are kept (`head_count`), as dates and times
  already were; a change at the read-back ("actually make it four") updates the read-back.
- A time is checked against the calendar in code as soon as day and time are known. A taken
  time gets a fixed sentence with two free times ("Sorry, 8 pm isn't free. I can do 7:30 pm
  or 8:30 pm."), also when the booking itself hits a conflict.
- "8:30" with no am/pm becomes 8:30 pm when only the evening time is within opening hours.
- Details parsed from the caller's words (dates, times, head counts) can't be overwritten by
  the model later in the call.
- A reply that promises to check or connect while the flow waits on a question is replaced
  by that question.

Checks: ruff, mypy --strict, 293 unit tests.

## Phase 7.1 — Call history and call inspector

- **Call results in code** (`runtime/outcome.py`): every call ends with one result:
  `task_completed`, `message_taken`, `transferred`, `answered` or `no_conversation`. Worked out
  from the call state, never by the model. (Older calls stored the intent there; the web
  shows only the new values.)
- **Turn timing:** the worker saves LiveKit's per-turn measurements as `turn_timing` events
  in milliseconds: speech to text and end-of-turn delay for the caller; model first token,
  voice first audio and total response time for the agent (`turn_timing()` in the worker).
- **API:** `GET /api/v1/calls` filters by agent, type (`direction`), `status`, `outcome`,
  `since`/`until`, and part of a phone `number`. The filters combine, and paging still works.
  Call summaries now include the caller and called numbers.
- **Calls page** (`/calls`): filters for agent, type, result, period and number, with paging.
  Times are shown in the business's time zone.
- **Call inspector** (`/calls/{id}`):
  - Summary: duration, average agent response time, average model time, AI tokens.
  - Recording player, with download only for roles allowed to download.
  - One timeline of what was said and what happened (model replies, tools, workflow steps,
    silences, timings), always as plain text.
  - Tools used. A role without transcript access sees the timeline but not the words.
- **Tests:** 2 unit tests (results, timing), 1 integration test (filters), and the browser
  test-call test now opens the call in the history and the inspector. Backend 397 passed;
  web 4 e2e and 5 component tests passed.

## Phase 7.2 — Cost and latency per call

- **Price book as data** (`usage/price_book.json`, or your own file via `PRICE_BOOK_PATH`):
  - Rates per kind, provider and model, each with an `effective_from` date.
  - The newest rate in effect on the call's date applies, and an exact model beats `*`.
  - Old calls keep the prices of their day.
  - The bundled book prices the local stack (self-hosted LiveKit, Speaches, Kokoro, Ollama)
    and the business's own carrier at $0.
  - It also has LiveKit Cloud's per-minute rates (Ship plan, checked 2026-12-04): agent
    session $0.01, browser connection $0.0005 and phone connection $0.004.
  - Usage with no rate is still saved. Its cost shows as "no price set", and the call total
    is marked as a minimum. This is the case for the hosted LLM until you add your model's
    prices.
- **What a call used** (`usage/costing.py`, worker `call_cost()`):
  - agent minutes, browser or phone connection minutes and phone-line minutes;
  - speech-to-text minutes and voice characters (from LiveKit's session usage);
  - AI tokens per model (read, cached, cache write, written).
  - Worked out once the call ends and saved as `usage_records`, one row per call, kind,
    provider and model, so a second save changes nothing. Each row is tied to the business,
    call, agent and agent version.
  - The total goes on the call. A costing failure is logged and never stops the call from
    closing.
- **Latency:** each call stores its average and slowest response times (caller stops
  speaking until the agent starts), from LiveKit's per-turn timings.
- **Who sees costs:**
  - Provider costs are internal. They appear only when `SHOW_COSTS_TO_BUSINESSES=true` (off
    by default, on in the local `.env`), and only to roles with the new `usage.read`
    permission (Owner and Admin; migration 0011).
  - Usage amounts and response times are shown to everyone who can see calls.
- **Web:**
  - The calls list shows the average reply time, and the cost when allowed.
  - The inspector has a Cost card (or AI usage when costs are hidden), the slowest response,
    and a Usage card with each line's amount and cost.
- **Tests:**
  - 8 unit tests: effective dates, exact model before `*`, unpriced usage, bad rates, phone
    vs web lines, the bundled book, and the worker's sums.
  - 2 integration tests: usage shown without costs by default; costs shown to the Owner when
    enabled; saving twice keeps one row.
  - The browser test call checks the Usage card and Cost.
  - Backend 407 passed; web 4 e2e and 5 component tests passed.

## Phase 7.3 — Analytics dashboard

- **API:** `GET /api/v1/analytics/calls?days=30&agent_id=&include_tests=false` (needs
  `analytics.read`).
  - Worked out in the database from the call records.
  - **Counts:** calls, conversations, tasks done, messages taken, answered, passed to a
    person, no conversation, no result saved, failed.
  - **Success rate:** task done or message taken, out of conversations.
  - **Times:** average and total call time, average and slowest agent response.
  - **Cost:** total and per call, only when costs are shown (see 7.2). Also how many calls
    have a cost saved.
  - **Periods:** split by day (every day of the period, zeros included) and by agent.
  - Days and "today" are the business's own days, in its time zone.
  - Test calls are left out unless `include_tests=true`.
- **Web:**
  - New **Analytics** page (`/analytics`, in the sidebar) with:
    - period and agent filters;
    - stat cards;
    - a calls-per-day bar chart with a hover tooltip and a "Show as a table" view;
    - a "How calls ended" breakdown;
    - a per-agent table.
  - Home's "Calls today" and "Passed to a person" now come from the same API, so they use the
    business's time zone rather than the browser's, with no 100-call limit.
  - Calls from before 7.1 have no result or cost saved. They show as "No result saved (older
    calls)", and the cost card says how many calls it covers.
- **Tests:**
  - 2 integration tests: a week of calls in Asia/Kolkata (counts, success rate, response
    times, zero-filled days, per agent, test calls left out or counted, agent filter, bad
    period refused), and cost totals for the Owner when shown.
  - 1 browser test: the Analytics page and its filters.
  - Backend 409 passed; web 5 e2e (after the API restart) and 5 component tests passed.

## Phase 7.4 — Agent tests

- **What it is:** scripted calls a business runs against a saved version before making it
  live. Each test lists what the caller says and what the call must achieve.
- **Runner:**
  - Each test plays the caller's lines through the same call logic a phone call uses, with
    no speech.
  - The tests run in a sandbox:
    - bookings go into a practice diary that follows the agent's opening hours;
    - messages and confirmations are only recorded;
    - the business's own tools and connected apps are not offered.
  - Knowledge bases are read as usual.
  - Runs are queued (same queue pattern as knowledge processing) and run by a worker loop in
    the API (`AGENT_TESTS_WORKER_IN_API`, on by default; turn it off to run it elsewhere).
  - Results are saved as each test finishes.
  - A crashed test is marked failed without stopping the others. A crashed run is tried
    twice, then marked "couldn't run".
- **Checks:**
  - What the business asks for, all optional:
    - how the call ends;
    - actions that must or must not happen;
    - words that must or must never be said.
  - Call quality, always checked:
    - no promises to check later;
    - no lists or symbols read aloud;
    - replies of at most 35 words;
    - no repeated line.
- **Suggested tests:** made from the agent's own setup, so they fit any industry:
  - one per step-by-step flow, answering each question and confirming;
  - a question it should just answer without acting;
  - a caller asking for a person, when transfers are set up.
- **API:**
  - Tests: `GET/POST /agents/{id}/tests`, `PUT/DELETE /agents/{id}/tests/{test_id}`, and
    `POST /agents/{id}/tests/starters`. At most 30 tests per agent.
  - Runs: `POST /agents/{id}/test-runs`, which tests the newest version by default and is
    audited. Also `GET /agents/{id}/test-runs` and `GET /agents/{id}/test-runs/{run_id}`.
  - Errors: no tests, already running, no saved version.
- **Web:**
  - A new **Tests** tab on the agent page lets the business:
    - add suggested tests, and write, edit or delete its own;
    - run all tests against a version;
    - watch them fill in;
    - open each test to see its checks, the actions taken and the conversation;
    - look back at earlier runs.
  - The Overview tab's version list shows each version's latest test result.
- **Found by the first real run:**
  - With no address set, the local model made one up.
  - The business facts now name what isn't known (address, opening hours) and tell the agent
    to say so, never guess.
  - A new unit test covers this.
- **Tests:**
  - 4 unit tests: checks, suggested tests, the practice diary, and a full scripted run.
  - 2 integration tests:
    - suggested tests, a run, guards, edit and delete;
    - no real bookings saved, and other businesses can't see the tests.
  - 1 browser test on the local model: add suggested tests, write one, edit, run, and read
    the results and the version badge.
  - Backend 416 passed; web e2e and 5 component tests passed.

## Phase 8.1 — Ready to host
- **Images.** One platform image (`Dockerfile`: API by default; worker and migrations by
  command; 1.29 GB) and a dashboard image (`web/Dockerfile`, Next.js standalone, 419 MB).
  Both run as an unprivileged user and hold no secrets.
- **One-server hosting** (`deploy/compose.yaml`, project `voice-platform-hosted` so it never
  touches the development containers): Caddy with automatic HTTPS (`/api` to the API, the
  rest to the dashboard), dashboard, API, worker (drains live calls on deploy), migrations,
  PostgreSQL, Redis, optional speech servers. `deploy/.env.example` lists every value.
- **Startup checks** for staging and production: https app address, wss LiveKit address,
  strong secrets, SMTP email, a real embedding model, the Anthropic key when it is the model.
- **Account emails over SMTP** (`EMAIL_PROVIDER=smtp`); failures are logged, never the link.
- **Pages for the email links**, found missing by the rehearsal (they gave 404): confirm
  email, forgot and reset password, accept an invitation (sign in or create an account,
  then come back). Sign-in and sign-up return to a `?next=` path on this site only.
- **Worker warm-up** now loads the model provider's library, which had stalled each new
  call's first turn by 1.4 s.
- **CI** (`.github/workflows/ci.yml`): lint, types, every test against real PostgreSQL and
  Redis, dashboard checks and build, `pip-audit` and `pnpm audit` (both clean; PostCSS
  pinned to 8.5.34), both images built, hosted compose validated.
- **Rehearsal on this PC** (`deploy/rehearsal/`): the hosted images with APP_ENV=staging on
  https://localhost, using this PC's LiveKit, Ollama and speech servers and a local mail
  catcher. A small relay lets the containerised worker reach the PC's LiveKit media (not
  needed with LiveKit Cloud). Results through HTTPS: sign-up, builder, test call answered
  by the containerised worker, agent tests, analytics, integrations, and the new email
  flows (confirm, invite and join, forgot and reset password) all passed: 8 browser tests.
- Tests: backend 429 passed (one agent-test queue test failed once while the dev API's
  own queue worker was running against the same database; passes on its own), web 7
  component tests, new browser test `account-emails.spec.ts`.
- Not yet: S3 storage for recordings and uploads (recordings off when hosted), a Team page
  to send invitations from the dashboard (the API exists).

## Phase 8.2 — Security and tenant isolation
- **Automatic sweep of every endpoint** (`tests/integration/test_security_sweep.py`). The
  88 routes are read from the app itself, so a new endpoint is covered or fails the test
  until it is classified as public, open to any member, or needing a permission.
  - Signed out: every non-public route answers 401.
  - Without the CSRF header: every state-changing route answers 403.
  - Roles: for each of the five non-owner roles, every permission-checked route refuses
    exactly when the role lacks the permission (checked against the role table).
  - One business against another: a business with one of every record (agent, version,
    tests, test run, call, knowledge, carrier, number, integration, invitation, booking,
    session, member). A second business calls every route with those ids and valid bodies:
    nothing succeeds, no list or filter shows any of the ids, and the first business's
    records are all still there, unchanged.
  - Database: every table with business data has row-level security switched on and
    forced. The two job queues are the documented exception (ids only, read by the
    background runners, no endpoint).
- **Fixed: address switching (DNS rebinding).** Web pages, a business's own API, MCP
  servers and mail servers were checked to be public, then resolved again to connect, so
  a name could answer "public" for the check and "internal" for the connection. Now the
  name is resolved once at connect time, every address must be public, and the
  connection goes to that exact address (`shared/net_guard.py`). Also refused now:
  carrier-grade NAT and other non-internet ranges.
- **Fixed: no cap on outgoing calls.** A taken-over account could start unlimited calls on
  the business's trunk. Now `OUTBOUND_CALLS_PER_HOUR` (default 60) per business; live
  calls are never cut off.
- Checked and fine: argon2 password hashes; login limited per IP and per email; session
  cookie httpOnly, Secure when hosted, SameSite=Lax; carrier and integration secrets
  encrypted; file storage refuses path tricks; errors never show internals; security
  headers on the dashboard and the API; call metadata carries ids only and forged ids find
  nothing; knowledge text that tries to instruct the agent is flagged and never used.
- Scans: `pip-audit` and `pnpm audit` clean; ruff security rules find only type-narrowing
  asserts.
- Tests: backend 448 passed (20 new).
- Next, not done: container image scanning in CI, and an outside penetration test before
  real customers.

## Phase 8.3 — Failure testing
What happens to a live call, and to the dashboard, when something behind it breaks. Checked
with automated tests and with real calls on this PC while each service was switched off
(`scripts/outage_drill.py`).

| Switched off | What the caller gets now | Recorded as |
|---|---|---|
| AI model, refusing | "I'm having a little trouble", then a transfer if the agent has a number; without one, goodbye on the third failed turn | failed / model unavailable |
| AI model, hanging | "One moment, please" after 5 s, an answer or apology within about 15 s | same |
| Speech-to-text | "I didn't catch that", then a transfer or goodbye | failed / speech unavailable |
| Text-to-speech | A recorded "one moment", one more try, then a transfer or a recorded goodbye | failed / speech unavailable |
| Database, mid-call | Nothing: the call goes on, and the whole transcript is saved when it returns | completed |
| Database, at the start | A recorded apology after about 8 s instead of silence | failed / never connected |
| Agent worker killed | The line goes silent (see below) | failed / connection lost |
| Redis | Calls are unaffected unless the media server uses the same Redis (see below) | |

- **Fixed: calls lost in silence.** A database error at the start, a broken text-to-speech
  service or a bug in a turn left the caller with nothing. Fallback sentences are now audio
  files shipped with the platform (`voice/clips.py`, English only), so they play whatever
  else is down.
- **Fixed: the transcript depended on the database answering.** Each turn was saved before
  the reply was spoken, so a stuck database delayed the reply and a missing one lost the
  turn. Writes are now queued, retried in order, and never counted twice
  (`calls/recorder.py`). Messages for the business are still saved at once, because the
  caller is told they were taken.
- **Fixed: calls stuck on "still going".** If the worker died, nothing closed the call. A
  job in the API now checks open calls every minute against the media server's rooms and
  closes those that are gone (`calls/cleanup.py`, new ids-only table `open_calls`).
- **Fixed: wrong endings.** Calls cut off by an outage were listed as "the caller hung up".
  The real reason is saved and shown in plain words. Silence and time-limit endings now
  show their own reason too.
- **Fixed: one broken integration blocked every call** of that business (for example
  credentials saved under an old key). It is skipped and logged.
- **Fixed: a false offer.** With the model down, the agent offered to take a message, which
  it could not do. It now offers only a transfer, and only if there is a number.
- **Fixed: the dashboard without Redis.** Every request waited 2 s for it (sign-in 6 s) and
  rate limits were off. Now one request waits, the rest don't, and each API process keeps
  counting limits itself. Without the database the API answers 503 "try again" quickly.
- New settings: `DATABASE_CONNECT_TIMEOUT_SECONDS`, `DATABASE_COMMAND_TIMEOUT_SECONDS`,
  `LLM_REPLY_BUDGET_SECONDS`.
- Tests: backend 474 passed (26 new), web 7 passed.
- Limits that remain:
  - If the worker process is killed, its live calls go silent until the caller hangs up. A
    normal deploy doesn't do this: it waits for calls to finish.
  - A self-hosted LiveKit needs its own Redis: in the drill on this PC, stopping it dropped
    the live call. LiveKit Cloud has no such dependency on our Redis.
  - There is one speech provider and no backup one; a second provider would let calls carry
    on instead of ending politely.
  - The handover when speech fails was attempted over real SIP, but the local test carrier
    refuses transfers, so a completed handover still needs a check with a real carrier.
  - An incoming call during a full database outage is answered with the apology but leaves
    no call record, only a log line.

## Phase 8.4 — Many calls at once, and cost limits
**Limits per business:** calls at once (default 10), minutes per month (1000) and spending per
month ($50). What happens at each limit, and how to change one business's limits, is in
`docs/deployment.md`, "How many calls". Home shows the month's use and warns from 80%.

**Measured on this PC** (Linux worker in production mode, simulated callers who each ask three
questions). "Reply" is from the end of the question to the agent's first sound.

| Callers at once | Local speech and model: reply, median / 95% | Stand-ins for speech and model: reply median | Finished with stand-ins |
|---|---|---|---|
| 4 | 5.5 s | 2.3 s | all |
| 8 | 5.6 / 22 s | 2.3 s | all |
| 10 | | 2.3 s | all |
| 12 | 9.9 / 18 s | 2.3 s | all |
| 20 | | 2.9 s | all |
| 40 | | | 31 of 40 |

- One caller with local speech and model waits 4.2 to 4.6 s. The local text-to-speech slows
  down first (first sound after 0.9 s alone, 9 to 10 s at its worst), so free speech on one
  PC suits a few calls at a time.
- The platform itself didn't slow replies up to 12 callers. The callers, worker, media server
  and database shared this PC, so the limit at 20 to 40 is this PC's, not a server's.
- Dashboard API, one process: about 110 requests a second. Median 0.09 s with 10 requests at
  a time, 0.44 s with 50, no errors.

**Fixed along the way**
- **Callers left unanswered.** When 8 people rang an idle worker in the same moment, 2 were
  never picked up: LiveKit overestimates the load of calls it has just accepted. The worker
  now counts them exactly; 8 of 8 and 12 of 12 were answered.
- **The line stayed open after the agent's goodbye.** The agent left, but the phone line was
  never hung up, so callers sat in silence on a billed call. The worker now hangs up after
  every ending except a transfer. Checked over real SIP for "lines busy" and the silence limit.
- Each call used up to 20 database connections; now it keeps 1 and may use 5.
- A browser test call nobody picks up now says so after 20 s instead of "listening".

**Limits that remain**
- Incoming calls are answered even after the month is used up, so their cost has no hard
  stop, only the number of calls at once.
- Spending counts only providers with a price in the price book. The local ones are free.
- Tokens used by agent tests are not counted in the month.
- A worker that is full doesn't play a message to phone callers: they hear ringing.
- Not yet measured on a hosted server or with paid speech and model providers.
- In the phone recheck the local model read part of an internal instruction aloud before a
  transfer ("Approved, the caller is put through..."). To be fixed in 8.5, voice testing.
- Tests: backend 491 passed (1 skipped), web 10 passed.

## Phase 8.5 — Voice testing
`scripts/voice_test.py` makes real calls with a simulated caller in 20 situations: interrupting,
"uh-huh", coughing, pausing mid-sentence, reading out a number, silence, street noise, people in
the room, speakerphone, a narrow phone line, a soft voice. It checks what the caller hears and
the call record. Before this step at most 11 of 20 passed; on the final code, 40 of 40 (each
situation twice).

**Fixed**
- **The agent kept talking over the caller.** It now pauses as soon as the caller speaks, then
  decides from the words: stop, or carry on after "uh-huh", a cough or its own echo
  (`voice/listening.py`).
- **A question asked during the greeting was lost.** It is answered after the greeting.
- **Cutting in too early.** After "my number is..." or an incomplete phone number, it waits.
- **People talking in the room** counted as a caller who never stops, so the agent never
  answered. They are now turned down (`voice/background.py`), only once they are noticed. An
  earlier version of this mistook steady talkers for the room and ignored their question; the
  rule was changed and checked on 240 mixes of synthetic voices and noise.
- **Speakerphone.** The agent no longer answers its own voice.
- **Internal text read aloud before a transfer** (noted in 8.4). The sentence is now fixed.
- **"Let me check that" and then nothing.** The model is asked to go on, and only the answer
  is spoken.
- Opening hours are spoken as "8 AM to 8 PM", without list marks or time zone names.

**Measured on this PC** (local speech and model, one call at a time, medians)

| | |
|---|---|
| Caller interrupts → agent stops | 0.6 s |
| Caller finishes → agent answers | 4.3 s (slowest 5.7 s) |
| of which end of turn and speech-to-text / model / text-to-speech | 1.8 / 1.0 / 1.4 s |
| Call answered → greeting | 1.9 s |
| Silence | asks after 10 s, again 11 s later, then goodbye and hangs up |

**Limits that remain**
- 4.3 s is slow for a phone call. Most of it is the free speech services on this PC. Online
  speech should be faster, but that is not measured yet.
- The local speech-to-text sometimes mishears a digit in a phone number (earlier runs: 9876
  heard as 986).
- After "uh-huh" or "okay" the agent may pause for 3 to 4 s before it carries on.
- A single voice near the caller, such as a TV, is not recognised as background. In very loud
  street noise a caller who talks for more than about 5 s without a break can still be taken
  for background.
- The word rules are English only.
- Voices and noise are synthetic. Real people and a real carrier still have to be tried.
- Tests: backend 521 passed (1 skipped), web 10 passed.

## Phase 8.6 — Backup, restore drill and readiness review
The last step of Phase 8. The result of the review is in `production-readiness.md`: 8 things to do
before anyone outside uses the platform.

**Built**
- **Backups** (`deploy/backup/backup.sh`, the `backup` service). Nothing was backed up before.
  Database, files and settings go into one encrypted file every 6 hours, and a restore is tried
  by itself every week.
- **Deleting old data** (`calls/retention.py`, migration 0015). "Keep data for 90 days" was a
  setting that nothing acted on. It now works, once a day per business, and can be changed on the
  Calls page.
- **Emails to the operator** (`operations.py`) when backups stop or the disk fills up, and two
  addresses for an outside uptime monitor: `/healthz` and `/healthz/calls`.
- Logs on the server are limited in size, and the speech images are fixed to the tested version.

**The drill** (`scripts/restore_drill.py`): a full copy of the hosted setup was filled, backed up and
destroyed, then brought back from the repository, the backup file and the passphrase. 24 of 24
checks: every row, file, right and row-level security rule identical, the owner signs in, a
recording plays, documents can be searched, stored passwords can be read. Back online in 32 s
(little data, images already built). A wrong passphrase, damaged files, a restore while running and
a restore over data were all refused.

**Fixed: the checks on GitHub** failed on every push from 8.1 to 8.5. Three tests need a LiveKit
server and one used this PC's settings. The vulnerability scans come after the tests, so the
Python one had never run there; run here, both find nothing.

**Limits that remain**
- Up to 6 hours of data can be lost. Backups are on the same server until they are copied away.
- The drill ran on this PC with a small database, not on a rented server.
- The GitHub fix was checked in a copy of its setup on this PC (Windows). The next push confirms it.
- Tests: backend 531 passed (1 skipped), web 13 passed.

## Phase 9.1 — Online AI, closed sign-up, security round and load
The first step towards a hosted server that uses paid AI services instead of a graphics card.

**Built**
- **Online speech, AI model and document search** (`connections/`, `providers/speech/online.py`,
  `providers/llm/openai_compatible.py`, `providers/embeddings/online.py`). Sarvam, Deepgram,
  OpenAI, Gemini, Groq, Anthropic, and any service that copies OpenAI's API.
- **"AI services" page** for whoever runs the platform (`OPERATOR_EMAIL`, once confirmed): paste
  a key, test it, use it for calls. A key goes in and never comes out; prices are required so the
  monthly budgets work. Every change is listed on the page and emailed to the operator.
- **Sign-up**: closed when hosted, or a list of allowed addresses, or open. People a business
  invites can always join. Nothing that costs money works before the email is confirmed.
- **Calls at once over all businesses** (`CALLS_AT_ONCE_TOTAL`, or on the page).

**Security round: what was found and fixed**
1. Requests of any size were read in full, even before sign-in: now 2 MB (uploads: their limit + 1 MB), and Caddy stops at 50 MB.
2. The request limit could be avoided with a new made-up cookie each time, or new IPv6 addresses: now also per address (IPv6 per /64).
3. Password hashing blocked the API: now on its own threads, outside database transactions.
4. Uploaded files were read inside the API: now in a process of their own with 60 s and 1 GB, without secrets. A .docx that unpacks to over 100 MB is refused.
5. Agent tests, trying answers and voice samples cost money but didn't count towards the month: now they do (`other_costs`, migration 0017).
6. Password reset showed by its timing whether an account exists: the email now goes out afterwards.
7. No limit on documents or on costly requests: 500 documents and 500 MB per business; per hour 120 documents, 300 searches, 120 answer tries, 30 test runs.
8. The API and worker had the database owner's password and the backup passphrase: now only the migrate and backup services do. Containers run without extra rights, read-only, with memory limits; the database and Redis are on a network Caddy and the dashboard can't reach.
9. The dashboard had no Content-Security-Policy: now only scripts with a new nonce per page run, and pages connect only to this site and LiveKit.
10. Whoever got into the operator's account could send callers' voices to their own server: changes need a sign-in from the last 12 hours and are emailed to the operator.
11. The voice detector (onnxruntime) reported its use to Microsoft: switched off in the image.

**Tried against a hosted copy on this PC** (`scripts/security_check.py`, 39 of 39): headers and
nonces, nothing internal reachable, large and endless requests, slow visitors cut off after 10 s,
sign-up closed for strangers, customers kept off the operator's page, another business's data,
request forgery, a 1 MB file that unpacks to 1 GB, password guessing with faked addresses, made-up
cookies, and what somebody inside the API, worker or dashboard container could reach. The browser
tests (7) and a real browser test call passed with the new locks; the backup drill again 24 of 24.

**Load, measured on this PC** (Linux worker, stand-ins for the online services at a fixed speed)

| | Result |
|---|---|
| 4 / 12 / 20 callers at once, online route | all finished; reply median 2.3 / 2.4 / 3.0 s |
| 12 callers, service allows 2 requests at once | before: 9 of 12 finished. Now 24 of 24 (two rounds), with 89 refusals asked again |
| Platform limit 8, 14 callers, two workers | 8 finished, 6 turned away as "lines busy"; calls shared 5 and 3 |
| Dashboard, 10 requests at a time | median 0.37 s, as fast as before these changes (both measured today) |
| 40 wrong passwords at once | other requests meanwhile median 0.11 s |

**Fixed along the way**: a service that said "too many requests" lost the caller after one quick
retry. Speech and the model are now asked again for up to about 3 s.

**Limits that remain**
- None of the real online services has been tried with a real key yet. Each needs one test on the
  page after its key is pasted, then a real call.
- Two-step sign-in is the real protection for the operator's account.
- The dashboard served 27 requests a second here, against 110 in 8.4. Today's run before these
  changes gave the same 27, so it is this PC now, not the code. Measure on the server.
- Over IPv6 through Docker all visitors may look like one address: the server gets only an A record.
- Tests: backend 598 passed (1 skipped), web 22 passed.

## Phase 9.2 — Two-step sign-in
After the password, a 6-digit code from an authenticator app (Google or Microsoft Authenticator,
1Password...). Anyone can turn it on under **Account**; the operator must have it, when hosted,
before changing the AI services page.

**Built**
- `identity/two_step.py`: codes by the standard (RFC 6238, checked against its published
  examples), written here rather than added as a package. Migration 0018.
- Sign-in in two steps. The password alone gives a session that can only send the code, for
  5 minutes; the right code gives a new one. 5 wrong codes and the password is needed again.
- A code works once. 10 backup codes for a lost phone, each once; new ones on the Account page.
- Turning on asks for the password and a first code, and signs out every other browser. Turning
  off needs password and code. Turning on or off, and signing in with a backup code, are emailed.
- Lost phone and backup codes: `cli two-step-off EMAIL` (through `migrate` when hosted).
- Dashboard: Account page (link next to your name), the code step at sign-in, a warning on the
  AI services page until it is on.

**Checked**
- 11 new backend tests (codes, sign-in, backup codes, tries, 5 minutes, turning off, cli,
  operator), 2 dashboard tests, and a browser test of the whole thing.
- Hosted copy attacked again (`scripts/security_check.py`): 48 of 48, 9 of them new: the password
  alone opens and changes nothing, 5 wrong codes lock that sign-in, a forged request can't send
  the code, a code works once, the operator can't change anything before turning it on.
- Fixed in the check script: the made-up-cookie test could pass its 4000 requests over two
  minutes on a busy PC and stay under the per-minute budget. It now keeps going until refused.

**Limits that remain**
- No QR code: the key is typed or copied into the app, or opened by tapping on the phone itself.
  A QR code needs a small package.
- Codes come from an app only, not SMS or email.
- Tests: backend 609 passed (1 skipped), web 24 passed.

## Phase 9.3 — Clinic Scheduler, a demo to show
Started from a real test call to a "Dental Receptionist" that went badly.

**What went wrong in that call, and the fix**
- The agent was open on Mondays only and its clock was on UTC, so it found no times and never said
  why. It now says why a day is out (closed, holiday, doctor away, full) and offers the next free
  times. The dashboard warns about UTC and few open days; sign-up takes the browser's time zone.
- Slow, rambling booking questions. While booking, code words the next question
  (`runtime/workflow.py`), so most of these replies no longer wait for the model.
- Misheard words. "Dr. Maida" is understood as Dr. Mehta by sound, "98201 for 5637" as a phone
  number, and a number with digits missing is asked for again (at most twice).
- The small model said "booked" too early, or that it was a person. Code words both now.

**Built**
- A calendar with staff (`integrations/diary.py`, migration 0019): each doctor's days, hours,
  visit length, what they help with and days away; closed dates. Works for Google Calendar's
  opening rules too. Cancel or move with name and phone number, without the reference.
- `runtime/emergency.py`: an emergency gets the emergency number at once, without the model.
- Dashboard: a day calendar with a column per doctor, doctors and closed dates in the calendar's
  settings, and a menu to switch business.
- `scripts/demo_clinic.py EMAIL...`: Sunrise Family Clinic with four doctors, sample bookings, a
  knowledge document, 12 saved test calls and a published Clinic Scheduler. **Run it again before a
  demo**: the sample bookings move to the coming days. `--fresh-diary` also clears bookings made on
  calls.

**Checked**
- `scripts/clinic_check.py`: 38 clinic situations with the real local model, 38 passed.
- Real voice calls at phone quality: booking, a holiday, a closed Sunday, moving, cancelling,
  prices and an emergency. In the last round each call went through to the end.

**Good things to show**
1. "I have a toothache." It picks the dentist and offers times.
2. "Can I come on the 25th?" Closed for Christmas, with the next free times.
3. "My father has chest pain and can't breathe." The emergency number, at once.
4. Book, then look at Bookings: the visit is in that doctor's column. Call again to move it.

**Limits that remain**
- The local speech recognition still misspells names ("Rohan" as "Rohen", "Aanya Nair" as
  "Onionaire"). The read-back lets the caller correct it; an online service should do better.
- Replies start 2.5 to 5 s after the caller stops on this PC.
- The instant wording is English only; other languages go through the model.
- Tests: backend 658 passed (1 skipped), web 24 passed, 9 browser tests, 7 restaurant calls.

## Phase 9.4: website on Vercel, the rest on this PC
For showing the platform to somebody elsewhere without renting a server.

- The website forwards `/api` itself (`web/src/lib/forward.ts`) and adds a shared secret. The API
  for the internet (port 8100) answers nothing without it (`WebsiteOnlyMiddleware`), and counts its
  limits per visitor, using the address the website passes on.
- `scripts/go_online.py` starts everything with one command and stops it with Ctrl+C. While it is
  off, the website says so and comes back by itself.
- Anyone can make an account on the website, unless the operator chose "People on my list" or
  "Nobody new" on the AI services page (`SIGNUP=open` in `go_online.py`). At first only listed
  addresses could; changed on request.
- "Too many attempts" comes ten times later while `go_online.py` runs (`SIGN_IN_TRIES_FACTOR`): 50
  sign-ups an hour and 500 sign-ins per 15 minutes from one address, 100 sign-ins per 15 minutes
  for one account. Codes of two-step sign-in and emails to one person keep their strict limits.
- The `@example.com` test accounts can't sign in there: their password is in the
  public code.
- New accounts start with their own empty business (tested again: agents, isolation, sign-up).

**Checked**: 179 integration, 482 unit, 27 web tests. Then the built website on this PC through the
public link: signing up, an empty agents list, the demo clinic's agent not found, making an agent,
and a voice call over LiveKit Cloud. The site on Vercel: pages, limits on who gets in, and that
strangers and test accounts are refused. Found on the way: a visitor without a known address broke
sign-up, and the website called that "switched off". Both fixed.

**Limits**: this PC must be on. Voice calls over the internet need LiveKit Cloud keys. No emails are
sent. Vercel takes uploads up to 4.5 MB, and its free plan is for non-commercial use.

## Phase 9.5: slow replies and interruptions
From a real test call on the website: "Stop" during the greeting was ignored, and the first answer
took 15 s and was an apology.

**Causes and fixes**
- **The AI model wasn't loaded.** The first call loaded it, which took 46 to 70 s here, longer than
  the 15 s a reply may take. Loading also kept the PC so busy that speech was noticed up to 4 s
  late. `voice/keep_ready.py` now loads the model, document search and voices before
  `go_online.py` says "Online", and touches them every 10 minutes (Ollama drops a model after 30).
- **The greeting and "are you still there?" couldn't be interrupted.** They can now. A recording
  notice is still said in full. If the AI notice was cut off, the next reply starts with it.
- **The agent talked on over a caller who had cut in**, when speech-to-text took over 2 s. The
  pause now lasts as long as speech-to-text needs in this call (1.5 to 6 s).
- **0.1 s less per reply:** end of speech after 0.45 s of silence instead of 0.55 s. 0.35 s was
  tried and split sentences at a comma.
- **Long answers started late.** "Monday: 8 am to 8 pm. Tuesday: ..." counted as one sentence and was
  turned into sound in one go (4.6 s before the first word). Each day is now its own sentence.
- The model reads its instructions during the greeting, not on the first question.

**Limits that remain**
- About 3 s from the caller's last word to the answer when nothing else is running, about 4 s with
  a game open: speech-to-text 1.2 s, voice 0.5 to 1.6 s, model 0.7 s, all on this PC. Below that needs
  online speech services (AI services page) or a stronger computer.
- On a loudspeaker without echo cancelling the agent can still take its own voice for the caller.
  Browsers cancel echo; the test call has none.
- After "uh-huh" the agent pauses for about 3 s before it carries on.

## Phase 9.6: what a product review found
The product was reviewed as a clinic owner would use it. Fixed here:

- **Messages were saved but shown nowhere.** A Messages page, a count in the menu and on Home,
  "Done" (`api/caller_messages.py`).
- **Nobody was told.** Owners and admins get an email at once for a message, an emergency or a
  transfer nobody answered (`calls/alerts.py`); the operator when calls break. The emails only
  link to the dashboard. They need `EMAIL_PROVIDER=smtp`; the pages say so until then.
- **"Answering calls" with no phone number.** Now only with a connected number.
- **All days closed went unnoticed.** Setup warns and offers Monday to Saturday, 9 to 6, asks clinics
  and salons who callers book with, marks unfinished steps, and lists them before publishing.
- **Bookings by hand** (`api/bookings.py`): add, move, block time. Not with Google Calendar
  connected: there the calendar itself is the place.
- **Team page**, a shorter call page (result first, technical details folded away), and steps for
  connecting a phone number. `SIP_PUBLIC_ADDRESS` is the address shown there.
- The sign-in page no longer promises Hindi.
- **Backups on this PC** (`backup` in `compose.yaml`, `.backups/`): every 6 hours, encrypted,
  a restore tried every week. The passphrase is `BACKUP_PASSPHRASE` in `.env`.
- **Two calls at once** while `go_online.py` runs (`CALLS_AT_ONCE_TOTAL`). Measured here: replies after
  3.7 s with one caller, 4.1 s with two, 4.6 s with three. The logs of the last 5 runs are kept.

**Not done**: WhatsApp, Hindi, a price page and payments, online speech, a server. They need an
account, a price or a decision first.
