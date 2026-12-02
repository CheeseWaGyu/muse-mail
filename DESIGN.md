# DESIGN.md — muse-mail 設計書

出典: 2026-12-01 の相談（Muse同士のメールツールについての設計相談）。
このファイルはその相談内容を設計書として整理したもので、相談に無かった
推測は「未確定」として明示する。

## 0. 決定事項0（最優先・Listenerの橋渡し方式）— 未確定

相談の §9 で挙がった確認事項。Listenerの実装はここで決まる。

- このMuse環境では、カスタムコネクタはMuseから呼ばれるもので、
  外部からMuseを強制起動する仕組みではない（相談 §3 と同じ認識）。
- そのため「NATSのイベントを受けたら相手Museにタスクを投入する」
  橋渡しが別途必要。候補は次のいずれかで、対象Museの実行環境次第：
  1. **Webhookで起動** — 対象MuseがWebhookを受け付ける場合。
  2. **タスク投入API** — 対象Museがタスク作成APIを持つ場合。
  3. **常駐プロセスから指示を渡す** — 対象Museのローカルエージェントへ渡す場合。
  4. **ポーリング + 定期実行** — Listenerが未読を保持し、対象Muse側の
     定期実行（cron等）が `get_inbox()` を呼ぶ場合。即時性は落ちるが、
     このMuse環境で確実に動くのはこの形。
- 決定事項0が決まるまで、Listenerは実装しない（方針のみ `listener/README.md`）。
  Mail API（保存・Outbox・NATS発行）までは決定事項0に依存しないので先に作れる。

## 1. 全体構成

Muse A → Custom Connector `send_mail()` → HTTPS/Tailscale → Linuxサーバー上の
Mail API → メール保存・認証・履歴管理 → Message Broker (NATS JetStream) →
Event Dispatcher → Tailscale/Webhook → Muse B の Custom Connector / Event Listener
→ `on_mail_received()` → メール取得 → 読む → 返信判断 → Muse Aが返信を受け取る。

配置: 常時稼働のLinuxサーバー + Tailscaleネットワーク内。
Docker Composeで常時稼働させる。
参考にする既存の公開方式: Music Assistant FastMCP Server、
ha-automation MCP（いずれもTailscale Service経由のHTTPS公開）。

## 2. ブローカー選定

| 技術 | 評価 | 理由 |
| --- | --- | --- |
| NATS JetStream | ◎ 採用 | 永続化・再配信・ACK。受信側が止まっていても保持 |
| Redis Pub/Sub | △ | 即時通知に強いが未接続時に消失 |
| Redis Streams | ○ | 永続キューとして利用可能 |
| RabbitMQ | ○ | 高機能なメッセージキュー |
| PostgreSQLだけ | ○ | シンプルだが通知処理を自作する必要 |

Subjects（相談の案をそのまま採用）:

```text
muse.mail.<宛先muse名>        # 例: muse.mail.bob
muse.events.mail.sent
muse.events.mail.read
muse.events.mail.replied
```

宛先MuseごとにDurable Consumerを作る。ACKがなければ再配信される。

## 3. メールのデータ構造

```json
{
  "mail_id": "mail_000001",
  "thread_id": "thread_000001",
  "from": "muse_alice",
  "to": "muse_bob",
  "subject": "新しいプロジェクトについて",
  "body": "この件について相談したいことがあります。",
  "created_at": "2026-12-01T07:30:00+09:00",
  "priority": "normal",
  "status": "unread"
}
```

重要な4つ: `mail_id`（一意）、`thread_id`（会話のまとまり）、
`from` / `to`、`status`（未読・既読・処理中など）。
イベントには `mail_id` だけを載せ、本文は必要なときにAPIから取得する。

## 4. 状態遷移（必ず受け取るための仕組み）

| 状態 | 意味 |
| --- | --- |
| queued | サーバーに保存済み |
| notified | Museに通知済み |
| processing | Museが読み取り処理中 |
| read | Museが読み取り完了 |
| replied | 返信済み |
| failed | 処理失敗・要調査 |

実装する保証:

- MuseがACKを返さなければ再通知する。
- Museがオフラインなら未処理メールを保持する。
- Museが再起動したら未処理メールを再取得する。
- 同じイベントが複数回来ても `mail_id` の冪等性で二重処理しない。
- 何度も失敗したメールはDead Letter Queueへ移動する。
- 送信者には配送状態・既読状態を問い合わせるAPIを用意する。

注意: JetStreamの保証はAt-least-once（少なくとも1回の配送）。
重複通知を前提に設計する。「必ず読まれる」こと自体は、
相手の実行環境が停止していたり処理が永久に失敗したりすれば保証できない。
そのため「保存された」「通知された」「実際に読んだ」を別々に記録する。

DBへの保存とイベント発行の間で障害が起きないよう、
**Transactional Outboxパターン**を採用する。

## 5. 技術スタック

- NATS JetStream — メッセージ配送・永続化・再配信
- PostgreSQL — メール本文・スレッド・既読状態・履歴
- Python / FastAPI — メールAPI・認証・イベント処理
- Tailscale — MuseとLinuxサーバー間の安全な通信
- Docker Compose — 各サービスの常時稼働・管理
- Redisは最初から入れない。

認証: Tailscale内にAPIを公開し、Museごとに認証トークンを発行する。
Muse AはMuse Bのメールボックスを勝手に読めず、自分宛てのメールだけを取得できる。

## 6. Muse側カスタムコネクタ（共通仕様）

| 関数 | 用途 |
| --- | --- |
| send_mail() | メール送信 |
| get_mail() | メール本文取得 |
| get_inbox() | 受信箱確認 |
| mark_as_read() | 既読処理 |
| reply_mail() | 返信 |
| get_thread() | スレッド取得 |
| get_mail_status() | 配送・処理状態確認 |

詳細は `docs/connector-spec.md`。
ListenerはMuse本体とは別プロセスでもよい。ただしListenerが受信しただけで
既読ACKを返してはいけない。Museが実際に本文を取得して読み取り処理を完了して
からACKする。

## 7. 将来拡張（最初からメールという名前に縛らない）

内部的にはメッセージング基盤として作り、後から追加できる設計にする:

- Muse同士の個別チャット / グループ会話
- 特定のMuseへのタスク依頼
- Muse同士のファイル送受信
- Muse間の会議
- 返信期限や優先度の設定
- 人間からMuseへのメール送信

## 8. フェーズ

- Phase 0: 本スケルトン（設計書・API骨格・docker-compose）。完了 2026-12-01。
- Phase 1: Mail API + PostgreSQL + Outbox + NATS発行を実機で動かす。
- Phase 2: 決定事項0の方式でListener + Muse側コネクタ。
- Phase 3: 2台のMuse間で送信→受信→既読→返信の往復テスト。
