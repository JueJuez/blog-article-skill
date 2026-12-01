"""PLAN-20260908 阶段4.3：系列课点名补齐命令（RED）。

行为：scripts/backfill_series.py —— 「补齐 <UP> 的系列课」给系列任一集 URL：
① 1 次 view API 列全集 → ② 登记表过滤已总结 → ③ D8 护栏（**真实抓取失败**累计 3 次转人工；
队列存量条目**只计 `report["in_queue"]`、不再计失败**——巡检并行消费，「排队」是常态，见 945c036）
→ ④ 剩余集逐条抓字幕入 pending_summaries 降级队列（folder=系列容器路由 + 第NN集_ 前缀 + prompt 预计算）
→ 子 Agent 消费。
"""
import json
import os
import sys
from unittest import mock

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

import scripts.backfill_series as bs  # noqa: E402
from shared.routing import MONITOR_ROOT  # noqa: E402
from prompts.templates import QUALITY_GATE_SELFCHECK  # noqa: E402
from prompts.provenance import text_hash  # noqa: E402

SEASON = "Penny的爬虫实战"
AUTHOR = "测试UP主"
EP_BVID = "BV1xx411c7mD"
SEASON_URL = f"https://www.bilibili.com/video/{EP_BVID}"
SERIES_FOLDER = f"{MONITOR_ROOT}/B站/{AUTHOR}/{SEASON}"


def _ep_urls() -> list:
    """_info(layout=(2,2)) 展开出的全集 URL（第 1 集即输入 URL）。"""
    return [SEASON_URL,
            "https://www.bilibili.com/video/BV002",
            "https://www.bilibili.com/video/BV003",
            "https://www.bilibili.com/video/BV004"]


def _info(layout=(2, 2)) -> dict:
    """view API mock 返回：layout 各 section 集数，第 1 集替换为输入 bvid。"""
    sections, n = [], 0
    for cnt in layout:
        sec = []
        for _ in range(cnt):
            n += 1
            sec.append({"bvid": f"BV{n:03d}"})
        sections.append({"episodes": sec})
    all_eps = [ep for s in sections for ep in s["episodes"]]
    all_eps[0]["bvid"] = EP_BVID
    return {"author": AUTHOR, "pubdate": 1700000000,
            "ugc_season": {"title": SEASON, "sections": sections}}


REGISTRY = {AUTHOR: {"platform": "bilibili", "monitored": True, "aliases": []}}


def _fake_transcript(url: str, fail_urls: set = None):
    """按 URL 返回字幕；fail_urls 中的 URL 返回 None（模拟抓取失败）。"""
    fail_urls = fail_urls or set()
    if url in fail_urls:
        return None
    n = url.rsplit("BV", 1)[-1].lstrip("0") or "1"
    return (f"标题{n}", [{"text": f"台词{n}"}], AUTHOR)


def _read_json(path) -> list:
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        return json.load(f)



def _fake_save_raw(content: str, title: str, tmp_dir: str) -> str:
    """按 save_raw_content_to_file 真实行为落盘：4 行暂存头 + 正文（hash 口径回归的落点）。"""
    from datetime import datetime
    path = os.path.join(tmp_dir, f"raw_{abs(hash(title))}.md")
    lines = ["> 原始文章内容（自动暂存）", f"> 标题：{title}",
             f"> 时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}", "", "---", ""]
    header = "\n".join(lines)
    with open(path, "w", encoding="utf-8") as f:
        f.write(header + content)
    return path
    with open(path, "w", encoding="utf-8") as f:
        f.write(header + content)
    return path


def _common_patches(tmp_dir: str, ep2_hit: bool, info: dict, fail_urls: set = None):
    """公共 mock 面：返回 (patch 上下文列表构造器, 待解包 mock 对象字典)。"""
    hit = {_ep_urls()[1]} if ep2_hit else set()
    ctx = [
        mock.patch.dict(os.environ, {"MON_PENDING_SUMMARY_PATH":
                                     os.path.join(tmp_dir, "pending.json")}),
        mock.patch.object(bs, "FAILURES_PATH",
                          os.path.join(tmp_dir, "failures.json")),
        mock.patch("videos.fetch._bili_get_video_info", return_value=info),
        mock.patch("videos.fetch.fetch_transcript",
                   side_effect=lambda u: _fake_transcript(u, fail_urls)),
        mock.patch("articles.main.save_raw_content_to_file",
                   side_effect=lambda content, title="", prefix="_raw_":
                       _fake_save_raw(content, title, tmp_dir)),
        mock.patch("articles.dedup.batch_is_summarized", return_value=hit),
        mock.patch("shared.routing.load_account_registry", return_value=REGISTRY),
        mock.patch("shared.routing.load_node_registry", return_value={}),
    ]
    return ctx


