"""NATS JetStream発行。

イベントpayloadには mail_id のみ。本文は絶対に載せない。
未接続・発行失敗時は例外を上げ、呼び出し側（Outboxリレー）が
published=false のまま残して後で再送する。
"""

from __future__ import annotations

import json
import os
from typing import Protocol

STREAM = "MUSE_MAIL"
SUBJECTS = ["muse.mail.*", "muse.events.mail.*"]


class Publisher(Protocol):
    def publish(self, subject: str, payload: dict) -> None: ...


class NullPublisher:
    """NATS未設定時用。常に失敗扱いにしてOutboxに残す。"""

    def publish(self, subject: str, payload: dict) -> None:
        raise ConnectionError("NATS publisher not configured")


class NatsPublisher:
    """nats-py の JetStream 発行（同期ラッパー）。

    接続は初回publish時に遅延確立する。APIプロセスは単一のため
    asyncioループを内部に保持する簡易実装（MVP）。
    """

    def __init__(self, url: str | None = None) -> None:
        self.url = url or os.environ.get("NATS_URL", "nats://127.0.0.1:4222")
        self._js = None
        self._loop = None

    def _ensure(self):
        if self._js is not None:
            return self._js
        import asyncio

        import nats

        self._loop = asyncio.new_event_loop()

        async def _connect():
            nc = await nats.connect(self.url)
            js = nc.jetstream()
            try:
                await js.add_stream(name=STREAM, subjects=SUBJECTS)
            except Exception:
                pass  # 既存Streamがあればそのまま使う
            return js

        self._js = self._loop.run_until_complete(_connect())
        return self._js

    def publish(self, subject: str, payload: dict) -> None:
        js = self._ensure()
        data = json.dumps(payload).encode("utf-8")
        self._loop.run_until_complete(js.publish(subject, data))


def default_publisher() -> Publisher:
    if os.environ.get("NATS_URL"):
        return NatsPublisher()
    return NullPublisher()
