"""MuseごとのBearerトークン認証。

トークン対応表は TOKEN_FILE（0600のJSON: {muse名: token}）からのみ読む。
ソースコード・ログにトークンを残さない。比較は定数時間比較。
"""

from __future__ import annotations

import json
import os
import secrets
from pathlib import Path

from fastapi import Header, HTTPException


def load_tokens() -> dict[str, str]:
    """{token: muse名} を返す。ファイルが無ければ空（全リクエスト401）。"""
    path = os.environ.get("TOKEN_FILE", "")
    if not path or not Path(path).exists():
        return {}
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return {token: name for name, token in data.items()}


def known_muses() -> set[str]:
    return set(load_tokens().values())


def authenticate(authorization: str | None = Header(default=None)) -> str:
    """Bearerトークンを検証し、呼び出し元Muse名を返す。"""
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="missing bearer token")
    token = authorization[len("Bearer "):]
    for known, name in load_tokens().items():
        if secrets.compare_digest(token, known):
            return name
    raise HTTPException(status_code=401, detail="invalid token")
