#!/bin/sh
# Run the agent worker in Linux, in production mode, against the local services: for load
# tests (on Windows all calls share one process). Local development only.
#   docker build -t voice-platform-app:load . && sh scripts/linux_worker.sh [WORKER_MAX_CALLS=8 ...]
# Shares the media server's network, whose address for audio is 127.0.0.1.
set -eu
. ./.env
extra=""
for setting in "$@"; do extra="$extra -e $setting"; done
docker rm -f voice-platform-load-worker >/dev/null 2>&1 || true
# shellcheck disable=SC2086
docker run -d --name voice-platform-load-worker --network container:voice-platform-livekit-1 \
  --env-file .env \
  -e DATABASE_URL="postgresql://voice_app:${APP_DB_PASSWORD}@postgres:5432/${POSTGRES_DB}" \
  -e REDIS_URL="redis://:${REDIS_PASSWORD}@redis:6379/0" \
  -e LIVEKIT_URL=ws://127.0.0.1:7880 \
  -e LOCAL_STT_URL=http://stt:8000/v1 -e LOCAL_TTS_URL=http://tts:8880/v1 \
  -e OLLAMA_BASE_URL=http://host.docker.internal:11434 \
  -e CALLS_AT_ONCE_PER_BUSINESS=200 -e RECORDINGS_ENABLED=false $extra \
  voice-platform-app:load python -m voice_platform.voice.livekit_worker start
