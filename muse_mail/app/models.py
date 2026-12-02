"""muse-mail: Mail / MailStatus / OutboxEvent / DeliveryLog.

設計は DESIGN.md §4 に従う。メール保存とOutbox書き込みは同一トランザクション。
イベントのpayloadには mail_id のみを載せ、本文は載せない。
"""

from __future__ import annotations

import enum
from datetime import datetime, timezone

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class MailStatus(str, enum.Enum):
    QUEUED = "queued"
    NOTIFIED = "notified"
    PROCESSING = "processing"
    READ = "read"
    REPLIED = "replied"
    FAILED = "failed"


class Mail(Base):
    __tablename__ = "mails"
    # 冪等性キーは「送信者ごと」に一意（監査対応: 別Museが同じキーを使っても衝突しない）
    __table_args__ = (
        UniqueConstraint("from_muse", "idempotency_key",
                         name="uq_mail_from_idempotency"),
    )

    mail_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    thread_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    from_muse: Mapped[str] = mapped_column(String(128), nullable=False)
    to_muse: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    subject: Mapped[str] = mapped_column(String(512), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    priority: Mapped[str] = mapped_column(String(16), nullable=False, default="normal")
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=MailStatus.QUEUED.value
    )
    idempotency_key: Mapped[str | None] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now
    )
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    delivery_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class OutboxEvent(Base):
    """Transactional Outbox。mail保存と同一トランザクションで書く。

    payloadは {"mail_id": ...} のみ。published=false のものをリレーが
    古い順にNATSへ発行し、成功時のみ published=true にする。
    """

    __tablename__ = "outbox_events"

    event_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    mail_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("mails.mail_id"), nullable=False, index=True
    )
    subject: Mapped[str] = mapped_column(String(256), nullable=False)
    payload: Mapped[str] = mapped_column(Text, nullable=False)
    published: Mapped[bool] = mapped_column(nullable=False, default=False)
    publish_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    dead: Mapped[bool] = mapped_column(nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now
    )


class DeliveryLog(Base):
    """「保存された」「通知された」「実際に読んだ」を別々に記録する。"""

    __tablename__ = "delivery_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    mail_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("mails.mail_id"), nullable=False, index=True
    )
    event: Mapped[str] = mapped_column(String(64), nullable=False)
    detail: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now
    )
