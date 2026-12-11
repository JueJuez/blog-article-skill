"""tests/test_wechat_skills.py — 微信技能薄入口单测（全部 mock 子进程，不联网）。

覆盖：
  - 技能目录定位（env 优先 / 缺失即报错）
  - bookId resolve：JSON 解析、有效值校验、在线结果写缓存、缓存命中不再调用技能
  - 同名多候选（ambiguous）不写缓存，避免把错号固化
  - search / fetch / backend list 的输出解析与 200013 频控标记
  - 缓存兼容旧版扁平映射与损坏文件
"""
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from shared import wechat_skills as wx  # noqa: E402


_FAKE_BACKEND = r'''
import json
import sys

args = sys.argv[1:]

def emit(payload):
    print(json.dumps(payload, ensure_ascii=False))
    raise SystemExit(0)

if "resolve" in args:
    name = args[args.index("--name") + 1]
    if name == "坏号":
        emit({"query": name, "nickname": "坏号", "alias": "", "fakeid": "f",
              "book_id": None, "matches": []})
    if name == "多候选":
        emit({"query": name, "nickname": "别的号", "alias": "", "fakeid": "f2",
              "book_id": "MP_WXS_222",
              "matches": [{"nickname": "别的号"}, {"nickname": "多候选"}]})
    emit({"query": name, "nickname": name, "alias": "alias", "fakeid": "ZmFrZQ==",
          "book_id": "MP_WXS_123", "matches": [{"nickname": name}]})

if "state" in args:
    emit({"logged_in": True, "token_len": 10, "is_wxamp": False,
          "url": "https://mp.weixin.qq.com/cgi-bin/home", "verify": None})

if "list" in args:
    emit({"fakeid": "f", "ret": 200013, "err_msg": "freq control",
          "total_count": 0, "items": []})

emit({"ok": True})
'''

_FAKE_SEARCH = r'''
import json
import sys

args = sys.argv[1:]
if args and args[0] == "fetch":
    urls = [args[i + 1] for i, value in enumerate(args) if value == "--url"]
    print(json.dumps([{"url": url, "ok": True, "title": "标题", "account": "公众号",
                       "chars": 42, "path": "C:/tmp/fake.md"} for url in urls],
                     ensure_ascii=False))
    raise SystemExit(0)

query = args[args.index("--query") + 1]
print(json.dumps({
    "query": query, "pages": 1, "ret": 0, "count": 1,
    "items": [{"title": "标题", "account": "公众号", "publish_time": 1,
               "publish_text": "今天", "summary": "摘要",
               "url": "https://mp.weixin.qq.com/s/fake", "doc_id": "d1",
               "read_tag": "", "read_score": 0}],
}, ensure_ascii=False))
'''

_FAKE_FETCH = r'''
import json
import sys

args = sys.argv[1:]
urls = [args[i + 1] for i, value in enumerate(args) if value == "--url"]
print(json.dumps([{"url": url, "ok": True, "title": "标题", "account": "公众号",
                   "chars": 42, "path": "C:/tmp/fake.md"} for url in urls],
                 ensure_ascii=False))
'''


@pytest.fixture
def fake_skills(tmp_path, monkeypatch):
    content = tmp_path / "wechat-content" / "scripts"
    backend = tmp_path / "selfmedia-backend" / "scripts"
    content.mkdir(parents=True)
    backend.mkdir(parents=True)
    (content / "wechat_search.py").write_text(_FAKE_SEARCH, encoding="utf-8")
    (backend / "backend.py").write_text(_FAKE_BACKEND, encoding="utf-8")
    monkeypatch.setenv(wx.WECHAT_CONTENT_DIR_ENV, str(content.parent))
    monkeypatch.setenv(wx.SELFMEDIA_BACKEND_DIR_ENV, str(backend.parent))
    monkeypatch.setenv("WECHAT_BOOKID_CACHE", str(tmp_path / "bookid_cache.json"))
    return content.parent, backend.parent


def test_check_reports_installed(fake_skills):
    info = wx.check()
    assert info["ok"] is True
    assert info["wechat_content"]["ok"] is True
    assert info["selfmedia_backend"]["ok"] is True


def test_missing_skill_raises(monkeypatch, tmp_path):
    monkeypatch.setenv(wx.WECHAT_CONTENT_DIR_ENV, str(tmp_path / "not-installed"))
    with pytest.raises(wx.WechatSkillMissing):
        wx.wechat_content_dir()


