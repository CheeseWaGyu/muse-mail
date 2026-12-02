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
    - mails の冪等性制約を「キー単独の一意」から「(送信者, キー)の複合一意」へ付け替える
      - SQLite: 列定義由来の自動インデックス（sqlite_autoindex_*）は
        DROP INDEX では消せないため、テーブル再構築で除去する
      - PostgreSQL: 旧の一意制約を DROP し、複合一意制約を追加する
        （旧制約は複合より厳しいため、既存データに複合の重複はあり得ない）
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
    if "mails" not in inspector.get_table_names():
        return
    if engine.dialect.name == "sqlite":
        _migrate_sqlite_idempotency()
    elif engine.dialect.name == "postgresql":
        _migrate_postgres_idempotency()


def _sqlite_single_key_unique_exists(conn) -> bool:
    """mails に idempotency_key 単独の一意制約（自動インデックス）があるか。"""
    from sqlalchemy import text

    rows = conn.execute(text("PRAGMA index_list('mails')")).fetchall()
    for row in rows:
        # row: (seq, name, unique, origin, partial) — origin 'u' は制約由来
        name, unique, origin = row[1], row[2], row[3]
        if not unique or origin != "u":
            continue
        cols = [r[2] for r in conn.execute(
            text(f"PRAGMA index_info('{name}')")).fetchall()]
        if cols == ["idempotency_key"]:
            return True
    return False


def _migrate_sqlite_idempotency() -> None:
    from sqlalchemy import text

    from .models import Mail

    with engine.connect() as conn:
        if not _sqlite_single_key_unique_exists(conn):
            return
    # テーブル再構築（自動インデックスは DROP INDEX で消せないため）。
    # SQLiteのインデックス名はDB全体で一意で、RENAMEでは変わらないため、
    # 明示インデックスは先に落とす（新テーブルの作成時にメタデータから
    # 同名で再作成される）。DDLはトランザクション内なので、途中で失敗
    # しても元のテーブルはそのまま残る。
    with engine.begin() as conn:
        conn.execute(text("PRAGMA foreign_keys=OFF"))
        conn.execute(text("PRAGMA legacy_alter_table=ON"))
        explicit_indexes = [r[0] for r in conn.execute(text(
            "SELECT name FROM sqlite_master WHERE type='index' "
            "AND tbl_name='mails' AND sql IS NOT NULL")).fetchall()]
        for idx_name in explicit_indexes:
            conn.execute(text(f'DROP INDEX IF EXISTS "{idx_name}"'))
        old_cols = [r[1] for r in conn.execute(
            text("PRAGMA table_info('mails')")).fetchall()]
        new_cols = [c.name for c in Mail.__table__.columns]
        cols = [c for c in new_cols if c in old_cols]
        conn.execute(text("ALTER TABLE mails RENAME TO mails_migration_old"))
        Mail.__table__.create(conn, checkfirst=False)
        col_list = ", ".join(cols)
        conn.execute(text(
            f"INSERT INTO mails ({col_list}) SELECT {col_list} "
            "FROM mails_migration_old"))
        conn.execute(text("DROP TABLE mails_migration_old"))
        conn.execute(text("PRAGMA legacy_alter_table=OFF"))
        conn.execute(text("PRAGMA foreign_keys=ON"))


def _migrate_postgres_idempotency() -> None:
    from sqlalchemy import text

    with engine.begin() as conn:
        rows = conn.execute(text("""
            SELECT c.conname
            FROM pg_constraint c
            JOIN pg_class t ON t.oid = c.conrelid
            JOIN pg_namespace n ON n.oid = t.relnamespace
            WHERE t.relname = 'mails' AND c.contype = 'u'
              AND n.nspname = current_schema()
              AND (SELECT array_agg(a.attname ORDER BY a.attname)
                   FROM unnest(c.conkey) AS k
                   JOIN pg_attribute a
                     ON a.attrelid = c.conrelid AND a.attnum = k)
                  = ARRAY['idempotency_key']
        """)).fetchall()
        for (conname,) in rows:
            conn.execute(text(f'ALTER TABLE mails DROP CONSTRAINT "{conname}"'))
        exists = conn.execute(text(
            "SELECT 1 FROM pg_constraint c "
            "JOIN pg_namespace n ON n.oid = c.connamespace "
            "WHERE c.conrelid = 'mails'::regclass "
            "AND c.conname = 'uq_mail_from_idempotency' "
            "AND n.nspname = current_schema()")).first()
        if not exists:
            conn.execute(text(
                "ALTER TABLE mails ADD CONSTRAINT uq_mail_from_idempotency "
                "UNIQUE (from_muse, idempotency_key)"))


def get_session():
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()
