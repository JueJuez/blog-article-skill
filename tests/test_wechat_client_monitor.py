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
    """客户端源有号间/篇间停顿；单测里全部跳过。"""
    monkeypatch.setattr(wc.time, "sleep", lambda _seconds: None)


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


def test_first_run_baselines_without_opening_articles():
    runner = FakeRunner({0: _titles(*[f"第{i}篇公众号文章标题" for i in range(25)])})
    state = {"sources": {}}
    items, health = wc.discover_wechat_client(state, [_entry()], runner=runner)

    assert items == []
    assert health["baseline"] == ["测试号"]
    assert health["new"] == 0
    assert runner.opened == []
    key = wc._source_key(_entry())
    seen = state["sources"][key]["seen"]
    baseline = state["sources"][key]["baseline"]
    assert len(seen) == 20
    assert len(baseline) == 20
    assert runner.closed_windows == 1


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
    assert runner.closed_windows == 1


def test_client_unavailable_skips_all_without_clicking():
    runner = FakeRunner({0: _titles("不该被打开的文章标题")}, available=False)
    state = {"sources": {}}
    items, health = wc.discover_wechat_client(state, [_entry()], runner=runner)

    assert items == []
    assert health["skipped"] == ["测试号"]
    assert runner.searches == []
    assert health["errors"][0][1] == "unavailable"


def test_include_baseline_processes_first_page_only():
    runner = FakeRunner({0: _titles("首跑也要总结的文章一", "首跑也要总结的文章二")})
    state = {"sources": {}}
    items, health = wc.discover_wechat_client(
        state, [_entry()], include_baseline=True, max_pages=5, runner=runner
    )

    assert len(items) == 2
    assert health["new"] == 2
    assert health["baseline"] == []
    assert all(wc._norm_title(x["title"]) in state["sources"][wc._source_key(_entry())]["seen"]
               for x in items)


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
