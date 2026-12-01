"""主题归档根覆盖（archive_overrides.json）回归测试。

需求（2026-11-30）：销售类账号的 AI 总结统一收进 vault 顶层「销售/」，
不再按平台散到【监控】/B站/<账号> 或【我的总结】/作者/<名>；后续可按同一机制
登记「其他主题 + 账号」，主题目录与「销售」同级。
保护点：
1. 命中覆盖的作者 → <root>/<作者>（无系列）；有系列 → <root>/<作者>/<系列>。
2. 作者名带空格/多余空白也能命中（与 _match_account 同口径）。
3. 未登记作者、配置缺失时路由完全不变（不制造回归）。
4. themes（主题→账号清单）与 authors（单作者直配）两种写法都生效；系统根不可占用。
5. 登记/移除/改归属走 register_archive_author / unregister_archive_author。
"""
import json
import sys
from pathlib import Path

import pytest

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from shared import routing


def _write(tmp_path, data) -> str:
    p = tmp_path / "archive_overrides.json"
    p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return str(p)


@pytest.fixture()
def overrides(tmp_path, monkeypatch):
    """首版写法（authors 直配）+ themes 写法并存。"""
    path = _write(tmp_path, {
        "authors": {"李四": "销售/"},
        "themes": {"销售": ["销售张三"], "投资": ["投资王五"]},
    })
    monkeypatch.setattr(routing, "_overrides_path", lambda: path)
    return path


def test_author_override_flat(overrides):
    got = routing.resolve_folder({
        "author": "销售张三", "url": "https://www.bilibili.com/video/BV1xx",
    })
    assert got == "销售/销售张三"


def test_author_override_series(overrides):
    got = routing.resolve_folder({
        "author": "销售张三", "url": "https://www.bilibili.com/video/BV1xx",
        "series": "大客户销售课",
    })
    assert got == "销售/销售张三/大客户销售课"


def test_legacy_author_mapping_still_works(overrides):
    got = routing.resolve_folder({
        "author": " 李四 ", "url": "https://hosting.wavpub.cn/noninsurance/",
    })
    assert got == "销售/李四"


def test_second_theme_routes_same_way(overrides):
    got = routing.resolve_folder({"author": "投资王五", "url": ""})
    assert got == "投资/投资王五"


def test_unlisted_author_route_unchanged(overrides):
    got = routing.resolve_folder({
        "author": "笨笨的韭菜", "title": "今天又绿了", "url": "https://www.bilibili.com/video/BV1xx",
    })
    assert got == "【监控】/B站/笨笨的韭菜/日更"


def test_missing_config_falls_back(monkeypatch, tmp_path):
    monkeypatch.setattr(routing, "_overrides_path", lambda: str(tmp_path / "nope.json"))
    assert routing.resolve_folder({"author": "未知作者X", "url": ""}) == "【我的总结】/作者/未知作者X"


def test_reserved_root_is_ignored(tmp_path, monkeypatch):
    path = _write(tmp_path, {"themes": {"【监控】": ["坏账号"], "销售": ["好账号"]}})
    monkeypatch.setattr(routing, "_overrides_path", lambda: path)
    assert routing.load_archive_overrides() == {"好账号": "销售"}
    assert routing.resolve_folder({"author": "坏账号", "url": ""}) == "【我的总结】/作者/坏账号"


def test_register_and_unregister_roundtrip(tmp_path, monkeypatch):
    path = tmp_path / "archive_overrides.json"
    monkeypatch.setattr(routing, "_overrides_path", lambda: str(path))
    assert routing.register_archive_author("新账号", "销售") == "added"
    # 重复登记幂等
    assert routing.register_archive_author("新账号", "销售") == "already"
    assert routing.load_archive_overrides()["新账号"] == "销售"
    # 改归属必须显式 move
    with pytest.raises(routing.ArchiveThemeError):
        routing.register_archive_author("新账号", "投资")
    assert routing.register_archive_author("新账号", "投资", move=True) == "moved"
    assert routing.load_archive_overrides()["新账号"] == "投资"
    assert routing.unregister_archive_author("新账号") is True
    assert "新账号" not in routing.load_archive_overrides()
    assert routing.unregister_archive_author("新账号") is False


def test_register_rejects_reserved_root(tmp_path, monkeypatch):
    monkeypatch.setattr(routing, "_overrides_path", lambda: str(tmp_path / "x.json"))
    with pytest.raises(routing.ArchiveThemeError):
        routing.register_archive_author("某账号", "【监控】")


def test_example_config_is_valid_json():
    p = BASE_DIR / "monitors" / "archive_overrides.example.json"
    data = json.loads(p.read_text(encoding="utf-8"))
    assert isinstance(data.get("themes"), dict) and data["themes"]


def test_real_config_routes_registered_authors():
    """本机配置存在时，每个登记账号都应按 主题/账号 落盘（配置不入库，缺失则跳过）。"""
    p = BASE_DIR / "monitors" / "archive_overrides.json"
    if not p.exists():
        pytest.skip("no local archive_overrides.json")
    for name, root in routing.load_archive_overrides().items():
        assert routing.resolve_folder({"author": name, "url": ""}) == f"{root}/{name}"
