"""server/app（正本）と muse_mail/app（アドオン用コピー）の同一性テスト。

二重管理の不整合をテスト実行時に検出する（監査対応 2026-12-02）。
乖離していたら deploy/sync_addon.sh を実行して再コミットすること。
"""

from __future__ import annotations

from pathlib import Path

SERVER_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = SERVER_DIR.parent


def _tree_files(root: Path) -> dict[str, bytes]:
    return {
        str(p.relative_to(root)): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file() and "__pycache__" not in p.parts
    }


def test_addon_app_matches_server_app():
    addon_app = REPO_ROOT / "muse_mail" / "app"
    if not addon_app.exists():
        import pytest
        pytest.skip("add-on tree not present in this checkout")
    assert _tree_files(SERVER_DIR / "app") == _tree_files(addon_app), (
        "muse_mail/app differs from server/app; run deploy/sync_addon.sh")


def test_addon_support_files_match_sources():
    pairs = [
        (SERVER_DIR / "requirements.txt", REPO_ROOT / "muse_mail" / "requirements.txt"),
        (REPO_ROOT / "deploy" / "nats.conf.tmpl", REPO_ROOT / "muse_mail" / "nats.conf.tmpl"),
    ]
    for src, dst in pairs:
        if src.exists() and dst.exists():
            assert src.read_bytes() == dst.read_bytes(), f"{dst} differs from {src}"
