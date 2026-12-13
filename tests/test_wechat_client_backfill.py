"""tests/test_wechat_client_backfill.py — 微信客户端「按日期补齐」与落盘前终检（不启动微信/UI）。

覆盖（2026-12-12）：
  - 补齐断点：写盘 / 续跑 / done / since 变化重置 / 失败每次重试 / 每块落盘 / 进错号回滚
  - 补齐模式不改 seen/baseline；纯计数不写断点；停滚 token 传给 collect
  - apply_summaries：身份拦截（页面号名 vs 订阅名/别名）、错号留痕按 url 去重、
    补齐范围终筛（直连分支 + CDP 批量分支），跨轮重试队列不受范围筛选影响
  - run.py 接线：--client-backfill 不带 --apply = 纯计数且不落 state；带 --apply 才传范围

隔离：断点与错号留痕都指向临时目录；每个用例结束后断言真实 monitors/ 下没有多出断点/错号
文件、state.json 未被改写。所有微信交互都是假 runner，命令行入口全部打桩。
"""
import copy
import hashlib
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from monitors import run as run_mod  # noqa: E402
from monitors import wechat_client as wc  # noqa: E402

MONITORS = os.path.join(ROOT, "monitors")
_REAL_CLIENT_FILES = tuple(
    os.path.join(MONITORS, name)
    for name in (".wxclient_backfill.json", ".wxclient_identity_mismatch.json")
)
_STATE_FILE = os.path.join(MONITORS, "state.json")
# apply_summaries 读重试队列用的是常量 PENDING_REFETCH_PATH（不走 env 覆盖），
# 所以这些真实文件也要纳入「没被改写」的核对
_PROTECTED_FILES = tuple(os.path.join(MONITORS, name) for name in (
    "state.json", "pending_refetch.json", "pending_summaries.json"))


def _mtimes():
    return [os.path.getmtime(path) if os.path.exists(path) else None for path in _PROTECTED_FILES]


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    """不睡、不查真实登记表；断点 / 错号留痕指到临时目录；用例后核对真实文件没被动过。"""
    monkeypatch.setattr(wc.time, "sleep", lambda _seconds: None)  # 同一个 time 模块，run.py 也生效
    monkeypatch.setattr(wc, "_is_summarized_url", lambda _url: False)
    monkeypatch.setattr(wc, "WECHAT_CLIENT_BACKFILL_STATE", str(tmp_path / ".wxclient_backfill.json"))
    monkeypatch.setattr(run_mod, "IDENTITY_MISMATCH_PATH",
                        str(tmp_path / ".wxclient_identity_mismatch.json"))
    # 重试队列的读（常量）与写（env）都指到临时文件：既不读真实队列，更不覆盖它
    queue = str(tmp_path / "pending_refetch.json")
    monkeypatch.setattr(run_mod, "PENDING_REFETCH_PATH", queue)
    monkeypatch.setenv("MON_PENDING_REFETCH_PATH", queue)
    monkeypatch.setenv("MON_PENDING_SUMMARY_PATH", str(tmp_path / "no_such_pending.json"))
    client_before = [os.path.exists(path) for path in _REAL_CLIENT_FILES]
    protected_before = _mtimes()
    yield
    assert [os.path.exists(path) for path in _REAL_CLIENT_FILES] == client_before, \
        "测试不得在真实 monitors/ 下创建断点 / 错号文件"
    assert _mtimes() == protected_before, "测试不得读写后改写真实 monitors/ 下的 state / 队列文件"


# ---------------------------------------------------------------------------
# 公共小工具
# ---------------------------------------------------------------------------
def _epoch(year, month, day, hour=0, minute=0):
    return int(time.mktime(datetime(year, month, day, hour, minute).timetuple()))


def _row(text, date="", pinned=False, paid=False):
    return {"text": text, "date": date, "pinned": pinned, "paid": paid}


def _screen(index, *rows):
    return {"index": index, "image_posts": 0,
            "items": [dict(row, y=120 * (number + 1)) for number, row in enumerate(rows)]}


def _norm(text):
    return wc._norm_title(text)


def _url(title):
    return "https://mp.weixin.qq.com/s/" + hashlib.md5(title.encode("utf-8")).hexdigest()[:12]


def _ok(index, title):
    return {"index": index, "title": title, "url": _url(title), "closed": True, "homepage": True}


def _entry(name="测试号", **extra):
    return {"name": name, "share_url": f"https://mp.weixin.qq.com/mp/profile_ext?x={name}",
            "category": "测试", **extra}


def _kinds(health, bucket="errors"):
    return {(name, kind) for name, kind, _msg in health[bucket]}


# 补齐用例的清单：日期 token 带年份，不依赖运行测试时的系统日期
PINNED = "顶部没有日期的置顶文章标题"
A = "十二月十日发布的文章标题"
B = "十二月一日发布的文章标题"
C = "十一月二十日发布的文章标题"
D = "十一月十九日发布的更早文章标题"
SINCE, UNTIL = _epoch(2026, 11, 20), _epoch(2026, 12, 12)
IN_RANGE = _screen(0, _row(PINNED, "", pinned=True), _row(A, "2026年12月10日"),
                   _row(B, "2026年12月1日"), _row(C, "2026年11月20日"), _row(D, "2026年11月19日"))


