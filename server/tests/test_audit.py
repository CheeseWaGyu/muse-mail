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
    send(client)
    resp = client.get("/v1/wake/bob")  # 認証なし（Hook検知専用）
    assert resp.status_code == 200
    data = resp.json()
    assert data["has_unread"] is True and data["unread_count"] == 1
    assert set(data) == {"muse", "has_unread", "unread_count", "latest_mail_id"}
    assert client.get("/v1/wake/nobody").status_code == 404
    mail_id = data["latest_mail_id"]
    client.post(f"/v1/mails/{mail_id}/read", headers=auth("bob"))
    assert client.get("/v1/wake/bob").json()["has_unread"] is False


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
        for _ in range(3):
            assert outbox.relay_outbox(session, client.fake_publisher) == 0
        from app.models import OutboxEvent
        event = session.query(OutboxEvent).filter_by(mail_id=mail_id).one()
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
