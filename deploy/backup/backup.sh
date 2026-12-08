#!/usr/bin/env bash
# Backups of the hosted platform: the database, uploaded files and recordings, and deploy/.env,
# in one encrypted file. Runs in the "backup" service of deploy/compose.yaml:
#
#   docker compose exec backup backup now               make one now (do this before an update)
#   docker compose exec backup backup list
#   docker compose exec backup backup check [FILE]      try a restore in a spare database
#   docker compose run --rm backup restore FILE         put it back (stop api and worker first)
#   ... restore FILE --replace                          also when there is data already
#
# "env FILE" prints the deploy/.env inside a backup, for a new server (docs/disaster-recovery.md).
# Encrypted with BACKUP_PASSPHRASE (GnuPG, AES-256). Without the passphrase a backup is useless:
# keep it somewhere other than this server.
set -euo pipefail
umask 077

BACKUPS=/backups
EVERY_HOURS=${BACKUP_EVERY_HOURS:-6}
KEEP_DAYS=${BACKUP_KEEP_DAYS:-14}
CHECK_DAYS=7
DB=${PGDATABASE:-voice_platform}
APP_ROLE=voice_app
WORK=
export PGOPTIONS='-c client_min_messages=warning'

say() { echo "$(date -u +%FT%TZ) $*" >&2; }
die() { say "FAILED: $*"; exit 1; }
cleanup() {
  if [ -n "$WORK" ]; then rm -rf "/tmp/${WORK:?}"; fi
  WORK=
}
trap cleanup EXIT
trap 'exit 143' TERM INT
new_work() { WORK=$(basename "$(mktemp -d /tmp/backup.XXXXXX)"); }

# Quiet, one value per line, stop at the first error. Always names its database.
sql() { psql -XAtq -v ON_ERROR_STOP=1 -d "$1" -c "$2"; }

gpg_() {
  # gpg needs a home folder, even for passphrase-only encryption.
  export GNUPGHOME=/tmp/gnupg
  mkdir -p "$GNUPGHOME"
  gpg --batch --quiet --yes --no-symkey-cache --pinentry-mode loopback --passphrase-fd 3 "$@" \
    3<<<"$BACKUP_PASSPHRASE"
}

need_passphrase() { [ -n "${BACKUP_PASSPHRASE:-}" ] || die "BACKUP_PASSPHRASE is not set"; }

backups() { find "$BACKUPS" -maxdepth 1 -name 'voice-*.tar.gpg' -printf '%f\n' | sort -r; }

path_of() { # a file name, or nothing for the newest
  local name=${1:-$(backups | sed -n 1p)}
  [ -n "$name" ] || die "there are no backups in $BACKUPS"
  name=$BACKUPS/$(basename "$name")
  [ -f "$name" ] || die "$name does not exist"
  echo "$name"
}

unpack() { # FILE: into /tmp/$WORK. Fails if the file was damaged or the passphrase is wrong.
  new_work
  gpg_ --decrypt "$1" | tar -x -C "/tmp/$WORK" ||
    die "can't open $(basename "$1"): damaged, or wrong passphrase"
  [ -s "/tmp/$WORK/database.dump" ] || die "$(basename "$1") has no database in it"
}

now() {
  need_passphrase
  local name
  name=voice-$(date -u +%Y%m%dT%H%M%SZ).tar.gpg
  new_work
  # The database first: every file it mentions exists by the time the files are copied.
  pg_dump --format=custom --file="/tmp/$WORK/database.dump" "$DB"
  cp /config/.env "/tmp/$WORK/env"
  # tar's exit code 1 only means that a file changed or went away while it was read.
  { tar -c -C "/tmp/$WORK" database.dump env -C / files || [ $? -eq 1 ]; } |
    gpg_ --symmetric --cipher-algo AES256 --output "$BACKUPS/.partial"
  # Read it back to the end before it counts as a backup.
  gpg_ --decrypt "$BACKUPS/.partial" | tar -xO database.dump | cmp - "/tmp/$WORK/database.dump" ||
    die "the new backup can't be read back"
  mv "$BACKUPS/.partial" "$BACKUPS/$name"
  cleanup
  say "saved $name ($(du -h "$BACKUPS/$name" | cut -f1))"
  prune
}

prune() { # every backup of the last two days, then one a day for KEEP_DAYS; always the newest
  local name day age last= newest=1
  for name in $(backups); do
    day=${name:6:8}
    age=$((($(date -u +%s) - $(date -u -d "$day ${name:15:2}:${name:17:2}" +%s)) / 86400))
    if [ $newest = 1 ] || [ $age -lt 2 ] || { [ $age -lt "$KEEP_DAYS" ] && [ "$day" != "$last" ]; }; then
      last=$day
    else
      rm -f "/backups/${name:?}"
      say "removed $name"
    fi
    newest=0
  done
}

