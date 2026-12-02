"""DB接続。DATABASE_URL環境変数（未設定時はローカルSQLite）。

本番は docker-compose の PostgreSQL。テストは一時SQLiteファイルを使う。
スキーマ作成はMVPとして create_all（マイグレーションは将来Alembicへ）。
"""

from __future__ import annotations

import os

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from .models import Base

DATABASE_URL = os.environ.get("DATABASE_URL", "sqlite:///./muse_mail.db")

_connect_args = {"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {}
engine = create_engine(DATABASE_URL, connect_args=_connect_args)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def init_db() -> None:
    Base.metadata.create_all(engine)
    _migrate()


def _migrate() -> None:
    """既存DB向けの軽量マイグレーション（監査対応）。

    create_all は既存テーブルへ列追加・制約変更をしないため、版をまたぐ
    変更はここで明示的に適用する。新規DBでは全て no-op。
    - outbox_events.publish_attempts / dead 列の追加
    - SQLite: mails.idempotency_key の単独一意インデックスを外し、
      (from_muse, idempotency_key) の複合一意インデックスを作る
    PostgreSQL の制約付け替えは対象外（移行が必要になったら Alembic で行う）。
    """
    from sqlalchemy import inspect, text

    inspector = inspect(engine)
    if "outbox_events" in inspector.get_table_names():
        cols = {c["name"] for c in inspector.get_columns("outbox_events")}
        with engine.begin() as conn:
            if "publish_attempts" not in cols:
                conn.execute(text(
                    "ALTER TABLE outbox_events ADD COLUMN publish_attempts INTEGER NOT NULL DEFAULT 0"))
            if "dead" not in cols:
                conn.execute(text(
                    "ALTER TABLE outbox_events ADD COLUMN dead BOOLEAN NOT NULL DEFAULT 0"))
    if engine.dialect.name == "sqlite" and "mails" in inspector.get_table_names():
        with engine.begin() as conn:
            indexes = conn.execute(text(
                "SELECT name, sql FROM sqlite_master "
                "WHERE type='index' AND tbl_name='mails'")).fetchall()
            for name, sql in indexes:
                # 単独カラムの自動一意インデックス（列定義由来）を落とす
                if sql and "idempotency_key" in sql and "from_muse" not in sql \
                        and "UNIQUE" in sql.upper():
                    conn.execute(text(f'DROP INDEX IF EXISTS "{name}"'))
            conn.execute(text(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_mail_from_idempotency "
                "ON mails (from_muse, idempotency_key)"))


def get_session():
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()
