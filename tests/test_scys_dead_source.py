"""scys 死源（帖子页打不开）自动处置守护测试（2026-12-06）。

背景：列表接口正常返回帖子，详情页却拿不到正文——页面标题停在站点默认值
「生财官网·会员主题贴」，正文只剩导航 +「暂时无法打开这篇内容」。2026-10-25、
2026-12-01 两次实踩，过去外壳会原样进待总结队列并永久滞留。用户 2026-12-06 授权
自动清理、不再逐条询问。

钉死四件事：判据三条全中才算（真帖/登录墙不误伤）；抓取端死源不入队列但记 done
与台账；连续打不开中止本域本轮；队列清洗端自动出队且 monitors 队列不受影响。
"""
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import scys_batch_fetch as sbf
from shared import scys_dead_source as sd
from scripts import filter_pending as fp

DEFAULT_TITLE = sd.SCYS_DEFAULT_TITLE
SHELL_BODY = "首页\n超级标\n大航海\n课程\n聚会\n圈友\n寻鲸之旅\nAI问答\n2\n暂时无法打开这篇内容\n重新加载"


@pytest.fixture(autouse=True)
def _isolate_scys_state(monkeypatch, tmp_path):
    """任何测试不得写真实 scys state / 队列 / 跨标签账本 / 死源台账，也不真 sleep。"""
    monkeypatch.setattr(sbf, "BASE", tmp_path)
    monkeypatch.setattr(sbf, "CROSS_TAG_SEEN_PATH", tmp_path / "cross_tag_seen.json")
    monkeypatch.setattr(sbf, "MIGRATE_PENDING_PATH", tmp_path / "migrate_pending.json")
    monkeypatch.setattr(sd, "LEDGER_PATH", tmp_path / "dead_sources.jsonl")
    monkeypatch.setattr(sbf.time, "sleep", lambda s: None)
    monkeypatch.setattr(sbf, "_touch", lambda sess: None)


def _ledger_lines() -> list:
    if not sd.LEDGER_PATH.exists():
        return []
    return [json.loads(x) for x in sd.LEDGER_PATH.read_text(encoding="utf-8").splitlines()]


class _Page:
    def __init__(self, title: str, body: str):
        self._title, self._body, self.goto_n = title, body, 0
        self.closed = False

    def goto(self, *a, **k):
        self.goto_n += 1

    def wait_for_timeout(self, *a):
        pass

    def title(self):
        return self._title

    def close(self):
        self.closed = True


# ---------- 判据 ----------

class TestDeadSourceReason:
    def test_real_shell_shape_is_dead(self):
        r = sd.dead_source_reason(DEFAULT_TITLE, SHELL_BODY)
        assert r and "暂时无法打开这篇内容" in r

    def test_real_title_same_text_is_not_dead(self):
        """真帖正文里出现同一句报错文案（比如作者在讨论这个提示）不能被误伤。"""
        body = "正文论述。" * 80 + "\n暂时无法打开这篇内容\n"
        assert sd.dead_source_reason("英文区 X 只靠官方分成能赚多少？", body) is None

    def test_default_title_but_substantial_body_is_not_dead(self):
        assert sd.dead_source_reason(DEFAULT_TITLE, "正文。" * 300) is None

    def test_login_wall_is_not_dead(self):
        """登录墙是登录态问题，要停下来登录；不能当死帖静默丢。"""
        assert sd.dead_source_reason(DEFAULT_TITLE, "立即登录\n登录后查看") is None
        assert sd.dead_source_reason(DEFAULT_TITLE, SHELL_BODY + "\n请登录") is None

    def test_default_title_and_empty_body_is_dead(self):
        r = sd.dead_source_reason(DEFAULT_TITLE, "")
        assert r and "页面未加载" in r

    def test_empty_or_none_inputs_are_not_dead(self):
        assert sd.dead_source_reason("", "") is None
        assert sd.dead_source_reason(None, None) is None

    def test_login_markers_single_source(self):
        assert sbf.LOGIN_MARKERS is sd.LOGIN_MARKERS


# ---------- 队列条目判定（读原文文件） ----------

