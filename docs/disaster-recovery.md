# Backups and recovery

For the one-server setup in `deploy/`. Practised with `scripts/restore_drill.py` (see "The drill").

## What is backed up
The `backup` service makes one encrypted file every `BACKUP_EVERY_HOURS` (6), in `BACKUP_DIR`
(`deploy/backups`), named by its time in UTC. It holds the whole database, uploaded documents
and recordings, and `deploy/.env` with every key. Each file is read back before it counts, and
once a week one is restored into a spare database to prove that it works.

Kept: everything from the last 2 days, then one a day for `BACKUP_KEEP_DAYS` (14). Not backed up:
Redis (only counters that fill again) and HTTPS certificates (issued again by themselves).

| | |
|---|---|
| Most that can be lost | what happened since the last backup: up to 6 hours |
| Time to come back | 32 s in the drill with images already built and little data. On a new server add renting it, building the images (minutes) and DNS |

**Two things only you can do:**
1. **Keep `BACKUP_PASSPHRASE` somewhere else**, such as a password manager. Without it no backup
   can be opened, by anyone.
2. **Copy `BACKUP_DIR` to another machine or storage provider every day.** Backups on the same
   server are lost with it. The files are encrypted, so any storage will do. For example, from
   another computer: `rsync -a root@SERVER:/path/to/deploy/backups/ ./voice-backups/`

The operator (`OPERATOR_EMAIL`) gets an email when there has been no good backup for about two
rounds, or the disk is over 85% full. That email comes from the server itself, so also point an
outside uptime monitor at `https://APP_DOMAIN/healthz` (API, database, Redis) and
`https://APP_DOMAIN/healthz/calls` (the agent can take calls).

## Commands (in `deploy/`)
```sh
docker compose exec backup backup now          # before every update
docker compose exec backup backup list
docker compose exec backup backup check        # try the newest one in a spare database
docker compose logs backup
```

## The server is gone: a new one
Needs the repository, one backup file and the passphrase.
```sh
git clone REPOSITORY voice && cd voice/deploy
mkdir backups && cp /path/to/voice-YYYYMMDDTHHMMSSZ.tar.gpg backups/
FILE=voice-YYYYMMDDTHHMMSSZ.tar.gpg

# 1. The settings and keys, out of the backup
read -rs BACKUP_PASSPHRASE && export BACKUP_PASSPHRASE
docker run --rm -e BACKUP_PASSPHRASE --entrypoint backup \
  -v "$PWD/backup/backup.sh:/usr/local/bin/backup:ro" -v "$PWD/backups:/backups" \
  pgvector/pgvector:pg16 env "$FILE" > .env && chmod 600 .env

# 2. The data
docker compose up -d --wait postgres
docker compose run --rm backup restore "$FILE"

# 3. Everything else, then point the domain's DNS at this server
docker compose up -d --build
```
Use the same version of the code as the backup, or a newer one: the database is brought up to
date on start. Never an older one.

## Going back to an earlier backup on the same server
Everything after that backup is undone, for every business.
```sh
docker compose stop api worker backup          # waits for live calls to finish
docker compose run --rm backup restore FILE --replace
docker compose up -d
```
The database that was there is kept as `voice_platform_before_<time>`. Drop it once you are sure.
Files added since the backup stay on disk.

## Deleted data and backups
What a business deletes, or what is older than it wants kept, stays inside backups until those
expire (`BACKUP_KEEP_DAYS`). After a restore the daily clean-up deletes it again within a day.
Copies on another machine need the same limit: delete them there too.

## The drill
`uv run python scripts/restore_drill.py` builds a complete server on a development PC, fills it,
backs it up, destroys it and brings it back the way described above. It compares every row,
every file, and the rules that separate businesses. It also tries a wrong passphrase, damaged
files and restoring at the wrong moment. Run it after changing the backup script, the compose
file or the PostgreSQL version, and at least every three months.

## When something else fails
| What | What happens |
|---|---|
| Agent worker stops | Calls on it end and are closed in the records within minutes. Docker starts it again; with a second worker, new calls go there |
| Database down | Live calls go on; transcripts are saved when it is back. New callers hear an apology |
| Redis down | Everything works; request limits are counted in each process |
| Model or speech down | Callers hear an apology and are put through to a person if the agent has a number for that |
| LiveKit or the carrier down | No calls. There is no second route yet |

Measured in Phase 8.3 (build log).
