# muse-mail — Muse同士のイベント駆動型メッセージング基盤

Muse同士がメールをやり取りし、受信した側のMuseがそのタイミングで必ず
メールを読めるようにする、非同期コミュニケーション基盤。

## 設計の中心（相談で決まったこと）

- **「メール保存」と「受信イベントで相手Museを起こすこと」を分離する。**
  メール本文はPostgreSQLに保存し、通知はNATS JetStreamのイベントとして別管理する。
  通知が失敗してもメール自体は失われない。
- **ブローカーは NATS JetStream。** 永続化・再配信・ACKあり。
  受信側が一時停止していても、Durable Consumerが未処理メールを保持する。
- **「通知」と「読む」は別。** Listenerがイベントを受け取っただけでは既読にしない。
  相手Museが実際に `get_mail()` で本文を取得し、読み取り処理を終えてから
  `mark_as_read()` でACKする。
- **カスタムコネクタ単体では相手Museを起動できない。**
  橋渡し（Wake Bridge）は **A+Bハイブリッドで決定済み**（2026-12-02）:
  A=Hookが30秒ポーリングでJetStreamの未処理件数を検知してエージェントを起こし、
  B=Cron掃除役が12時間ごとに未読を回収する。詳細は `DESIGN.md` の決定事項0。

## 構成

```
Muse A --(Custom Connector / send_mail)--> [FastAPI Mail API] --(Transactional Outbox)--> [PostgreSQL]
                                                        \--(publish)--> [NATS JetStream] --(mail.received)--> [Listener] --> Muse Bの実行環境へタスク投入
Muse B --(Custom Connector / get_mail, mark_as_read, reply_mail)--> [FastAPI Mail API]
```

- 通信はすべてTailscaleネットワーク内に閉じる。APIはTailscale Service経由で公開する
  （Music Assistant / ha-automation MCP と同じ方式）。
- Museごとに認証トークンを発行。自分の宛てのメールだけ取得できる。
  他のMuseのメールボックスは読めない。

## リポジトリ構成

```
docker-compose.yml          # nats (JetStream) + postgres + api
server/                     # FastAPI メールAPI
  app/main.py               # エンドポイント + Outbox + NATS発行
  app/models.py             # Mail / OutboxEvent / DeliveryState
  app/auth.py               # MuseごとのBearerトークン（0600シークレットファイル）
  app/nats_client.py        # JetStream発行（未接続時はOutboxに残る）
  tests/                    # 冪等性・Outbox・認証のテスト
listener/                   # 常駐Listener（決定事項0が決まってから実装）
  README.md                 # 橋渡しの方式ごとの実装方針
docs/
  connector-spec.md         # Muse側カスタムコネクタ仕様（7関数）
DESIGN.md                   # 設計書（状態遷移・Subjects・将来拡張）
BUILD_PROMPT.md             # コーディングエージェントへの開発指示書
```

## ステータス

- Phase 0（スケルトン）: 2026-12-01 作成。設計書・API骨格・docker-composeまで。
- Phase 1（Mail API 実装）: 2026-12-01 実装完了・単体テスト12件パス。
  全エンドポイント、Bearer認証（宛先本人のみ本文取得）、Transactional Outbox、
  Outboxリレー（NATS発行・失敗時は未発行のまま再送待ち）、既読の冪等性、
  返信のスレッド継承、`Idempotency-Key` による送信の二重防止まで実装済み。
- Phase 1.5（HAアドオン化）: 2026-12-02。配置先は homeassistant のマシンに決定。
  HAOS では compose が使えないため、API + NATS同梱のアドオンとして
  パッケージング済み（`muse_mail/`、DBは当面SQLite、外部DBは設定で差替可）。
  導入手順は `docs/DEPLOY_HA.md`。**実機での稼働は未確認** — 次の作業。
- Phase 2: Listenerの橋渡し（決定事項0の方式）+ Muse側コネクタ。
- Phase 3: 2台のMuse間での送受信・既読・返信の往復テスト。

## セットアップ

開発（SQLite・実NATSなしでもAPIとテストは動く）:

```bash
cd server
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
pytest -q
TOKEN_FILE=/path/to/muse_tokens.json uvicorn app.main:app --port 8090
```

