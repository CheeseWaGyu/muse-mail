"""テスト共通設定: 一時SQLite + 一時トークンファイル + FakePublisher。

実DB（PostgreSQL）・実NATSなしで動く（BUILD_PROMPT.md §7）。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

SERVER_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SERVER_DIR))

TOKENS = {"alice": "token-alice-secret", "bob": "token-bob-secret",
          "carol": "token-carol-secret"}


class FakePublisher:
    def __init__(self, fail: bool = False):
        self.sent: list[tuple[str, dict]] = []
        self.msg_ids: list[str | None] = []
        self.fail = fail

    def publish(self, subject: str, payload: dict, msg_id: str | None = None) -> None:
        if self.fail:
            raise ConnectionError("fake NATS down")
        self.sent.append((subject, payload))
        self.msg_ids.append(msg_id)


@pytest.fixture()
def client(tmp_path, monkeypatch):
    db_file = tmp_path / "test.db"
    token_file = tmp_path / "muse_tokens.json"
    token_file.write_text(json.dumps(TOKENS), encoding="utf-8")
    os.chmod(token_file, 0o600)
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file}")
    monkeypatch.setenv("TOKEN_FILE", str(token_file))

    # 環境変数を変えたのでモジュールを読み直す
    for name in list(sys.modules):
        if name == "app" or name.startswith("app."):
            del sys.modules[name]
    from app.db import init_db
    from app.main import app

    init_db()
    app.state.publisher = FakePublisher()
    from fastapi.testclient import TestClient

    with TestClient(app) as c:
        c.fake_publisher = app.state.publisher  # type: ignore[attr-defined]
        yield c


def auth(name: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKENS[name]}"}


def send(client, frm="alice", to="bob", subject="hello", body="body text", **kw):
    return client.post("/v1/mails",
                       json={"to": to, "subject": subject, "body": body, **kw},
                       headers=auth(frm))
