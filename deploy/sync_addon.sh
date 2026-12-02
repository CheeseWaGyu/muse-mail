#!/usr/bin/env bash
# server/app をアドオン側 muse_mail/app へ同期する（アドオンのビルドコンテキストは
# アドオンフォルダ内のみのため、コピーを同梱する。正は server/app）。
set -euo pipefail
cd "$(dirname "$0")/.."
rm -rf muse_mail/app
cp -r server/app muse_mail/app
find muse_mail/app -name __pycache__ -type d -exec rm -rf {} + 2>/dev/null || true
cp server/requirements.txt muse_mail/requirements.txt
cp deploy/nats.conf.tmpl muse_mail/nats.conf.tmpl
echo "synced server/app -> muse_mail/app"
