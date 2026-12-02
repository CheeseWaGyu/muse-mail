"""muse-mail Mail API（Phase 1）。

仕様は docs/connector-spec.md と BUILD_PROMPT.md §5。
- メール保存とOutbox書き込みは同一トランザクション。
- NATS発行が失敗しても送信は成功として返す（Outboxリレーが再送する）。
- 本文取得だけでは既読にならない。既読は POST .../read のみ、かつ冪等。
- イベントpayloadは {"mail_id": ...} のみ。本文は載せない。
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from pydantic import BaseModel, field_validator
from sqlalchemy.orm import Session

from .auth import authenticate, known_muses
from .db import get_session, init_db
from .models import DeliveryLog, Mail, MailStatus, OutboxEvent
from .nats_client import Publisher, default_publisher
from .outbox import relay_outbox

from contextlib import asynccontextmanager


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    init_db()
    yield


app = FastAPI(title="muse-mail", version="0.2.0-phase1", lifespan=_lifespan)
app.state.publisher: Publisher = default_publisher()

PRIORITIES = {"low", "normal", "high"}
UNREAD_STATUSES = {MailStatus.QUEUED.value, MailStatus.NOTIFIED.value,
                   MailStatus.PROCESSING.value}


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _mail_dict(mail: Mail, with_body: bool = False) -> dict:
    data = {
        "mail_id": mail.mail_id,
        "thread_id": mail.thread_id,
        "from": mail.from_muse,
        "to": mail.to_muse,
        "subject": mail.subject,
        "priority": mail.priority,
        "status": mail.status,
        "created_at": mail.created_at.isoformat() if mail.created_at else None,
        "read_at": mail.read_at.isoformat() if mail.read_at else None,
    }
    if with_body:
        data["body"] = mail.body
    return data


def _add_outbox(session: Session, mail: Mail, subject: str) -> OutboxEvent:
    event = OutboxEvent(
        event_id=_new_id("evt"),
        mail_id=mail.mail_id,
        subject=subject,
        payload=json.dumps({"mail_id": mail.mail_id}),
        published=False,
    )
    session.add(event)
    return event


def _get_mail_or_404(session: Session, mail_id: str) -> Mail:
    mail = session.get(Mail, mail_id)
    if mail is None:
        raise HTTPException(status_code=404, detail="mail not found")
    return mail


def _try_relay(session: Session, request: Request) -> None:
    """ベストエフォートで即時発行を試す。失敗しても呼び出しは成功扱い。"""
    try:
        relay_outbox(session, request.app.state.publisher)
    except Exception:
        session.rollback()


class SendMailRequest(BaseModel):
    to: str
    subject: str
    body: str
    priority: str = "normal"

    @field_validator("priority")
    @classmethod
    def _priority_ok(cls, v: str) -> str:
        if v not in PRIORITIES:
            raise ValueError("priority must be low, normal or high")
        return v


class ReplyRequest(BaseModel):
    body: str
    subject: str | None = None


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/v1/mails", status_code=201)
def send_mail(
    req: SendMailRequest,
    request: Request,
    idempotency_key: str | None = Header(default=None),
    caller: str = Depends(authenticate),
    session: Session = Depends(get_session),
):
    muses = known_muses()
    if muses and req.to not in muses:
        raise HTTPException(status_code=422, detail="unknown recipient")
    if req.to == caller:
        raise HTTPException(status_code=422, detail="cannot send mail to yourself")
    if idempotency_key:
        existing = (
            session.query(Mail)
            .filter(Mail.from_muse == caller,
                    Mail.idempotency_key == idempotency_key)
            .first()
        )
        if existing is not None:
            return {**_mail_dict(existing), "idempotent_replay": True}
    mail = Mail(
        mail_id=_new_id("mail"),
        thread_id=_new_id("thread"),
        from_muse=caller,
        to_muse=req.to,
        subject=req.subject,
        body=req.body,
        priority=req.priority,
        status=MailStatus.QUEUED.value,
        idempotency_key=idempotency_key,
    )
    session.add(mail)
    _add_outbox(session, mail, f"muse.mail.{req.to}")
    session.add(DeliveryLog(mail_id=mail.mail_id, event="queued", detail="stored"))
    session.commit()  # メールとOutboxを同一トランザクションで確定
    _try_relay(session, request)
    session.refresh(mail)
    return {**_mail_dict(mail), "delivery": "queued_or_notified"}


@app.get("/v1/inbox")
def get_inbox(
    status: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    caller: str = Depends(authenticate),
    session: Session = Depends(get_session),
):
    query = session.query(Mail).filter(Mail.to_muse == caller)
    if status == "unread":
        query = query.filter(Mail.status.in_(sorted(UNREAD_STATUSES)))
    elif status is not None:
        query = query.filter(Mail.status == status)
    mails = query.order_by(Mail.created_at.desc()).limit(limit).all()
    return {"mails": [_mail_dict(m) for m in mails]}


@app.get("/v1/mails/{mail_id}")
def get_mail(
    mail_id: str,
    caller: str = Depends(authenticate),
    session: Session = Depends(get_session),
):
    mail = _get_mail_or_404(session, mail_id)
    if mail.to_muse != caller:
        raise HTTPException(status_code=403, detail="only the recipient may read this mail")
    return _mail_dict(mail, with_body=True)  # 取得だけでは既読にしない


@app.post("/v1/mails/{mail_id}/read")
def mark_as_read(
    mail_id: str,
    request: Request,
    caller: str = Depends(authenticate),
    session: Session = Depends(get_session),
):
    mail = _get_mail_or_404(session, mail_id)
    if mail.to_muse != caller:
        raise HTTPException(status_code=403, detail="only the recipient may mark as read")
    if mail.status in (MailStatus.READ.value, MailStatus.REPLIED.value):
        return _mail_dict(mail)  # 冪等: 2回目以降も成功し、イベントは再発行しない
    mail.status = MailStatus.READ.value
    mail.read_at = _now()
    _add_outbox(session, mail, "muse.events.mail.read")
    session.add(DeliveryLog(mail_id=mail.mail_id, event="read", detail=""))
    session.commit()
    _try_relay(session, request)
    session.refresh(mail)
    return _mail_dict(mail)


@app.post("/v1/mails/{mail_id}/reply", status_code=201)
def reply_mail(
    mail_id: str,
    req: ReplyRequest,
    request: Request,
    caller: str = Depends(authenticate),
    session: Session = Depends(get_session),
):
    original = _get_mail_or_404(session, mail_id)
    if original.to_muse != caller:
        raise HTTPException(status_code=403, detail="only the recipient may reply")
    subject = req.subject or (
        original.subject if original.subject.startswith("Re: ")
        else f"Re: {original.subject}"
    )
    reply = Mail(
        mail_id=_new_id("mail"),
        thread_id=original.thread_id,  # スレッド継承
        from_muse=caller,
        to_muse=original.from_muse,
        subject=subject,
        body=req.body,
        priority=original.priority,
        status=MailStatus.QUEUED.value,
    )
    session.add(reply)
    _add_outbox(session, reply, f"muse.mail.{reply.to_muse}")
    original.status = MailStatus.REPLIED.value
    if original.read_at is None:
        original.read_at = _now()
    _add_outbox(session, original, "muse.events.mail.replied")
    session.add(DeliveryLog(mail_id=original.mail_id, event="replied",
                            detail=reply.mail_id))
    session.commit()
    _try_relay(session, request)
    session.refresh(reply)
    return _mail_dict(reply)


@app.get("/v1/threads/{thread_id}")
def get_thread(
    thread_id: str,
    caller: str = Depends(authenticate),
    session: Session = Depends(get_session),
):
    mails = (
        session.query(Mail)
        .filter(Mail.thread_id == thread_id)
        .order_by(Mail.created_at)
        .all()
    )
    if not mails:
        raise HTTPException(status_code=404, detail="thread not found")
    if not any(caller in (m.from_muse, m.to_muse) for m in mails):
        raise HTTPException(status_code=403, detail="not a thread participant")
    return {"thread_id": thread_id, "mails": [_mail_dict(m, with_body=True) for m in mails]}


@app.get("/v1/mails/{mail_id}/status")
def get_mail_status(
    mail_id: str,
    caller: str = Depends(authenticate),
    session: Session = Depends(get_session),
):
    mail = _get_mail_or_404(session, mail_id)
    if caller not in (mail.from_muse, mail.to_muse):
        raise HTTPException(status_code=403, detail="only sender or recipient may check status")
    logs = (
        session.query(DeliveryLog)
        .filter(DeliveryLog.mail_id == mail_id)
        .order_by(DeliveryLog.id)
        .all()
    )
    return {
        **_mail_dict(mail),
        "delivery_attempts": mail.delivery_attempts,
        "history": [
            {"event": log.event, "detail": log.detail,
             "at": log.created_at.isoformat() if log.created_at else None}
            for log in logs
        ],
    }