class TestDeadQueueEntry:
    def _raw(self, tmp_path, name, title, body):
        p = tmp_path / name
        p.write_text(f"# {title}\n\n> 来源：https://scys.com/x\n> 抓取时间：t\n"
                     f"> 渠道：c\n\n---\n\n{body}\n", encoding="utf-8")
        return str(p)

    def test_shell_entry_flagged(self, tmp_path):
        e = {"topicId": "519", "url": "https://scys.com/articleDetail/xq_topic/519",
             "title": DEFAULT_TITLE, "chars": 47, "project": "出海",
             "output": self._raw(tmp_path, "519.md", DEFAULT_TITLE, SHELL_BODY)}
        d = sd.dead_queue_entry(e)
        assert d["topicId"] == "519" and d["project"] == "出海" and d["by"] == "filter_pending"
        assert "暂时无法打开这篇内容" in d["reason"]

    def test_entry_title_missing_falls_back_to_raw_title(self, tmp_path):
        e = {"topicId": "7", "output": self._raw(tmp_path, "7.md", DEFAULT_TITLE, SHELL_BODY)}
        assert sd.dead_queue_entry(e)["reason"]

    def test_live_entry_not_flagged(self, tmp_path):
        e = {"topicId": "9", "title": "真帖标题", "chars": 900,
             "output": self._raw(tmp_path, "9.md", "真帖标题", "正文。" * 300)}

        assert sd.dead_queue_entry(e) is None

    def test_missing_or_unreadable_raw_not_flagged(self, tmp_path):
        """原文没了核对不了 → 不丢（宁可留着让人看见）。"""
        assert sd.dead_queue_entry({"topicId": "1"}) is None
        assert sd.dead_queue_entry({"topicId": "1", "output": str(tmp_path / "nope.md")}) is None


# ---------- 抓取端 ----------

class TestFetchArticleDeadBranch:
    def _run(self, monkeypatch, page, calls):
        def _rec(url, **kw):
            calls.append("images")
        monkeypatch.setattr(sbf, "_record_images", _rec)
        monkeypatch.setattr(sbf, "page_html", lambda page: "<html></html>")
        fake = SimpleNamespace(
            _extract_body=lambda p: p._body,
            _collect_links=lambda p: calls.append("links") or [],
            _classify=lambda links: ([], []))
        return sbf.ScysBatchFetcher.fetch_article(fake, page, "519")

    def test_dead_page_skips_images_links_and_returns_early(self, monkeypatch, tmp_path):
        calls = []
        r = self._run(monkeypatch, _Page(DEFAULT_TITLE, SHELL_BODY), calls)
        assert "暂时无法打开这篇内容" in r["dead_reason"]
        assert r["external_docs"] == [] and r["related"] == [] and r["login_wall"] == []
        assert calls == []                      # 外壳不记图片台账、不收链接
        assert r["output"] == str(tmp_path / "519.md")
        assert DEFAULT_TITLE in open(r["output"], encoding="utf-8").read()  # 外壳留证

    def test_live_page_keeps_old_flow(self, monkeypatch, tmp_path):
        calls = []
        body = "正文。" * 300
        r = self._run(monkeypatch, _Page("真帖标题", body), calls)
        assert r["dead_reason"] is None
        assert calls == ["images", "links"]    # 原流程原样
        assert r["chars"] == len(body)

    def test_main_body_never_lands_in_external_doc_file(self, monkeypatch, tmp_path):
        """回归（2026-12-06 实踩）：外链循环复用 slug/out 变量名，主帖的 out 若在循环前
        赋值，主帖正文会覆盖写进外链文件、<topicId>.md 不生成。"""
        monkeypatch.setattr(sbf, "_record_images", lambda url, **kw: None)
        monkeypatch.setattr(sbf, "page_html", lambda page: "<html></html>")
        monkeypatch.setattr(sbf, "human_gap", lambda rng: None)
        ext_href = "https://my.feishu.cn/wiki/JBVUwR7TtiY84vkqqrLc7uifnUD"
        main_body, ext_body = "主帖正文。" * 300, "外链文档正文。" * 200

        class _P(_Page):
            def go_back(self, **kw):
                pass

        fake = SimpleNamespace(
            _extract_body=lambda p: p._body,
            _collect_links=lambda p: [{"href": ext_href, "text": "知识库文档"}],
            _classify=lambda links: ([], links),
            _fetch_external=lambda p, href: {"url": href, "title": "外链标题", "body": ext_body})
        r = sbf.ScysBatchFetcher.fetch_article(
            fake, _P("真帖标题", main_body), "55521481188541154")
        main_out = tmp_path / "55521481188541154.md"
        ext_out = Path(r["external_docs"][0]["output"])
        assert r["output"] == str(main_out) and main_out.exists()
        assert Path(r["output"]).read_text(encoding="utf-8").count("主帖正文。") == 300
        assert Path(ext_out).name.startswith("55521481188541154_ext_")
        assert Path(ext_out).read_text(encoding="utf-8").count("外链文档正文。") == 200
        assert "主帖正文" not in Path(ext_out).read_text(encoding="utf-8")