load() { # DATABASE: a new database with the contents of database.dump
  sql postgres "DO \$\$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '$APP_ROLE') THEN
      CREATE ROLE $APP_ROLE NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE;
    END IF; END \$\$"
  sql postgres "DROP DATABASE IF EXISTS \"$1\""
  sql postgres "CREATE DATABASE \"$1\" TEMPLATE template0"
  pg_restore --single-transaction --no-owner --dbname="$1" "/tmp/$WORK/database.dump"
}

describe() { # DATABASE
  sql "$1" "SELECT 'schema ' || (SELECT version_num FROM alembic_version)
    || ', ' || (SELECT count(*) FROM organizations) || ' businesses, '
    || (SELECT count(*) FROM agents) || ' agents, '
    || (SELECT count(*) FROM calls) || ' calls (newest '
    || coalesce((SELECT to_char(max(created_at) AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI')
                 FROM calls) || ' UTC', 'none') || ')'"
}

missing_files() { # DATABASE FOLDER: files the database mentions that aren't there
  sql "$1" "SELECT 'knowledge/' || storage_key FROM knowledge_documents WHERE deleted_at IS NULL
    UNION ALL SELECT 'recordings/' || storage_key FROM call_recordings WHERE status = 'ready'" |
    while IFS= read -r key; do if [ ! -f "$2/$key" ]; then echo "$key"; fi; done
}

check() {
  need_passphrase
  local file missing
  file=$(path_of "${1:-}")
  unpack "$file"
  load "${DB}_check"
  say "$(basename "$file") can be restored: $(describe "${DB}_check")"
  missing=$(missing_files "${DB}_check" "/tmp/$WORK/files" | wc -l)
  if [ "$missing" -gt 0 ]; then say "WARNING: $missing uploaded files or recordings are missing from it"; fi
  sql postgres "DROP DATABASE \"${DB}_check\""
  cleanup
}

restore() {
  need_passphrase
  local file replace=${2:-} busy old=
  [ -n "${1:-}" ] || die "which backup? (see: backup list)"
  file=$(path_of "$1")
  if [ "$(sql postgres "SELECT count(*) FROM pg_database WHERE datname = '$DB'")" = 1 ]; then
    busy=$(sql postgres "SELECT count(*) FROM pg_stat_activity WHERE datname = '$DB'")
    [ "$busy" = 0 ] || die "the database is in use: docker compose stop api worker backup"
    old=${DB}_before_$(date -u +%Y%m%d%H%M%S)
    if [ "$(sql "$DB" "SELECT to_regclass('public.organizations') IS NOT NULL")" = t ] &&
      [ "$(sql "$DB" "SELECT count(*) FROM organizations")" != 0 ]; then
      [ "$replace" = --replace ] || die "there is data here already; add --replace to put the backup in its place"
    fi
  fi
  unpack "$file"
  # Loaded next to the current database, which is moved aside only once that has worked.
  load "${DB}_restoring"
  # -p keeps the owner, so the app can still read and delete its files.
  tar -c -C "/tmp/$WORK/files" . | tar -xp -C /files
  if [ -n "$old" ]; then sql postgres "ALTER DATABASE \"$DB\" RENAME TO \"$old\""; fi
  sql postgres "ALTER DATABASE \"${DB}_restoring\" RENAME TO \"$DB\""
  say "restored $(basename "$file"): $(describe "$DB")"
  say "files missing: $(missing_files "$DB" /files | wc -l)"
  if [ -n "$old" ]; then say "what was there before is kept in database $old; drop it when you no longer need it"; fi
  say "now start everything: docker compose up -d"
}

older_than() { # FILE SECONDS: true if the time in FILE is that long ago, or there is none
  [ $(($(date -u +%s) - $(cat "$1" 2>/dev/null || echo 0))) -ge "$2" ]
}

stamp() { # readable by the API, which tells the operator when backups stop
  date -u +%s >"$BACKUPS/.stamp"
  chmod 644 "$BACKUPS/.stamp"
  mv "$BACKUPS/.stamp" "$BACKUPS/$1"
}

schedule() {
  need_passphrase
  say "a backup every $EVERY_HOURS h, kept for $KEEP_DAYS days, tried out every $CHECK_DAYS days"
  while true; do
    if older_than "$BACKUPS/last-success" $((EVERY_HOURS * 3600)) &&
      [ "$(sql "$DB" "SELECT to_regclass('public.organizations') IS NOT NULL" || true)" = t ]; then
      # Each in its own process, so that a failure ends that process and not this loop.
      if "$0" now && { ! older_than "$BACKUPS/last-check" $((CHECK_DAYS * 86400)) ||
        { "$0" check && stamp last-check; }; }; then
        stamp last-success
      else
        say "trying again in 15 minutes"
        sleep 900 &
        wait $!
      fi
    fi
    sleep 60 &
    wait $!
  done
}

case "${1:-}" in
  now | check | restore | schedule) "$@" ;;
  list) backups ;;
  env)
    need_passphrase
    gpg_ --decrypt "$(path_of "${2:-}")" | tar -xO env
    ;;
  *) die "unknown command: ${1:-} (now, list, check, restore, env, schedule)" ;;
esac
