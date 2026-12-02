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
   `/addon_configs/<リポジトリハッシュ>_muse_mail/muse_tokens.json` を作り、
   `chmod 600` 相当で置く。ストア経由のアドオンでは設定フォルダ名に
   リポジトリのハッシュが付く（例: `87e801db_muse_mail`。実際の名前は
   `ls /addon_configs` で確認する）。`/addon_configs/muse_mail/` は
   ローカルアドオン用で、ストア版では読まれない（2026-12-02 実機で確認）。
   中身は `{"<muse名>": "<トークン>", ...}`。初回の往復テスト用に
   まず2名分を発行する（名前と値は Muse と相談して決める。
   トークン値はチャットに貼らないこと — 生成はサーバー側で行う）。
3.5. **管理者を設定（任意だが推奨）**
   アドオン設定の `admin_muses` に、DLQ再投入（requeue）を許可する
   Muse名をカンマ区切りで入れる（例: 自分のMuse名）。未設定だと
   requeue は全員403になり、障害時の復旧操作ができない。
4. **アドオンを起動**し、ログに以下が出ることを確認:
   - `Starting NATS JetStream`
   - `Starting muse-mail API on :8090`
   - トークンファイル未配置だと API は起動を拒否する（fail-fast、監査対応）。
     その場合は 3. の配置を確認してからアドオンを再起動すること
5. **Tailscale Service を作成**（Music Assistant と同じ方式）
   - Service名: `muse-mail` → 転送先 `http://127.0.0.1:8090`
   - 監視ポート 8222 は公開しない（監査対応。検知は API の
     `/v1/wake/<muse名>` エンドポイントで代替する）

## Muse の作業（起動後）

- Tailscale経由で `GET /healthz` と、トークンを使った `/v1/inbox` の
  疎通を確認する（401/200 の切り分けまで）
- カスタムコネクタ `custom.muse-mail` を作り、このMuse分のトークンを
  Secure Vault 経由で登録する
- Hook（A）と掃除役Cron（B・12時間）を登録し、テストメールで往復確認する
  （NATSへ直接つなぐ手順はない。検知は `/v1/wake/<muse名>`、
  読み取りはAPI経由が現行方式。Listener用NATSユーザーは存在しない）

## 注意

- ホストに公開されるのはポート 8090 のみ。NATS(4222)と監視(8222)はアドオン内部のみで、到達範囲の確認は不要になった（監査対応 2026-12-02）。
- **8090の到達範囲は設定だけでは保証されない（再監査対応）**: HAアドオンの
  ポート公開はホストの全インターフェースに及びうる。本番運用前に、LAN内の
  別端末から `curl http://<HAのLANアドレス>:8090/healthz` を実行し、
  **接続できないこと**を確認すること。接続できる環境では、HAホスト側の
  ファイアウォールで 8090 を tailnet（100.64.0.0/10）からのみに制限するか、
  Tailscale ACL で Service へのアクセス元を絞ること。確認が済むまでは
  「Tailscaleのみ公開」とは扱わない。**LANやインターネットへ
  直接晒さず、Tailscale経由でのみ使う**こと（ファイアウォール前提は
  ha-automation MCP と同じ）。
- アドオンのアプリコードは `server/app` のコピー（`muse_mail/app`）。
  変更時は `deploy/sync_addon.sh` で再同期してから push すること。
