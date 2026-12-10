# -*- coding: utf-8 -*-
"""scys 死源（帖子页打不开）判定与台账：抓取端与队列清洗端共用的单一口径。

现象（2026-10-25、2026-12-01 两次实踩）：列表接口正常返回帖子，打开详情页却拿不到
正文——SPA 的页面标题停在站点默认值「生财官网·会员主题贴」，正文只剩导航菜单 +
「暂时无法打开这篇内容」。这种外壳无法总结，过去会原样进待总结队列并永久滞留
（topicId 已记 done 不会重抓，队列条目也没有人能总结）。

判据三条全中才算死源，任一不中一律不当（宁可留着让人看见，不静默丢）：
  1. 页面标题 == 站点默认标题（正常帖由前端替换成帖子标题）；
  2. 正文 < DEAD_BODY_MAX_CHARS；
  3. 正文不含登录墙标记——那是登录态问题，要停下来登录，不能当死帖丢。

处置（用户 2026-12-06 授权自动清理、不再逐条询问）：记 done 防重抓、不入待总结
队列、追加一行台账留痕。连续多篇打不开视为会话/站点级异常而非个别死帖，由抓取端
中止本域本轮并告警，交人核对。
"""
from __future__ import annotations

import json
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LEDGER_PATH = ROOT / "notes" / "_scraped" / "scys" / "dead_sources.jsonl"

SCYS_DEFAULT_TITLE = "生财官网·会员主题贴"
DEAD_BODY_MAX_CHARS = 300  # 与落盘门禁 MIN_WORDS 同值：低于它的外壳不可能成稿
LOGIN_MARKERS = ("立即登录", "登录后查看", "请登录", "成为会员", "开通会员", "订阅后")
_DEAD_PAGE_TEXTS = ("暂时无法打开这篇内容", "内容不存在")


def dead_source_reason(title: str, body: str) -> str | None:
    """是死源返回死因文案，否则返回 None。"""
    body = body or ""
    if (title or "").strip() != SCYS_DEFAULT_TITLE:
        return None
    if any(m in body for m in LOGIN_MARKERS):
        return None
    if len(body.strip()) >= DEAD_BODY_MAX_CHARS:
        return None
    hit = next((t for t in _DEAD_PAGE_TEXTS if t in body), "")
    return f"页面打不开（{hit}）" if hit else "页面未加载（默认标题且正文过短）"


def dead_record(*, topic_id, url, title, reason, by, list_title: str = "",
                project: str = "") -> dict:
    """台账行（也是 filter_pending 报告里的 dead_dropped 条目）。"""
    return {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "topicId": str(topic_id),
            "url": url, "title": title, "list_title": list_title,
            "project": project, "reason": reason, "by": by}


def append_dead_ledger(record: dict, path=None) -> bool:
    """台账追加一行；写失败只返回 False，不影响主流程。"""
    target = Path(path) if path else LEDGER_PATH
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
        return True
    except OSError:
        return False


def _raw_title(text: str) -> str:
    first = text.split("\n", 1)[0]
    return first[2:].strip() if first.startswith("# ") else ""


def _raw_body(text: str) -> str:
    """剥掉 write_output 的文件头（标题行 + 来源/抓取时间/渠道引用块 + `---`），取正文。"""
    _, sep, body = text.partition("\n---\n")
    return body if sep else text


def dead_queue_entry(entry: dict) -> dict | None:
    """待总结队列条目是否为死源外壳；是则返回台账行，否则 None。

    只读。原文文件缺失/不可读时无法核对，按「不是死源」处理（不丢）。
    """
    path = entry.get("output") or entry.get("raw_file")
    if not path:
        return None
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None
    title = entry.get("title") or _raw_title(text)
    reason = dead_source_reason(title, _raw_body(text))
    if not reason:
        return None
    return dead_record(topic_id=entry.get("topicId", ""), url=entry.get("url", ""),
                       title=title, reason=reason, by="filter_pending",
                       project=entry.get("project", ""))
