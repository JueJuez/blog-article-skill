"""按公众号笔记文件名解析日期（供 --client-backfill --since last / 缺口审计）。

笔记文件名形如 ``20261211_标题.md``（前缀是发布日），同一账号的笔记可能在多个子目录
（如 ``日更/``、``哥飞SEO教程/``）。只读：不改文件、不依赖当前工作目录。

目录约定（以实际库为准）：
- ``<vault>/【监控】/公众号/<账号>/``（哥飞、中金点睛等）
- ``<vault>/【监控】/<账号>/``（生财有术等）
"""
from __future__ import annotations

import re
from datetime import date
from pathlib import Path

_DATE_PREFIX = re.compile(r"^(\d{8})(?:_|-|\s)")


def account_note_dirs(vault: str | Path, account: str) -> list[Path]:
    """账号笔记目录候选；找不到返回空列表。"""
    base = Path(vault) / "【监控】"
    candidates = [base / "公众号" / account, base / account]
    found = [path for path in candidates if path.is_dir()]
    if found:
        return found
    if base.is_dir():
        # 兜底：两级目录下同名（例如 【监控】/公众号/<分类>/<账号>）。
        return [path for path in base.glob(f"*/{account}") if path.is_dir()]
    return []


def note_dates(vault: str | Path, account: str) -> list[date]:
    """该账号所有带 YYYYMMDD_ 前缀的笔记发布日期（升序、去重）。"""
    dates: set[date] = set()
    for root in account_note_dirs(vault, account):
        for path in root.rglob("*.md"):
            matched = _DATE_PREFIX.match(path.name)
            if not matched:
                continue
            raw = matched.group(1)
            try:
                dates.add(date(int(raw[:4]), int(raw[4:6]), int(raw[6:8])))
            except ValueError:
                continue
    return sorted(dates)


def note_date_bounds(vault: str | Path, account: str) -> tuple[date | None, date | None]:
    """(最早, 最新) 笔记发布日期；没有带日期前缀的笔记返回 (None, None)。"""
    dates = note_dates(vault, account)
    if not dates:
        return None, None
    return dates[0], dates[-1]


def gap_before(vault: str | Path, account: str,
               boundary: date) -> tuple[date, date, int] | None:
    """``boundary`` 之前最近的一段笔记空档，返回 (起点, 终点, 天数)。

    取「boundary 前最后一篇笔记 → boundary」这一段：它才是当前范围没覆盖到的那段
    （例如最近一篇笔记是 9-28、今天默认只补 30 天，空档就是 9-28→30 天前）。
    终点是 boundary（或最后一篇笔记）；空档实际覆盖 ``起点 .. 终点-1``。
    没有更早的笔记时返回 None。
    """
    dates = sorted(d for d in note_dates(vault, account) if d <= boundary)
    if not dates:
        return None
    points = sorted(set(dates) | {boundary})
    if len(points) < 2:
        return None
    start, end = points[-2], points[-1]
    days = (end - start).days
    return (start, end, days) if days > 0 else None
