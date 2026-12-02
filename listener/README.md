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
- 検知: NATS監視エンドポイント `:8222/jsz?streams=true&consumers=true` から
  Stream `MUSE_MAIL` の状態（`last_seq`）と自分の Consumer
  `muse-mail-<自Muse名>` の `num_pending` を読む。本文・トークンは扱わない。
- wake 条件: `num_pending > 0` かつ `last_seq` が前回 wake 時に記録した値より
  大きい。前回値は `~/hooks/state/` に保持する（dry run では書き換えない）。
- wake payload: `{"pending": <件数>, "last_seq": <値>}` のみ。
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
2. 監視エンドポイント（8222）の tailnet 公開を確認する。
3. Hookスクリプトを配置し、dry run で silent/wake の判断を検証してから有効化。
4. Cron 掃除役を12時間間隔で登録する。
5. テストメールを送り、Aで読まれること、Bでも回収できることを確認する。