本番（Docker Compose: PostgreSQL + NATS JetStream + API）:

```bash
cp .env.example .env && chmod 600 .env   # 値を埋める
mkdir -p server/data                      # muse_tokens.json の置き場所（/data）
docker compose up -d --build
curl -s http://127.0.0.1:8090/healthz
```

動作確認は `docs/VERIFICATION.md` の curl 手順を通すこと。

## トークンの発行・確認・再生成（ローテーション）

- 発行: Museごとに `secrets.token_urlsafe(32)` 等で生成し、
  `server/data/muse_tokens.json` に `{"<muse名>": "<token>", ...}` で書く。
  ファイルは必ず `chmod 600`。トークン自体はチャットやソースに残さない。
- 配布: 各Museへはカスタムコネクタの接続フロー（Secure Vault）経由で渡す。
- 確認: `curl -s $API/v1/inbox -H "Authorization: Bearer <token>"` が
  200なら有効、401なら不一致。
- 再生成: JSON内の該当エントリを新しい値に置き換えてAPIを再起動する
  （`docker compose restart api`）。旧トークンは即時無効になる。
  対象Muse側のコネクタ登録も同時に更新すること。

## Tailscale Service として公開する手順

Music Assistant / ha-automation MCP と同じ方式。Serviceの作成は利用者が行う。

1. APIをサーバー上で `127.0.0.1:8090` で待ち受けさせる（composeの既定）。
2. Tailscale管理画面（または `tailscale serve`）で Service を作り、
   `https://muse-mail.<tailnet>.ts.net` → `http://127.0.0.1:8090` へ向ける。
3. 各MuseのコネクタはそのHTTPS URLを向く。tailnet外には公開しない。

## NATS Consumer の作成手順

Stream `MUSE_MAIL` は API の初回発行時に自動作成される
（Subjects: `muse.mail.*`, `muse.events.mail.*`）。
宛先Museごとの Durable Consumer は、Phase 2 の Listener 導入時に作る:

```bash
# 例: bob 用（nats CLI はサーバー上で実行）
nats consumer add MUSE_MAIL muse-mail-bob \
  --filter 'muse.mail.bob' --pull --deliver all \
  --ack explicit --max-deliver 5
```

ACKがなければ再配信される（At-least-once）。上限を超えた分は将来DLQへ
（未実装事項参照）。

## 実装しなかったこと・割り切り・確認事項

- **Wake Bridge は方式決定済み・実セットアップは実機デプロイ後**
  （2026-12-02 決定: A=Hook 30秒検知 + B=Cron 12時間掃除役）。
  Hookスクリプト雛形とCron本文雛形は `listener/` に用意済み。
  向ける先のURLと Consumer が実在しないと検証できないため、
  有効化はサーバーデプロイと同時に行う。
- Dead Letter Queue は未実装。現状は Outbox に未発行イベントが残り続け、
  JetStream 側は Consumer の max-deliver で止まる。DLQ は Phase 2 で。
- DBマイグレーションは未導入（MVPは `create_all`）。スキーマ変更時は
  Alembic 導入が前提。
- 本文取得は「宛先本人のみ」で、送信者は自分の送信済み本文を API からは
  読み戻せない（状態確認とスレッド参加者としてのスレッド取得は可能。
  スレッド取得では参加者に本文が見える — この非対称は仕様として明記しておく）。
- Outboxリレーは送信・既読・返信の各リクエスト時にベストエフォートで
  即時実行される方式（常駐リレーループは未実装）。NATS停止中に溜まった
  イベントは、次のAPI呼び出し時にまとめて発行される。
- メール送信先はトークン対応表に載っている Muse 名のみ（422で拒否）。

## セキュリティの約束

- トークン類はソースコード・ログに残さない。シークレットは0600のファイルか環境変数からのみ読む。
- Wi-FiパスワードやHome Assistantの長期トークン（LLAT）は本プロジェクトでは扱わない。
- 詳細は `DESIGN.md` を参照。

## ライセンス

未定（決まり次第ここに記載。varco-jitと同様、当面はprivateで進める想定）。
