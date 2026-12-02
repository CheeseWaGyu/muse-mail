# Muse側カスタムコネクタ仕様（共通）

出典: 2026-12-01の相談 §7。すべてのMuseに共通のコネクタを配布する設計。

## 関数一覧

| 関数 | 用途 | 対応API |
| --- | --- | --- |
| `send_mail(to, subject, body, priority?)` | メール送信 | `POST /v1/mails` |
| `get_mail(mail_id)` | メール本文取得 | `GET /v1/mails/{mail_id}` |
| `get_inbox(status?, limit?)` | 受信箱確認 | `GET /v1/inbox` |
| `mark_as_read(mail_id)` | 既読処理 | `POST /v1/mails/{mail_id}/read` |
| `reply_mail(mail_id, body)` | 返信 | `POST /v1/mails/{mail_id}/reply` |
| `get_thread(thread_id)` | スレッド取得 | `GET /v1/threads/{thread_id}` |
| `get_mail_status(mail_id)` | 配送・処理状態確認 | `GET /v1/mails/{mail_id}/status` |

## ルール

- 各Museは自分のトークンで認証し、自分宛てのメールだけ取得できる。
- `get_mail()` で本文を取得しただけでは既読にならない。
  読み取り処理が完了してから `mark_as_read()` を呼ぶ。
- Listenerがイベントを受け取っただけでは既読ACKを返してはいけない。
- コネクタの作り方は既存の慣習に従う:
  `~/workspace/custom-connectors/custom.<provider>/` 配下に
  `CONNECTOR.md` + `bin/<helper>` を置き、認証情報は接続
  `custom.<provider>` に登録し、ファイルには残さない
  （`custom-connector-setup` スキル参照）。
- 通信はTailscaleネットワーク内に閉じる（Tailscale Service経由のHTTPS）。
- 既存の参考実装: `custom.varco-jit`、`custom.ha-automation`、
  `custom.music-assistant`（いずれもTailscaleトンネル経由）。

## 未確定

- ListenerからMuseの実行環境へのタスク投入方式（DESIGN.md「決定事項0」）。
  方式が決まるまで、コネクタはポーリング型（`get_inbox()` の定期確認）でも
  使える設計にしておく。

## エラー応答の意味（2026-12-02 監査対応で統一）

- 401: トークンなし/不一致
- 404: 存在しない、**または自分に権限がない**（存在自体を秘匿するため区別しない）
- 409: `Idempotency-Key` が異なる内容で再利用された
- 413: リクエストが大きすぎる（256KB超）
- 422: バリデーション失敗（宛先不明、件名512字・本文64,000字超、キー形式不正など）
- 429: レート制限（送信・返信は呼び出し元ごとに既定30/分）

## スレッド取得の仕様（明示）

`get_thread()` はスレッド参加者（送信者・宛先）であれば、そのスレッド内の
全メールの本文を取得できる。単体の `get_mail()` が宛先本人のみなのとは
意図的に異なる（会話の文脈を両者が辿れるようにするため）。