class Runner:
    """collect 新流程的假 runner：只记录调用，不碰微信。"""

    def __init__(self, screens):
        self.screens = screens
        self.calls = []
        self.searches = []
        self.open_calls = []
        self.collect_kwargs = None
        self.failing = {}      # 标题 → 单篇 result 的 error
        self.payloads = []     # 按调用顺序弹出作为批量返回；用完后默认全部成功

    def available(self):
        self.calls.append("available")

    def preflight(self):
        self.calls.append("preflight")
        return {"ok": True}

    def ensure_search(self):
        self.calls.append("ensure_search")
        return {"ok": True}

    def prepare(self):
        self.calls.append("prepare")

    def untop(self):
        self.calls.append("untop")

    def search_account(self, name):
        self.calls.append("search")
        self.searches.append(name)
        return {"ok": True}

    def collect(self, name, *, max_screens, max_items, stop_date_tokens=(), uia_probe_out=""):
        self.calls.append("collect")
        self.collect_kwargs = {"max_screens": max_screens, "max_items": max_items,
                               "stop_date_tokens": list(stop_date_tokens),
                               "uia_probe_out": uia_probe_out}
        return {"ok": True, "mode": "collect", "account": name, "profile_name": name,
                "identity": "ok", "stopped_because": "stop_date", "screens": self.screens,
                "item_total": 0, "elapsed_ms": 0, "timings": {}}

    def open_articles(self, titles, page=0, *, profile_title="", allow_scroll_down=False,
                      no_top=False, max_scroll_down=12):
        self.calls.append("open_articles")
        self.open_calls.append(list(titles))
        if self.payloads:
            return self.payloads.pop(0)
        results = []
        for index, title in enumerate(titles):
            error = self.failing.get(title, "")
            results.append({"index": index, "title": title, "url": "" if error else _url(title),
                            "closed": not error, "homepage": not error, "error": error})
        return {"ok": not any(r["error"] for r in results), "results": results, "fatal": ""}

    def restore_search_tab(self):
        self.calls.append("restore")
        return {"ok": True}


def _backfill(runner, state, path, **kwargs):
    return wc.discover_wechat_client(state, [_entry()], runner=runner, backfill_since=SINCE,
                                     backfill_until=UNTIL, backfill_state_path=str(path), **kwargs)


