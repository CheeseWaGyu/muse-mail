#!/usr/bin/with-contenv bashio
# shellcheck shell=bash
# muse-mail アドオン起動: NATS JetStream（同梱バイナリ、認証あり）+ Mail API。
# - DB: options.database_url が空なら /data/muse_mail.db (SQLite)、
#   指定があればそちら（PostgreSQL等）を使う。
# - トークン対応表は /config/muse_tokens.json（addon_config、0600想定）。
# - NATSパスワードは初回起動時に生成して /data に 0600 で保存する
#   （値はログに出さない）。監視ポート8222はコンテナ内部のみで公開しない。
# - 常駐Outboxリレーを有効化する（5秒間隔）。
set -e

mkdir -p /data/jetstream

DATABASE_URL="$(bashio::config 'database_url')"
if [ -z "${DATABASE_URL}" ] || [ "${DATABASE_URL}" = "null" ]; then
  DATABASE_URL="sqlite:////data/muse_mail.db"
fi
export DATABASE_URL
export MUSE_MAIL_ADMIN_MUSES="$(bashio::config 'admin_muses')"
# トークンファイルの場所はHAのバージョンでマウント先が異なるため候補を探す
TOKEN_FILE=""
for cand in /config/muse_tokens.json /addon_configs/muse_mail/muse_tokens.json /data/muse_tokens.json; do
  if [ -f "$cand" ]; then
    TOKEN_FILE="$cand"
    break
  fi
done
export TOKEN_FILE="${TOKEN_FILE:-/config/muse_tokens.json}"
bashio::log.info "Token file path: ${TOKEN_FILE}"
export NATS_URL="nats://127.0.0.1:4222"
export NATS_USER="api"
export MUSE_MAIL_RELAY_INTERVAL_SEC="5"

gen_password() {
  # $1: file path. 無ければ生成して 0600 で保存し、パスを標準出力ではなく
  # ファイル経由で使う（値はログ・引数に出さない）。
  if [ ! -f "$1" ]; then
    python3 -c 'import secrets; print(secrets.token_urlsafe(32))' > "$1"
    chmod 600 "$1"
  fi
}
gen_password /data/nats_api_password
export NATS_PASSWORD_FILE="/data/nats_api_password"

# NATS設定をテンプレートから生成（生成物は /data に置き、0600にする）
python3 - <<'PYEOF'
from pathlib import Path
tmpl = Path("/srv/nats.conf.tmpl").read_text(encoding="utf-8")
api_pw = Path("/data/nats_api_password").read_text(encoding="utf-8").strip()
conf = tmpl.replace("__API_PASSWORD__", api_pw)
out = Path("/data/nats.conf")
out.write_text(conf, encoding="utf-8")
out.chmod(0o600)
PYEOF

if [ ! -f "${TOKEN_FILE}" ]; then
  bashio::log.warning "muse_tokens.json not found at ${TOKEN_FILE}: all API calls will return 401 until it is placed and the add-on restarted"
fi

bashio::log.info "Starting NATS JetStream with auth (store: /data/jetstream)"
nats-server -c /data/nats.conf &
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