def test_backfill_lists_season_filters_registry_and_enqueues(tmp_path):
    """正常主流程：列全集 → 已登记过滤 → 剩余抓字幕入队（容器路由+前缀+prompt）。"""
    urls = _ep_urls()
    ctx = _common_patches(str(tmp_path), ep2_hit=True, info=_info())
    for c in ctx:
        c.start()
    try:
        report = bs.backfill_series([SEASON_URL], gap=0)
    finally:
        for c in reversed(ctx):
            c.stop()
    assert report["episodes"] == 4
    assert report["skip_summarized"] == 1
    assert report["queued"] == 3
    pending = _read_json(os.path.join(str(tmp_path), "pending.json"))
    assert len(pending) == 3
    assert urls[1] not in [p["url"] for p in pending]  # 已登记集不入队
    first = pending[0]
    assert first["url"] == urls[0]
    assert first["title"].startswith("第01集_")
    assert first["folder"] == SERIES_FOLDER  # 系列容器路由（监控 UP）
    assert first["raw_file"]
    assert QUALITY_GATE_SELFCHECK and first["prompt"].endswith(QUALITY_GATE_SELFCHECK)
    assert first["note_type"]
    assert first["generation_context"]["type_origin"] == "auto"
    assert first["generation_context"]["note_type"] == first["note_type"]
    assert first["generation_context"]["prompt_sha256"] == text_hash(first["prompt"])
    with open(first["raw_file"], "w", encoding="utf-8") as f:
        f.write("台词1")
    from scripts.filter_pending import refresh_prompt
    assert refresh_prompt(first) in ("refreshed", "kept")


def test_fail_limit_moves_episode_to_manual_review(tmp_path):
    """D8：账本 fail_count=3 → 不抓字幕不入队进转人工；fail_count=1 对比组正常重试。"""
    urls = _ep_urls()
    fails = os.path.join(str(tmp_path), "failures.json")
    with open(fails, "w", encoding="utf-8") as f:
        json.dump({urls[0]: {"fail_count": 3, "last_error": "历史失败"},
                   urls[2]: {"fail_count": 1, "last_error": "历史失败"}}, f)
    ctx = _common_patches(str(tmp_path), ep2_hit=False, info=_info())
    for c in ctx:
        c.start()
    try:
        report = bs.backfill_series([SEASON_URL], gap=0)
    finally:
        for c in reversed(ctx):
            c.stop()
    manual_urls = [m["url"] for m in report["manual"]]
    assert urls[0] in manual_urls
    pending = _read_json(os.path.join(str(tmp_path), "pending.json"))
    assert urls[0] not in [p["url"] for p in pending]
    assert report["queued"] == 3  # ep2 与 ep3（fail_count=1<3 继续重试）、ep4 均入队
    assert len(_read_json(os.path.join(str(tmp_path), "pending.json"))) == 3


def test_transcript_failure_bumps_ledger_and_continues(tmp_path):
    """边界：抓字幕失败 → 账本 +1（不入队），本轮继续处理其余集。"""
    urls = _ep_urls()
    ctx = _common_patches(str(tmp_path), ep2_hit=False, info=_info(),
                          fail_urls={urls[0]})
    for c in ctx:
        c.start()
    try:
        report = bs.backfill_series([SEASON_URL], gap=0)
    finally:
        for c in reversed(ctx):
            c.stop()
    with open(os.path.join(str(tmp_path), "failures.json"), encoding="utf-8") as f:
        fails = json.load(f)
    assert fails[urls[0]]["fail_count"] == 1
    assert fails[urls[0]]["last_error"]
    assert report["failed"] == 1
    assert report["queued"] == 3  # 其余 3 集不受影响
    pending = _read_json(os.path.join(str(tmp_path), "pending.json"))
    assert urls[0] not in [p["url"] for p in pending]


def test_queued_but_not_summarized_counted_not_penalized(tmp_path):
    """D8 修订（行为变更见 945c036）：队列已有条目 → **不再计失败**，只计入 in_queue。

    背景：backfill 现按巡检节奏反复跑、与队列消费**并行**，「在队列等消费」是常态；
    旧逻辑每轮 bump 会把正常排队的集误推成 3 次转人工。故改为只计数不入账。
    ⚠️ 真实抓取失败仍走 bump_failure 并达 3 转人工（覆盖见 test_fetch_failure 类用例），
    本用例锁的是「排队 ≠ 失败」这条边界，防止有人把 D8 惩罚加回去。
    """
    urls = _ep_urls()
    fails = os.path.join(str(tmp_path), "failures.json")
    with open(fails, "w", encoding="utf-8") as f:
        json.dump({urls[0]: {"fail_count": 2, "last_error": "上轮失败"}}, f)
    with open(os.path.join(str(tmp_path), "pending.json"), "w", encoding="utf-8") as f:
        json.dump([{"url": urls[0], "title": "第01集_旧条目"}], f)
    ctx = _common_patches(str(tmp_path), ep2_hit=False, info=_info())
    for c in ctx:
        c.start()
    try:
        report = bs.backfill_series([SEASON_URL], gap=0)
    finally:
        for c in reversed(ctx):
            c.stop()
    with open(fails, encoding="utf-8") as f:
        fails_now = json.load(f)
    assert fails_now[urls[0]]["fail_count"] == 2      # 不变：排队不算失败
    assert report["in_queue"] == 1                    # 但要有可见性
    assert urls[0] not in [m["url"] for m in report["manual"]]   # 不转人工
    pending = _read_json(os.path.join(str(tmp_path), "pending.json"))
    assert len(pending) == 4  # 旧条目保留，ep1 不重复入队，新增 ep2/ep3/ep4 三条


