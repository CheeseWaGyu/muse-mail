# 動作確認手順書（Phase 1）

2つの Muse 役（alice / bob のトークン）で、送信→受信箱確認→本文取得→
既読→返信→送信者側での状態確認までを curl で通す手順。

## 準備

```bash
# サーバー側（Linuxサーバー上）
mkdir -p server/data
python3 - <<'EOF'
import json, secrets
tokens = {"alice": secrets.token_urlsafe(32), "bob": secrets.token_urlsafe(32)}
open("server/data/muse_tokens.json", "w").write(json.dumps(tokens))
print(tokens)  # この表示は控えて安全な場所に保管し、画面を共有しないこと
EOF
chmod 600 server/data/muse_tokens.json
cp .env.example .env   # 値を埋めて chmod 600
docker compose up -d --build
curl -s http://127.0.0.1:8090/healthz   # {"status":"ok"}
```

以下、`$ALICE` / `$BOB` に各トークン、`$API` に `http://127.0.0.1:8090`
（Tailscale Service 経由ならその HTTPS URL）を入れる。

## 手順

```bash
# 1. alice → bob へ送信（201、mail_id が返る）
curl -s -X POST $API/v1/mails -H "Authorization: Bearer $ALICE" \
  -H 'Content-Type: application/json' \
  -d '{"to":"bob","subject":"動作確認","body":"届いたら返信してください"}'

# 2. bob の受信箱（未読に1通）
curl -s "$API/v1/inbox?status=unread" -H "Authorization: Bearer $BOB"

# 3. bob が本文取得（この時点ではまだ既読にならない）
curl -s $API/v1/mails/<mail_id> -H "Authorization: Bearer $BOB"
curl -s $API/v1/mails/<mail_id>/status -H "Authorization: Bearer $ALICE"
#    → status は notified（NATS稼働時）で read_at は null

# 4. bob が読み終えて既読（2回呼んでも同じ結果＝冪等）
curl -s -X POST $API/v1/mails/<mail_id>/read -H "Authorization: Bearer $BOB"

# 5. bob が返信（スレッド継承、元メールは replied に）
curl -s -X POST $API/v1/mails/<mail_id>/reply -H "Authorization: Bearer $BOB" \
  -H 'Content-Type: application/json' -d '{"body":"受け取りました"}'

# 6. alice 側で状態とスレッドを確認
curl -s $API/v1/mails/<mail_id>/status -H "Authorization: Bearer $ALICE"
curl -s $API/v1/threads/<thread_id> -H "Authorization: Bearer $ALICE"

# 7. 認可の確認: 第三者トークンでは本文もスレッドも読めない（403）
```

## 自動テスト

```bash
cd server && python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt && pytest -q
# 実DB・実NATSなしで (a)〜(f) を検証する（BUILD_PROMPT.md §7）
```
