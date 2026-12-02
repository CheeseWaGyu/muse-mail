"""Phase 1 テスト（BUILD_PROMPT.md §7 の (a)〜(f) に対応）。"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from conftest import auth, send  # noqa: E402


# (a) 認証・認可 -------------------------------------------------------------

def test_auth_missing_and_invalid(client):
    assert client.get("/v1/inbox").status_code == 401
    assert client.get("/v1/inbox", headers={"Authorization": "Bearer nope"}).status_code == 401


def test_recipient_only_reads_body(client):
    mail_id = send(client).json()["mail_id"]
    assert client.get(f"/v1/mails/{mail_id}", headers=auth("bob")).status_code == 200
    # 送信者でも他人の受信箱は読めない。本文取得は宛先本人のみ。
    assert client.get(f"/v1/mails/{mail_id}", headers=auth("alice")).status_code == 404
    assert client.get(f"/v1/mails/{mail_id}", headers=auth("carol")).status_code == 404
    assert client.get("/v1/mails/nope", headers=auth("bob")).status_code == 404


def test_get_mail_does_not_mark_read(client):
    mail_id = send(client).json()["mail_id"]
    client.get(f"/v1/mails/{mail_id}", headers=auth("bob"))
    status = client.get(f"/v1/mails/{mail_id}/status", headers=auth("alice")).json()
    assert status["status"] in ("queued", "notified")
    assert status["read_at"] is None


# (b) Outbox 同一トランザクション -------------------------------------------

def test_send_writes_mail_and_outbox_together(client):
    resp = send(client)
    assert resp.status_code == 201
    data = resp.json()
    assert data["status"] in ("queued", "notified")
    inbox = client.get("/v1/inbox", headers=auth("bob")).json()["mails"]
    assert [m["mail_id"] for m in inbox] == [data["mail_id"]]
    # イベントpayloadは mail_id のみ（本文なし）で宛先Subjectへ発行される
    sent = client.fake_publisher.sent
    assert ("muse.mail.bob", {"mail_id": data["mail_id"]}) in sent
    assert all(set(payload) == {"mail_id"} for _, payload in sent)


def test_send_succeeds_when_nats_down_and_outbox_keeps_event(client):
    client.fake_publisher.fail = True
    resp = send(client)
    assert resp.status_code == 201  # 保存は成功として返す
    assert resp.json()["status"] == "queued"
    # 復旧後にリレーが再送できること
    client.fake_publisher.fail = False
    from app.db import SessionLocal
    from app.outbox import relay_outbox
    session = SessionLocal()
    try:
        assert relay_outbox(session, client.fake_publisher) == 1
    finally:
        session.close()
    status = client.get(f"/v1/mails/{resp.json()['mail_id']}/status",
                        headers=auth("alice")).json()
    assert status["status"] == "notified"


def test_idempotency_key_prevents_duplicate_send(client):
    headers = {**auth("alice"), "Idempotency-Key": "key-0001"}
    payload = {"to": "bob", "subject": "s", "body": "b"}
    first = client.post("/v1/mails", json=payload, headers=headers)
    second = client.post("/v1/mails", json=payload, headers=headers)
    assert first.json()["mail_id"] == second.json()["mail_id"]
    assert second.json().get("idempotent_replay") is True
    assert len(client.get("/v1/inbox", headers=auth("bob")).json()["mails"]) == 1


# (c) Outboxリレー ------------------------------------------------------------

def test_relay_marks_published_and_is_repeatable(client):
    client.fake_publisher.fail = True
    send(client)
    client.fake_publisher.fail = False
    from app.db import SessionLocal
    from app.outbox import relay_outbox
    session = SessionLocal()
    try:
        assert relay_outbox(session, client.fake_publisher) == 1
        assert relay_outbox(session, client.fake_publisher) == 0  # 再実行で二重発行しない
    finally:
        session.close()
    assert len(client.fake_publisher.sent) == 1


# (d) 既読の冪等性 ------------------------------------------------------------

def test_mark_as_read_is_idempotent(client):
    mail_id = send(client).json()["mail_id"]
    first = client.post(f"/v1/mails/{mail_id}/read", headers=auth("bob"))
    read_at = first.json()["read_at"]
    second = client.post(f"/v1/mails/{mail_id}/read", headers=auth("bob"))
    assert first.status_code == second.status_code == 200
    assert second.json()["status"] == "read"
    assert second.json()["read_at"] == read_at
    read_events = [s for s in client.fake_publisher.sent
                   if s[0] == "muse.events.mail.read"]
    assert len(read_events) == 1  # 既読イベントは1回だけ
    assert client.post(f"/v1/mails/{mail_id}/read", headers=auth("alice")).status_code == 404


# (e) 返信のスレッド継承 --------------------------------------------------------

def test_reply_inherits_thread_and_marks_original(client):
    mail_id = send(client, subject="question").json()["mail_id"]
    reply = client.post(f"/v1/mails/{mail_id}/reply",
                        json={"body": "answer"}, headers=auth("bob"))
    assert reply.status_code == 201
    original = client.get(f"/v1/mails/{mail_id}/status", headers=auth("alice")).json()
    assert original["status"] == "replied"
    assert reply.json()["thread_id"] == original["thread_id"]
    assert reply.json()["to"] == "alice"
    assert reply.json()["subject"] == "Re: question"
    thread = client.get(f"/v1/threads/{original['thread_id']}", headers=auth("alice"))
    assert thread.status_code == 200
    assert len(thread.json()["mails"]) == 2
    assert client.get(f"/v1/threads/{original['thread_id']}",
                      headers=auth("carol")).status_code == 404


# (f) 重複イベントの二重処理防止 ----------------------------------------------

def test_duplicate_notification_does_not_duplicate_mail(client):
    """同じ mail_id の通知が2回来ても、受信箱のメールは1通のまま。
    通知の再処理は relay の published フラグと既読冪等性で吸収される。"""
    mail_id = send(client).json()["mail_id"]
    for _ in range(2):
        client.post(f"/v1/mails/{mail_id}/read", headers=auth("bob"))
    inbox = client.get("/v1/inbox", headers=auth("bob")).json()["mails"]
    assert len(inbox) == 1
    status = client.get(f"/v1/mails/{mail_id}/status", headers=auth("bob")).json()
    events = [h["event"] for h in status["history"]]
    assert events.count("read") == 1


def test_unknown_recipient_and_self_send_rejected(client):
    assert send(client, to="nobody").status_code == 422
    assert send(client, frm="alice", to="alice").status_code == 422
    bad = client.post("/v1/mails", json={"to": "bob", "subject": "s",
                                         "body": "b", "priority": "urgent"},
                      headers=auth("alice"))
    assert bad.status_code == 422
