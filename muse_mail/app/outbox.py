"""Transactional Outbox リレー。

published=false のイベントを古い順に発行し、成功したものだけ
published=true にする。発行できなければそのまま残り、次回リレーで再送する。
muse.mail.<宛先> の発行に成功したら、メールの状態を notified に進め、
DeliveryLog に「通知された」を記録する（「読んだ」とは別）。

監査対応（2026-12-02）:
- プロセス内ロックで同時リレーを直列化し、二重発行を防ぐ
  （発行自体にも Nats-Msg-Id の重複排除が効く）。
- 発行試行回数を数え、上限（MAX_PUBLISH_ATTEMPTS、既定10）を超えたら
  Dead Letter として dead=true にし、DeliveryLog に記録する。以後は拾わない。
"""

from __future__ import annotations

import json
import os
import threading

from sqlalchemy.orm import Session

from .models import DeliveryLog, Mail, MailStatus, OutboxEvent
from .nats_client import Publisher

MAX_PUBLISH_ATTEMPTS = int(os.environ.get("OUTBOX_MAX_ATTEMPTS", "10"))
# DLQ入りは「回数」だけでなく「経過時間」も条件にする（監査対応:
# 5秒間隔リレーで10回失敗≒50秒の一時障害で恒久DLQ入りするのを防ぐ）。
DEAD_AFTER_SEC = int(os.environ.get("OUTBOX_DEAD_AFTER_SEC", "3600"))
_relay_lock = threading.Lock()


def _age_sec(event: OutboxEvent) -> float:
    from datetime import datetime, timezone
    created = event.created_at
    if created is None:
        return 0.0
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - created).total_seconds()


def requeue_dead(session: Session, mail_id: str | None = None,
                 actor: str | None = None) -> int:
    """DLQ入りイベントを再投入可能に戻す（復旧操作）。戻した件数を返す。

    mail_id を指定するとそのメールのイベントだけを対象にする。
    実行者は DeliveryLog に記録する（監査対応）。
    """
    query = session.query(OutboxEvent).filter(OutboxEvent.dead.is_(True))
    if mail_id:
        query = query.filter(OutboxEvent.mail_id == mail_id)
    dead = query.all()
    for event in dead:
        event.dead = False
        event.publish_attempts = 0
        session.add(DeliveryLog(
            mail_id=event.mail_id, event="requeued",
            detail=f"outbox event {event.event_id} requeued from DLQ by {actor or 'unknown'}"))
    session.commit()
    return len(dead)


def relay_outbox(session: Session, publisher: Publisher, limit: int = 100) -> int:
    """未発行イベントを発行する。発行できた件数を返す（同時実行は直列化）。"""
    with _relay_lock:
        return _relay_locked(session, publisher, limit)


def _relay_locked(session: Session, publisher: Publisher, limit: int) -> int:
    events = (
        session.query(OutboxEvent)
        .filter(OutboxEvent.published.is_(False), OutboxEvent.dead.is_(False))
        .order_by(OutboxEvent.created_at, OutboxEvent.event_id)
        .limit(limit)
        .all()
    )
    published_count = 0
    for event in events:
        event.publish_attempts += 1
        try:
            publisher.publish(event.subject, json.loads(event.payload),
                              msg_id=event.event_id)
        except Exception:
            if event.publish_attempts >= MAX_PUBLISH_ATTEMPTS \
                    and _age_sec(event) >= DEAD_AFTER_SEC:
                event.dead = True
                session.add(DeliveryLog(
                    mail_id=event.mail_id, event="dead_letter",
                    detail=f"outbox event {event.event_id}: {event.publish_attempts} attempts over {int(_age_sec(event))}s"))
            session.commit()
            continue  # 残して次回再送する（メール保存自体は成功済み）
        event.published = True
        mail = session.get(Mail, event.mail_id)
        if mail is not None and event.subject.startswith("muse.mail."):
            mail.delivery_attempts += 1
            if mail.status == MailStatus.QUEUED.value:
                mail.status = MailStatus.NOTIFIED.value
            session.add(DeliveryLog(mail_id=mail.mail_id, event="notified",
                                    detail=event.subject))
        published_count += 1
    session.commit()
    return published_count
