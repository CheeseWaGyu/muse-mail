"""muse-mail Mail API（Phase 1）。

仕様は docs/connector-spec.md と BUILD_PROMPT.md §5。
- メール保存とOutbox書き込みは同一トランザクション。
- NATS発行が失敗しても送信は成功として返す（Outboxリレーが再送する）。
- 本文取得だけでは既読にならない。既読は POST .../read のみ、かつ冪等。
- イベントpayloadは {"mail_id": ...} のみ。本文は載せない。
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from collections import defaultdict, deque
from datetime import datetime, timezone

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import text as sql_text
from sqlalchemy.orm import Session

from .auth import authenticate, known_muses, validate_tokens
from .db import SessionLocal, get_session, init_db
from .models import DeliveryLog, Mail, MailStatus, OutboxEvent
from .nats_client import Publisher, default_publisher
from .outbox import relay_outbox

from contextlib import asynccontextmanager

MAX_BODY_CHARS = 64_000
MAX_REQUEST_BYTES = 256_000
RATE_PER_MIN = int(os.environ.get("MUSE_MAIL_RATE_PER_MIN", "30"))
RELAY_INTERVAL_SEC = float(os.environ.get("MUSE_MAIL_RELAY_INTERVAL_SEC", "0"))
_IDEMPOTENCY_KEY_RE = re.compile(r"^[A-Za-z0-9._\-]{8,128}$")


class _RateLimiter:
    """呼び出し元ごとの固定ウィンドウ制限（プロセス内、MVP）。"""

    def __init__(self, per_min: int) -> None:
        self.per_min = per_min
        self._hits: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, key: str) -> bool:
        if self.per_min <= 0:
            return True
        now = time.monotonic()
        with self._lock:
            hits = self._hits[key]
            while hits and now - hits[0] > 60:
                hits.popleft()
            if len(hits) >= self.per_min:
                return False
            hits.append(now)
            return True


_limiter = _RateLimiter(RATE_PER_MIN)
_relay_stop = threading.Event()


def _relay_loop() -> None:
    """常駐リレー（MUSE_MAIL_RELAY_INTERVAL_SEC > 0 のときだけ動く）。

    NATS停止中に溜まったOutboxを、API呼び出しがなくても自動で再送する。
    """
    while not _relay_stop.wait(RELAY_INTERVAL_SEC):
        session = SessionLocal()
        try:
            relay_outbox(session, app.state.publisher)
        except Exception:
            session.rollback()
        finally:
            session.close()


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    validate_tokens()  # 不正なトークンファイルでは起動しない（値はログに出ない）
    init_db()
    thread = None
    if RELAY_INTERVAL_SEC > 0:
        thread = threading.Thread(target=_relay_loop, daemon=True)
        thread.start()
    yield
    _relay_stop.set()


app = FastAPI(title="muse-mail", version="0.3.0-phase1.1", lifespan=_lifespan)
app.state.publisher: Publisher = default_publisher()


@app.middleware("http")
async def _request_size_limit(request: Request, call_next):
    length = request.headers.get("content-length")
    if length is not None and length.isdigit() and int(length) > MAX_REQUEST_BYTES:
        return JSONResponse(status_code=413, content={"detail": "request too large"})
    return await call_next(request)


def _rate_limit(caller: str, action: str) -> None:
    if not _limiter.check(f"{caller}:{action}"):
        raise HTTPException(status_code=429, detail="rate limit exceeded")


def _validate_idempotency_key(key: str | None) -> None:
    if key is not None and not _IDEMPOTENCY_KEY_RE.match(key):
        raise HTTPException(status_code=422,
                            detail="Idempotency-Key must be 8-128 chars of [A-Za-z0-9._-]")


def _hidden(mail_exists: bool) -> HTTPException:
    """存在秘匿: 権限外のメールは「存在しない」ことにする（監査対応）。"""
    return HTTPException(status_code=404, detail="mail not found")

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
    to: str = Field(max_length=128)
    subject: str = Field(max_length=512)
    body: str = Field(max_length=MAX_BODY_CHARS)
    priority: str = "normal"

    @field_validator("priority")
    @classmethod
    def _priority_ok(cls, v: str) -> str:
        if v not in PRIORITIES:
            raise ValueError("priority must be low, normal or high")
        return v


class ReplyRequest(BaseModel):
    body: str = Field(max_length=MAX_BODY_CHARS)
    subject: str | None = Field(default=None, max_length=512)


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/readyz")
def readyz(session: Session = Depends(get_session)):
    """深い健全性確認（監査対応）。秘密情報は返さない。

    DB接続、トークンファイルの検証結果（件数のみ）、Outboxの滞留/DLQ件数を返す。
    NATS自体の疎通は Outbox の published 状況で間接的に分かる。
    """
    try:
        session.execute(sql_text("SELECT 1"))
        db_ok = True
    except Exception:
        db_ok = False
    try:
        token_count = len(validate_tokens())
        tokens_ok = token_count > 0
    except Exception:
        token_count, tokens_ok = 0, False
    pending = session.query(OutboxEvent).filter(
        OutboxEvent.published.is_(False), OutboxEvent.dead.is_(False)).count()
    dead = session.query(OutboxEvent).filter(OutboxEvent.dead.is_(True)).count()
    ready = db_ok and tokens_ok
    return JSONResponse(status_code=200 if ready else 503, content={
        "ready": ready, "db": db_ok, "token_file": tokens_ok,
        "token_count": token_count, "outbox_pending": pending, "outbox_dead": dead,
    })


@app.get("/v1/wake/{muse_name}")
def wake_check(muse_name: str, session: Session = Depends(get_session)):
    """Wake Bridge（A）用の最小情報エンドポイント（監査対応で新設）。

    Hookスクリプトは秘密情報を持てないため、検知専用に
    「未読があるか・何件か・最新seq相当（最新mailの作成順）」だけを返す。
    本文・件名・送信者は返さない。NATS監視ポート(8222)は外部公開しない。
    """
    if muse_name not in known_muses():
        raise HTTPException(status_code=404, detail="unknown muse")
    unread = (
        session.query(Mail)
        .filter(Mail.to_muse == muse_name, Mail.status.in_(sorted(UNREAD_STATUSES)))
        .order_by(Mail.created_at.desc())
        .all()
    )
    latest = unread[0].mail_id if unread else None
    return {"muse": muse_name, "has_unread": len(unread) > 0,
            "unread_count": len(unread), "latest_mail_id": latest}


@app.post("/v1/mails", status_code=201)
def send_mail(
    req: SendMailRequest,
    request: Request,
    idempotency_key: str | None = Header(default=None),
    caller: str = Depends(authenticate),
    session: Session = Depends(get_session),
):
    _rate_limit(caller, "send")
    _validate_idempotency_key(idempotency_key)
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
            if (existing.to_muse, existing.subject, existing.body) != \
                    (req.to, req.subject, req.body):
                raise HTTPException(
                    status_code=409,
                    detail="Idempotency-Key already used with a different payload")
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
        raise _hidden(True)  # 宛先以外には存在自体を見せない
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
        raise _hidden(True)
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
    idempotency_key: str | None = Header(default=None),
    caller: str = Depends(authenticate),
    session: Session = Depends(get_session),
):
    _rate_limit(caller, "reply")
    _validate_idempotency_key(idempotency_key)
    original = _get_mail_or_404(session, mail_id)
    if original.to_muse != caller:
        raise _hidden(True)
    if idempotency_key:
        existing = (
            session.query(Mail)
            .filter(Mail.from_muse == caller,
                    Mail.idempotency_key == idempotency_key)
            .first()
        )
        if existing is not None:
            if existing.thread_id != original.thread_id or existing.body != req.body:
                raise HTTPException(
                    status_code=409,
                    detail="Idempotency-Key already used with a different payload")
            return _mail_dict(existing)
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
        idempotency_key=idempotency_key,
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
        raise HTTPException(status_code=404, detail="thread not found")
    return {"thread_id": thread_id, "mails": [_mail_dict(m, with_body=True) for m in mails]}


@app.get("/v1/mails/{mail_id}/status")
def get_mail_status(
    mail_id: str,
    caller: str = Depends(authenticate),
    session: Session = Depends(get_session),
):
    mail = _get_mail_or_404(session, mail_id)
    if caller not in (mail.from_muse, mail.to_muse):
        raise _hidden(True)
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
