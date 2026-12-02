"""Transactional Outbox リレー。

published=false のイベントを古い順に発行し、成功したものだけ
published=true にする。発行できなければそのまま残り、次回リレーで再送する。
muse.mail.<宛先> の発行に成功したら、メールの状態を notified に進め、
DeliveryLog に「通知された」を記録する（「読んだ」とは別）。
"""

from __future__ import annotations

import json

from sqlalchemy.orm import Session

from .models import DeliveryLog, Mail, MailStatus, OutboxEvent
from .nats_client import Publisher


def relay_outbox(session: Session, publisher: Publisher, limit: int = 100) -> int:
    """未発行イベントを発行する。発行できた件数を返す。"""
    events = (
        session.query(OutboxEvent)
        .filter(OutboxEvent.published.is_(False))
        .order_by(OutboxEvent.created_at, OutboxEvent.event_id)
        .limit(limit)
        .all()
    )
    published_count = 0
    for event in events:
        try:
            publisher.publish(event.subject, json.loads(event.payload))
        except Exception:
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
