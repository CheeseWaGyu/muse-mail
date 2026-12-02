# muse-mail — コーディングエージェントへの開発指示書

以下をそのままコピーして、実装を担当するコーディングエージェントに渡してください。
設計の根拠は `DESIGN.md`、Muse側の関数仕様は `docs/connector-spec.md` を参照。

---

あなたは、Muse同士のイベント駆動型メッセージング基盤「muse-mail」を
設計・実装するエンジニアです。以下の要件をすべて満たす、実際に動作する
成果物を作成してください。不明点は推測で進めず、最後に「確認事項」として列挙してください。

## 1. 背景と全体像

- 利用者は、複数のMuse（Meta Muse）が常時稼働するTailscaleネットワークと
  Linuxサーバーを持っている。
- あるMuseからメールが送信されたら、別のMuseが必ずそのタイミングで
  メールを受け取り、読む仕組みがほしい。
- 設計の中心は「メール保存」と「受信イベントで相手Museを起こすこと」の分離。
  メール本文はPostgreSQLに保存し、通知はNATS JetStreamのイベントとして別管理する。
  通知が失敗してもメール自体は失われないこと。
- カスタムコネクタ単体では相手Museを起動できないため、常駐Listener / Hookが
  イベントを受けてMuseの実行環境へタスクとして渡す橋渡しが要る。
  **この橋渡しの方式は未確定（DESIGN.md「決定事項0」）のため、Phase 1では
  Listenerを実装しないこと。** Mail API・保存・Outbox・NATS発行までを作る。
  Listenerは方式が決まってからPhase 2で実装する。

## 2. 技術スタックと配置

- 言語: Python 3.12以上。APIはFastAPI、検証はpydantic、DBはSQLAlchemy +
  PostgreSQL、NATSクライアントは `nats-py`（JetStream対応）。依存バージョンはピン留めすること。
- 配置: Docker Compose（`docker-compose.yml` に nats・postgres・api）。
  NATSはJetStream有効化（`-js`）。各サービスは再起動後も自動で復帰すること。
- 公開方法: Tailscaleネットワーク内に閉じる。APIはTailscale Service経由で
  HTTPS公開する想定だが、Serviceの作成自体は利用者が行うので、成果物は
  「指定ポートでHTTPを待ち受けるサーバー」と「Serviceとして公開する手順書」でよい。
  参考: Music Assistant FastMCP Server、ha-automation MCPの公開方式。
- トークン類をソースコード・設定ファイル・ログに平文で残さないこと。
  シークレットは環境変数または権限0600のファイルからのみ読む。

## 3. 認証

- サーバーはMuseごとにBearerトークンを発行する。トークンは利用者が発行・配布する。
  トークンとMuse名の対応は0600のシークレットファイル
  （例: `/data/muse_tokens.json`）で管理し、起動時に読み込む。
- すべてのAPIリクエストで `Authorization: Bearer <token>` を検証する。
  不一致・欠落は401。比較は定数時間比較で行う。
- 認可ルール: あるMuseは自分宛てのメールだけ取得・既読・返信できる。
  他のMuse宛てのメール本文の取得は403で拒否する。
  送信は `from` が自分のMuse名と一致する場合のみ許可する。
- トークンの再生成（ローテーション）手順もREADMEに書くこと。

## 4. データモデル

`server/app/models.py` の骨格に沿って実装すること。

- Mail: `mail_id`（`mail_` + ULID相当の一意なID。サーバー側で生成）、
  `thread_id`（新規は送信時に生成、返信時は元のスレッドを継承）、
  `from_muse`、`to_muse`、`subject`、`body`、`priority`（normal/low/high）、
  `status`（queued/notified/processing/read/replied/failed）、
  `created_at`、`read_at`（nullable）、`delivery_attempts`。
- OutboxEvent: メール保存と同一トランザクションで書き込む。
  `event_id`、`mail_id`、`subject`（例: `muse.mail.<to_muse>`）、
  `payload`（`mail_id` のみ。本文は載せない）、`published`（bool）、
  `created_at`。リレーが未発行のものを拾ってNATSへ発行し、発行済みにする。
- DeliveryLog: 「保存された」「通知された」「実際に読んだ」を別々に記録する。
  各イベントに時刻と結果を残す。