# ---------------------------------------------------------------------------
# 分P系列课兜底（2026-11-06）：无 ugc_season、单 BV 多分P（如搬运书课）
# ---------------------------------------------------------------------------

def _pages_info(pages: int = 3, title: str = "《测试书课》") -> dict:
    """view API mock 返回：无 ugc_season、多分P。"""
    return {"author": AUTHOR, "pubdate": 1700000000, "title": title,
            "pages": [{"cid": 900 + i, "page": i + 1, "part": f"第{i + 1}节"}
                      for i in range(pages)],
            "ugc_season": None}


def test_multipage_fallback_expands_pages(tmp_path):
    """无合集的多P视频 → 按分P展开成系列课：series=视频标题剥整包《》，
    每P一条（ep_index=P号、url 带 ?p=N、publish_time=视频级 pubdate）；
    单P无合集仍是「非系列」（不误展开）。"""
    ctx = _common_patches(str(tmp_path), ep2_hit=False, info=_pages_info())
    for c in ctx:
        c.start()
    try:
        season = bs.list_season_episodes(SEASON_URL)
        assert season["season_title"] == "测试书课"          # 整包《》剥掉
        assert season["author"] == AUTHOR
        assert [e["ep_index"] for e in season["episodes"]] == [1, 2, 3]
        assert [e["url"] for e in season["episodes"]] == [
            f"{SEASON_URL}?p={n}" for n in (1, 2, 3)]
        assert all(e["publish_time"] == 1700000000 for e in season["episodes"])

        report = bs.backfill_series([SEASON_URL], gap=0)
    finally:
        for c in reversed(ctx):
            c.stop()
    assert report["series"] == 1
    assert report["queued"] == 3
    pending = _read_json(os.path.join(str(tmp_path), "pending.json"))
    assert [p["url"] for p in pending] == [f"{SEASON_URL}?p={n}" for n in (1, 2, 3)]
    first = pending[0]
    assert first["title"].startswith("第01集_")
    assert first["folder"] == f"{MONITOR_ROOT}/B站/{AUTHOR}/测试书课"
    assert first["publish_time"] == 1700000000

    # 对照：单P无合集 → 非系列（list_season_episodes 返回 None）
    with mock.patch("videos.fetch._bili_get_video_info",
                    return_value=_pages_info(pages=1, title="单P视频")):
        assert bs.list_season_episodes(SEASON_URL) is None


def test_author_override_files_under_lecturer(tmp_path):
    """--author 覆盖：入队条目作者/标签/容器用讲师名（搬运课挂夏鹏本鹏名下）；
    源 UP 不变（排除名单守卫仍按真实作者判定）。"""
    reg = {**REGISTRY, "夏鹏本鹏": {"platform": "bilibili", "monitored": True,
                                    "aliases": []}}
    ctx = _common_patches(str(tmp_path), ep2_hit=False, info=_pages_info())
    ctx.append(mock.patch("shared.routing.load_account_registry", return_value=reg))
    for c in ctx:
        c.start()
    try:
        report = bs.backfill_series([SEASON_URL], gap=0, author_override="夏鹏本鹏")
    finally:
        for c in reversed(ctx):
            c.stop()
    assert report["queued"] == 3
    pending = _read_json(os.path.join(str(tmp_path), "pending.json"))
    for p in pending:
        assert p["author"] == "夏鹏本鹏"
        assert p["tags"] == ["夏鹏本鹏"]
        assert p["folder"] == f"{MONITOR_ROOT}/B站/夏鹏本鹏/测试书课"


def test_entry_hash_covers_raw_file_content(tmp_path):
    """hash 口径回归（2026-11-06 修）：backfill 入队条目的 source_sha256 必须覆盖
    raw 文件**整文件内容**（含暂存头）——save_pending 回读整文件复算，按纯文本算
    必报 PROVENANCE_MISMATCH（monitors 口径是落盘回读全文再 dispatch）。"""
    ctx = _common_patches(str(tmp_path), ep2_hit=False, info=_pages_info())
    for c in ctx:
        c.start()
    try:
        report = bs.backfill_series([SEASON_URL], gap=0)
    finally:
        for c in reversed(ctx):
            c.stop()
    assert report["queued"] == 3
    pending = _read_json(os.path.join(str(tmp_path), "pending.json"))
    from prompts.provenance import validate_dispatch
    for entry in pending:
        validate_dispatch(entry)  # source_text=None → 回读 raw_file 整文件复算，不抛即过
        assert entry["generation_context"]["prompt_sha256"] == entry["generation_context"]["prompt_sha256"]
        with open(entry["raw_file"], encoding="utf-8") as f:
            from prompts.provenance import text_hash
            assert entry["generation_context"]["source_sha256"] == text_hash(f.read())
