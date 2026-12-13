"""流程分派的能力检查（2026-12-12）：已安装技能不认识 open --collect 时自动退回旧流程。

保护的情景：项目侧默认走 collect 新流程，但技能副本还是旧版（没有 --collect 参数）。
没有这项检查时，日常监控会在第一个号点进去之后才停手；有它在开跑前就退回旧流程并告警，
交接期间监控照常可用。检查只读技能 CLI 源码，不起进程、不碰微信。
"""
import pytest

from monitors import wechat_client as wc

URL = "https://mp.weixin.qq.com/s/flow_dispatch_1"
TITLE = "首跑要取链接的一篇文章标题"


@pytest.fixture(autouse=True)
def _no_real_sleep_or_registry(monkeypatch):
    monkeypatch.setattr(wc.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(wc, "_is_summarized_url", lambda _url: False)


class DualRunner:
    """同时带 collect 与旧流程方法的假 runner：记录实际走了哪条路。"""

    def __init__(self):
        self.paths = []

    def available(self):
        return None

    def preflight(self):
        return {"ok": True}

    def ensure_search(self):
        return {"ok": True}

    def untop(self):
        return {"ok": True}

    def restore_search_tab(self):
        return {"ok": True}

    def search_account(self, name):
        return {"ok": True}

    def collect(self, name, **kwargs):
        self.paths.append("collect")
        return {"ok": True, "mode": "collect", "profile_name": name, "identity": "ok",
                "stopped_because": "max_screens", "item_total": 1, "timings": {},
                "screens": [{"index": 0, "image_posts": 0, "items": [
                    {"text": TITLE, "y": 100, "date": "", "pinned": False, "paid": False}]}]}

    def open_account(self, name):
        self.paths.append("legacy")
        return {"ok": True, "items": [{"text": TITLE, "pinned": False}]}

    def scroll_next(self, steps=4):
        return {"ok": True, "items": []}

    def open_articles(self, titles, page=0, **kwargs):
        return {"ok": True, "fatal": "", "items": [], "results": [
            {"index": 0, "title": titles[0], "url": URL, "closed": True, "homepage": True, "error": ""}]}

    def page(self, page=0):
        # 旧流程翻页也会走 ClientRunner.page；这里必须返回空，不能落到真实微信窗口
        # （否则测试会读到当前机器上的真实公众号主页，结果依赖现场）。
        return {"ok": True, "items": []}


class ProdLikeRunner(DualRunner, wc.ClientRunner):
    """带生产类身份的假 runner：会被做技能能力检查（普通假 runner 不会）。"""


def _entry():
    return {"name": "测试号", "category": "测试"}


def _warning_kinds(health):
    return [(name, kind) for name, kind, _msg in health["warnings"]]


def test_fake_runner_runs_collect_flow():
    runner = DualRunner()

    items, health = wc.discover_wechat_client({"sources": {}}, [_entry()], runner=runner)

    assert runner.paths == ["collect"] and health["flow"] == "collect"
    assert [it["url"] for it in items] == [URL]


def test_production_runner_falls_back_to_legacy_when_skill_is_old(monkeypatch):
    """生产 runner + 旧技能：开跑前就退回旧流程，照常出结果，并说明原因。"""
    monkeypatch.setattr(wc, "_skill_supports_collect", lambda: False)
    runner = ProdLikeRunner()

    items, health = wc.discover_wechat_client({"sources": {}}, [_entry()], runner=runner)

    assert runner.paths and set(runner.paths) == {"legacy"}   # 没调用 collect，走的是旧流程
    assert health["flow"] == "legacy" and [it["url"] for it in items] == [URL]
    assert ("all", "skill_unsupported") in _warning_kinds(health)


def test_production_runner_keeps_collect_when_skill_is_new(monkeypatch):
    monkeypatch.setattr(wc, "_skill_supports_collect", lambda: True)
    runner = ProdLikeRunner()

    _items, health = wc.discover_wechat_client({"sources": {}}, [_entry()], runner=runner)

    assert runner.paths == ["collect"] and health["flow"] == "collect"
    assert ("all", "skill_unsupported") not in _warning_kinds(health)


def test_backfill_is_refused_with_clear_reason_when_skill_is_old(monkeypatch):
    monkeypatch.setattr(wc, "_skill_supports_collect", lambda: False)
    runner = ProdLikeRunner()

    items, health = wc.discover_wechat_client(
        {"sources": {}}, [_entry()], runner=runner, backfill_since=1, backfill_until=2)

    assert items == [] and runner.paths == []
    assert health["errors"][0][:2] == ("all", "flow")
    assert "技能不认识 open --collect" in health["errors"][0][2]
    assert health["skipped"] == ["测试号"]


def test_skill_supports_collect_reads_installed_cli_source(tmp_path, monkeypatch):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    cli = scripts / "wechat_content.py"
    monkeypatch.setattr(wc.wx, "wechat_content_dir", lambda: tmp_path)

    cli.write_text('open_cmd.add_argument("--account", default="")\n', encoding="utf-8")
    assert wc._skill_supports_collect() is False

    cli.write_text('open_cmd.add_argument("--collect", action="store_true")\n', encoding="utf-8")
    assert wc._skill_supports_collect() is True

    cli.unlink()
    assert wc._skill_supports_collect() is False      # 读不到一律当不支持
