"""監査対応（2026-12-02）のテスト。

対象: トークンファイル検証、サイズ制限、レート制限、返信の冪等性、
Idempotency-Keyの検証と不一致409、存在秘匿、wakeエンドポイント、
readyz、OutboxのDLQとNats-Msg-Id付与。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from conftest import auth, send  # noqa: E402


def test_token_file_validation_rejects_bad_files(tmp_path):
    import json

    from app.auth import validate_tokens
    import os

    def check(content):
        f = tmp_path / "t.json"
        f.write_text(content, encoding="utf-8")
        os.environ["TOKEN_FILE"] = str(f)
        return validate_tokens

    import pytest
    with pytest.raises(Exception):
        check(json.dumps({"a": "short"}))()  # 短すぎる
    with pytest.raises(Exception):
        check(json.dumps({"a": "x" * 20, "b": "x" * 20}))()  # 重複
    with pytest.raises(Exception):
        check(json.dumps({"a": ""}))()  # 空
    assert check(json.dumps({"a": "x" * 20}))() == {"a": "x" * 20}


def test_body_and_subject_size_limits(client):
    big = client.post("/v1/mails",
                      json={"to": "bob", "subject": "s", "body": "x" * 64_001},
                      headers=auth("alice"))
    assert big.status_code == 422
    long_subject = client.post("/v1/mails",
                               json={"to": "bob", "subject": "s" * 513, "body": "b"},
                               headers=auth("alice"))
    assert long_subject.status_code == 422


def test_idempotency_key_format_and_mismatch(client):
    bad = client.post("/v1/mails", json={"to": "bob", "subject": "s", "body": "b"},
                      headers={**auth("alice"), "Idempotency-Key": "short"})
    assert bad.status_code == 422
    headers = {**auth("alice"), "Idempotency-Key": "key-0001"}
    client.post("/v1/mails", json={"to": "bob", "subject": "s", "body": "b"}, headers=headers)
    mismatch = client.post("/v1/mails",
                           json={"to": "bob", "subject": "s", "body": "DIFFERENT"},
                           headers=headers)
    assert mismatch.status_code == 409


def test_reply_idempotency(client):
    mail_id = send(client).json()["mail_id"]
    headers = {**auth("bob"), "Idempotency-Key": "reply-0001"}
    first = client.post(f"/v1/mails/{mail_id}/reply", json={"body": "ans"}, headers=headers)
    second = client.post(f"/v1/mails/{mail_id}/reply", json={"body": "ans"}, headers=headers)
    assert first.status_code == 201
    assert first.json()["mail_id"] == second.json()["mail_id"]
    inbox = client.get("/v1/inbox", headers=auth("alice")).json()["mails"]
    assert len([m for m in inbox if m["thread_id"] == first.json()["thread_id"]]) == 1


def test_existence_hiding_for_status(client):
    mail_id = send(client).json()["mail_id"]
    # 第三者には存在自体を見せない（404）。当事者は見える。
    assert client.get(f"/v1/mails/{mail_id}/status", headers=auth("carol")).status_code == 404
    assert client.get(f"/v1/mails/{mail_id}/status", headers=auth("alice")).status_code == 200


def test_wake_endpoint_minimal_info(client):
    mail_id = send(client).json()["mail_id"]
    resp = client.get("/v1/wake/bob")  # 認証なし（Hook検知専用）
    assert resp.status_code == 200
    data = resp.json()
    # mail_id自体も件数も返さない。不透明なetagだけが変化シグナル
    assert data["has_unread"] is True
    assert set(data) == {"muse", "has_unread", "wake_etag"}
    assert mail_id not in str(data)
    etag1 = data["wake_etag"]
    assert client.get("/v1/wake/bob").json()["wake_etag"] == etag1  # 変化なしなら同じ
    assert client.get("/v1/wake/nobody").status_code == 404
    client.post(f"/v1/mails/{mail_id}/read", headers=auth("bob"))
    after = client.get("/v1/wake/bob").json()
    assert after["has_unread"] is False and after["wake_etag"] != etag1


def test_readyz(client):
    resp = client.get("/readyz")
    assert resp.status_code == 200
    data = resp.json()
    assert data["ready"] is True and data["db"] is True
    assert data["token_count"] == 3
    assert "token" not in str(data).lower().replace("token_count", "").replace("token_file", "")


def test_outbox_dead_letter_after_max_attempts(client, monkeypatch):
    monkeypatch.setenv("OUTBOX_MAX_ATTEMPTS", "3")
    for name in list(sys.modules):
        if name == "app" or name.startswith("app."):
            del sys.modules[name]
    import importlib
    import app.outbox as outbox
    importlib.reload(outbox)
    outbox.MAX_PUBLISH_ATTEMPTS = 3

    client.fake_publisher.fail = True
    mail_id = send(client).json()["mail_id"]
    from app.db import SessionLocal
    session = SessionLocal()
    try:
        # 経過時間条件: 作りたては回数を超えてもDLQ入りしない
        for _ in range(3):
            assert outbox.relay_outbox(session, client.fake_publisher) == 0
        from app.models import OutboxEvent
        event = session.query(OutboxEvent).filter_by(mail_id=mail_id).one()
        assert event.dead is False
        # 作成時刻を過去にずらすとDLQ入りする
        from datetime import datetime, timedelta, timezone
        event.created_at = datetime.now(timezone.utc) - timedelta(hours=2)
        session.commit()
        outbox.DEAD_AFTER_SEC = 3600
        assert outbox.relay_outbox(session, client.fake_publisher) == 0
        session.refresh(event)
        assert event.dead is True and event.published is False
        # DLQ入りしたものはもう拾わない
        assert outbox.relay_outbox(session, client.fake_publisher) == 0
    finally:
        session.close()
    history = client.get(f"/v1/mails/{mail_id}/status", headers=auth("alice")).json()["history"]
    assert "dead_letter" in [h["event"] for h in history]


def test_relay_sets_msg_id_for_jetstream_dedup(client):
    send(client)
    assert client.fake_publisher.msg_ids, "publisher must receive a msg_id"
    assert all(mid and mid.startswith("evt_") for mid in client.fake_publisher.msg_ids)


def test_rate_limit_on_send(client, monkeypatch):
    import app.main as main
    monkeypatch.setattr(main, "_limiter", main._RateLimiter(2))
    assert send(client).status_code == 201
    assert send(client).status_code == 201
    assert send(client).status_code == 429


def test_requeue_dead_endpoint(client, monkeypatch):
    monkeypatch.setenv("MUSE_MAIL_ADMIN_MUSES", "alice")
    import app.main as main
    monkeypatch.setattr(main.os, "environ", {**main.os.environ,
                                             "MUSE_MAIL_ADMIN_MUSES": "alice"})
    client.fake_publisher.fail = True
    mail_id = send(client).json()["mail_id"]
    from app.db import SessionLocal
    from app.models import OutboxEvent
    session = SessionLocal()
    try:
        event = session.query(OutboxEvent).filter_by(mail_id=mail_id).one()
        event.dead = True
        session.commit()
    finally:
        session.close()
    assert client.post("/v1/admin/outbox/requeue").status_code == 401
    # 管理者allowlist外のMuseは実行できない
    assert client.post("/v1/admin/outbox/requeue",
                       headers=auth("bob")).status_code == 403
    resp = client.post("/v1/admin/outbox/requeue", headers=auth("alice"))
    assert resp.status_code == 200 and resp.json()["requeued"] == 1
    history = client.get(f"/v1/mails/{mail_id}/status",
                         headers=auth("alice")).json()["history"]
    requeued = [h for h in history if h["event"] == "requeued"]
    assert requeued and "alice" in requeued[0]["detail"]
    client.fake_publisher.fail = False
    from app.outbox import relay_outbox
    session = SessionLocal()
    try:
        assert relay_outbox(session, client.fake_publisher) == 1
    finally:
        session.close()


def test_chunked_body_size_limit(client):
    """Content-Lengthなし（chunked）でも実バイト数で413になる。"""
    def gen():
        yield b'{"to":"bob","subject":"s","body":"'
        yield b"x" * 300_000
        yield b'"}'
    resp = client.post("/v1/mails", content=gen(),
                       headers={**auth("alice"), "Content-Type": "application/json"})
    assert resp.status_code == 413


def test_idempotency_key_scoped_per_sender(client):
    """同じキーでも送信者が違えば衝突しない（複合一意制約）。"""
    h = {"Idempotency-Key": "shared-key-1"}
    a = client.post("/v1/mails", json={"to": "bob", "subject": "s", "body": "b"},
                    headers={**auth("alice"), **h})
    b = client.post("/v1/mails", json={"to": "alice", "subject": "s", "body": "b"},
                    headers={**auth("bob"), **h})
    assert a.status_code == 201 and b.status_code == 201
    assert a.json()["mail_id"] != b.json()["mail_id"]


def test_idempotency_priority_mismatch_is_409(client):
    headers = {**auth("alice"), "Idempotency-Key": "prio-key-1"}
    client.post("/v1/mails", json={"to": "bob", "subject": "s", "body": "b",
                                   "priority": "normal"}, headers=headers)
    resp = client.post("/v1/mails", json={"to": "bob", "subject": "s", "body": "b",
                                          "priority": "high"}, headers=headers)
    assert resp.status_code == 409


def test_migration_upgrades_old_schema(tmp_path, monkeypatch):
    """旧スキーマDBを init_db が移行し、送信者別キー登録ができることまで確認。"""
    import sqlite3
    db_file = tmp_path / "old.db"
    conn = sqlite3.connect(db_file)
    conn.execute("CREATE TABLE outbox_events (event_id TEXT PRIMARY KEY, "
                 "mail_id TEXT, subject TEXT, payload TEXT, published BOOLEAN, "
                 "created_at DATETIME)")
    # 旧モデル相当: idempotency_key に列定義の UNIQUE（自動インデックスになる）
    conn.execute("CREATE TABLE mails (mail_id TEXT PRIMARY KEY, "
                 "thread_id TEXT NOT NULL, from_muse TEXT NOT NULL, "
                 "to_muse TEXT NOT NULL, subject TEXT NOT NULL, body TEXT NOT NULL, "
                 "priority TEXT NOT NULL, status TEXT NOT NULL, "
                 "idempotency_key TEXT UNIQUE, created_at DATETIME NOT NULL, "
                 "read_at DATETIME, delivery_attempts INTEGER NOT NULL)")
    # 現行モデルと同じ明示インデックス（SQLiteでは名前が全体で一意）
    conn.execute("CREATE INDEX ix_mails_thread_id ON mails (thread_id)")
    conn.execute("CREATE INDEX ix_mails_to_muse ON mails (to_muse)")
    # 外部キーで mails を参照する子テーブル＋行
    conn.execute("CREATE TABLE delivery_log (id INTEGER PRIMARY KEY, "
                 "mail_id TEXT REFERENCES mails(mail_id), event TEXT NOT NULL, "
                 "detail TEXT NOT NULL, created_at DATETIME NOT NULL)")
    conn.execute("INSERT INTO mails VALUES ('m1','t1','alice','bob','s','b',"
                 "'normal','queued','key-1','2026-01-01',NULL,0)")
    conn.execute("INSERT INTO delivery_log VALUES (1,'m1','stored','',"
                 "'2026-01-01')")
    # 移行前: 別送信者の同じキーは旧制約で弾かれる
    import pytest as _pytest
    with _pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO mails VALUES ('m2','t1','bob','alice','s','b',"
                     "'normal','queued','key-1','2026-01-01',NULL,0)")
    conn.commit()
    conn.close()
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file}")
    import sys
    for name in list(sys.modules):
        if name == "app" or name.startswith("app."):
            del sys.modules[name]
    import app.db as db
    db.init_db()
    conn = sqlite3.connect(db_file)
    cols = [r[1] for r in conn.execute("PRAGMA table_info(outbox_events)")]
    assert "publish_attempts" in cols and "dead" in cols
    # 移行後: 別送信者の同じキーは登録できる
    conn.execute("INSERT INTO mails VALUES ('m2','t1','bob','alice','s','b',"
                 "'normal','queued','key-1','2026-01-01',NULL,0)")
    conn.commit()
    # データと関連行が保持され、インデックスが再作成され、FKが健全なこと
    assert conn.execute("SELECT COUNT(*) FROM mails").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM delivery_log").fetchone()[0] == 1
    idx = {r[1] for r in conn.execute("PRAGMA index_list('mails')")}
    assert "ix_mails_thread_id" in idx and "ix_mails_to_muse" in idx
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    # 同じ送信者の同じキーは今も弾かれる（複合一意）
    with _pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO mails VALUES ('m3','t1','alice','bob','s','b',"
                     "'normal','queued','key-1','2026-01-01',NULL,0)")
    conn.close()
