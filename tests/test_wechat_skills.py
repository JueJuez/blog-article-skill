"""tests/test_wechat_skills.py — 微信技能薄入口单测（全部 mock 子进程，不联网）。

覆盖：
  - 技能目录定位（env 优先 / 缺失即报错）
  - bookId resolve：JSON 解析、有效值校验、在线结果写缓存、缓存命中不再调用技能
  - 同名多候选（ambiguous）不写缓存，避免把错号固化
  - search / fetch / backend list 的输出解析与 200013 频控标记
  - 缓存兼容旧版扁平映射与损坏文件
  - 2026-12-12 客户端 collect（只滚不点）与批量取链接新参数：断言拼出来的命令行
"""
import json
import os
import sys
from pathlib import Path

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


# ---------------------------------------------------------------------------
# 2026-12-12 客户端 collect / 批量取链接新参数
# 全部拦截 wx._run 并把技能目录指到临时目录：测试进程里不可能起真实技能子进程，
# 也就不可能碰到微信窗口。这里断言的是拼出来的命令行与落盘的计划文件。
# ---------------------------------------------------------------------------
class _Proc:
    def __init__(self, stdout="", stderr="", returncode=0):
        self.stdout, self.stderr, self.returncode = stdout, stderr, returncode


@pytest.fixture
def fake_client(monkeypatch, tmp_path):
    """拦截 wx._run：记录命令行、读走计划文件内容、按预设返回。"""
    box = {"root": tmp_path, "cmds": [], "proc": _Proc(), "raise": None, "plan": None,
           "plan_bytes": b"", "out_text": None, "out_written": 0, "batch_titles": None}

    def _fake_run(cmd, *, cwd, timeout):
        cmd = [str(part) for part in cmd]
        box["cmds"].append(cmd)
        if "--collect-plan" in cmd:
            box["plan_path"] = Path(cmd[cmd.index("--collect-plan") + 1])
            box["plan_bytes"] = box["plan_path"].read_bytes()
            box["plan"] = json.loads(box["plan_bytes"].decode("utf-8"))
            box["out_path"] = Path(cmd[cmd.index("--collect-out") + 1])
        if "--batch" in cmd:
            box["batch_path"] = Path(cmd[cmd.index("--batch") + 1])
            box["batch_titles"] = json.loads(box["batch_path"].read_text(encoding="utf-8"))
            box["out_path"] = Path(cmd[cmd.index("--batch-out") + 1])
        if box["out_text"] is not None:  # 模拟技能在中途/崩溃前已把结果写进落点文件
            box["out_path"].write_text(box["out_text"], encoding="utf-8")
            box["out_written"] += 1
        if box["raise"] is not None:
            raise box["raise"]
        return box["proc"]

    monkeypatch.setattr(wx, "_run", _fake_run)
    monkeypatch.setattr(wx, "wechat_content_dir", lambda: tmp_path)
    return box


def _script(box):
    return [wx.python_exe(), str(box["root"] / "scripts" / "wechat_content.py")]


def test_client_collect_builds_command_and_utf8_plan(fake_client):
    fake_client["proc"].stdout = json.dumps(
        {"ok": True, "mode": "collect", "identity": "ok", "screens": []}, ensure_ascii=False)
    payload = wx.client_collect(" 财联社 ", max_screens=12, max_items=600,
                                stop_date_tokens=["8天前", "11月30日"],
                                uia_probe_out="C:/p/uia_probe_财联社.txt")

    cmd = fake_client["cmds"][0]
    assert cmd[:2] == _script(fake_client)
    assert cmd[2:] == ["open", "--collect", "--account", "财联社",
                       "--collect-plan", str(fake_client["plan_path"]),
                       "--collect-out", str(fake_client["out_path"]), "--topmost",
                       "--assume-search"]
    assert fake_client["plan"] == {
        "max_screens": 12, "max_items": 600, "stop_date_tokens": ["8天前", "11月30日"],
        "scroll_steps": 4, "min_title_len": 8, "uia_probe_out": "C:/p/uia_probe_财联社.txt",
    }
    assert "财联社".encode("utf-8") in fake_client["plan_bytes"]   # 计划按 UTF-8 写盘
    assert payload["identity"] == "ok"
    # 临时计划 / 落点 / 目录都已清理
    assert not fake_client["plan_path"].exists() and not fake_client["out_path"].exists()
    assert not fake_client["plan_path"].parent.exists()


