"""tests/test_wechat_client_monitor.py — 微信客户端监控源单测（不启动微信/UI）。

覆盖：
  - 首跑基线：只写 seen/baseline，不打开文章
  - 增量：同页新/旧混排、边界停止、置顶已见不误停
  - 多页：首页全新年、下一页遇已见即停；关闭后回页靠 page(page) 重定位
  - 失败：URL 不合法/未验证/关闭失败不 mark_seen；连续失败中止该号
  - 客户端不可用：health skipped，不崩整轮
  - run.py --mode wechat-client 接线：只跑客户端源
  - 2026-12-12 collect 新流程（默认）：错误分类 / 日期 / 清单合并 / 计划 / 按 index 回配 /
    未执行重试 / 停手分类 / 纯计数；旧流程用例（FakeRunner，无 collect）继续覆盖回退路径
"""
import copy
import hashlib
import os
import sys
import time
from datetime import datetime, timedelta

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from monitors import wechat_client as wc  # noqa: E402
from monitors import run as run_mod  # noqa: E402

# 真实断点 / 错号留痕文件：测试既不读也不许写（路径重定向到临时目录 + 用例后断言未新增）
_REAL_CLIENT_FILES = tuple(
    os.path.join(ROOT, "monitors", name)
    for name in (".wxclient_backfill.json", ".wxclient_identity_mismatch.json")
)


