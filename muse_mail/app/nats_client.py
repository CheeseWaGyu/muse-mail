"""NATS JetStream発行。

イベントpayloadには mail_id のみ。本文は絶対に載せない。
未接続・発行失敗時は例外を上げ、呼び出し側（Outboxリレー）が
published=false のまま残して後で再送する。

監査対応（2026-12-02）:
- NATS接続にユーザー認証を使う。ユーザー名は NATS_USER（既定 "api"）、
  パスワードは NATS_PASSWORD_FILE（0600ファイル）か NATS_PASSWORD から読む。
  パスワードをログ・ソースに残さない。
- 発行時に Nats-Msg-Id ヘッダー（= Outbox の event_id）を付け、
  JetStream の重複排除ウィンドウで二重発行を防ぐ。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Protocol

STREAM = "MUSE_MAIL"
SUBJECTS = ["muse.mail.*", "muse.events.mail.*"]


def _nats_password() -> str | None:
    path = os.environ.get("NATS_PASSWORD_FILE", "")
    if path and Path(path).exists():
        return Path(path).read_text(encoding="utf-8").strip()
    return os.environ.get("NATS_PASSWORD") or None


class Publisher(Protocol):
    def publish(self, subject: str, payload: dict, msg_id: str | None = None) -> None: ...


class NullPublisher:
    """NATS未設定時用。常に失敗扱いにしてOutboxに残す。"""

    def publish(self, subject: str, payload: dict, msg_id: str | None = None) -> None:
        raise ConnectionError("NATS publisher not configured")


class NatsPublisher:
    """nats-py の JetStream 発行（同期ラッパー）。

    接続は初回publish時に遅延確立する。APIプロセスは単一のため
    asyncioループを内部に保持する簡易実装（MVP）。
    """

    def __init__(self, url: str | None = None) -> None:
        self.url = url or os.environ.get("NATS_URL", "nats://127.0.0.1:4222")
        self.user = os.environ.get("NATS_USER", "api")
        self._js = None
        self._loop = None

    def _ensure(self):
        if self._js is not None:
            return self._js
        import asyncio

        import nats

        self._loop = asyncio.new_event_loop()

        async def _connect():
            password = _nats_password()
            kwargs = {"user": self.user, "password": password} if password else {}
            nc = await nats.connect(self.url, **kwargs)
            js = nc.jetstream()
            try:
                await js.add_stream(name=STREAM, subjects=SUBJECTS)
            except Exception:
                pass  # 既存Streamがあればそのまま使う
            return js

        self._js = self._loop.run_until_complete(_connect())
        return self._js

    def publish(self, subject: str, payload: dict, msg_id: str | None = None) -> None:
        js = self._ensure()
        data = json.dumps(payload).encode("utf-8")
        headers = {"Nats-Msg-Id": msg_id} if msg_id else None
        self._loop.run_until_complete(js.publish(subject, data, headers=headers))


def default_publisher() -> Publisher:
    if os.environ.get("NATS_URL"):
        return NatsPublisher()
    return NullPublisher()
