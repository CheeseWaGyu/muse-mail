# Home Assistant マシンへの導入手順（アドオン方式）

配置先: homeassistant のマシン（HAOS）。任意の docker compose は使えないため、
ha-muse-automation-mcp と同じ **HAアドオン** の形で入れる。
アドオン1つに Mail API + NATS JetStream を同梱し、DBは当面 SQLite
（`/data` に永続化）。規模が個人利用のため十分という割り切りで、
外部PostgreSQLを使いたい場合はアドオン設定 `database_url` で差し替え可能。

## Môn の作業（HA画面）

1. **アドオンリポジトリ追加**
   設定 → アドオン → アドオンストア → ⋮ → リポジトリを追加:
   `https://github.com/CheeseWaGyu/muse-mail`
2. **「muse-mail」アドオンをインストール**（ビルドに数分かかる想定）
3. **トークン対応表を配置**
   `/addon_configs/muse_mail/muse_tokens.json` を作り、`chmod 600` 相当で置く。
   中身は `{"<muse名>": "<トークン>", ...}`。初回の往復テスト用に
   まず2名分を発行する（名前と値は Muse と相談して決める。
   トークン値はチャットに貼らないこと — 生成はサーバー側で行う）。
4. **アドオンを起動**し、ログに以下が出ることを確認:
   - `Starting NATS JetStream`
   - `Starting muse-mail API on :8090`
   - `muse_tokens.json not found` の警告が出たら 3. の配置漏れ
5. **Tailscale Service を作成**（Music Assistant と同じ方式）
   - Service名: `muse-mail` → 転送先 `http://127.0.0.1:8090`
   - 監視ポート 8222 は Service にせず、tailnet 上のマシンアドレス直通で使う
     （Muse のVMからの到達確認は Muse 側で行う）

## Muse の作業（起動後）

- Tailscale経由で `GET /healthz` と、トークンを使った `/v1/inbox` の
  疎通を確認する（401/200 の切り分けまで）
- カスタムコネクタ `custom.muse-mail` を作り、このMuse分のトークンを
  Secure Vault 経由で登録する
- Durable Consumer `muse-mail-<muse名>` を作成する
- Hook（A）と掃除役Cron（B・12時間）を登録し、テストメールで往復確認する

## 注意

- ポート 8090/4222/8222 はホストに公開される。**LANやインターネットへ
  直接晒さず、Tailscale経由でのみ使う**こと（ファイアウォール前提は
  ha-automation MCP と同じ）。
- アドオンのアプリコードは `server/app` のコピー（`muse_mail/app`）。
  変更時は `deploy/sync_addon.sh` で再同期してから push すること。
