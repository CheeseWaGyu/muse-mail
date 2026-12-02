#!/usr/bin/with-contenv bashio
# shellcheck shell=bash
# muse-mail アドオン起動: NATS JetStream（同梱バイナリ）+ Mail API。
# - DB: options.database_url が空なら /data/muse_mail.db (SQLite)、
#   指定があればそちら（PostgreSQL等）を使う。
# - トークン対応表は /config/muse_tokens.json（addon_config、0600想定）。
#   トークンの値はログに出さない。
set -e

mkdir -p /data/jetstream

DATABASE_URL="$(bashio::config 'database_url')"
if [ -z "${DATABASE_URL}" ] || [ "${DATABASE_URL}" = "null" ]; then
  DATABASE_URL="sqlite:////data/muse_mail.db"
fi
export DATABASE_URL
export TOKEN_FILE="/config/muse_tokens.json"
export NATS_URL="nats://127.0.0.1:4222"

if [ ! -f "${TOKEN_FILE}" ]; then
  bashio::log.warning "muse_tokens.json not found at ${TOKEN_FILE}: all API calls will return 401 until it is placed and the add-on restarted"
fi

bashio::log.info "Starting NATS JetStream (store: /data/jetstream)"
nats-server -js -sd /data/jetstream -m 8222 &
NATS_PID=$!

# NATSが受け付けるまで少し待つ（失敗してもAPIは起動する。Outboxが再送する）
for i in $(seq 1 30); do
  if curl --silent --fail --max-time 2 http://127.0.0.1:8222/healthz >/dev/null 2>&1; then
    break
  fi
  sleep 1
done

bashio::log.info "Starting muse-mail API on :8090"
cd /srv
exec python -m uvicorn app.main:app --host 0.0.0.0 --port 8090