def _book(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _record(collected=(), failed=(), since=SINCE, until=UNTIL, done=False):
    return {"since": since, "until": until, "collected": dict(collected), "failed": dict(failed),
            "done": done, "updated_at": 1}


# ===========================================================================
# 补齐断点
# ===========================================================================
def test_backfill_collects_in_range_and_writes_done_checkpoint(tmp_path):
    path = tmp_path / "book.json"
    runner = Runner([IN_RANGE])
    state = {"sources": {}}
    before = copy.deepcopy(state)
    items, health = _backfill(runner, state, path)

    assert [item["title"] for item in items] == [A, B, C]
    assert [item["list_date"] for item in items] == ["2026年12月10日", "2026年12月1日", "2026年11月20日"]
    record = _book(path)["测试号"]
    assert record["since"] == SINCE and record["until"] == UNTIL and record["done"] is True
    assert set(record["collected"]) == {_norm(A), _norm(B), _norm(C)} and record["failed"] == {}
    assert all(url.startswith("https://mp.weixin.qq.com/s/") for url in record["collected"].values())
    assert state == before                                   # 不改 seen/baseline
    assert health["backfill_mode"] is True and health["backfill"]["测试号"] == {
        "in_range": 3, "collected_prev": 0, "newly": 3, "failed": 0, "remaining": 0}
    assert health["backfill_state"] == str(path)
    assert runner.open_calls == [[A, B, C]]                   # 置顶区（无日期）与范围外的不打开
    assert "范围内 3" in wc.format_health(health) and str(path) in wc.format_health(health)


def test_backfill_resumes_from_checkpoint(tmp_path):
    path = tmp_path / "book.json"
    path.write_text(json.dumps({"测试号": _record(collected={_norm(B): _url("旧的" + B)})},
                               ensure_ascii=False), encoding="utf-8")
    runner = Runner([IN_RANGE])
    items, health = _backfill(runner, {"sources": {}}, path)

    assert runner.open_calls == [[A, C]]                      # B 已在断点里，不再打开
    assert [item["title"] for item in items] == [A, C]
    summary = health["backfill"]["测试号"]
    assert (summary["in_range"], summary["collected_prev"], summary["newly"], summary["remaining"]) == (3, 1, 2, 0)
    record = _book(path)["测试号"]
    assert record["collected"][_norm(B)] == _url("旧的" + B)  # 旧的进度保留
    assert record["done"] is True


def test_backfill_replays_fetched_links_until_body_handoff_is_acknowledged(tmp_path):
    path = tmp_path / "book.json"
    state = {"sources": {}}
    first, _ = _backfill(Runner([IN_RANGE]), state, path)

    resumed = Runner([IN_RANGE])
    remaining, _ = _backfill(resumed, state, path)
    assert resumed.open_calls == []
    assert remaining == first
    assert set(_book(path)["测试号"]["pending"]) == {item["url"] for item in first}

    wc.acknowledge_backfill_items(remaining, SINCE, UNTIL, path=str(path))
    assert _book(path)["测试号"]["pending"] == {}
    assert _backfill(Runner([IN_RANGE]), state, path)[0] == []


def test_backfill_truncated_scan_does_not_close_checkpoint(tmp_path):
    class LimitedRunner(Runner):
        def collect(self, *args, **kwargs):
            return dict(super().collect(*args, **kwargs), stopped_because="max_items")

    path = tmp_path / "book.json"
    _backfill(LimitedRunner([IN_RANGE]), {"sources": {}}, path)

    assert _book(path)["测试号"]["done"] is False


def test_backfill_failed_articles_are_retried_every_run(tmp_path):
    path = tmp_path / "book.json"
    path.write_text(json.dumps({"测试号": _record(
        collected={_norm(A): _url(A), _norm(B): _url(B)}, failed={_norm(C): "主页未找到标题"})},
        ensure_ascii=False), encoding="utf-8")

    first = Runner([IN_RANGE])
    first.failing[C] = "主页未找到标题"
    _items, health = _backfill(first, {"sources": {}}, path)
    assert first.open_calls == [[C]]                          # failed 的每次都重试
    assert health["backfill"]["测试号"]["failed"] == 1 and health["backfill"]["测试号"]["remaining"] == 1
    assert _book(path)["测试号"]["done"] is False

    second = Runner([IN_RANGE])
    items, health = _backfill(second, {"sources": {}}, path)
    assert second.open_calls == [[C]] and [item["title"] for item in items] == [C]
    record = _book(path)["测试号"]
    assert record["failed"] == {} and set(record["collected"]) == {_norm(A), _norm(B), _norm(C)}
    assert record["done"] is True and health["backfill"]["测试号"]["failed"] == 0


def test_backfill_resets_checkpoint_when_since_changes(tmp_path):
    path = tmp_path / "book.json"
    path.write_text(json.dumps({"测试号": _record(
        collected={_norm(t): _url(t) for t in (A, B, C)}, since=SINCE - 10 * 86400, done=True)},
        ensure_ascii=False), encoding="utf-8")
    runner = Runner([IN_RANGE])
    _items, health = _backfill(runner, {"sources": {}}, path)

    assert runner.open_calls == [[A, B, C]]                   # 旧 since 的进度不算数，全部重取
    assert health["backfill"]["测试号"]["collected_prev"] == 0
    record = _book(path)["测试号"]
    assert record["since"] == SINCE and record["until"] == UNTIL and record["done"] is True


def test_backfill_resets_checkpoint_when_until_changes(tmp_path):
    path = tmp_path / "book.json"
    path.write_text(json.dumps({"测试号": _record(collected={_norm(t): _url(t) for t in (A, B)}, done=True)},
                               ensure_ascii=False), encoding="utf-8")
    runner = Runner([IN_RANGE])
    wc.discover_wechat_client({"sources": {}}, [_entry()], runner=runner, backfill_since=SINCE,
                              backfill_until=SINCE, backfill_state_path=str(path))
    # until 改了 → 断点重置；新范围是 11月20日 当天：只有 C 在范围内，A/B（12 月）晚于新 until
    assert runner.open_calls == [[C]]
    assert _book(path)["测试号"]["until"] == SINCE


def test_backfill_corrupt_record_starts_over(tmp_path):
    path = tmp_path / "book.json"
    path.write_text(json.dumps({"测试号": {"since": SINCE, "collected": "not-a-dict"}}, ensure_ascii=False),
        encoding="utf-8")
    runner = Runner([IN_RANGE])
    _items, _health = _backfill(runner, {"sources": {}}, path)
    assert runner.open_calls == [[A, B, C]]


def test_backfill_corrupt_file_is_reported_and_treated_as_empty(tmp_path):
    path = tmp_path / "book.json"
    path.write_text("{not json", encoding="utf-8")
    runner = Runner([IN_RANGE])
    _items, health = _backfill(runner, {"sources": {}}, path)
    assert ("all", "backfill_state") in _kinds(health, "warnings")
    assert set(_book(path)["测试号"]["collected"]) == {_norm(A), _norm(B), _norm(C)}


def test_backfill_done_account_is_skipped_without_touching_wechat(tmp_path):
    path = tmp_path / "book.json"
    path.write_text(json.dumps({"测试号": _record(
        collected={_norm(t): _url(t) for t in (A, B, C)}, done=True)}, ensure_ascii=False), encoding="utf-8")
    runner = Runner([IN_RANGE])
    items, health = _backfill(runner, {"sources": {}}, path)

    assert items == [] and runner.searches == [] and runner.open_calls == []
    assert runner.calls == ["available", "preflight", "ensure_search", "untop"]
    assert health["backfill"]["测试号"] == {
        "in_range": 3, "collected_prev": 3, "newly": 0, "failed": 0, "remaining": 0}
    assert health["ok"] == 1 and health["accounts_detail"][0]["account"] == "测试号"


def test_backfill_count_only_still_lists_plan_for_done_account(tmp_path):
    """纯计数是为了看清单：即使断点已完成也要滚一遍把计划列出来，但不写断点。"""
    path = tmp_path / "book.json"
    collected = {_norm(t): _url(t) for t in (A, B, C)}
    path.write_text(json.dumps({"测试号": _record(collected=collected, done=True)}, ensure_ascii=False),
                    encoding="utf-8")
    before = path.read_text(encoding="utf-8")
    runner = Runner([IN_RANGE])
    _items, health = _backfill(runner, {"sources": {}}, path, count_only=True)

    assert runner.searches == ["测试号"] and runner.open_calls == []
    plan = health["plans"][0]
    assert plan["to_fetch"] == 0 and plan["collected_prev"] == 3 and plan["in_range"] == 3
    assert [row["collected"] for row in plan["rows"]] == [True, True, True]
    assert path.read_text(encoding="utf-8") == before


def test_backfill_count_only_prints_plan_without_writing_checkpoint(tmp_path):
    path = tmp_path / "book.json"
    runner = Runner([IN_RANGE])
    state = {"sources": {}}
    before = copy.deepcopy(state)
    items, health = _backfill(runner, state, path, count_only=True)

    assert items == [] and state == before and not path.exists()
    assert runner.open_calls == []
    plan = health["plans"][0]
    assert plan["mode"] == "backfill" and plan["in_range"] == 3 and plan["to_fetch"] == 3
    assert plan["undated"] == 1 and plan["collected_prev"] == 0
    assert [(row["text"], row["fetch"]) for row in plan["rows"]] == [(A, True), (B, True), (C, True)]


def test_backfill_checkpoint_is_written_after_each_chunk(tmp_path, monkeypatch):
    monkeypatch.setattr(wc, "WECHAT_CLIENT_BATCH_CHUNK", 1)
    path = tmp_path / "book.json"
    runner = Runner([IN_RANGE])
    runner.failing[B] = "主页未找到标题"
    runner.failing[C] = "WX_WINDOW_STATE 关闭文章后未回到公众号主页"
    state = {"sources": {}}
    items, health = _backfill(runner, state, path)

    assert [item["title"] for item in items] == [A] and state == {"sources": {}}
    record = _book(path)["测试号"]
    assert set(record["collected"]) == {_norm(A)}             # 前两块的结果已落盘
    assert set(record["failed"]) == {_norm(B), _norm(C)} and record["done"] is False
    assert ("测试号", "window_state") in _kinds(health)
    assert health["backfill"]["测试号"] == {
        "in_range": 3, "collected_prev": 0, "newly": 1, "failed": 2, "remaining": 2}


def test_backfill_checkpoint_write_is_atomic(tmp_path, monkeypatch):
    """写到一半失败不能留下半截文件：临时文件 + os.replace。"""
    path = tmp_path / "book.json"
    replaced = []
    real_replace = os.replace

    def spy(src, dst):
        replaced.append((str(src), str(dst)))
        return real_replace(src, dst)

    monkeypatch.setattr(wc.os, "replace", spy)
    _items, _health = _backfill(Runner([IN_RANGE]), {"sources": {}}, path)

    assert replaced and replaced[0] == (str(path) + ".tmp", str(path))
    assert not (tmp_path / "book.json.tmp").exists()
    assert set(_book(path)["测试号"]["collected"]) == {_norm(A), _norm(B), _norm(C)}


def test_backfill_passes_stop_tokens_and_backfill_screens_to_collect(tmp_path):
    runner = Runner([IN_RANGE])
    _backfill(runner, {"sources": {}}, tmp_path / "book.json")

    kwargs = runner.collect_kwargs
    assert kwargs["max_screens"] == wc.WECHAT_CLIENT_BACKFILL_SCREENS
    assert "2026年11月19日" in kwargs["stop_date_tokens"]       # 早于 since：停滚
    assert "2026年11月20日" not in kwargs["stop_date_tokens"]   # since 当天：范围内
    assert "2026年12月4日" not in kwargs["stop_date_tokens"]


def test_backfill_identity_discard_rolls_back_checkpoint(tmp_path, monkeypatch):
    monkeypatch.setattr(wc, "WECHAT_CLIENT_BATCH_CHUNK", 1)
    path = tmp_path / "book.json"
    old = {_norm(B): _url("旧的" + B)}
    path.write_text(json.dumps({"测试号": _record(collected=old)}, ensure_ascii=False), encoding="utf-8")
    runner = Runner([IN_RANGE])
    runner.payloads = [
        {"ok": True, "fatal": "", "results": [_ok(0, A)]},
        {"ok": False, "fatal": "WX_IDENTITY_MISMATCH 当前主页不是请求的公众号", "results": []},
    ]
    state = {"sources": {}}
    before = copy.deepcopy(state)
    items, health = _backfill(runner, state, path)

    assert items == [] and state == before
    assert ("测试号", "identity") in _kinds(health)
    assert _book(path)["测试号"]["collected"] == old           # 本轮写进去的 A 被回滚
    assert health["backfill"]["测试号"] == {
        "in_range": 3, "collected_prev": 1, "newly": 0, "failed": 0, "remaining": 2}  # 作废的不算「本次新取」


def test_backfill_keeps_incremental_boundary_untouched(tmp_path):
    """补齐不动增量边界：已有的 seen/baseline 原样保留，也不写 last_check。"""
    key = wc._source_key(_entry())
    state = {"sources": {key: {"seen": [_norm("日常监控已见过的文章标题")], "baseline": [], "last_check": 5}}}
    before = copy.deepcopy(state)
    _items, health = _backfill(Runner([IN_RANGE]), state, tmp_path / "book.json")

    assert state == before and health["new"] == 3 and health["baseline"] == []


# ===========================================================================
# apply_summaries：身份终检与补齐范围终筛
# ===========================================================================
CONTENT = "这是一段足够长的正文内容，用来通过最短正文长度校验，不触发限流重试。" * 4


def _wechat_item(url, mp_name="哥飞", aliases=(), publish_time=0, title="一篇用于落盘前终检的测试文章标题"):
    return {"source": "wechat", "route": "article", "id": url, "title": title, "mp_name": mp_name,
            "mp_aliases": list(aliases), "publish_time": publish_time, "url": url,
            "sub_name": mp_name, "list_date": "2026年12月3日"}


def _wire_apply(monkeypatch, tmp_path):
    """给 apply_summaries 打桩：正文抓取、页面身份、总结入口都换成记录器；队列指向临时目录。"""
    import articles.fetch as fetch_mod
    monkeypatch.setattr("articles.dedup.batch_is_summarized", lambda urls: set())
    box = {"summarized": [], "fetched": [], "lookups": [], "fetch": {}, "identity": {}}

    def fake_fetch(url, cdp_on_fail=True):
        box["fetched"].append(url)
        return box["fetch"][url]

    def fake_identity(url):
        box["lookups"].append(url)
        value = box["identity"].get(url, {})
        if isinstance(value, Exception):
            raise value
        return value

    monkeypatch.setattr(fetch_mod, "fetch_web_content", fake_fetch)
    monkeypatch.setattr(fetch_mod, "get_mp_identity", fake_identity, raising=False)
    monkeypatch.setattr(run_mod, "_summarize_article",
                        lambda it, *args, **kwargs: box["summarized"].append(it["url"]))
    return run_mod, box, fetch_mod


def _refetch_queue(tmp_path):
    path = tmp_path / "pending_refetch.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []


def test_identity_gate_blocks_when_page_name_matches_neither_name_nor_aliases(tmp_path, monkeypatch, capsys):
    mr, box, _fetch = _wire_apply(monkeypatch, tmp_path)
    url = "https://mp.weixin.qq.com/s/wrong"
    box["fetch"][url] = ("标题", CONTENT, 0)
    box["identity"][url] = {"nickname": "哈哈哥飞", "biz": "Mg=="}
    item = _wechat_item(url, mp_name="哥飞", aliases=[])

    stats = mr.apply_summaries([item], obsidian=False, consume_prev_refetch=False)

    assert box["summarized"] == [] and stats["identity_mismatch"] == 1
    out = capsys.readouterr().out
    assert f"[identity-block] {item['title']}｜订阅名 哥飞｜页面号名 哈哈哥飞｜{url}" in out
    assert "错号拦截 1" in out
    assert json.loads(Path(mr.IDENTITY_MISMATCH_PATH).read_text(encoding="utf-8")) == [
        {"title": item["title"], "mp_name": "哥飞", "nickname": "哈哈哥飞", "url": url}]
    assert _refetch_queue(tmp_path) == []                     # 不入重抓队列


@pytest.mark.parametrize("nickname,mp_name,aliases", [
    ("哥飞", "哥飞", []),
    ("哥 飞", "哥飞", []),                       # 规范化去空白
    ("中金研究", "中金点睛", ["中金研究"]),       # 命中别名
    ("中金公司", "中金点睛", ["中金研究", "中金公司"]),
    ("", "哥飞", []),                             # 没取到号名：放行
])
def test_identity_gate_allows_name_alias_or_missing_nickname(tmp_path, monkeypatch, capsys,
                                                             nickname, mp_name, aliases):
    mr, box, _fetch = _wire_apply(monkeypatch, tmp_path)
    url = "https://mp.weixin.qq.com/s/" + hashlib.md5(nickname.encode("utf-8")).hexdigest()[:6]
    box["fetch"][url] = ("标题", CONTENT, 0)
    box["identity"][url] = {"nickname": nickname, "biz": "Mg=="}

    stats = mr.apply_summaries([_wechat_item(url, mp_name, aliases)], obsidian=False,
                               consume_prev_refetch=False)

    assert box["summarized"] == [url] and stats["identity_mismatch"] == 0
    assert "identity-block" not in capsys.readouterr().out
    assert not Path(mr.IDENTITY_MISMATCH_PATH).exists()


def test_identity_gate_can_be_switched_off(tmp_path, monkeypatch):
    mr, box, _fetch = _wire_apply(monkeypatch, tmp_path)
    monkeypatch.setattr(mr, "WECHAT_IDENTITY_GATE", False)
    url = "https://mp.weixin.qq.com/s/off"
    box["fetch"][url] = ("标题", CONTENT, 0)
    box["identity"][url] = {"nickname": "别的号", "biz": "Mg=="}

    stats = mr.apply_summaries([_wechat_item(url, "哥飞", [])], obsidian=False, consume_prev_refetch=False)
    assert box["summarized"] == [url] and stats["identity_mismatch"] == 0
    assert box["lookups"] == []                               # 关闭后连查都不查


def test_identity_gate_warns_and_allows_when_identity_lookup_fails(tmp_path, monkeypatch, capsys):
    """articles.fetch.get_mp_identity 不存在或抛异常：放行 + 一行告警，不崩整轮。"""
    mr, box, _fetch = _wire_apply(monkeypatch, tmp_path)
    url = "https://mp.weixin.qq.com/s/boom"
    box["fetch"][url] = ("标题", CONTENT, 0)
    box["identity"][url] = AttributeError("module 'articles.fetch' has no attribute 'get_mp_identity'")

    stats = mr.apply_summaries([_wechat_item(url, "哥飞", [])], obsidian=False, consume_prev_refetch=False)

    assert box["summarized"] == [url] and stats["error"] == 0
    assert "[identity-warn]" in capsys.readouterr().err


def test_identity_gate_only_looks_up_wechat_items(tmp_path, monkeypatch):
    mr, box, _fetch = _wire_apply(monkeypatch, tmp_path)
    url = "https://mp.weixin.qq.com/s/x"
    box["fetch"][url] = ("标题", CONTENT, 0)
    without_name = _wechat_item(url, "哥飞", [])
    without_name["mp_name"] = ""                              # 非客户端来源的条目可能没有 mp_name

    mr.apply_summaries([without_name], obsidian=False, consume_prev_refetch=False)

    assert box["summarized"] == [url] and box["lookups"] == []


def test_identity_mismatch_file_dedupes_by_url(tmp_path, monkeypatch):
    mr, box, _fetch = _wire_apply(monkeypatch, tmp_path)
    url = "https://mp.weixin.qq.com/s/twice"
    box["fetch"][url] = ("标题", CONTENT, 0)
    box["identity"][url] = {"nickname": "别的号", "biz": "Mg=="}
    for _round in range(2):
        mr.apply_summaries([_wechat_item(url, "哥飞", [])], obsidian=False, consume_prev_refetch=False)

    assert len(json.loads(Path(mr.IDENTITY_MISMATCH_PATH).read_text(encoding="utf-8"))) == 1


def test_identity_mismatch_file_write_failure_does_not_break_the_run(tmp_path, monkeypatch, capsys):
    mr, box, _fetch = _wire_apply(monkeypatch, tmp_path)
    monkeypatch.setattr(mr, "IDENTITY_MISMATCH_PATH", str(tmp_path))   # 目录当文件 → 写失败
    url = "https://mp.weixin.qq.com/s/unwritable"
    box["fetch"][url] = ("标题", CONTENT, 0)
    box["identity"][url] = {"nickname": "别的号", "biz": "Mg=="}

    stats = mr.apply_summaries([_wechat_item(url, "哥飞", [])], obsidian=False, consume_prev_refetch=False)
    assert box["summarized"] == [] and stats["identity_mismatch"] == 1
    assert "[identity-block-err]" in capsys.readouterr().err


def test_range_skip_drops_articles_published_outside_backfill_window(tmp_path, monkeypatch, capsys):
    mr, box, _fetch = _wire_apply(monkeypatch, tmp_path)
    since, until = _epoch(2026, 11, 20), _epoch(2026, 11, 30)
    early = "https://mp.weixin.qq.com/s/early"
    late = "https://mp.weixin.qq.com/s/late"
    inside = "https://mp.weixin.qq.com/s/inside"
    unknown = "https://mp.weixin.qq.com/s/unknown"
    box["fetch"] = {early: ("标题", CONTENT, _epoch(2026, 11, 19, 23, 59)),
                    late: ("标题", CONTENT, _epoch(2026, 12, 1)),
                    inside: ("标题", CONTENT, _epoch(2026, 11, 30, 23, 59)),
                    unknown: ("标题", CONTENT, 0)}           # 没抓到发布时间

    stats = mr.apply_summaries([_wechat_item(u, "哥飞", []) for u in (early, late, inside, unknown)],
                               obsidian=False, consume_prev_refetch=False,
                               since_ts=since, until_ts=until)

    assert box["summarized"] == [inside, unknown]             # 范围内 + 没时间的不拦
    assert stats["out_of_range"] == 2
    out = capsys.readouterr().out
    assert out.count("[out-of-range]") == 2 and "早于补齐范围" in out and "晚于补齐范围" in out
    assert "范围外跳过 2" in out
    assert _refetch_queue(tmp_path) == []                     # 范围外的不进重抓队列


def test_range_skip_is_inactive_without_a_range(tmp_path, monkeypatch, capsys):
    mr, box, _fetch = _wire_apply(monkeypatch, tmp_path)
    url = "https://mp.weixin.qq.com/s/daily"
    box["fetch"][url] = ("标题", CONTENT, _epoch(2020, 1, 1))  # 很旧，但日常监控不按日期筛

    stats = mr.apply_summaries([_wechat_item(url, "哥飞", [])], obsidian=False, consume_prev_refetch=False)

    assert box["summarized"] == [url] and stats["out_of_range"] == 0
    assert "范围外跳过" not in capsys.readouterr().out


def test_range_skip_also_applies_to_cdp_batch_branch(tmp_path, monkeypatch):
    mr, box, fetch_mod = _wire_apply(monkeypatch, tmp_path)
    monkeypatch.setattr(mr, "_acquire_session", lambda holder, max_attempts=2: object())
    old = "https://mp.weixin.qq.com/s/cdp-old"
    ok = "https://mp.weixin.qq.com/s/cdp-ok"
    batch = {old: ("标题", CONTENT, _epoch(2026, 11, 1)), ok: ("标题", CONTENT, _epoch(2026, 11, 25))}
    monkeypatch.setattr(fetch_mod, "fetch_wechat_batch", lambda urls, session=None: batch)
    for url in batch:
        box["fetch"][url] = fetch_mod.NEEDS_CDP              # 直连撞墙 → 交给 CDP 批量
    items = [_wechat_item(url, "哥飞", []) for url in batch]

    stats = mr.apply_summaries(items, obsidian=False, consume_prev_refetch=False,
                               since_ts=_epoch(2026, 11, 20), until_ts=_epoch(2026, 11, 30))

    assert box["summarized"] == [ok] and stats["out_of_range"] == 1
    by_url = {item["url"]: item for item in items}
    assert by_url[ok]["publish_time"] == _epoch(2026, 11, 25)  # CDP 分支顺手回填了发布时间


def test_range_skip_leaves_cross_run_refetch_queue_alone(tmp_path, monkeypatch):
    """跨轮重试队列里的旧条目属于日常监控，不能被补齐范围筛掉后从队列里消失。"""
    mr, box, _fetch = _wire_apply(monkeypatch, tmp_path)
    queued = "https://mp.weixin.qq.com/s/queued"
    fresh = "https://mp.weixin.qq.com/s/fresh"
    (tmp_path / "pending_refetch.json").write_text(json.dumps(
        [dict(_wechat_item(queued, "哥飞", [], publish_time=_epoch(2026, 10, 1)), refetch_count=1)],
        ensure_ascii=False), encoding="utf-8")
    box["fetch"] = {queued: ("标题", CONTENT, 0), fresh: ("标题", CONTENT, _epoch(2026, 11, 25))}

    stats = mr.apply_summaries([_wechat_item(fresh, "哥飞", [])], obsidian=False,
                               since_ts=_epoch(2026, 11, 20), until_ts=_epoch(2026, 11, 30))

    assert sorted(box["summarized"]) == sorted([queued, fresh])
    assert stats["out_of_range"] == 0


def test_backfill_refetch_keeps_original_date_range(tmp_path, monkeypatch):
    mr, box, _fetch = _wire_apply(monkeypatch, tmp_path)
    url = "https://mp.weixin.qq.com/s/backfill-retry"
    since, until = _epoch(2026, 11, 20), _epoch(2026, 11, 30)
    item = _wechat_item(url, "哥飞", [])
    mr.apply_summaries([item], consume_prev_refetch=False, since_ts=since, until_ts=until)
    assert _refetch_queue(tmp_path)[0]["client_backfill_range"] == [since, until]

    box["fetch"][url] = ("标题", CONTENT, _epoch(2026, 11, 19))
    stats = mr.apply_summaries([])
    assert box["summarized"] == [] and stats["out_of_range"] == 1
    assert _refetch_queue(tmp_path) == []


def test_print_client_plans_backfill_header_marks_and_truncation(capsys):
    rows = [{"text": f"计划打印的第{i}篇公众号文章标题", "date": "2026年12月3日", "pinned": i == 0,
             "paid": i == 1, "fetch": i != 1, "collected": i == 2, "failed": i == 3}
            for i in range(65)]
    health = wc._new_health()
    health["plans"] = [{"account": "哥飞", "mode": "backfill", "in_range": 64, "paid": 1, "undated": 4,
                        "to_fetch": 61, "collected_prev": 3, "boundary": False, "pinned_boundary": False,
                        "stopped_because": "stop_date", "gap_risk": ["哥飞#屏3"], "rows": rows}]

    run_mod._print_client_plans(health)
    out = capsys.readouterr().out

    assert ("[client-backfill 计划] 哥飞：范围内 64 篇（付费 1 · 未标日期不计 4） · 断点已取 3 · 本次待取 61"
            in out)
    assert "…共 65 条" in out                            # 每号最多打印 60 条
    assert "60. 2026年12月3日" in out and "61. 2026年12月3日" not in out
    for mark in ("[付费]", "[置顶]", "[已取]", "[上次失败]"):
        assert mark in out, mark
    assert "stop_date" in out and "哥飞#屏3" in out


def test_print_client_plans_backfill_shows_undated_top_and_missing_dates(capsys):
    """顶部无日期按最新纳入、日期全部缺失：两种都要在预览里说出来，不能让人以为范围是准的。"""
    health = wc._new_health()
    health["plans"] = [{"account": "哥飞", "mode": "backfill", "in_range": 22, "paid": 0, "undated": 1,
                        "undated_top": 4, "dates_missing": False, "to_fetch": 22, "collected_prev": 0,
                        "boundary": False, "pinned_boundary": False, "stopped_because": "", "gap_risk": [],
                        "rows": []}]
    run_mod._print_client_plans(health)
    out = capsys.readouterr().out
    assert "顶部无日期按最新纳入 4" in out and "未标日期不计 1" in out
    assert "列表日期全部缺失" not in out

    health["plans"][0].update({"undated": 0, "undated_top": 20, "dates_missing": True, "in_range": 20})
    run_mod._print_client_plans(health)
    out = capsys.readouterr().out
    assert "列表日期全部缺失，无法按日期截断，只取顶部条目" in out


def test_print_client_plans_first_run_and_incremental_headers(capsys):
    health = wc._new_health()
    health["plans"] = [
        {"account": "甲号", "mode": "first_run", "in_range": 20, "paid": 0, "undated": 0, "to_fetch": 20,
         "collected_prev": 0, "boundary": False, "pinned_boundary": False, "stopped_because": "",
         "gap_risk": [], "rows": []},
        {"account": "乙号", "mode": "incremental", "in_range": 0, "paid": 0, "undated": 0, "to_fetch": 0,
         "collected_prev": 0, "boundary": False, "pinned_boundary": False, "stopped_because": "max_screens",
         "gap_risk": [], "rows": []},
    ]
    run_mod._print_client_plans(health)
    out = capsys.readouterr().out
    assert "[client 计划] 甲号：首跑 · 本次待取 20 篇" in out
    assert "[client 计划] 乙号：增量 · 本次待取 0 篇 · 未到已见边界" in out
    assert "清单停止原因：max_screens" in out


def test_print_client_plans_is_silent_for_legacy_health(capsys):
    run_mod._print_client_plans({"ok": 1, "new": 0, "baseline": [], "errors": [], "skipped": [],
                                "pages": 1, "opened": 1, "elapsed": 1.0})
    assert capsys.readouterr().out == ""


# ===========================================================================
# run.py 接线：--client-backfill / 预览 = 纯计数 / --apply 才传范围
# ===========================================================================
def _wire_main(monkeypatch):
    """给 main() 打桩：不读真实订阅与 state、不写 ledger、不拿运行锁、不碰微信。"""
    import monitors.run_lock as lock_mod
    box = {"discover": None, "apply": None, "saved": 0}
    monkeypatch.setattr(run_mod, "load_subscriptions",
                        lambda: {"wechat": [_entry("哥飞")], "bilibili": []})
    monkeypatch.setattr(run_mod, "load_state", lambda: {"sources": {}})

    def _save(state):
        box["saved"] += 1

    def _discover(subs, state, **kwargs):
        box["discover"] = kwargs
        return []

    def _apply(items, *args, **kwargs):
        box["apply"] = {"args": args, "kwargs": kwargs}
        return {}

    monkeypatch.setattr(run_mod, "save_state", _save)
    monkeypatch.setattr(run_mod, "discover_all", _discover)
    monkeypatch.setattr(run_mod, "apply_summaries", _apply)
    monkeypatch.setattr(run_mod, "new_run_id", lambda: "run-test")
    for name in ("_ledger_record_discover", "_ledger_record_land", "finalize_run"):
        monkeypatch.setattr(run_mod, name, lambda *args, **kwargs: None)
    monkeypatch.setattr(lock_mod, "acquire_run_lock", lambda *args, **kwargs: object())
    return box


def _run_main(monkeypatch, *argv):
    box = _wire_main(monkeypatch)
    monkeypatch.setattr(sys, "argv", ["run.py", *argv])
    run_mod.main()
    return box


def test_client_backfill_without_apply_is_count_only_and_saves_nothing(monkeypatch, capsys):
    box = _run_main(monkeypatch, "--client-backfill", "--since", "7")

    assert box["discover"]["mode"] == "wechat-client"        # 隐含 --mode wechat-client
    assert box["discover"]["client_count_only"] is True
    assert box["discover"]["client_backfill_until"] - box["discover"]["client_backfill_since"] == 7 * 86400
    assert box["discover"]["client_backfill_state"] is None  # 用默认断点路径
    assert box["apply"] is None and box["saved"] == 0        # 预览不落 state、不总结
    assert "纯计数" in capsys.readouterr().out


def test_client_backfill_apply_passes_range_and_skips_state_save(monkeypatch):
    box = _run_main(monkeypatch, "--client-backfill", "--since", "2026-11-20",
                    "--until", "2026/11/30", "--apply")

    assert box["discover"]["client_count_only"] is False
    assert box["discover"]["client_backfill_since"] == _epoch(2026, 11, 20)
    assert box["discover"]["client_backfill_until"] == _epoch(2026, 11, 30)
    assert box["apply"]["kwargs"]["since_ts"] == _epoch(2026, 11, 20)
    assert box["apply"]["kwargs"]["until_ts"] == _epoch(2026, 11, 30)
    assert box["saved"] == 0                                # 补齐不改 seen/baseline，不重写 state.json


def test_client_backfill_defaults_to_last_30_days(monkeypatch, capsys):
    box = _run_main(monkeypatch, "--client-backfill")
    assert box["discover"]["client_backfill_until"] - box["discover"]["client_backfill_since"] == 30 * 86400
    assert "默认补最近 30 天" in capsys.readouterr().out


def test_client_backfill_calendar_months(monkeypatch):
    monkeypatch.setattr(run_mod.time, "time", lambda: _epoch(2026, 12, 12))
    box = _run_main(monkeypatch, "--client-backfill", "--since", "3m", "--until", "2026-12-12")
    assert box["discover"]["client_backfill_since"] == _epoch(2026, 9, 12)


def test_client_backfill_since_last_reads_notes(monkeypatch, tmp_path, capsys):
    vault = tmp_path / "vault"
    for stamp in ("20260928", "20261211"):
        path = vault / "【监控】" / "公众号" / "测试号" / "日更" / f"{stamp}_x.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x", encoding="utf-8")
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(vault))
    monkeypatch.setattr(run_mod.time, "time", lambda: _epoch(2026, 12, 12))

    box = _run_main(monkeypatch, "--client-backfill", "--names", "测试号",
                    "--since", "last", "--until", "2026-12-12")

    assert box["discover"]["client_backfill_since"] == _epoch(2026, 12, 11)
    out = capsys.readouterr().out
    assert "--since last → 2026-12-11" in out
    assert "可能有空档" in out and "2026-09-28" in out


