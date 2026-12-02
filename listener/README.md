# Wake Bridge（旧称 Listener）— A+B ハイブリッド（決定済み 2026-12-02）

方式の決定経緯と契約は `../DESIGN.md` の「0. 決定事項0」を参照。
ここには、このMuse環境での実装物とセットアップ手順を置く。

## 構成

| 役割 | 実装 | 間隔 | 秘密情報 |
|---|---|---|---|
| A: 検知 | Hook（軽量スクリプト→wakeでエージェント起動） | 30秒ポーリング | 持たない |
| B: 回収 | Cron（エージェント定期実行） | 12時間 | コネクタ経由のみ |

## A: Hook

- 雛形: `muse-mail-wake.sh.example`
  （実運用では `~/hooks/scripts/muse-mail-wake.sh` に置き、Hookとして登録する）
- 検知: Mail API の `GET /v1/wake/<自Muse名>` を読む。返すのは
  未読の有無と変化検知用の不透明な `wake_etag` のみ
  （本文・件名・送信者・件数・mail_id は返さない。再監査対応 2026-12-02）。
  当初案の「NATS監視エンドポイント(8222)の jsz」は、監視APIに認証がなく
  情報量も多いため、監査対応（2026-12-02）で不採用とし、8222は公開しない。
- wake 条件: 未読あり かつ `wake_etag` が前回 wake 時に記録した値と異なる。
  前回値は `~/hooks/state/` に保持する（dry run では書き換えない）。
- wake payload: `{"wake_etag": <etag>}` のみ。
- 起きたエージェントへの指示（Hook登録時の prompt の要旨）:
  「muse-mail コネクタで get_inbox(status=unread) を呼び、各メールを
  get_mail で取得して内容を把握し、読み終えたものから mark_as_read する。
  返信が必要な内容なら下書きをユーザーに提示してから送る（勝手に送らない）。
  処理結果は要約してユーザーに報告する。」
- 前提: 監視エンドポイントを tailnet 経由で読めること（DESIGN.md §0 残課題）。

## B: Cron 掃除役

- 雛形: `cron-sweep.md`（そのまま cron の body に使う文面）
- 間隔: 12時間（トークン節約のため長め。利用者の指示、2026-12-02）
- 未読ゼロなら何も報告せず終了する。未読があれば A と同じ手順で読む。

## 鉄則（方式によらず）

- 検知しただけでは既読ACKを返さない。
- Museが実際に `get_mail()` で本文を取得し、読み取り処理を完了してから
  `mark_as_read()` でACKする。
- 重複イベントは `mail_id` の冪等性で二重処理しない。
- ACKがなければJetStreamが再配信する（At-least-onceを前提にする）。

## セットアップ順序（実機デプロイ後）

1. サーバーをデプロイし、宛先Museごとの Durable Consumer を作る
   （手順は本体 README「NATS Consumer の作成手順」）。
2. API の `/v1/wake/<muse名>` が Tailscale Service 経由で読めることを確認する（8222は公開しない）。
3. Hookスクリプトを配置し、dry run で silent/wake の判断を検証してから有効化。
4. Cron 掃除役を12時間間隔で登録する。
5. テストメールを送り、Aで読まれること、Bでも回収できることを確認する。
