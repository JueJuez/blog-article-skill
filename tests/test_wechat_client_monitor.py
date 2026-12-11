"""tests/test_wechat_client_monitor.py — 微信客户端监控源单测（不启动微信/UI）。

覆盖：
  - 首跑基线：只写 seen/baseline，不打开文章
  - 增量：同页新/旧混排、边界停止、置顶已见不误停
  - 多页：首页全新年、下一页遇已见即停；关闭后回页靠 page(page) 重定位
  - 失败：URL 不合法/未验证/关闭失败不 mark_seen；连续失败中止该号
  - 客户端不可用：health skipped，不崩整轮
  - run.py --mode wechat-client 接线：只跑客户端源
"""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from monitors import wechat_client as wc  # noqa: E402
from monitors import run as run_mod  # noqa: E402


@pytest.fixture(autouse=True)
def _no_real_sleep(monkeypatch):
    """客户端源有号间/篇间停顿；单测里全部跳过；默认不查真实总结登记表。"""
    monkeypatch.setattr(wc.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(wc, "_is_summarized_url", lambda _url: False)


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