def _fetcher(monkeypatch, items, results):
    """构造一个 collect_list / fetch_article 全部打桩的抓取器。"""
    monkeypatch.setattr(sbf.ScysBatchFetcher, "collect_list", lambda self, page: items)
    seen = []

    def _fake_fetch(self, page, tid, **kw):
        seen.append(str(tid))
        return results[str(tid)]
    monkeypatch.setattr(sbf.ScysBatchFetcher, "fetch_article", _fake_fetch)
    f = sbf.ScysBatchFetcher("出海", 1, 0, 1, since_days=35, engagement={"min_coin": 30})
    return f, seen


def _dead(tid):
    return {"topicId": tid, "url": sbf.ARTICLE_URL.format(topic_id=tid), "title": DEFAULT_TITLE,
            "chars": 47, "login_wall": [], "dead_reason": "页面打不开（暂时无法打开这篇内容）",
            "external_docs": [], "related": [], "output": ""}


def _live(tmp_path, tid="9002"):
    out = tmp_path / f"{tid}.md"
    out.write_text("真帖正文。" * 200, encoding="utf-8")
    return {"topicId": tid, "url": sbf.ARTICLE_URL.format(topic_id=tid), "title": "真帖标题",
            "chars": 1000, "login_wall": [], "dead_reason": None,
            "external_docs": [], "related": [], "output": str(out)}


class TestRunOnceDeadHandling:
    def _items(self, *tids):
        # 带上发布时间与精华标记，才能穿过 filter_todo 的时间窗与互动门槛
        return [{"topicId": t, "showTitle": f"帖子{t}", "isDigested": True,
                 "gmtCreate": time.time()} for t in tids]

    def test_dead_not_enqueued_but_done_and_ledgered(self, monkeypatch, tmp_path):
        f, seen = _fetcher(monkeypatch, self._items("519", "9002"),
                           {"519": _dead("519"), "9002": _live(tmp_path)})
        assert f._run_once(False, session=SimpleNamespace(new_page=lambda: _Page("t", "b"))) == 0
        assert seen == ["519", "9002"]
        pending = json.loads(f.pending_path.read_text(encoding="utf-8"))
        assert [e["topicId"] for e in pending] == ["9002"]          # 死源不入队列
        assert set(f.state["done"]) == {"519", "9002"}              # 但记 done 防重抓
        ledger = _ledger_lines()
        assert len(ledger) == 1 and ledger[0]["by"] == "scys_batch_fetch"
        assert ledger[0]["topicId"] == "519" and ledger[0]["list_title"] == "帖子519"
        assert ledger[0]["project"] == "出海"
        owners = json.loads(sbf.CROSS_TAG_SEEN_PATH.read_text(encoding="utf-8"))
        assert list(owners) == [sbf.ARTICLE_URL.format(topic_id="9002")]  # 死源不认领

    def test_no_dead_writes_no_ledger(self, monkeypatch, tmp_path):
        f, _ = _fetcher(monkeypatch, self._items("9003"), {"9003": _live(tmp_path, "9003")})
        f._run_once(False, session=SimpleNamespace(new_page=lambda: _Page("t", "b")))
        assert _ledger_lines() == []

    def test_consecutive_dead_aborts_rest_of_domain(self, monkeypatch, tmp_path, capsys):
        """连续打不开 = 疑似登录态/站点级异常：中止本轮，余下不抓也不记 done，并告警。"""
        items = self._items("519", "520", "9004")
        results = {"519": _dead("519"), "520": _dead("520"), "9004": _live(tmp_path, "9004")}
        f, seen = _fetcher(monkeypatch, items, results)
        f._run_once(False, session=SimpleNamespace(new_page=lambda: _Page("t", "b")))
        assert seen == ["519", "520"] and "9004" not in f.state["done"]
        out = capsys.readouterr().out
        assert "连续 2 篇页面打不开" in out and "余下 1 篇未抓" in out
        assert "其中 2 篇页面打不开已跳过" in out

    def test_dead_then_live_resets_streak(self, monkeypatch, tmp_path):
        """隔一个真帖就不算连续：两篇死源隔开时三篇都照常处理完。"""
        items = self._items("519", "9005", "520")
        results = {"519": _dead("519"), "9005": _live(tmp_path, "9005"), "520": _dead("520")}
        f, seen = _fetcher(monkeypatch, items, results)
        f._run_once(False, session=SimpleNamespace(new_page=lambda: _Page("t", "b")))
        assert seen == ["519", "9005", "520"] and len(_ledger_lines()) == 2