def test_resolve_writes_cache_and_cache_hit_skips_skill(fake_skills, tmp_path):
    record = wx.resolve_book_id("测试号")
    assert record["book_id"] == "MP_WXS_123"
    assert record["source"] == "online"
    cache_file = tmp_path / "bookid_cache.json"
    entries = json.loads(cache_file.read_text(encoding="utf-8"))["entries"]
    assert entries["测试号"]["fakeid"] == "ZmFrZQ=="

    backend_script = fake_skills[1] / "scripts" / "backend.py"
    backend_script.unlink()
    cached = wx.resolve_book_id("测试号")
    assert cached["source"] == "cache"
    assert cached["book_id"] == "MP_WXS_123"


def test_resolve_invalid_book_id_does_not_cache(fake_skills, tmp_path):
    with pytest.raises(wx.WechatSkillError):
        wx.resolve_book_id("坏号", refresh=True)
    assert not (tmp_path / "bookid_cache.json").exists()


def test_resolve_ambiguous_not_cached(fake_skills, tmp_path):
    record = wx.resolve_book_id("多候选", refresh=True)
    assert record["book_id"] == "MP_WXS_222"
    assert record["ambiguous"] is True
    assert not (tmp_path / "bookid_cache.json").exists()


def test_search_parses_items(fake_skills):
    payload = wx.search_articles("增额寿", pages=1, sort="latest")
    assert payload["ret"] == 0
    assert payload["items"][0]["url"] == "https://mp.weixin.qq.com/s/fake"


def test_fetch_returns_results(fake_skills):
    results = wx.fetch_articles(["https://mp.weixin.qq.com/s/a",
                                 "https://mp.weixin.qq.com/s/a",
                                 "https://mp.weixin.qq.com/s/b"])
    assert len(results) == 2
    assert all(item["ok"] for item in results)


def test_backend_list_marks_freq_control(fake_skills):
    payload = wx.backend_list(name="测试号")
    assert payload["freq_control"] is True
    assert payload["ret"] == 200013


def test_cache_accepts_legacy_flat_mapping(tmp_path):
    path = tmp_path / "legacy.json"
    path.write_text(json.dumps({"哥飞": "MP_WXS_2399233620",
                                "坏值": "not-a-bookid",
                                "字典": {"book_id": "MP_WXS_9"}}), encoding="utf-8")
    entries = wx.load_bookid_cache(path)
    assert entries["哥飞"]["book_id"] == "MP_WXS_2399233620"
    assert entries["字典"]["book_id"] == "MP_WXS_9"
    assert "坏值" not in entries


def test_cache_tolerates_corrupt_file(tmp_path):
    path = tmp_path / "corrupt.json"
    path.write_text("{not json", encoding="utf-8")
    assert wx.load_bookid_cache(path) == {}


def test_client_available_uses_client_windows_ok(monkeypatch):
    monkeypatch.setattr(
        wx, "client_check",
        lambda timeout=60: {"client": {"windows_ok": True, "windows": {"ok": True}}},
    )
    assert wx.client_available() == (True, "")


def test_client_available_reports_unavailable(monkeypatch):
    monkeypatch.setattr(
        wx, "client_check",
        lambda timeout=60: {"client": {"windows_ok": False,
                                       "windows": {"ok": False, "weixin": [], "appex": []}}},
    )
    ok, reason = wx.client_available()
    assert ok is False
    assert "微信窗口不可用" in reason


def test_client_preflight_rejects_minimized_main_window(monkeypatch):
    monkeypatch.setattr(
        wx, "client_check",
        lambda timeout=60: {"client": {"windows": {"weixin": [
            {"title": "微信", "minimized": True, "area": 590240},
            {"title": "Orbit", "minimized": False, "area": 310464},
        ]}}},
    )
    info = wx.client_preflight()
    assert info["ok"] is False
    assert "最小化" in info["reason"]


def test_client_preflight_accepts_visible_main_window(monkeypatch):
    monkeypatch.setattr(
        wx, "client_check",
        lambda timeout=60: {"client": {"windows": {"weixin": [
            {"title": "微信", "minimized": False, "area": 590240},
        ]}}},
    )
    info = wx.client_preflight()
    assert info["ok"] is True
    assert info["main"]["title"] == "微信"