def test_client_collect_defaults_without_topmost(fake_client):
    fake_client["proc"].stdout = "{}"
    wx.client_collect("哥飞", max_screens=3, max_items=50, topmost=False)
    cmd = fake_client["cmds"][0]
    assert "--topmost" not in cmd
    assert "--assume-search" in cmd   # 项目入口已搜索过，跳过技能内自动搜索
    assert fake_client["plan"]["stop_date_tokens"] == [] and fake_client["plan"]["uia_probe_out"] == ""
    assert fake_client["plan"]["max_screens"] == 3 and fake_client["plan"]["max_items"] == 50


def test_client_collect_can_let_skill_search(fake_client):
    fake_client["proc"].stdout = "{}"
    wx.client_collect("哥飞", max_screens=1, max_items=1, assume_search=False)
    assert "--assume-search" not in fake_client["cmds"][0]


def test_client_collect_rejects_blank_account_without_calling(fake_client):
    with pytest.raises(ValueError):
        wx.client_collect("  ", max_screens=1, max_items=1)
    assert fake_client["cmds"] == []


def test_client_collect_falls_back_to_out_file_and_keeps_leading_marker(fake_client):
    fake_client["proc"] = _Proc(stdout="", returncode=2,
                                stderr="WX_IDENTITY_MISMATCH 进了别的号\n" + "x" * 600)
    fake_client["out_text"] = json.dumps({"ok": True, "screens": [{"index": 0, "items": []}]},
                                         ensure_ascii=False)
    payload = wx.client_collect("哥飞", max_screens=5, max_items=100)

    assert payload["screens"] == [{"index": 0, "items": []}]      # 回读 --collect-out
    assert payload["_error"].startswith("WX_IDENTITY_MISMATCH")   # 开头的标记没被长报错截掉
    assert fake_client["out_written"] == 1 and not fake_client["out_path"].exists()


def test_client_collect_raises_when_no_output_and_cleans_up(fake_client):
    fake_client["proc"] = _Proc(stdout="", returncode=2,
                                stderr="WX_NO_SEARCH_WINDOW 微信主窗口没有出现")
    with pytest.raises(wx.WechatSkillError) as excinfo:
        wx.client_collect("哥飞", max_screens=5, max_items=100)
    assert "WX_NO_SEARCH_WINDOW" in str(excinfo.value)
    assert not fake_client["plan_path"].parent.exists()


def test_client_collect_timeout_still_reads_partial_out_file(fake_client):
    fake_client["raise"] = wx.WechatSkillError("技能调用超时（300s）：wechat_content.py")
    fake_client["out_text"] = json.dumps({"ok": True, "screens": [{"index": 0, "items": [{"text": "甲"}]}]})
    payload = wx.client_collect("哥飞", max_screens=5, max_items=100, timeout=300)
    assert payload["screens"][0]["items"][0]["text"] == "甲"
    assert "超时" in payload["_error"]


def test_client_collect_ignores_non_json_stdout(fake_client):
    fake_client["proc"] = _Proc(stdout="some debug line that is not json")
    with pytest.raises(wx.WechatSkillError):
        wx.client_collect("哥飞", max_screens=5, max_items=100)


def test_client_open_articles_default_command_is_unchanged(fake_client):
    """不传新参数 → 命令行与 2026-12-11 完全一致（旧流程与一次性脚本不受影响）。"""
    fake_client["proc"].stdout = json.dumps(
        {"ok": True, "results": [{"index": 0, "title": "甲", "url": "u", "open_ms": 1}]})
    payload = wx.client_open_articles(["甲", " 乙 "])

    cmd = fake_client["cmds"][0]
    assert cmd[:2] == _script(fake_client)
    assert cmd[2:] == ["open", "--batch", str(fake_client["batch_path"]),
                       "--batch-out", str(fake_client["out_path"]),
                       "--batch-page", "0", "--topmost", "--skip-text"]
    for flag in ("--profile-title", "--allow-scroll-down", "--no-top", "--max-scroll-down"):
        assert flag not in cmd, flag
    assert fake_client["batch_titles"] == ["甲", "乙"]
    assert payload["results"][0] == {"index": 0, "title": "甲", "url": "u", "open_ms": 1}  # 逐字段透传
    assert not fake_client["batch_path"].exists() and not fake_client["out_path"].exists()


def test_client_open_articles_passes_new_flags_when_asked(fake_client):
    fake_client["proc"].stdout = "{}"
    wx.client_open_articles(["甲"], page=2, profile_title=" 哥飞 ", allow_scroll_down=True,
                            no_top=True, max_scroll_down=5)
    cmd = fake_client["cmds"][0]
    assert cmd[cmd.index("--batch-page") + 1] == "2"
    assert cmd[cmd.index("--profile-title") + 1] == "哥飞"
    assert cmd[cmd.index("--allow-scroll-down") + 1] == "--max-scroll-down"
    assert cmd[cmd.index("--max-scroll-down") + 1] == "5"
    assert "--no-top" in cmd


