"""MuseごとのBearerトークン認証。

トークン対応表は TOKEN_FILE（0600のJSON: {muse名: token}）からのみ読む。
ソースコード・ログにトークンを残さない。比較は定数時間比較。

監査対応（2026-12-02）: 起動時にスキーマ検証する。空トークン・短すぎる
トークン・重複トークン・不正なJSONは起動失敗（fail-fast）にする。
検証エラーにトークンの値自体は含めない。
"""

from __future__ import annotations

import json
import os
import secrets
from pathlib import Path

from fastapi import Header, HTTPException

MIN_TOKEN_LENGTH = 16


def _read_token_file() -> dict[str, str]:
    path = os.environ.get("TOKEN_FILE", "")
    if not path or not Path(path).exists():
        return {}
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("token file must be a JSON object {muse_name: token}")
    return {str(name): str(token) for name, token in data.items()}


def validate_tokens() -> dict[str, str]:
    """{muse名: token} を検証して返す。不正なら ValueError（値は含めない）。"""
    raw = _read_token_file()
    seen: dict[str, str] = {}
    for name, token in raw.items():
        if not name.strip():
            raise ValueError("token file contains an empty muse name")
        if len(token) < MIN_TOKEN_LENGTH:
            raise ValueError(f"token for '{name}' is shorter than {MIN_TOKEN_LENGTH} chars")
        if token in seen:
            raise ValueError(f"duplicate token shared by '{seen[token]}' and '{name}'")
        seen[token] = name
    return raw


def load_tokens() -> dict[str, str]:
    """{token: muse名} を返す。ファイル不正時は空（全リクエスト401）。"""
    try:
        raw = validate_tokens()
    except Exception:
        return {}
    return {token: name for name, token in raw.items()}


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
