# -*- coding: utf-8 -*-
"""回归测试：B站无字幕视频 ASR 失败的有界重试（2026-12-06）。

背景：`apply_summaries` 的 ASR 池失败分支此前直接把条目写回 pending_refetch，
不计失败次数、不走 `_decide_retry_or_drop`——源无人声的动画/音乐短片（任何 ASR
都无解，RULES §4.4）每轮重下重转、永远重试（实测 6 条连续 3~4 轮、每轮各试 2 次）。
策略：与公众号同一套状态机——跨轮计数到 WECHAT_MAX_REFETCH 即移出重试队列，
并在轮次末尾上报原因。全部离线（不联网、不下载、不加载模型）。
"""
import json
import os
import sys
from unittest import mock

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (BASE_DIR, os.path.join(BASE_DIR, "monitors")):
    if _p not in sys.path:
        sys.path.insert(0, _p)


def _no_cc_video(bv="BV1TESTNOSPEECH", refetch_count=None):
    it = {"source": "bilibili", "route": "video", "id": bv,
          "title": f"纯动画短片（无旁白）{bv}", "mp_name": "某UP", "sub_name": "某UP",
          "publish_time": 0, "url": f"https://www.bilibili.com/video/{bv}",
          "is_charging": False, "charging_badge": "", "duration_secs": 160}
    if refetch_count is not None:
        it["refetch_count"] = refetch_count
    return it


def _run_apply(items, monkeypatch, tmp_path, capsys):
    """把无 CC 视频喂进 apply_summaries，ASR 池桩返回空 → (stats, 重试队列条目, 输出)。

    隔离边界：重试队列与待总结队列都指向临时文件；字幕探测、ASR 池、并发探测、
    总结入口全部打桩，测试不得触碰真实队列 / 网络 / 显卡 / 模型。
    """
    import monitors.run as mr

    refetch = tmp_path / "pending_refetch.json"
    monkeypatch.setenv("MON_PENDING_REFETCH_PATH", str(refetch))
    monkeypatch.setenv("MON_PENDING_SUMMARY_PATH", str(tmp_path / "no_such_pending.json"))
    monkeypatch.setattr(mr, "detect_asr_max_concurrency", lambda: 1)

    def _asr_empty(batch, _max):
        return {}, [x["url"] for x in batch]

    with mock.patch("articles.dedup.batch_is_summarized", return_value=set()), \
         mock.patch("videos.fetch.fetch_transcript", lambda url: None), \
         mock.patch("asr_pool.run_asr_batch", _asr_empty), \
         mock.patch.object(mr, "_summarize_video_item", lambda *a, **k: None):
        stats = mr.apply_summaries(list(items), obsidian=False, consume_prev_refetch=False)
    queued = json.loads(refetch.read_text(encoding="utf-8")) if refetch.exists() else None
    return stats, queued, capsys.readouterr().out


class TestAsrFailureBoundedRetry:
    def test_first_failure_is_requeued_with_counter(self, monkeypatch, tmp_path, capsys):
        """上一版的缺陷：回写不带 refetch_count，于是永远到不了上限。"""
        import monitors.run as mr
        stats, queued, out = _run_apply([_no_cc_video()], monkeypatch, tmp_path, capsys)
        assert queued and queued[0]["id"] == "BV1TESTNOSPEECH"
        assert queued[0]["refetch_count"] == 1
        assert stats["error"] == 1 and stats["refetch_pending"] == 1
        assert "[asr-fail]" in out and f"1/{mr.WECHAT_MAX_REFETCH}" in out
        assert "[asr-drop]" not in out

    def test_below_limit_still_retried(self, monkeypatch, tmp_path, capsys):
        stats, queued, out = _run_apply([_no_cc_video(refetch_count=1)], monkeypatch, tmp_path, capsys)
        assert queued[0]["refetch_count"] == 2
        assert stats["refetch_pending"] == 1 and "[asr-drop]" not in out

    def test_limit_reached_is_dropped_and_reported(self, monkeypatch, tmp_path, capsys):
        """连续 WECHAT_MAX_REFETCH 轮 ASR 无结果 → 移出重试队列，并在末尾上报原因。"""
        import monitors.run as mr
        stats, queued, out = _run_apply(
            [_no_cc_video(refetch_count=mr.WECHAT_MAX_REFETCH - 1)], monkeypatch, tmp_path, capsys)
        assert queued == []                          # 重试队列里没有它了
        assert stats["refetch_pending"] == 0 and stats["error"] == 1
        assert "[asr-drop]" in out and "ASR 无结果" in out
        assert "已移出重试队列" in out and "纯动画短片（无旁白）BV1TESTNOSPEECH" in out
        assert "ASR 兜底失败，入重试队列" not in out

    def test_mixed_batch_only_drops_the_exhausted_one(self, monkeypatch, tmp_path, capsys):
        import monitors.run as mr
        fresh = _no_cc_video("BV1FRESH")
        tired = _no_cc_video("BV1TIRED", refetch_count=mr.WECHAT_MAX_REFETCH - 1)
        stats, queued, out = _run_apply([fresh, tired], monkeypatch, tmp_path, capsys)
        assert [x["id"] for x in queued] == ["BV1FRESH"] and queued[0]["refetch_count"] == 1
        assert stats["refetch_pending"] == 1 and stats["error"] == 2
        assert "[asr-fail]" in out and "[asr-drop]" in out
        assert "纯动画短片（无旁白）BV1TIRED" in out   # 上报里点名被移出的那条


class TestDecideRetryOrDrop:
    def test_default_reason_keeps_wechat_wording(self):
        import monitors.run as mr
        decision, payload = mr._decide_retry_or_drop({"url": "u"}, 1)
        assert decision == "drop" and "抓取正文为空" in payload

    def test_custom_reason_receives_count(self):
        import monitors.run as mr
        assert mr._decide_retry_or_drop({"refetch_count": 2}, 3, drop_reason=lambda n: f"x{n}") == \
            ("drop", "x3")

    def test_retry_strips_content_and_counts(self):
        import monitors.run as mr
        decision, payload = mr._decide_retry_or_drop({"url": "u", "content": "正文"}, 3)
        assert decision == "retry" and payload == {"url": "u", "refetch_count": 1}

    def test_boundary_is_inclusive_at_limit(self):
        import monitors.run as mr
        below = mr._decide_retry_or_drop({"refetch_count": mr.WECHAT_MAX_REFETCH - 2},
                                          mr.WECHAT_MAX_REFETCH)[0]
        at = mr._decide_retry_or_drop({"refetch_count": mr.WECHAT_MAX_REFETCH - 1},
                                      mr.WECHAT_MAX_REFETCH)[0]
        assert (below, at) == ("retry", "drop")