# ---------- 队列清洗端 ----------

class TestFilterPendingDropsDead:
    def _entry(self, tmp_path, tid, title, body, name):
        raw = tmp_path / name
        raw.write_text(f"# {title}\n\n> 来源：u\n\n---\n\n{body}\n", encoding="utf-8")
        return {"topicId": tid, "url": f"https://scys.com/articleDetail/xq_topic/{tid}",
                "title": title, "chars": len(body), "output": str(raw), "prompt": "旧"}

    def test_dead_dropped_from_scys_queue_and_ledgered(self, tmp_path):
        q = tmp_path / "scys.json"
        live = self._entry(tmp_path, "9006", "真帖标题", "正文。" * 300, "9006.md")
        dead = self._entry(tmp_path, "519", DEFAULT_TITLE, SHELL_BODY, "519.md")
        q.write_text(json.dumps([live, dead], ensure_ascii=False), encoding="utf-8")
        stats = fp._run_queue(str(q), fp.filter_scys, drop_dead=True)
        assert stats["kept"] == 1 and stats["dropped"] == 1
        assert [d["topicId"] for d in stats["dead_dropped"]] == ["519"]
        assert [e["topicId"] for e in json.loads(q.read_text(encoding="utf-8"))] == ["9006"]
        assert [x["topicId"] for x in _ledger_lines()] == ["519"]

    def test_monitors_queue_untouched_by_default(self, tmp_path):
        """死源规则只对 scys 队列生效：默认不传 drop_dead，同形条目原样保留。"""
        q = tmp_path / "mon.json"
        e = self._entry(tmp_path, "519", DEFAULT_TITLE, SHELL_BODY, "m519.md")
        q.write_text(json.dumps([e], ensure_ascii=False), encoding="utf-8")
        stats = fp._run_queue(str(q), lambda es: (es, []))
        assert stats["kept"] == 1 and stats["dead_dropped"] == []
        assert len(json.loads(q.read_text(encoding="utf-8"))) == 1

    def test_dry_run_previews_without_deleting(self, tmp_path):
        q = tmp_path / "scys.json"
        dead = self._entry(tmp_path, "519", DEFAULT_TITLE, SHELL_BODY, "519.md")
        q.write_text(json.dumps([dead], ensure_ascii=False), encoding="utf-8")
        before = os.path.getmtime(str(q))
        stats = fp._run_queue(str(q), fp.filter_scys, dry_run=True, drop_dead=True)
        assert [d["topicId"] for d in stats["dead_dropped"]] == ["519"]
        assert stats["kept"] == 1 and stats["dry_run"] is True
        assert os.path.getmtime(str(q)) == before
        assert _ledger_lines() == []       # 预览不记台账
