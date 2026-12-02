# 最初の push 手順（Môn用）

GitHub側で空のリポジトリを作ってから、この一式をそのまま push する。

## 1. GitHubで空のprivateリポジトリを作る

- https://github.com/new
- Owner: CheeseWaGyu / Name: `muse-mail` / **Private**
- README・.gitignore・ライセンスは**付けない**（空のまま作成）

## 2. DLしたzipを展開してpush（bash）

```bash
cd ~/Downloads   # zipを置いた場所
unzip muse-mail.zip
cd muse-mail
git init -b main
git add -A
git commit -m "Phase 0+1: design, Mail API with transactional outbox, tests"
git remote add origin git@github.com:CheeseWaGyu/muse-mail.git
# SSHでなければ: https://github.com/CheeseWaGyu/muse-mail.git
git push -u origin main
```

## 3. push後にやること

- Muse の GitHub App の対象リポジトリに `muse-mail` を追加する
  （追加してもらえれば、以降の push は Muse 側からもできるようになる）
- このファイル（FIRST_PUSH.md）は push に含めて構わない
  （手順の記録として残す想定）
