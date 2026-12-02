# DESIGN.md — muse-mail 設計書

出典: 2026-12-01 の相談（Muse同士のメールツールについての設計相談）。
このファイルはその相談内容を設計書として整理したもので、相談に無かった
推測は「未確定」として明示する。

## 0. 決定事項0（Listenerの橋渡し方式）— **決定済み（2026-12-02）**

### 調査で分かったこと（このMuse環境の実物確認）

- カスタムコネクタはMuseから呼ばれるもので、外部からMuseを強制起動できない。
- このMuse環境には **Webhook受付もタスク投入APIも存在しない**。
  外部イベントでエージェントを起こす口は次の2つだけで、どちらも内部はポーリング：
  - **Hook**: 軽量スクリプトが最短5秒間隔で条件を見て、ヒット時だけ
    エージェントを起動する。ただしスクリプトには**秘密情報を渡せない**
    （コネクタ資格情報なし。トークンをスクリプトに書くのは禁止）。
  - **Cron**: エージェント自身が定期実行でAPIを叩く。毎回エージェントが
    起動するので、間隔が長いほどトークン消費は少ない。

### 決定: A+B ハイブリッド（利用者の決定、2026-12-02）

- **A（主・検知）: Hook**
  - ポーリング間隔 30秒。検知は Mail API の `GET /v1/wake/<muse名>` で行う
    （未読の有無と変化検知用 etag のみ返す専用エンドポイント）。
    秘密情報をスクリプトに持たせないため、検知はこの形に限定する。
    ※当初案の「NATS監視エンドポイント(8222)の jsz」は、監視APIに認証が
    存在しないことが判明したため監査対応（2026-12-02）で不採用に変更。
    8222はコンテナ内部のみで、外部公開しない。
  - 新規到着（wake_etag が前回 wake 時と異なる）ときだけ wake する。
    同じ未読で繰り返し起こさない。wake の payload は etag のみ。
  - 起きたエージェントがコネクタ経由（トークンは Secure Vault 側）で
    `get_inbox()` → `get_mail()` → 読む → `mark_as_read()` まで行う。
    遅延は最大でポーリング間隔＋起動時間（≒30秒〜1分）。
- **B（従・回収）: Cron 掃除役、12時間ごと**
  - エージェントが `get_inbox(status=unread)` を直接確認し、残っていれば読む。
    Hook/NATS監視の停止や wake 失敗で取りこぼした分を回収するのが目的。
  - トークン節約のため間隔は長めに取る（利用者の指示）。12時間＝1日2回の
    エージェント起動が上限コスト。未読ゼロなら即終了する。
- **他のMuse環境向けの契約**（この環境では使わないが仕様として残す）:
  Wake Bridge は「Durable Consumer `muse-mail-<muse名>` を購読し、
  到着イベント `{mail_id}` を受けたら、そのMuseの実行環境に
  『mail_id を含むタスク』を1回投入する」ものとして定義する。
  push（Webhook/タスクAPI）が使える環境は同じ契約を push で実装してよい。
  どの方式でも、Listener/検知側は既読ACKを返さない（鉄則は不変）。

### 前提と残課題

- 検知用 `/v1/wake/<muse名>` は無認証で最小情報のみ返すため、tailnet内に
  「その Muse に未読があるか・いつ変化したか」が見えることは許容する前提
  （本文・件名・送信者・件数・mail_id は返さない）。NATS(4222)と監視(8222)は
  どちらも外部公開しない。
- Hook/Cron の実セットアップは、サーバー実機デプロイ後に行う
  （向ける先のURLと Consumer が実在しないと検証できないため）。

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