@pytest.fixture(autouse=True)
def _no_real_sleep(monkeypatch, tmp_path):
    """客户端源有号间/篇间停顿；单测里全部跳过；默认不查真实总结登记表。

    2026-12-12：补齐断点重定向到临时目录，并在用例结束后断言真实 monitors/ 下没有多出
    断点 / 错号文件——让「测试污染真实断点」结构上不可能。
    """
    monkeypatch.setattr(wc.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(wc, "_is_summarized_url", lambda _url: False)
    monkeypatch.setattr(wc, "WECHAT_CLIENT_BACKFILL_STATE",
                        str(tmp_path / ".wxclient_backfill.json"))
    before = [os.path.exists(path) for path in _REAL_CLIENT_FILES]
    yield
    assert [os.path.exists(path) for path in _REAL_CLIENT_FILES] == before, \
        "测试不得在真实 monitors/ 下创建断点 / 错号文件"


def _titles(*titles, pinned=()):
    return [{"text": t, "pinned": t in pinned} for t in titles]


class FakeRunner:
    def __init__(self, pages, articles=None, available=True):
        self.pages = pages
        self.articles = articles or {}
        self.is_available = available
        self.searches = []
        self.opened = []
        self.closed_windows = 0
        self.prepared = 0
        self.page_calls = []

    def prepare(self):
        self.prepared += 1

    def available(self):
        if not self.is_available:
            raise wc.WechatClientUnavailable("微信窗口不可用（测试）")

    def search_account(self, name):
        self.searches.append(name)
        return {"ok": True}

    def open_account(self, name):
        return {"ok": True, "items": self.pages.get(0, [])}

    def page(self, page):
        self.page_calls.append(page)
        return {"ok": True, "items": self.pages.get(page, [])}

    def open_article(self, title):
        self.opened.append(title)
        return self.articles.get(title, {
            "url": f"https://mp.weixin.qq.com/s/{abs(hash(title))}",
            "verified": True, "closed": True, "homepage": True,
        })

    def close_window(self):
        self.closed_windows += 1
        return {"ok": True}


def _entry(name="测试号", share_url="https://mp.weixin.qq.com/mp/profile_ext?x=1"):
    return {"name": name, "share_url": share_url, "category": "测试"}


def test_parse_items_filters_metadata_and_dedupes():
    payload = {"items": _titles(
        "这是一篇正常的长标题文章",
        "3天前",
        "阅读 1万+",
        "全部 贴图 文章 视频号",
        "这是一篇正常的长标题文章",
        "短标题",
    )}
    parsed = wc._parse_items(payload, "测试号")
    assert [x["text"] for x in parsed] == ["这是一篇正常的长标题文章"]


def test_first_run_fetches_latest_20_and_sets_baseline():
    """2026-12-11 起首跑默认抓最近 20 篇并交给 apply_summaries，不再只建基线。"""
    runner = FakeRunner({0: _titles(*[f"第{i}篇公众号文章标题" for i in range(25)])})
    state = {"sources": {}}
    items, health = wc.discover_wechat_client(state, [_entry()], runner=runner)

    assert len(items) == 20
    assert health["baseline"] == ["测试号"]
    assert health["first_run"] == 20
    assert health["new"] == 20
    assert len(runner.opened) == 20
    key = wc._source_key(_entry())
    seen = state["sources"][key]["seen"]
    baseline = state["sources"][key]["baseline"]
    assert len(seen) == 20
    assert len(baseline) == 20
    # 2026-12-11：不再每号关闭 AppEx（会把常驻搜一搜窗口一起关掉）。
    assert runner.closed_windows == 0


def test_first_run_scrolls_pages_until_limit():
    """首屏不够 20 时要跨页继续，凑满 run_limit 即停。"""
    runner = FakeRunner({
        0: _titles(*[f"第0页第{i}篇文章" for i in range(10)]),
        1: _titles(*[f"第1页第{i}篇文章" for i in range(10)]),
        2: _titles("不该再打开的第2页文章"),
    })
    state = {"sources": {}}
    items, health = wc.discover_wechat_client(state, [_entry()], runner=runner, max_pages=5)

    assert len(items) == 20
    assert health["first_run"] == 20
    assert 1 in runner.page_calls
    assert all("第2页" not in x["title"] for x in items)


def test_client_baseline_only_skips_articles():
    """--client-baseline-only 保留旧行为：只写首屏基线，不打开文章。"""
    runner = FakeRunner({0: _titles(*[f"第{i}篇公众号文章标题" for i in range(25)])})
    state = {"sources": {}}
    items, health = wc.discover_wechat_client(
        state, [_entry()], baseline_only=True, runner=runner
    )

    assert items == []
    assert health["baseline"] == ["测试号"]
    assert health["first_run"] == 0
    assert runner.opened == []
    key = wc._source_key(_entry())
    assert len(state["sources"][key]["seen"]) == 20
    assert len(state["sources"][key]["baseline"]) == 20


def test_incremental_processes_only_titles_before_boundary():
    old = "上次已经总结过的文章"
    runner = FakeRunner({0: _titles("今天新增的第一篇文章", "今天新增的第二篇文章", old)})
    key = wc._source_key(_entry())
    state = {"sources": {key: {"seen": [wc._norm_title(old)]}}}

    items, health = wc.discover_wechat_client(state, [_entry()], runner=runner)

    assert [x["title"] for x in items] == ["今天新增的第一篇文章", "今天新增的第二篇文章"]
    assert health["new"] == 2
    assert runner.opened == ["今天新增的第一篇文章", "今天新增的第二篇文章"]
    assert wc._norm_title(old) in state["sources"][key]["seen"]
    assert all(x["source"] == "wechat" and x["route"] == "article" for x in items)
    assert all(x["url"].startswith("https://mp.weixin.qq.com/s") for x in items)


def test_pinned_seen_item_does_not_stop_new_items():
    old = "置顶的旧文章标题"
    runner = FakeRunner({0: _titles(old, "置顶之后新增的文章", pinned={old})})
    key = wc._source_key(_entry())
    state = {"sources": {key: {"seen": [wc._norm_title(old)]}}}

    items, health = wc.discover_wechat_client(state, [_entry()], runner=runner)

    assert [x["title"] for x in items] == ["置顶之后新增的文章"]
    assert health["new"] == 1


def test_multi_page_scans_until_seen_boundary():
    old = "很老的已见文章标题"
    page0 = [f"第{i}篇全新文章标题" for i in range(20)]
    page1 = ["第20篇全新文章标题", old]
    runner = FakeRunner({0: _titles(*page0), 1: _titles(*page1)})
    key = wc._source_key(_entry())
    state = {"sources": {key: {"seen": [wc._norm_title(old)]}}}

    items, health = wc.discover_wechat_client(state, [_entry()], runner=runner)

    assert len(items) == 21
    assert health["new"] == 21
    assert health["pages"] == 2
    assert runner.page_calls.count(1) >= 1
    assert all(x["title"] != old for x in items)


def test_invalid_url_does_not_mark_seen_and_allows_retry_next_run():
    new = "取链接失败的新文章标题"
    runner = FakeRunner(
        {0: _titles(new)},
        articles={new: {"url": "", "verified": True, "closed": True, "homepage": True}},
    )
    key = wc._source_key(_entry())
    state = {"sources": {key: {"seen": ["别的已见文章标题"]}}}
    items, health = wc.discover_wechat_client(state, [_entry()], runner=runner)

    assert items == []
    assert health["new"] == 0
    assert any(kind == "article" for _name, kind, _msg in health["errors"])
    assert wc._norm_title(new) not in state["sources"][key].get("seen", [])


def test_close_failure_aborts_account():
    new = "关闭失败的新文章标题"
    runner = FakeRunner(
        {0: _titles(new)},
        articles={new: {"url": "https://mp.weixin.qq.com/s/x", "verified": True,
                        "closed": False, "homepage": False}},
    )
    key = wc._source_key(_entry())
    state = {"sources": {key: {"seen": ["别的已见文章标题"]}}}
    items, health = wc.discover_wechat_client(state, [_entry()], runner=runner)

    assert items == []
    assert health["skipped"] == ["测试号"]
    assert runner.closed_windows == 0


def test_client_unavailable_skips_all_without_clicking():
    runner = FakeRunner({0: _titles("不该被打开的文章标题")}, available=False)
    state = {"sources": {}}
    items, health = wc.discover_wechat_client(state, [_entry()], runner=runner)

    assert items == []
    assert health["skipped"] == ["测试号"]
    assert runner.searches == []
    assert health["errors"][0][1] == "unavailable"


def test_first_run_default_processes_visible_articles():
    runner = FakeRunner({0: _titles("首跑也要总结的文章一", "首跑也要总结的文章二")})
    state = {"sources": {}}
    items, health = wc.discover_wechat_client(
        state, [_entry()], max_pages=5, runner=runner
    )

    assert len(items) == 2
    assert health["new"] == 2
    assert health["baseline"] == ["测试号"]
    assert health["first_run"] == 2
    assert all(wc._norm_title(x["title"]) in state["sources"][wc._source_key(_entry())]["seen"]
               for x in items)


def test_stock_url_is_skipped_and_marked_seen(monkeypatch):
    """存量排除：URL 已在登记表则只 mark_seen，不重复入队。"""
    monkeypatch.setattr(wc, "_is_summarized_url", lambda _url: True)
    runner = FakeRunner({0: _titles("已经总结过的旧文章标题")})
    key = wc._source_key(_entry())
    state = {"sources": {key: {"seen": ["更早的边界标题"]}}}

    items, health = wc.discover_wechat_client(state, [_entry()], runner=runner)

    assert items == []
    assert health["stock_skip"] == 1
    assert health["new"] == 0
    assert wc._norm_title("已经总结过的旧文章标题") in state["sources"][key]["seen"]


def test_add_wechat_entry_appends_and_dedupes_aliases():
    subs = {"wechat": [{"name": "已有号", "aliases": ["别名"]}]}
    added, entry = run_mod.add_wechat_entry(subs, "新号", "测试分类")
    assert added is True
    assert entry == {"name": "新号", "category": "测试分类"}
    assert subs["wechat"][-1] == entry

    added2, entry2 = run_mod.add_wechat_entry(subs, "别名", "别的分类")
    assert added2 is False
    assert entry2["name"] == "已有号"
    assert len(subs["wechat"]) == 2


def test_restore_search_tab_called_after_failure():
    """单号失败也要恢复搜一搜标签，避免遗留文章标签阻断下一号搜索。"""
    class RestoreRunner(FakeRunner):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.restored = 0

        def open_account(self, name):
            raise RuntimeError("主页打不开")

        def restore_search_tab(self):
            self.restored += 1
            return {"ok": True}

    runner = RestoreRunner({0: _titles("不该处理的标题")})
    state = {"sources": {}}
    items, health = wc.discover_wechat_client(state, [_entry()], runner=runner)

    assert items == []
    assert health["skipped"] == ["测试号"]
    assert runner.restored == 1


def test_validate_article_accepts_url_even_if_verified_false():
    # 2026-12-11 实测：OCR 标题带空格/错字时 verified=false，但 URL/关闭/回主页都正常。
    result = {"url": "https://mp.weixin.qq.com/s/real", "verified": False,
              "opened": True, "closed": True, "homepage": True}
    assert wc._validate_article(result) == ""


def test_discover_all_wechat_client_runs_only_client_source(monkeypatch):
    item = {"source": "wechat", "mp_url": "x", "route": "article", "title": "t"}
    called = {}

    def fake_discover(state, entries, **kwargs):
        called["entries"] = entries
        called["kwargs"] = kwargs
        return [item], {"ok": 1, "new": 1, "baseline": [], "errors": [], "skipped": [],
                        "pages": 1, "opened": 1, "elapsed": 1.0}

    monkeypatch.setattr(wc, "discover_wechat_client", fake_discover)
    subs = {"wechat": [_entry()], "bilibili": [{"uid": 1, "name": "up"}], "scys": [{"name": "s"}]}
    state = {"sources": {}}

    result = run_mod.discover_all(subs, state, mode="wechat-client", client_names={"测试号"})

    assert result == [item]
    assert called["entries"] == [_entry()]
    assert called["kwargs"]["names"] == {"测试号"}


# ---------------------------------------------------------------------------
# 2026-12-11 P0/P1：批量、preflight、焦点重试
# ---------------------------------------------------------------------------


class BatchFakeRunner(FakeRunner):
    def __init__(self, pages, articles=None, available=True):
        super().__init__(pages, articles=articles, available=available)
        self.batches = []
        self.ensured = 0
        self.untopped = 0
        self.preflighted = 0

    def preflight(self):
        self.preflighted += 1
        return {"ok": True}

    def ensure_search(self):
        self.ensured += 1
        return {"ok": True, "mode": "existing_search"}

    def untop(self):
        self.untopped += 1
        return {"ok": True}

    def open_articles(self, titles, page=0):
        self.batches.append((list(titles), page))
        results = []
        for title in titles:
            result = self.open_article(title)
            results.append({"title": title, **result})
        return {"ok": True, "results": results, "items": self.pages.get(page, []), "fatal": ""}


def test_batch_runner_processes_page_candidates_in_one_call():
    old = "上一次已经见过的标题"
    runner = BatchFakeRunner({0: _titles("今天新增的文章甲", "今天新增的文章乙", old)})
    key = wc._source_key(_entry())
    state = {"sources": {key: {"seen": [wc._norm_title(old)]}}}

    items, health = wc.discover_wechat_client(state, [_entry()], runner=runner)

    assert [x["title"] for x in items] == ["今天新增的文章甲", "今天新增的文章乙"]
    assert runner.batches == [(["今天新增的文章甲", "今天新增的文章乙"], 0)]
    assert runner.preflighted == 1
    assert runner.ensured == 1
    assert runner.untopped == 1
    assert health["new"] == 2


def test_batch_partial_failure_does_not_mark_failed_title_seen():
    class PartialRunner(BatchFakeRunner):
        def open_articles(self, titles, page=0):
            self.batches.append((list(titles), page))
            return {
                "ok": False,
                "results": [
                    {"title": titles[0], "url": "https://mp.weixin.qq.com/s/ok",
                     "closed": True, "homepage": True, "error": ""},
                    {"title": titles[1], "url": "", "closed": False,
                     "homepage": False, "error": "主页未找到标题"},
                ],
                "items": self.pages.get(page, []),
                "fatal": "",
            }

    runner = PartialRunner({0: _titles("成功取到链接的新文章标题", "取链接失败的新文章标题")})
    key = wc._source_key(_entry())
    state = {"sources": {key: {"seen": ["更早的已见标题"]}}}

    items, health = wc.discover_wechat_client(state, [_entry()], runner=runner)

    assert [x["title"] for x in items] == ["成功取到链接的新文章标题"]
    assert wc._norm_title("成功取到链接的新文章标题") in state["sources"][key]["seen"]
    assert wc._norm_title("取链接失败的新文章标题") not in state["sources"][key]["seen"]
    assert health["new"] == 1


def test_focus_error_retries_and_reuses_search_window():
    class FlakyRunner(BatchFakeRunner):
        def __init__(self, pages):
            super().__init__(pages)
            self.search_calls = 0

        def search_account(self, name):
            self.search_calls += 1
            if self.search_calls == 1:
                raise RuntimeError("微信窗口已失去焦点，停止输入关键词。")
            return {"ok": True}

    runner = FlakyRunner({0: _titles("重试后成功的新文章")})
    state = {"sources": {}}

    items, health = wc.discover_wechat_client(
        state, [_entry()], include_baseline=True, runner=runner
    )

    assert [x["title"] for x in items] == ["重试后成功的新文章"]
    assert runner.search_calls == 2
    assert runner.ensured >= 1


def test_preflight_failure_skips_all_without_clicking():
    class BlockedRunner(BatchFakeRunner):
        def preflight(self):
            raise wc.WechatClientUnavailable("微信主窗口已最小化；请恢复主窗口后再跑")

    runner = BlockedRunner({0: _titles("不该打开的文章")})
    state = {"sources": {}}

    items, health = wc.discover_wechat_client(state, [_entry()], runner=runner)

    assert items == []
    assert health["skipped"] == ["测试号"]
    assert runner.searches == []
    assert health["errors"][0][1] == "preflight"


# ---------------------------------------------------------------------------
# 2026-12-12 collect 新流程：纯函数（错误分类 / 日期 / 清单合并 / 计划）
# ---------------------------------------------------------------------------
_NOW = datetime(2026, 12, 12, 10, 0, 0)  # 周六；所有日期用例以它为「现在」
NOW_TS = int(time.mktime(_NOW.timetuple()))
T = [f"第{number}篇公众号文章标题" for number in range(1, 10)]  # T[0]…T[8]，都 ≥ 8 字
NEW1, NEW2 = "今天新增的第一篇文章标题", "今天新增的第二篇文章标题"
OLD = "上次已经总结过的文章标题"


def _epoch(year, month, day):
    return int(time.mktime(datetime(year, month, day).timetuple()))


def _days_ago(days):
    return int(time.mktime((_NOW.date() - timedelta(days=days)).timetuple()))


def _row(text, date="", pinned=False, paid=False):
    """collect 返回的单条原始条目。"""
    return {"text": text, "date": date, "pinned": pinned, "paid": paid}


def _screen(index, *rows):
    items = []
    for number, row in enumerate(rows):
        item = dict(row)
        item.setdefault("y", 120 * (number + 1))
        items.append(item)
    return {"index": index, "items": items, "image_posts": 0}


def _merged(text, date="", pinned=False, paid=False):
    """合并后的清单条目（build_plan 的输入形状）。"""
    return {"text": text, "norm": wc._norm_title(text), "date": date,
            "pinned": pinned, "paid": paid, "screen": 0}


def _texts(rows):
    """取标题：清单行用 text，交给 apply_summaries 的监控条目用 title。"""
    return [row.get("text") or row["title"] for row in rows]


def _url(title):
    return "https://mp.weixin.qq.com/s/" + hashlib.md5(title.encode("utf-8")).hexdigest()[:12]


def _kinds(health, bucket="errors"):
    return {(name, kind) for name, kind, _msg in health[bucket]}


def _ok_result(index, title):
    return {"index": index, "title": title, "url": _url(title), "closed": True, "homepage": True}


# ---- 错误分类 ------------------------------------------------------------


@pytest.mark.parametrize("mark,kind", [
    ("WX_IDENTITY_MISMATCH", "identity"),
    ("WX_NO_SEARCH_WINDOW", "no_search_window"),
    ("WX_ACCOUNT_CARD_NOT_FOUND", "card_not_found"),
    ("WX_VIDEO_CHANNEL", "video_channel"),
    ("WX_FOCUS_LOST", "focus"),
    ("WX_WINDOW_STATE", "window_state"),
    ("WX_SEARCH_NOT_SUBMITTED", "search_not_submitted"),
])
def test_classify_skill_error_maps_each_marker(mark, kind):
    assert wc.classify_skill_error(f"{mark} 原中文说明在后") == kind


def test_classify_skill_error_keeps_legacy_chinese_focus_match():
    assert wc.classify_skill_error("WechatSkillError: 微信窗口已失去焦点，停止输入关键词。") == "focus"


def test_classify_skill_error_returns_empty_without_marker():
    assert wc.classify_skill_error("RuntimeError: 一个没有任何标记的错误") == ""
    assert wc.classify_skill_error(None) == ""
    assert wc.classify_skill_error("") == ""


def test_classify_skill_error_prefers_ascii_marker_over_chinese_focus_text():
    """托盘类错误的中文里可能也含「找不到可操作的微信主窗口」：以 ASCII 标记为准。"""
    text = "WX_NO_SEARCH_WINDOW 找不到可操作的微信主窗口"
    assert wc._is_focus_error(text) is True
    assert wc.classify_skill_error(text) == "no_search_window"


# ---- 日期 ----------------------------------------------------------------


@pytest.mark.parametrize("token,days", [
    ("今天", 0), ("昨天", 1), ("前天", 2), ("3天前", 3),
    ("5小时前", 0),             # now=10:00：5 小时前是今天 05:00
    ("12小时前", 1), ("15小时前", 1),   # now=10:00：12 小时前已是昨天 22:00
    ("30分钟前", 0), ("1周前", 7), ("2周前", 14), ("2个月前", 60),
])
def test_parse_list_date_relative_tokens(token, days):
    assert wc.parse_list_date(token, NOW_TS) == _days_ago(days)


@pytest.mark.parametrize("char", list("一二三四五六") + ["日", "天"])
def test_parse_list_date_weekday_is_the_most_recent_past_one(char):
    index = 6 if char in "日天" else "一二三四五六".index(char)
    expected = None
    for back in range(2, 9):  # 今天/昨天/前天另有 token，从 2 天前起找
        day = _NOW.date() - timedelta(days=back)
        if day.weekday() == index:
            expected = int(time.mktime(day.timetuple()))
    assert wc.parse_list_date(f"星期{char}", NOW_TS) == expected


@pytest.mark.parametrize("token,expected", [
    ("12月3日", (2026, 12, 3)), ("12月12日", (2026, 12, 12)),      # 不晚于今天：按今年
    ("12月13日", (2025, 12, 13)), ("12月25日", (2025, 12, 25)),    # 晚于今天：按去年
    ("1月1日", (2026, 1, 1)),
    ("2025年12月10日", (2025, 12, 10)),
    (" 12 月 3 日 ", (2026, 12, 3)),
])
def test_parse_list_date_absolute_tokens(token, expected):
    assert wc.parse_list_date(token, NOW_TS) == _epoch(*expected)


@pytest.mark.parametrize("token", ["", None, "abc", "13月40日", "2026年13月1日", "2月29日", "星期八"])
def test_parse_list_date_returns_none_when_unparseable(token):
    assert wc.parse_list_date(token, NOW_TS) is None


def test_stop_date_tokens_only_contains_dates_older_than_since():
    since_ts = _epoch(2026, 12, 5)
    tokens = wc.stop_date_tokens(since_ts, NOW_TS)

    # 范围内（含 since 当天）与最近几天的 token：绝不能进集合，否则会提前停滚
    for safe in ("今天", "昨天", "前天", "星期一", "星期六", "7天前", "1周前",
                 "12月5日", "12月10日", "12月12日"):
        assert safe not in tokens, safe
    # 早于 since 当天：进集合
    for old in ("8天前", "400天前", "2周前", "1个月前", "12月4日", "12月25日",
                "11月30日", "1月1日", "2025年1月1日", "2025年12月10日"):
        assert old in tokens, old
    # 去年 1 月 1 日之前的不生成（任务书口径）
    assert "2024年12月31日" not in tokens


def test_stop_date_tokens_never_reverse_parses_to_a_newer_date():
    """不带年份的 M月D日 必须回代校验：去年的 12 月 10 日早于 since，但这个 token 今天读到
    代表 2026-12-10（比 since 新）——放进去就会停在范围内的分组头上。"""
    tokens = wc.stop_date_tokens(_epoch(2026, 11, 1), NOW_TS)
    for token in tokens:
        stamp = wc.parse_list_date(token, NOW_TS)
        assert stamp is not None and stamp < _epoch(2026, 11, 1), token
    assert len(tokens) < 3000


def test_stop_date_tokens_week_and_month_follow_the_same_older_than_since_rule():
    # 周前/个月前与「解析日期早于 since 当天」同源判定（没有按类别另设门槛）：
    # 1周前=12月5日、1个月前=11月12日，都早于 since=12月10日，所以都在集合里。
    near = wc.stop_date_tokens(_epoch(2026, 12, 10), NOW_TS)     # since = 2 天前（当天算范围内）
    assert "3天前" in near and "2天前" not in near and "1天前" not in near
    assert "1周前" in near and "1个月前" in near
    assert "2026年12月9日" in near and "12月9日" in near and "12月10日" not in near
    # since 恰好是 7 天前：1周前 = since 当天（范围内，不停）；2周前才早于 since
    edge = wc.stop_date_tokens(_epoch(2026, 12, 5), NOW_TS)
    assert "1周前" not in edge and "2周前" in edge


def test_stop_date_tokens_with_future_since_only_covers_days_before_today():
    future = wc.stop_date_tokens(_epoch(2026, 12, 20), NOW_TS)
    assert future                                        # since 在未来：早于今天的都算「早于 since」
    for token in future:
        stamp = wc.parse_list_date(token, NOW_TS)
        assert stamp is not None and stamp < _epoch(2026, 12, 12), token
    assert "今天" not in future and "昨天" not in future and "星期五" not in future


def test_parse_since_accepts_dates_and_recent_days():
    assert wc.parse_since("2026-11-20", NOW_TS) == _epoch(2026, 11, 20)
    assert wc.parse_since("2026/11/20", NOW_TS) == _epoch(2026, 11, 20)
    for text in ("7", "7d", " 7D ", "7天", "7日"):
        assert wc.parse_since(text, NOW_TS) == _days_ago(7), text


@pytest.mark.parametrize("text, expected", [
    ("1m", (2026, 11, 12)), ("2m", (2026, 10, 12)), ("3m", (2026, 9, 12)),
    ("1个月", (2026, 11, 12)), ("3个月", (2026, 9, 12)),
    ("1q", (2026, 9, 12)), ("一季度", (2026, 9, 12)), ("2季度", (2026, 6, 12)),
    ("6m", (2026, 6, 12)), ("半年", (2026, 6, 12)),
    ("1y", (2025, 12, 12)), ("1年", (2025, 12, 12)), ("一年", (2025, 12, 12)),
])
def test_parse_since_accepts_calendar_units(text, expected):
    assert wc.parse_since(text, NOW_TS) == _epoch(*expected)


def test_parse_since_calendar_month_clamps_to_month_end():
    march31 = _epoch(2026, 3, 31)
    assert wc.parse_since("1m", march31) == _epoch(2026, 2, 28)
    assert wc.parse_since("1y", _epoch(2024, 2, 29)) == _epoch(2023, 2, 28)


@pytest.mark.parametrize("bad", ["", None, "abc", "2026-13-01", "2026-11-20 10:00", "-3", "1.5"])
def test_parse_since_rejects_unparseable_text(bad):
    assert wc.parse_since(bad, NOW_TS) is None


def test_parse_until_defaults_to_today_and_only_accepts_dates():
    assert wc.parse_until("", NOW_TS) == _epoch(2026, 12, 12)
    assert wc.parse_until("2026-12-01", NOW_TS) == _epoch(2026, 12, 1)
    assert wc.parse_until("7", NOW_TS) is None      # 「N 天」只对 --since 有意义


def test_carry_forward_dates_inherits_from_nearest_header_above():
    items = [_merged(T[0], ""), _merged(T[1], "", pinned=True), _merged(T[2], "12月3日"),
             _merged(T[3], ""), _merged(T[4], "12月1日"), _merged(T[5], ""), _merged(T[6], "")]
    out = wc.carry_forward_dates(items)
    # 首个日期头之前（置顶区）仍为空；其后为空的继承上方最近的日期头
    assert [row["date"] for row in out] == ["", "", "12月3日", "12月3日", "12月1日", "12月1日", "12月1日"]
    assert [row["date"] for row in items] == ["", "", "12月3日", "", "12月1日", "", ""]  # 入参未被改
    assert wc.carry_forward_dates([]) == []


# ---- 清单合并 ------------------------------------------------------------


def test_merge_screens_aligns_overlapping_screens_in_document_order():
    health = wc._new_health()
    screens = [
        _screen(0, _row(T[0]), _row(T[1]), _row(T[2]), _row(T[3]), _row(T[4])),
        _screen(1, _row(T[2], "今天"), _row(T[3], "今天"), _row(T[4], "今天"), _row(T[5], "今天")),
        _screen(2, _row(T[4], "昨天"), _row(T[5], "昨天"), _row(T[6], "昨天")),
    ]
    merged = wc.merge_screens(screens, "测试号", health)
    assert _texts(merged) == T[:7]
    assert health["gap_risk"] == []


def test_merge_screens_accepts_uia_tail_screens_with_sequential_y():
    """UIA 逐屏返回「上一屏尾 2 条 + 新增」，y 是顺序号（新卡加载时屏幕坐标会跳变）。"""
    health = wc._new_health()
    titles = [f"第{number}篇公众号文章标题" for number in range(1, 21)]
    screens = [
        _screen(0, *[_row(titles[i]) for i in range(10)]),
        _screen(1, *[_row(titles[i]) for i in range(8, 10)]),   # 没有新卡：只有尾 2 条
        _screen(8, *[_row(titles[i]) for i in range(8, 20)]),   # 新卡加载：尾 2 条 + 10 条新
    ]
    merged = wc.merge_screens(screens, "测试号", health)
    assert _texts(merged) == titles
    assert health["gap_risk"] == []


def test_merge_screens_fills_empty_date_and_flags_from_later_screen():
    screens = [
        _screen(0, _row(T[0]), _row(T[1]), _row(T[2])),
        _screen(1, _row(T[0], "12月3日"), _row(T[1], "12月3日", paid=True), _row(T[2], "12月3日"), _row(T[3], "12月3日")),
    ]
    merged = wc.merge_screens(screens, "测试号")
    assert [row["date"] for row in merged] == ["12月3日"] * 4
    assert merged[1]["paid"] is True          # 付费/置顶标记任一屏命中即算（宁可多跳）
    assert merged[0]["paid"] is False


def test_merge_screens_appends_and_flags_gap_risk_when_no_overlap():
    health = wc._new_health()
    screens = [_screen(0, _row(T[0]), _row(T[1]), _row(T[2])), _screen(3, _row(T[7]), _row(T[8]))]
    merged = wc.merge_screens(screens, "测试号", health)
    assert _texts(merged) == [T[0], T[1], T[2], T[7], T[8]]
    assert health["gap_risk"] == ["测试号#屏3"]


def test_merge_screens_keeps_same_title_cards_within_one_screen():
    same = "重名系列文章的同一个标题"
    screens = [_screen(0, _row(same), _row(same), _row(T[2]))]
    merged = wc.merge_screens(screens, "测试号")
    assert _texts(merged) == [same, same, T[2]]     # 同屏同名是两张不同的卡，不能丢
    # 跨屏重叠处才去重
    screens.append(_screen(1, _row(same), _row(same), _row(T[2]), _row(T[3])))
    merged = wc.merge_screens(screens, "测试号", wc._new_health())
    assert _texts(merged) == [same, same, T[2], T[3]]


def test_merge_screens_drops_noise_rows_and_sorts_by_y():
    screen = {"index": 0, "image_posts": 2, "items": [
        {"text": T[1], "y": 400, "date": "今天"},
        {"text": "3天前", "y": 300},
        {"text": "阅读 1万+", "y": 350},
        {"text": "测试号", "y": 260},            # 账号名本身不是文章
        {"text": "短标题", "y": 240},
        {"text": T[0], "y": 200, "date": "今天"},
        "not-a-dict",
    ]}
    merged = wc.merge_screens([screen, "not-a-screen"], "测试号")
    assert _texts(merged) == [T[0], T[1]]


def test_merge_screens_aligns_ocr_spaced_and_compact_titles():
    spaced = "何 立 峰 ： 健 全 用 好 资 本 市 场 稳 市 机 制"
    health = wc._new_health()
    screens = [
        _screen(0, _row(spaced), _row(T[1])),
        _screen(1, _row("何立峰：健全用好资本市场稳市机制"), _row(T[1]), _row(T[2])),
    ]
    merged = wc.merge_screens(screens, "测试号", health)
    assert _texts(merged) == [spaced, T[1], T[2]]   # 保留先读到的那份文本
    assert health["gap_risk"] == []


def test_merge_screens_needs_two_consecutive_hits_to_confirm_overlap():
    health = wc._new_health()
    # 本屏只有上一屏已有的一条：没有新条目，不追加也不算 gap
    merged = wc.merge_screens([_screen(0, _row(T[0]), _row(T[1])), _screen(1, _row(T[1]))], "测试号", health)
    assert _texts(merged) == [T[0], T[1]] and health["gap_risk"] == []
    # 本屏只有一条新的：无法确认对齐 → 追加并如实标记
    health = wc._new_health()
    merged = wc.merge_screens([_screen(0, _row(T[0]), _row(T[1])), _screen(1, _row(T[8]))], "测试号", health)
    assert _texts(merged) == [T[0], T[1], T[8]] and health["gap_risk"] == ["测试号#屏1"]


def test_merge_screens_does_not_append_repeats_when_scroll_did_not_move():
    """滚轮没生效时相邻两屏内容相同：靠对齐去重，不能把清单翻倍。"""
    health = wc._new_health()
    screens = [_screen(0, _row(T[0]), _row(T[1]), _row(T[2])), _screen(1, _row(T[0]), _row(T[1]), _row(T[2]))]
    merged = wc.merge_screens(screens, "测试号", health)
    assert _texts(merged) == T[:3] and health["gap_risk"] == []


# ---- 计划 ----------------------------------------------------------------


def test_build_plan_first_run_takes_top_n_and_skips_paid():
    titles = [f"首跑的第{i}篇公众号文章标题" for i in range(25)]
    items = [_merged(text, "今天") for text in titles]
    items[2]["paid"] = True
    rows, info = wc.build_plan(items, first_run_limit=20)
    assert info["mode"] == "first_run"
    assert _texts(rows) == [text for text in titles if text != titles[2]][:20]   # 付费跳过后仍凑满 20
    assert info["count"] == 20 and info["paid_skip"] == 1
    assert not any(row["paid"] for row in rows) and all(row["fetch"] for row in rows)
    assert "fetch" not in items[0]                      # build_plan 不改入参


def test_build_plan_incremental_stops_at_seen_boundary_and_honors_pinned():
    seen = {wc._norm_title(OLD)}
    rows, info = wc.build_plan([_merged(NEW1), _merged(NEW2), _merged(OLD), _merged("更早的完全不该处理的文章标题")], seen=seen)
    assert info["mode"] == "incremental" and _texts(rows) == [NEW1, NEW2]
    assert info["boundary"] is True and info["pinned_boundary"] is False

    # 首条已见且置顶：跳过不算边界，继续往下找新文
    other_old = "另一篇早已见过的旧文章标题"
    rows, info = wc.build_plan([_merged(OLD, pinned=True), _merged(NEW1), _merged(other_old)],
                               seen=seen | {wc._norm_title(other_old)})
    assert _texts(rows) == [NEW1] and info["pinned_boundary"] is True and info["boundary"] is True

    # 置顶但不是首条：仍按边界处理（沿用 _pick_candidates 语义）
    rows, info = wc.build_plan([_merged(NEW1), _merged(OLD, pinned=True), _merged(NEW2)], seen=seen)
    assert _texts(rows) == [NEW1] and info["boundary"] is True


def test_build_plan_incremental_skips_paid_candidates():
    paid = "需要付费才能阅读全文的文章标题"
    rows, info = wc.build_plan([_merged(paid, paid=True), _merged(NEW1), _merged(OLD)],
                               seen={wc._norm_title(OLD)})
    assert _texts(rows) == [NEW1] and info["paid_skip"] == 1


def test_build_plan_backfill_takes_undated_top_as_newest():
    """2026-12-11 哥飞实测：顶部 4 条无日期（相对日期头 OCR 读不到），第 5 条起才是「12月3日」。

    按「无日期不算」会把最新的几篇漏掉；顶部无日期的只会比下面第一条有日期的更新，
    所以除置顶旧文外都纳入，精确日期留给抓到正文后的终筛。
    """
    since_ts, until_ts = _epoch(2026, 11, 20), _epoch(2026, 12, 12)
    items = [
        _merged("顶部第一条没有日期的新文章"),
        _merged("顶部第二条没有日期的新文章"),
        _merged("顶部没有日期的置顶旧文标题", pinned=True),
        _merged("十二月三日发布的文章标题", "12月3日"),
        _merged("十一月二十日发布的文章标题", "11月20日"),
        _merged("十一月十九日发布的文章标题", "11月19日"),
    ]
    rows, info = wc.build_plan(items, since_ts=since_ts, until_ts=until_ts, now=NOW_TS)
    assert _texts(rows) == _texts(items[:2] + items[3:5])
    assert info["undated_top"] == 2 and info["undated_skip"] == 1
    assert info["dates_missing"] is False and info["count"] == 4

    # 第一条有日期的已晚于 until：顶部无日期的只会更晚，不用开（推断确定，不留给终筛）
    rows, info = wc.build_plan(items, since_ts=since_ts, until_ts=_epoch(2026, 11, 30), now=NOW_TS)
    assert _texts(rows) == ["十一月二十日发布的文章标题"]
    assert info["undated_top"] == 0 and info["undated_skip"] == 3

    # 全部没有日期：无法判断范围，只取顶部 first_run_limit 条并标记，由调用方告警
    bare = [_merged(f"第{i}篇没有日期的文章标题") for i in range(25)]
    rows, info = wc.build_plan(bare, since_ts=since_ts, until_ts=until_ts, now=NOW_TS, first_run_limit=20)
    assert len(rows) == 20 and info["dates_missing"] is True
    assert info["undated_top"] == 20 and info["undated_skip"] == 5


def test_build_plan_backfill_range_and_undated_rules():
    since_ts, until_ts = _epoch(2026, 11, 20), _epoch(2026, 12, 12)
    items = [
        _merged("顶部没有日期的置顶旧文标题", "", pinned=True),   # 首个日期头之前：不算
        _merged("十二月十日发布的文章标题", "12月10日"),
        _merged("日期头滚出视口的文章标题", ""),                   # 夹在范围内条目之间：算
        _merged("十二月一日发布的文章标题", "12月1日"),
        _merged("十一月二十日发布的文章标题", "11月20日"),         # since 当天：算
        _merged("十一月十九日发布的文章标题", "11月19日"),         # 早于 since：不算
        _merged("尾部没有日期的文章标题", ""),                     # 后面没有范围内条目：不算
    ]
    rows, info = wc.build_plan(items, since_ts=since_ts, until_ts=until_ts, now=NOW_TS)
    assert info["mode"] == "backfill"
    assert _texts(rows) == _texts(items[1:5])
    assert info["count"] == 4 and info["undated_skip"] == 2 and all(row["fetch"] for row in rows)

    # until 截断：12 月的条目出范围
    rows, info = wc.build_plan(items, since_ts=since_ts, until_ts=_epoch(2026, 11, 30), now=NOW_TS)
    assert _texts(rows) == ["十一月二十日发布的文章标题"]

    # 范围内的付费条目：列出来（fetch=False）但不取
    items[3]["paid"] = True
    rows, info = wc.build_plan(items, since_ts=since_ts, until_ts=until_ts, now=NOW_TS)
    assert _texts(rows) == _texts(items[1:5])
    assert info["paid_in_range"] == 1 and info["count"] == 3 and rows[2]["fetch"] is False

    # 只给 since（上界敞开）：12月1日 早于 since=12月5日，出范围。
    # 紧跟在范围内条目后面、自己没日期的那条：字面规则要求「夹在两个范围内条目之间」，这里不算——
    # 真实流程里 carry_forward_dates 先跑，它会继承上方的 12月10日，所以接龙后是在范围内的。
    rows, info = wc.build_plan(items, since_ts=_epoch(2026, 12, 5), now=NOW_TS)
    assert _texts(rows) == ["十二月十日发布的文章标题"]
    rows, info = wc.build_plan(wc.carry_forward_dates(items), since_ts=_epoch(2026, 12, 5), now=NOW_TS)
    assert _texts(rows) == ["十二月十日发布的文章标题", "日期头滚出视口的文章标题"]


# ---------------------------------------------------------------------------
# 2026-12-12 collect 新流程：状态机
# ---------------------------------------------------------------------------
class CollectFakeRunner:
    """collect 新流程的假 runner：只记录调用，不碰微信。

    open_payloads 按调用顺序弹出作为批量返回；用完后走默认「全部成功」。
    failing：标题 → result 里的 error 文案（单篇失败）。
    """

    def __init__(self, screens, *, profile_name="测试号", identity="ok", stopped_because="empty",
                 collect_error=None, search_error=None, ensure_error=None):
        self.screens = screens
        self.profile_name = profile_name
        self.identity = identity
        self.stopped_because = stopped_because
        self.collect_error = collect_error
        self.search_error = search_error
        self.ensure_error = ensure_error
        self.open_error = None
        self.open_payloads = []
        self.failing = {}
        self.collect_extra = {}     # 并进 collect 返回值的附加字段（_error / ok=false 等）
        self.screens_by_name = {}   # 按账号名给不同的清单（多号用例）；没给的用 self.screens
        self.calls = []
        self.searches = []
        self.collect_kwargs = None
        self.open_calls = []
        self.restored = 0

    def available(self):
        self.calls.append("available")

    def preflight(self):
        self.calls.append("preflight")
        return {"ok": True}

    def ensure_search(self):
        self.calls.append("ensure_search")
        if self.ensure_error is not None:
            raise self.ensure_error
        return {"ok": True}

    def prepare(self):
        self.calls.append("prepare")

    def untop(self):
        self.calls.append("untop")

    def search_account(self, name):
        self.calls.append("search")
        self.searches.append(name)
        if self.search_error is not None:
            raise self.search_error
        return {"ok": True}

    def collect(self, name, *, max_screens, max_items, stop_date_tokens=(), uia_probe_out=""):
        self.calls.append("collect")
        self.collect_kwargs = {"name": name, "max_screens": max_screens, "max_items": max_items,
                               "stop_date_tokens": list(stop_date_tokens),
                               "uia_probe_out": uia_probe_out}
        if self.collect_error is not None:
            raise self.collect_error
        payload = {"ok": True, "mode": "collect", "account": name, "profile_name": self.profile_name,
                   "identity": self.identity, "stopped_because": self.stopped_because,
                   "screens": self.screens_by_name.get(name, self.screens),
                   "item_total": sum(len(s.get("items") or []) for s in self.screens),
                   "elapsed_ms": 0, "timings": {}}
        payload.update(self.collect_extra)
        return payload

    def open_articles(self, titles, page=0, *, profile_title="", allow_scroll_down=False,
                      no_top=False, max_scroll_down=12):
        self.calls.append("open_articles")
        self.open_calls.append({"titles": list(titles), "page": page, "profile_title": profile_title,
                                "allow_scroll_down": allow_scroll_down, "no_top": no_top,
                                "max_scroll_down": max_scroll_down})
        if self.open_error is not None:
            raise self.open_error
        if self.open_payloads:
            return self.open_payloads.pop(0)
        results = []
        for index, title in enumerate(titles):
            error = self.failing.get(title, "")
            results.append({"index": index, "title": title, "url": "" if error else _url(title),
                            "closed": not error, "homepage": not error, "error": error,
                            "open_ms": 100, "copy_ms": 50, "close_ms": 50})
        return {"ok": True, "results": results, "fatal": ""}

    def restore_search_tab(self):
        self.calls.append("restore")
        self.restored += 1
        return {"ok": True}

    def open_account(self, name):  # 旧流程分派用：空主页
        return {"ok": True, "items": []}


def _seen_of(state, name="测试号"):
    return set(state["sources"][wc._source_key(_entry(name))].get("seen") or [])


def test_collect_first_run_takes_top_n_and_sets_baseline():
    titles = [f"首跑的第{i:02d}篇公众号文章标题" for i in range(25)]
    runner = CollectFakeRunner([_screen(0, *[_row(t, "今天") for t in titles[:15]]),
                                _screen(1, *[_row(t, "今天") for t in titles[10:]])])
    state = {"sources": {}}
    items, health = wc.discover_wechat_client(state, [_entry()], runner=runner)

    assert _texts(items) == titles[:20]
    assert len(runner.open_calls) == 1
    call = runner.open_calls[0]
    assert call["titles"] == titles[:20] and call["page"] == 0
    assert call["no_top"] is False and call["allow_scroll_down"] is True
    assert call["profile_title"] == "测试号"            # collect 返回的 profile_name 透传给批量
    assert call["max_scroll_down"] == wc.WECHAT_CLIENT_MAX_SCROLL_DOWN
    assert health["flow"] == "collect" and health["new"] == 20 and health["ok"] == 1
    assert health["baseline"] == ["测试号"] and health["first_run"] == 20
    assert health["screens"] == 2 and health["merged"] == 25
    assert health["timings"]["batch_open"] > 0 and health["calls"] == 8
    assert runner.restored == 1 and runner.calls[-1] == "untop"
    assert _seen_of(state) == {wc._norm_title(t) for t in titles[:20]}
    assert state["sources"][wc._source_key(_entry())]["baseline"] == [wc._norm_title(t) for t in titles[:20]]
    assert all(item["mp_aliases"] == [] and item["list_date"] == "今天" for item in items)


def test_collect_incremental_opens_only_titles_before_seen_boundary():
    runner = CollectFakeRunner([_screen(0, _row(NEW1), _row(NEW2), _row(OLD), _row(T[3]))])
    state = {"sources": {wc._source_key(_entry()): {"seen": [wc._norm_title(OLD)], "baseline": []}}}
    items, health = wc.discover_wechat_client(state, [_entry()], runner=runner)

    assert _texts(items) == [NEW1, NEW2]
    assert runner.open_calls[0]["titles"] == [NEW1, NEW2]
    assert _seen_of(state) == {wc._norm_title(NEW1), wc._norm_title(NEW2), wc._norm_title(OLD)}
    assert state["sources"][wc._source_key(_entry())]["baseline"] == []   # 增量不写首跑基线
    assert health["new"] == 2 and state["sources"][wc._source_key(_entry())]["last_check"] > 0


def test_collect_items_carry_subscription_aliases():
    entry = _entry("中金点睛")
    entry["aliases"] = ["中金研究", "中金公司"]
    runner = CollectFakeRunner([_screen(0, _row(T[0], "12月3日"))], profile_name="中金点睛")
    items, _health = wc.discover_wechat_client({"sources": {}}, [entry], runner=runner)
    assert items[0]["mp_name"] == "中金点睛"
    assert items[0]["mp_aliases"] == ["中金研究", "中金公司"] and items[0]["list_date"] == "12月3日"


def test_collect_identity_mismatch_skips_account_without_state_change():
    runner = CollectFakeRunner([_screen(0, _row(T[0]), _row(T[1]))],
                               collect_error=wc.wx.WechatSkillError("WX_IDENTITY_MISMATCH 进了别的号：哈哈哥飞"))
    state = {"sources": {wc._source_key(_entry()):
                         {"seen": [wc._norm_title(OLD)], "baseline": [], "last_check": 1}}}
    before = copy.deepcopy(state)
    items, health = wc.discover_wechat_client(state, [_entry()], runner=runner)

    assert items == []
    assert state == before                               # 不改任何 state
    assert health["skipped"] == ["测试号"] and health["ok"] == 0
    assert ("测试号", "identity") in _kinds(health)
    assert runner.open_calls == []                       # 不打开任何文章
    assert runner.calls.count("collect") == 1            # 不重试
    assert runner.restored == 1                          # finally 仍恢复搜一搜标签


@pytest.mark.parametrize("marker,kind", [("WX_VIDEO_CHANNEL", "video_channel"),
                                         ("WX_ACCOUNT_CARD_NOT_FOUND", "card_not_found")])
def test_collect_wrong_page_markers_skip_account_without_retry(marker, kind):
    runner = CollectFakeRunner([_screen(0, _row(T[0]))], collect_error=RuntimeError(f"{marker} 原中文说明"))
    state = {"sources": {}}
    before = copy.deepcopy(state)
    items, health = wc.discover_wechat_client(state, [_entry()], runner=runner)

    assert items == [] and state == before
    assert ("测试号", kind) in _kinds(health) and health["skipped"] == ["测试号"]
    assert runner.calls.count("search") == 1 and runner.calls.count("collect") == 1
    assert "prepare" not in runner.calls


def test_collect_unverified_identity_records_warning_but_proceeds():
    runner = CollectFakeRunner([_screen(0, _row(T[0]))], identity="unverified", profile_name="哥飞")
    items, health = wc.discover_wechat_client({"sources": {}}, [_entry()], runner=runner)
    assert _texts(items) == [T[0]]
    assert ("测试号", "identity") in _kinds(health, "warnings")
    assert any("哥飞" in msg for _name, _kind, msg in health["warnings"])


def test_collect_matches_results_by_index_not_by_title():
    runner = CollectFakeRunner([_screen(0, _row(T[0]), _row(T[1]), _row(T[2]))])
    runner.open_payloads.append({"ok": True, "fatal": "", "results": [
        {"index": 2, "title": "回显标题与输入完全不同丙", "url": _url(T[2]), "closed": True, "homepage": True},
        {"index": 0, "title": "回显标题与输入完全不同甲", "url": _url(T[0]), "closed": True, "homepage": True},
    ]})
    state = {"sources": {}}
    items, health = wc.discover_wechat_client(state, [_entry()], runner=runner)

    # 按 index 对回：条目标题用的是清单上的标题；index 1 没结果 = 未执行 → 再试一块
    assert [(item["title"], item["url"]) for item in items] == [(T[0], _url(T[0])), (T[2], _url(T[2])), (T[1], _url(T[1]))]
    assert runner.open_calls[1]["titles"] == [T[1]] and runner.open_calls[1]["no_top"] is False
    assert _kinds(health) == set()                       # 未执行不算失败
    assert _seen_of(state) == {wc._norm_title(t) for t in T[:3]}


def test_collect_falls_back_to_title_matching_for_old_skill_without_index():
    runner = CollectFakeRunner([_screen(0, _row(T[0]), _row(T[1]))])
    runner.open_payloads.append({"ok": True, "fatal": "", "results": [
        {"title": T[1], "url": _url(T[1]), "closed": True, "homepage": True},
        {"title": T[0], "url": _url(T[0]), "closed": True, "homepage": True},
    ]})
    items, health = wc.discover_wechat_client({"sources": {}}, [_entry()], runner=runner)
    assert _texts(items) == [T[0], T[1]]
    assert len(runner.open_calls) == 1 and _kinds(health) == set()


def test_collect_retries_unexecuted_articles_once_without_counting_failures():
    runner = CollectFakeRunner([_screen(0, _row(T[0]), _row(T[1]), _row(T[2]))])
    runner.open_payloads.append({"ok": False, "fatal": "连续 2 篇失败：主页未找到标题",
                                 "results": [_ok_result(0, T[0])]})
    state = {"sources": {}}
    items, health = wc.discover_wechat_client(state, [_entry()], runner=runner)

    assert _texts(items) == T[:3]
    assert runner.open_calls[1]["titles"] == [T[1], T[2]]   # 只补未执行的两篇
    assert runner.open_calls[1]["no_top"] is False         # 重试块回顶部重新定位
    assert health["errors"] == [] and health["skipped"] == []
    assert _seen_of(state) == {wc._norm_title(t) for t in T[:3]}


def test_collect_stops_account_when_articles_stay_unexecuted_after_one_retry():
    runner = CollectFakeRunner([_screen(0, _row(T[0]), _row(T[1]), _row(T[2]))])
    runner.open_payloads = [
        {"ok": False, "fatal": "公众号主页窗口不在前台", "results": [_ok_result(0, T[0])]},
        {"ok": False, "fatal": "公众号主页窗口不在前台", "results": [_ok_result(0, T[1])]},
    ]
    state = {"sources": {}}
    items, health = wc.discover_wechat_client(state, [_entry()], runner=runner)

    assert _texts(items) == [T[0], T[1]]                  # 重试前已成功的照常算
    assert len(runner.open_calls) == 2                    # 只再试一块
    assert health["skipped"] == ["测试号"]
    assert any("1 篇未执行" in msg for _n, _k, msg in health["errors"])
    assert wc._norm_title(T[2]) not in _seen_of(state)    # 未执行的不 mark_seen


def test_collect_window_state_fatal_stops_account_immediately():
    runner = CollectFakeRunner([_screen(0, _row(T[0]), _row(T[1]), _row(T[2]))])
    runner.open_payloads.append({"ok": False, "fatal": "WX_WINDOW_STATE 关闭文章后未回到公众号主页",
                                 "results": [_ok_result(0, T[0])]})
    state = {"sources": {}}
    items, health = wc.discover_wechat_client(state, [_entry()], runner=runner)

    assert _texts(items) == [T[0]]
    assert ("测试号", "window_state") in _kinds(health)
    assert len(runner.open_calls) == 1                    # 不再重试一块
    assert health["skipped"] == ["测试号"] and wc._norm_title(T[1]) not in _seen_of(state)


def test_collect_window_state_in_single_result_error_stops_account():
    runner = CollectFakeRunner([_screen(0, _row(T[0]), _row(T[1]), _row(T[2]))])
    runner.failing[T[0]] = "WX_WINDOW_STATE 关闭文章后未回到公众号主页"
    items, health = wc.discover_wechat_client({"sources": {}}, [_entry()], runner=runner)
    assert items == [] and ("测试号", "window_state") in _kinds(health)
    assert len(runner.open_calls) == 1


def test_collect_identity_marker_mid_batch_discards_whole_account():
    runner = CollectFakeRunner([_screen(0, _row(T[0]), _row(T[1]))])
    runner.open_payloads.append({"ok": False, "fatal": "", "results": [
        _ok_result(0, T[0]),
        {"index": 1, "error": "WX_IDENTITY_MISMATCH 当前主页不是请求的公众号"},
    ]})
    state = {"sources": {}}
    before = copy.deepcopy(state)
    items, health = wc.discover_wechat_client(state, [_entry()], runner=runner)
    assert items == [] and state == before
    assert ("测试号", "identity") in _kinds(health) and health["skipped"] == ["测试号"]


@pytest.mark.parametrize("where", ["search", "collect"])
def test_collect_no_search_window_stops_whole_round(where):
    error = RuntimeError("WX_NO_SEARCH_WINDOW 搜一搜窗口没有出现")
    kwargs = {f"{where}_error": error}
    runner = CollectFakeRunner([_screen(0, _row(T[0]))], **kwargs)
    state = {"sources": {}}
    items, health = wc.discover_wechat_client(state, [_entry("甲号"), _entry("乙号")], runner=runner)

    assert items == []
    assert runner.searches == ["甲号"]                    # 后续账号不再 search
    assert health["skipped"] == ["甲号", "乙号"]
    kinds = _kinds(health)
    assert ("甲号", "no_search_window") in kinds and ("乙号", "no_search_window") in kinds
    assert any(wc.NO_SEARCH_WINDOW_HINT in msg for _n, _k, msg in health["errors"])
    assert "prepare" not in runner.calls                 # 不再 ensure/prepare/重试
    assert runner.calls.count("ensure_search") == 1 and runner.calls.count("collect") <= 1
    assert state == {"sources": {}}
    assert runner.calls[-1] == "untop"                  # 收尾仍清置顶


def test_collect_no_search_window_in_preamble_stops_before_any_search():
    runner = CollectFakeRunner([_screen(0, _row(T[0]))],
                               ensure_error=RuntimeError("WX_NO_SEARCH_WINDOW 主窗口没有打开"))
    items, health = wc.discover_wechat_client({"sources": {}}, [_entry("甲号"), _entry("乙号")], runner=runner)

    assert items == [] and runner.searches == []
    assert health["skipped"] == ["甲号", "乙号"]
    assert "prepare" not in runner.calls
    assert any(wc.NO_SEARCH_WINDOW_HINT in msg for _n, _k, msg in health["errors"])


def test_collect_preamble_reuses_search_window_then_preps_on_plain_failure():
    """普通失败（非托盘类）沿用旧流程顺序：先复用，失败才清理遗留窗口再试一次。"""
    runner = CollectFakeRunner([_screen(0, _row(T[0]))], ensure_error=RuntimeError("existing_search 没找到"))
    items, health = wc.discover_wechat_client({"sources": {}}, [_entry()], runner=runner)

    assert _texts(items) == [T[0]]
    assert runner.calls.count("ensure_search") == 2      # 首次复用 + prepare 之后再试一次；两次都失败只告警
    assert runner.calls.count("prepare") == 1
    assert any(kind == "ensure_search" for _n, kind, _m in health["warnings"])


def test_collect_focus_error_is_retried_with_ensure_search():
    runner = CollectFakeRunner([_screen(0, _row(T[0]))])
    attempts = []

    def flaky_search(name):
        attempts.append(name)
        runner.calls.append("search")
        runner.searches.append(name)
        if len(attempts) == 1:
            raise RuntimeError("WX_FOCUS_LOST 微信窗口已失去焦点")   # 第一次失焦，第二次成功
        return {"ok": True}

    runner.search_account = flaky_search
    items, health = wc.discover_wechat_client({"sources": {}}, [_entry()], runner=runner)
    assert _texts(items) == [T[0]]
    assert len(attempts) == 2                            # 有界重试：ensure_search 后再来一次
    assert runner.calls.count("ensure_search") == 2 and _kinds(health) == set()


def test_collect_count_only_lists_plan_without_opening_or_touching_state():
    key = wc._source_key(_entry())
    state = {"sources": {key: {"seen": [wc._norm_title(OLD)], "baseline": [], "last_check": 7}}}
    before = copy.deepcopy(state)
    runner = CollectFakeRunner([_screen(0, _row(NEW1), _row(OLD), _row(T[3]))])
    items, health = wc.discover_wechat_client(state, [_entry()], runner=runner, count_only=True)

    assert items == [] and state == before
    assert runner.open_calls == []
    assert health["count_only"] is True and health["ok"] == 1 and health["new"] == 0
    plan = health["plans"][0]
    assert plan["account"] == "测试号" and plan["mode"] == "incremental"
    assert _texts(plan["rows"]) == [NEW1] and plan["to_fetch"] == 1 and plan["boundary"] is True
    assert "纯计数" in wc.format_health(health)


def test_collect_three_article_failures_in_a_row_do_not_abort(monkeypatch):
    monkeypatch.setattr(wc, "WECHAT_CLIENT_MAX_ARTICLE_FAILS", 4)
    titles = [f"连败检验的第{i}篇公众号文章标题" for i in range(6)]
    runner = CollectFakeRunner([_screen(0, *[_row(t) for t in titles])])
    for title in titles[:3]:
        runner.failing[title] = "主页未找到标题"
    state = {"sources": {}}
    items, health = wc.discover_wechat_client(state, [_entry()], runner=runner)

    assert _texts(items) == titles[3:]                    # 3 连败后仍继续，不连坐整号
    assert health["skipped"] == []
    assert sum(1 for _n, kind, _m in health["errors"] if kind == "article") == 3
    seen = _seen_of(state)
    assert all(wc._norm_title(t) not in seen for t in titles[:3])   # 失败不 mark_seen，下次重试
    assert all(wc._norm_title(t) in seen for t in titles[3:])


def test_collect_four_consecutive_article_failures_abort_account(monkeypatch):
    monkeypatch.setattr(wc, "WECHAT_CLIENT_MAX_ARTICLE_FAILS", 4)
    titles = [f"熔断检验的第{i}篇公众号文章标题" for i in range(5)]
    runner = CollectFakeRunner([_screen(0, *[_row(t) for t in titles])])
    for title in titles[:4]:
        runner.failing[title] = "主页未找到标题"
    state = {"sources": {}}
    items, health = wc.discover_wechat_client(state, [_entry()], runner=runner)

    assert items == [] and health["skipped"] == ["测试号"]      # 第 4 连败即停号，第 5 篇不再打开
    assert sum(1 for _n, kind, _m in health["errors"] if kind == "article") == 4
    assert any("连续 4 篇取链接失败" in msg for _n, _k, msg in health["errors"])
    assert state["sources"] == {}                              # 失败的都不 mark_seen，也不写 last_check


def test_collect_close_failure_result_stops_account_immediately():
    runner = CollectFakeRunner([_screen(0, _row(T[0]), _row(T[1]), _row(T[2]))])
    runner.failing[T[0]] = "文章关闭失败"
    state = {"sources": {}}
    items, health = wc.discover_wechat_client(state, [_entry()], runner=runner)
    assert items == [] and health["skipped"] == ["测试号"]
    assert len(runner.open_calls) == 1 and state["sources"] == {}


def test_collect_chunks_batches_and_passes_no_top_from_second_chunk(monkeypatch):
    monkeypatch.setattr(wc, "WECHAT_CLIENT_BATCH_CHUNK", 2)
    titles = [f"分块检验的第{i}篇公众号文章标题" for i in range(5)]
    runner = CollectFakeRunner([_screen(0, *[_row(t) for t in titles])])
    items, _health = wc.discover_wechat_client({"sources": {}}, [_entry()], runner=runner)

    assert [call["titles"] for call in runner.open_calls] == [titles[0:2], titles[2:4], titles[4:5]]
    assert [call["no_top"] for call in runner.open_calls] == [False, True, True]
    assert all(call["allow_scroll_down"] is True and call["page"] == 0 for call in runner.open_calls)
    assert all(call["profile_title"] == "测试号" for call in runner.open_calls)
    assert _texts(items) == titles


def test_collect_passes_screen_caps_and_no_stop_tokens_in_incremental_mode(monkeypatch):
    monkeypatch.setattr(wc, "WECHAT_CLIENT_COLLECT_SCREENS", 9)
    monkeypatch.setattr(wc, "WECHAT_CLIENT_UIA_PROBE", True)
    monkeypatch.setenv("LOCALAPPDATA", r"C:\Users\tester\AppData\Local")
    runner = CollectFakeRunner([_screen(0, _row(T[0]))])
    _items, health = wc.discover_wechat_client({"sources": {}}, [_entry()], runner=runner)

    kwargs = runner.collect_kwargs
    assert kwargs["max_screens"] == 9 and kwargs["max_items"] == wc.WECHAT_CLIENT_COLLECT_MAX_ITEMS
    assert kwargs["stop_date_tokens"] == []                 # 增量不按日期停滚
    assert kwargs["uia_probe_out"] == os.path.join(
        r"C:\Users\tester\AppData\Local", "wechat-content", "logs", "uia_probe_测试号.txt")
    assert "UIA探针 开" in wc.format_health(health)          # 开关状态在健康度里自报


def test_collect_uia_probe_is_off_by_default():
    runner = CollectFakeRunner([_screen(0, _row(T[0]))])
    wc.discover_wechat_client({"sources": {}}, [_entry()], runner=runner)
    assert runner.collect_kwargs["uia_probe_out"] == ""


def test_collect_same_url_from_two_titles_is_queued_once():
    runner = CollectFakeRunner([_screen(0, _row(T[0]), _row(T[1]))])
    runner.open_payloads.append({"ok": True, "fatal": "", "results": [
        {"index": 0, "url": _url(T[0]), "closed": True, "homepage": True},
        {"index": 1, "url": _url(T[0]), "closed": True, "homepage": True},
    ]})
    state = {"sources": {}}
    items, health = wc.discover_wechat_client(state, [_entry()], runner=runner)
    assert _texts(items) == [T[0]] and health["dup_skip"] == 1 and health["opened"] == 2
    assert _seen_of(state) == {wc._norm_title(T[0]), wc._norm_title(T[1])}   # 两张卡都算处理过


def test_collect_summarized_url_is_marked_seen_but_not_queued(monkeypatch):
    monkeypatch.setattr(wc, "_is_summarized_url", lambda url: url == _url(T[1]))
    runner = CollectFakeRunner([_screen(0, _row(T[0]), _row(T[1]))])
    state = {"sources": {}}
    items, health = wc.discover_wechat_client(state, [_entry()], runner=runner)
    assert _texts(items) == [T[0]] and health["stock_skip"] == 1 and health["new"] == 1
    assert _seen_of(state) == {wc._norm_title(T[0]), wc._norm_title(T[1])}


def test_collect_empty_homepage_is_an_error_not_zero_new():
    runner = CollectFakeRunner([_screen(0)], stopped_because="empty")
    state = {"sources": {}}
    items, health = wc.discover_wechat_client(state, [_entry()], runner=runner)
    assert items == [] and health["ok"] == 0 and health["skipped"] == ["测试号"]
    assert any("未识别到文章标题" in msg for _n, _k, msg in health["errors"])
    assert runner.open_calls == [] and state["sources"] == {}


def test_collect_baseline_only_writes_first_screen_baseline_without_opening():
    titles = [f"只建基线的第{i}篇公众号文章标题" for i in range(20)]
    runner = CollectFakeRunner([_screen(0, *[_row(t) for t in titles[:12]]),
                                _screen(1, *[_row(t) for t in titles[8:]])])
    state = {"sources": {}}
    items, health = wc.discover_wechat_client(state, [_entry()], runner=runner, baseline_only=True)

    assert items == [] and runner.open_calls == [] and health["first_run"] == 0
    assert health["baseline"] == ["测试号"]
    source = state["sources"][wc._source_key(_entry())]
    assert source["baseline"] == [wc._norm_title(t) for t in titles[:12]]   # 只写首屏
    assert set(source["seen"]) == set(source["baseline"])


def test_collect_truncation_warns_only_when_it_matters():
    old = "另一篇早已见过的文章标题"
    # 截断且没到已见边界：可能还有更早未扫内容 → 告警
    runner = CollectFakeRunner([_screen(0, _row(T[0]))], stopped_because="max_screens")
    key = wc._source_key(_entry())
    state = {"sources": {key: {"seen": [wc._norm_title(old)]}}}
    _items, health = wc.discover_wechat_client(state, [_entry()], runner=runner)
    assert any(kind == "collect_cap" for _n, kind, _m in health["warnings"])

    # 已到已见边界：更早的不用扫 → 不告警
    runner = CollectFakeRunner([_screen(0, _row(T[0]), _row(old))], stopped_because="max_screens")
    _items, health = wc.discover_wechat_client({"sources": {key: {"seen": [wc._norm_title(old)]}}},
                                               [_entry()], runner=runner)
    assert not any(kind == "collect_cap" for _n, kind, _m in health["warnings"])


def test_collect_flow_falls_back_to_legacy_when_configured(monkeypatch):
    monkeypatch.setattr(wc, "WECHAT_CLIENT_FLOW", "legacy")
    runner = CollectFakeRunner([_screen(0, _row(T[0]))])     # 有 collect 也不用
    items, health = wc.discover_wechat_client({"sources": {}}, [_entry()], runner=runner)
    assert runner.calls.count("collect") == 0 and runner.open_calls == []
    assert health["flow"] == "legacy"


def test_unrecognized_flow_value_runs_legacy_and_warns(monkeypatch):
    monkeypatch.setattr(wc, "WECHAT_CLIENT_FLOW", "whatever")
    runner = FakeRunner({0: _titles(T[0])})                  # 没有 collect 的旧 runner
    _items, health = wc.discover_wechat_client({"sources": {}}, [_entry()], runner=runner)
    assert health["flow"] == "legacy"
    assert any(kind == "flow" for _n, kind, _m in health["warnings"])


def test_backfill_is_refused_on_legacy_flow():
    """按日期补齐依赖 collect 清单：旧流程下直接拒绝，不悄悄当普通增量跑。"""
    runner = FakeRunner({0: _titles(T[0])})
    items, health = wc.discover_wechat_client({"sources": {}}, [_entry()], runner=runner,
                                              backfill_since=NOW_TS, backfill_until=NOW_TS)
    assert items == [] and health["skipped"] == ["测试号"] and runner.searches == []
    assert ("all", "flow") in _kinds(health)


def test_legacy_preview_with_count_only_still_opens_articles_but_warns():
    """旧流程没有「只数不点」能力：预览保持老行为（取链接、不落 state），并如实告警。"""
    runner = FakeRunner({0: _titles(T[0])})
    items, health = wc.discover_wechat_client({"sources": {}}, [_entry()], runner=runner, count_only=True)
    assert _texts(items) == [T[0]] and runner.opened == [T[0]]
    assert ("all", "count_only") in _kinds(health, "warnings")


def test_format_health_reports_flow_calls_and_only_nonzero_timings():
    health = wc._new_health()
    health["flow"] = "collect"
    health["calls"] = 7
    health["timings"].update({"search": 2.4, "collect": 10.2, "batch": 3.0, "batch_open": 1.5,
                              "batch_copy": 0.8, "batch_close": 0.7, "restore": 0.3})
    text = wc.format_health(health)
    assert "流程collect" in text and "调用 7 次" in text
    timing_segment = text.split("耗时", 1)[1]
    for part in ("搜索2s", "清单10s", "开2s", "拷1s", "关1s", "取链接3s", "恢复0s"):
        assert part in timing_segment, part
    assert "主页" not in timing_segment and "翻页" not in timing_segment   # 为 0 的不显示


def test_format_health_backfill_summary_and_config_self_report():
    health = wc._new_health()
    health["flow"] = "collect"
    health["backfill_mode"] = True
    health["backfill_state"] = "monitors/.wxclient_backfill.json"
    health["config"] = {"chunk": 40, "collect_screens": 12, "backfill_screens": 200,
                        "max_article_fails": 4, "uia_probe": False}
    health["backfill"] = {"甲号": {"in_range": 30, "collected_prev": 10, "newly": 12, "failed": 1, "remaining": 9}}
    text = wc.format_health(health)
    assert "范围内 30" in text and "断点已取 10" in text and "本次新取 12" in text
    assert "失败 1" in text and "剩 9" in text
    assert "补齐200屏" in text and "熔断4" in text
    assert "断点 monitors/.wxclient_backfill.json" in text and "UIA探针" not in text


def test_discover_all_passes_backfill_and_count_only_to_client_source(monkeypatch):
    called = {}

    def fake_discover(state, entries, **kwargs):
        called.update(kwargs)
        return [], wc._new_health()

    monkeypatch.setattr(wc, "discover_wechat_client", fake_discover)
    run_mod.discover_all({"wechat": [_entry()]}, {"sources": {}}, mode="wechat-client",
                         client_backfill_since=11, client_backfill_until=22,
                         client_count_only=True, client_backfill_state="x.json")

    assert called["backfill_since"] == 11 and called["backfill_until"] == 22
    assert called["count_only"] is True and called["backfill_state_path"] == "x.json"
    assert called["names"] is None                                  # 其余参数名保持不变


def test_article_item_carries_aliases_and_list_date():
    item = wc._article_item("中金点睛", T[0], "https://mp.weixin.qq.com/s/x", "投资交易",
                            mp_aliases=["中金研究"], list_date="12月3日")
    assert item["mp_aliases"] == ["中金研究"] and item["list_date"] == "12月3日"
    legacy = wc._article_item("哥飞", T[0], "https://mp.weixin.qq.com/s/y")
    assert legacy["mp_aliases"] == [] and legacy["list_date"] == ""   # 旧流程按位置调用，不变


@pytest.mark.parametrize("message,retries", [
    ("WX_FOCUS_LOST 微信窗口已失去焦点", 2),
    ("微信窗口已失去焦点，停止输入关键词。", 2),             # 旧中文失焦文案：等价重试
    ("WX_SEARCH_NOT_SUBMITTED 搜索词没有提交", 0),
    ("WX_NO_SEARCH_WINDOW 找不到可操作的微信主窗口", 0),    # 中文里带失焦词也不重试
])
def test_retry_focus_only_retries_focus_class(message, retries):
    attempts = []

    class Runner:
        def ensure_search(self):
            pass

    def failing():
        attempts.append(1)
        raise RuntimeError(message)

    with pytest.raises(RuntimeError):
        wc._retry_focus(Runner(), failing)
    assert len(attempts) == retries + 1


# ---------------------------------------------------------------------------
# 2026-12-12 collect 新流程：预检、整轮停手、截断告警等其余分支
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("error", [
    wc.WechatClientUnavailable("微信窗口不可用（测试）"),
    wc.wx.WechatSkillError("微信客户端自检 无 JSON 输出（exit=1）"),   # 底层技能错误也不能让整轮崩
])
def test_collect_unavailable_window_skips_all_without_clicking(error):
    runner = CollectFakeRunner([_screen(0, _row(T[0]))])

    def unavailable():
        runner.calls.append("available")
        raise error

    runner.available = unavailable
    items, health = wc.discover_wechat_client({"sources": {}}, [_entry("甲号"), _entry("乙号")], runner=runner)

    assert items == [] and health["skipped"] == ["甲号", "乙号"] and runner.searches == []
    assert ("all", "unavailable") in _kinds(health) and runner.calls == ["available"]


def test_collect_preflight_failure_skips_all_without_clicking():
    runner = CollectFakeRunner([_screen(0, _row(T[0]))])

    def blocked():
        runner.calls.append("preflight")
        raise wc.WechatClientUnavailable("微信主窗口已最小化；请恢复主窗口后再跑")

    runner.preflight = blocked
    items, health = wc.discover_wechat_client({"sources": {}}, [_entry()], runner=runner)

    assert items == [] and health["skipped"] == ["测试号"] and runner.searches == []
    assert ("all", "preflight") in _kinds(health)


def test_collect_preflight_plain_error_only_warns():
    runner = CollectFakeRunner([_screen(0, _row(T[0]))])

    def flaky():
        runner.calls.append("preflight")
        raise RuntimeError("preflight 读窗口尺寸失败")

    runner.preflight = flaky
    items, health = wc.discover_wechat_client({"sources": {}}, [_entry()], runner=runner)
    assert _texts(items) == [T[0]] and ("all", "preflight") in _kinds(health, "warnings")


def test_collect_payload_with_tray_marker_stops_round():
    """技能 exit≠0 但已写出部分清单：错误只在 _error 里，同样按标记停手。"""
    runner = CollectFakeRunner([_screen(0, _row(T[0]))])
    runner.collect_extra = {"_error": "WX_NO_SEARCH_WINDOW 搜一搜窗口没有出现", "ok": False}
    items, health = wc.discover_wechat_client({"sources": {}}, [_entry("甲号"), _entry("乙号")], runner=runner)

    assert items == [] and runner.searches == ["甲号"] and runner.open_calls == []
    assert ("甲号", "no_search_window") in _kinds(health) and health["skipped"] == ["甲号", "乙号"]


def test_collect_payload_ok_false_without_marker_is_a_single_account_error():
    runner = CollectFakeRunner([_screen(0, _row(T[0]))])
    runner.collect_extra = {"ok": False}
    items, health = wc.discover_wechat_client({"sources": {}}, [_entry("甲号"), _entry("乙号")], runner=runner)

    assert items == [] and runner.searches == ["甲号", "乙号"]       # 没有标记：不连坐其他号
    assert {name for name, _kind in _kinds(health)} == {"甲号", "乙号"}


def test_collect_batch_error_with_tray_marker_stops_round():
    runner = CollectFakeRunner([_screen(0, _row(T[0]), _row(T[1]))])
    runner.open_payloads.append({"ok": False, "fatal": "",
                                 "_error": "WX_NO_SEARCH_WINDOW 搜一搜窗口没有出现",
                                 "results": [_ok_result(0, T[0])]})
    items, health = wc.discover_wechat_client({"sources": {}}, [_entry("甲号"), _entry("乙号")], runner=runner)

    assert _texts(items) == [T[0]]                       # 停手前已成功的照常算
    assert len(runner.open_calls) == 1 and runner.searches == ["甲号"]
    assert health["skipped"] == ["甲号", "乙号"] and health["ok"] == 0
    assert ("乙号", "no_search_window") in _kinds(health)


@pytest.mark.parametrize("marker,kind", [("WX_VIDEO_CHANNEL", "video_channel"),
                                         ("WX_ACCOUNT_CARD_NOT_FOUND", "card_not_found"),
                                         ("WX_IDENTITY_MISMATCH", "identity")])
def test_collect_batch_level_wrong_page_marker_discards_account(marker, kind):
    runner = CollectFakeRunner([_screen(0, _row(T[0]), _row(T[1]))])
    runner.open_payloads.append({"ok": False, "fatal": f"{marker} 批量在错的页面上执行", "results": []})
    state = {"sources": {}}
    before = copy.deepcopy(state)
    items, health = wc.discover_wechat_client(state, [_entry()], runner=runner)

    assert items == [] and state == before
    assert ("测试号", kind) in _kinds(health) and len(runner.open_calls) == 1


def test_collect_batch_error_with_complete_results_only_warns():
    runner = CollectFakeRunner([_screen(0, _row(T[0]), _row(T[1]))])
    runner.failing[T[1]] = "主页未找到标题"
    runner.open_payloads.append({"ok": False, "fatal": "连续 2 篇失败：主页未找到标题",
                                 "results": [_ok_result(0, T[0]),
                                             {"index": 1, "error": "主页未找到标题"}]})
    items, health = wc.discover_wechat_client({"sources": {}}, [_entry()], runner=runner)

    assert _texts(items) == [T[0]] and health["skipped"] == []
    assert sum(1 for _n, kind, _m in health["errors"] if kind == "article") == 1
    assert any(kind == "batch" for _n, kind, _m in health["warnings"])


def test_collect_first_run_truncation_warns_only_when_short_of_limit():
    short = CollectFakeRunner([_screen(0, _row(T[0]))], stopped_because="max_screens")
    _items, health = wc.discover_wechat_client({"sources": {}}, [_entry()], runner=short, first_run_limit=5)
    assert ("测试号", "collect_cap") in _kinds(health, "warnings")

    enough = CollectFakeRunner([_screen(0, *[_row(t) for t in T[:6]])], stopped_because="max_items")
    _items, health = wc.discover_wechat_client({"sources": {}}, [_entry()], runner=enough, first_run_limit=5)
    assert not any(kind == "collect_cap" for _n, kind, _m in health["warnings"])


def test_collect_incremental_with_nothing_new_only_touches_last_check():
    key = wc._source_key(_entry())
    runner = CollectFakeRunner([_screen(0, _row(OLD))])
    state = {"sources": {key: {"seen": [wc._norm_title(OLD)], "baseline": [], "last_check": 1}}}
    items, health = wc.discover_wechat_client(state, [_entry()], runner=runner)

    assert items == [] and runner.open_calls == [] and health["ok"] == 1
    assert state["sources"][key]["last_check"] > 1 and set(state["sources"][key]["seen"]) == {wc._norm_title(OLD)}


def test_collect_names_filter_and_no_match():
    runner = CollectFakeRunner([_screen(0, _row(T[0]))], profile_name="乙号")
    items, _health = wc.discover_wechat_client({"sources": {}}, [_entry("甲号"), _entry("乙号")],
                                               runner=runner, names={"乙号"})
    assert runner.searches == ["乙号"] and _texts(items) == [T[0]]

    nobody = CollectFakeRunner([])
    items, health = wc.discover_wechat_client({"sources": {}}, [_entry("甲号")], runner=nobody, names={"丙号"})
    assert items == [] and ("all", "no_accounts") in _kinds(health) and nobody.calls == []


def test_collect_round_stops_at_second_account_keeps_first_accounts_items():
    runner = CollectFakeRunner([])
    runner.screens_by_name = {"甲号": [_screen(0, _row(T[0], "12月3日"))], "丙号": [_screen(0, _row(T[1]))]}
    tray = RuntimeError("WX_NO_SEARCH_WINDOW 搜一搜窗口没有出现")

    def collect(name, **kwargs):
        if name == "乙号":
            raise tray
        return CollectFakeRunner.collect(runner, name, **kwargs)

    runner.collect = collect
    items, health = wc.discover_wechat_client(
        {"sources": {}}, [_entry("甲号"), _entry("乙号"), _entry("丙号")], runner=runner)

    assert _texts(items) == [T[0]]                       # 甲号在停手前已跑完，条目保留
    assert runner.searches == ["甲号", "乙号"] and runner.restored == 2
    assert health["skipped"] == ["乙号", "丙号"] and health["ok"] == 1
    assert "untop" in runner.calls and health["ok"] + len(health["skipped"]) == 3


def test_collect_uia_probe_is_empty_without_localappdata(monkeypatch):
    monkeypatch.setattr(wc, "WECHAT_CLIENT_UIA_PROBE", True)
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    runner = CollectFakeRunner([_screen(0, _row(T[0]))])
    wc.discover_wechat_client({"sources": {}}, [_entry()], runner=runner)
    assert runner.collect_kwargs["uia_probe_out"] == ""


def test_collect_old_skill_without_collect_flag_stops_round_with_fallback_hint():
    """本机技能还是旧版、不认识 --collect：第一个号就停手并给出回退办法，别让每个号白搜一遍。"""
    runner = CollectFakeRunner([_screen(0, _row(T[0]))])
    runner.collect_error = wc.wx.WechatSkillError(
        "collect 无 JSON 输出（exit=2）：wechat_content.py: error: unrecognized arguments: "
        "--collect --collect-plan")
    items, health = wc.discover_wechat_client({"sources": {}}, [_entry("甲号"), _entry("乙号")], runner=runner)

    assert items == [] and runner.searches == ["甲号"] and runner.open_calls == []
    assert health["skipped"] == ["甲号", "乙号"]
    assert ("甲号", "skill_unsupported") in _kinds(health)
    assert ("乙号", "skill_unsupported") in _kinds(health)
    assert any(wc.SKILL_UNSUPPORTED_HINT in msg for _n, _k, msg in health["errors"])
    assert not any(wc.NO_SEARCH_WINDOW_HINT in msg for _n, _k, msg in health["errors"])   # 提示别串台