## 5. API仕様

すべて `/v1` 配下。詳細は `docs/connector-spec.md`。

1. `POST /v1/mails` — 送信。DB保存とOutbox書き込みを同一トランザクションで行う。
   成功時は `mail_id`・`thread_id`・`status: queued` を返す。
2. `GET /v1/mails/{mail_id}` — 本文取得。宛先本人のみ。
   取得しただけでは既読にしない（既読は別API）。
3. `GET /v1/inbox?status=unread&limit=50` — 自分宛ての受信箱一覧。
4. `POST /v1/mails/{mail_id}/read` — 既読処理。`status` を `read` にし、
   `read_at` を記録し、JetStreamへ `muse.events.mail.read` を発行する。
   冪等にすること（既にreadでも成功を返す）。
5. `POST /v1/mails/{mail_id}/reply` — 返信。元のスレッドを継承した新規メールを作成し、
   元メールを `replied` にする。返信先は元の送信者。
6. `GET /v1/threads/{thread_id}` — スレッド取得（参加者のみ）。
7. `GET /v1/mails/{mail_id}/status` — 配送・処理状態確認（送信者と宛先のみ）。

共通: 存在しない `mail_id` は404、権限外は403、バリデーション失敗は422。
NATSへの発行が一時的に失敗しても、メール保存自体は成功として返すこと
（Outboxリレーが後で再送する）。その旨をレスポンスに含めること。

## 6. NATS JetStream

- Stream名: `MUSE_MAIL`、Subjects: `muse.mail.*` と `muse.events.mail.*`。
- 送信時のイベント: `muse.mail.<to_muse>` に `{"mail_id": ...}` のみを載せる。
- 既読・返信時にも対応する `muse.events.mail.read` / `muse.events.mail.replied`
  を発行する（購読側が状態を追えるようにする）。
- 宛先MuseごとにDurable Consumerを作る想定で、Consumer名は
  `muse-mail-<muse名>` とする。Consumerの作成手順をREADMEに書くこと。
- NATSが落ちている間もメール送信は受け付け、Outboxリレーが復旧後に発行すること。
  リレーは `published=false` のイベントを古い順に処理し、発行成功時のみ
  `published=true` にする。

## 7. テスト

少なくとも以下を、実DB・実NATSなしで動く単体テストとして用意すること
（モックで検証）:

- (a) 認証の成功/失敗、他人のメール取得の拒否
- (b) 送信時にメール保存とOutbox書き込みが同一トランザクションであること
- (c) Outboxリレーが未発行イベントを発行し、発行済みにする
- (d) 既読処理の冪等性（2回呼んでもreadのまま、エラーにならない）
- (e) 返信が元のスレッドを継承し、元メールがrepliedになること
- (f) 重複イベント（同じmail_idの通知が2回来ても）二重処理しないこと

## 8. 納品物

1. ソースコード一式（`server/` 配下。`docker-compose.yml` を含む）
2. `README.md`: インストール手順、Tailscale Serviceとして公開する手順
   （ポートとパスの指定方法）、トークンの発行・確認・再生成手順、
   NATS Consumerの作成手順
3. 単体テスト（§7）
4. 動作確認手順書: 2つのMuse役（トークンA/B）で、送信→受信箱確認→
   本文取得→既読→返信→送信者側での状態確認までをcurlで通す手順
5. 実装しなかったこと・割り切ったこと・利用者に確認が必要な事項の一覧
   （特に決定事項0に関わるものは明記すること）

## 9. 禁止事項

- トークンやパスワードのハードコード、ログ出力
- 本文をNATSイベントに載せること（イベントには `mail_id` のみ）
- Listenerの実装（Phase 1では禁止。方式未確定のため）
- 汎用プロキシ、任意URLへのリクエスト、シェル実行などのツールの追加
- 検証を省略した送信経路（「強制送信」フラグ等）の実装

以上の要件で実装してください。まず最初に、設計概要（ディレクトリ構成、
使用ライブラリ、DBスキーマ、NATS Stream/Consumer設計）と、要件の中で
解釈に迷った点があればその解釈を提示し、その後に実装に進んでください。

---