def test_client_open_articles_without_allow_scroll_down_omits_scroll_flags(fake_client):
    fake_client["proc"].stdout = "{}"
    wx.client_open_articles(["甲"], profile_title="   ", max_scroll_down=9)  # allow_scroll_down 缺省 False
    cmd = fake_client["cmds"][0]
    assert "--profile-title" not in cmd and "--allow-scroll-down" not in cmd
    assert "--max-scroll-down" not in cmd and "--no-top" not in cmd


def test_client_open_articles_blank_titles_make_no_call(fake_client):
    assert wx.client_open_articles(["  "]) == {"ok": True, "results": [], "items": [], "fatal": ""}
    assert fake_client["cmds"] == []


def test_client_open_articles_failure_text_carries_leading_marker(fake_client):
    fake_client["proc"] = _Proc(stdout="", returncode=2,
                                stderr="WX_FOCUS_LOST 微信窗口已失去焦点\n" + "detail " * 100)
    with pytest.raises(wx.WechatSkillError) as excinfo:
        wx.client_open_articles(["甲"])
    assert str(excinfo.value).split("：", 1)[1].startswith("WX_FOCUS_LOST")


def test_client_open_articles_reads_partial_batch_out_on_failure(fake_client):
    """整批没结果但落点文件有前几篇：返回部分结果并带 _error（供调用方按标记分类）。"""
    fake_client["proc"] = _Proc(stdout="", returncode=2,
                                stderr="WX_WINDOW_STATE 关闭文章后未回到主页\n" + "detail " * 100)
    fake_client["out_text"] = json.dumps({"ok": False, "fatal": "WX_WINDOW_STATE 关闭文章后未回到主页",
                                          "results": [{"index": 0, "title": "甲", "url": "https://mp.weixin.qq.com/s/a",
                                                      "closed": True, "homepage": True}]})
    payload = wx.client_open_articles(["甲", "乙"])
    assert [r["index"] for r in payload["results"]] == [0]
    assert payload["_error"].startswith("WX_WINDOW_STATE")


def test_error_text_keeps_leading_marker_from_long_stderr():
    stderr = "WX_WINDOW_STATE 关闭文章后未回到主页\n" + "    + CategoryInfo          : NotSpecified\n" * 20
    assert len(stderr) > 600
    assert wx._error_text(stderr).startswith("WX_WINDOW_STATE 关闭文章后未回到主页")


def test_error_text_without_marker_equals_legacy_tail():
    stderr = "第一行\n" + "z" * 500
    assert wx._error_text(stderr) == wx._tail(stderr)     # 没有标记：与旧行为逐字一致
    assert wx._error_text("") == "" and wx._error_text(None) == ""


def test_error_text_finds_marker_that_is_not_at_line_start():
    """真实输出里标记不在行首：PowerShell 原始报错是「<脚本路径> : WX_…」，
    Python 入口打印的是「[error] WX_…」。按行首匹配会认不出来，退化成截尾文本。"""
    stderr = ("C:\\skills\\wechat_search_client.ps1 : WX_NO_SEARCH_WINDOW 已点击「搜索网络结果」，"
              "未找到搜一搜结果窗口。 | \n"
              + "    + CategoryInfo          : NotSpecified: (:) [:] [], WriteError | \n" * 12
              + "[error] WX_NO_SEARCH_WINDOW 已点击「搜索网络结果」；客户端搜索失败。\n")
    assert len(stderr) > 600
    first = wx._error_text(stderr).split(" | ")[0]
    assert "WX_NO_SEARCH_WINDOW" in first


def test_json_stdout_keeps_marker_from_long_stderr():
    """单步调用（搜索 / 进主页）没有 JSON 时，错误文本同样要保住标记——否则上层分不清
    「进错号 / 微信在托盘」。"""
    import subprocess as _sp
    proc = _sp.CompletedProcess(
        args=[], returncode=2, stdout="",
        stderr="[error] WX_IDENTITY_MISMATCH 进了「哈哈哥飞」，期望「哥飞」\n" + "detail " * 120)
    with pytest.raises(wx.WechatSkillError) as excinfo:
        wx._json_stdout(proc, "打开公众号主页（哥飞）")
    assert "WX_IDENTITY_MISMATCH" in str(excinfo.value)