@pytest.mark.parametrize("argv", [
    ["--client-backfill", "--since", "abc"],
    ["--client-backfill", "--since", "2026-13-01"],
    ["--client-backfill", "--until", "2026/13/40"],
    ["--client-backfill", "--until", "7"],
    ["--client-backfill", "--since", "2026-12-10", "--until", "2026-12-01"],
])
def test_client_backfill_rejects_bad_range_before_touching_anything(monkeypatch, argv):
    box = _run_main(monkeypatch, *argv)
    assert box["discover"] is None and box["apply"] is None and box["saved"] == 0


def test_plain_client_preview_is_count_only_and_saves_nothing(monkeypatch):
    box = _run_main(monkeypatch, "--mode", "wechat-client", "--names", "哥飞")
    assert box["discover"]["mode"] == "wechat-client" and box["discover"]["client_count_only"] is True
    assert box["discover"]["client_backfill_since"] is None and box["discover"]["client_backfill_until"] is None
    assert box["apply"] is None and box["saved"] == 0


def test_plain_client_apply_keeps_daily_behaviour(monkeypatch):
    """日常 --apply 不受影响：照常落 state、不给 apply_summaries 传补齐范围。"""
    box = _run_main(monkeypatch, "--mode", "wechat-client", "--apply")
    assert box["discover"]["client_count_only"] is False and box["saved"] == 1
    assert "since_ts" not in box["apply"]["kwargs"] and "until_ts" not in box["apply"]["kwargs"]
