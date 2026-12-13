"""shared/note_dates.py：按笔记文件名解析日期与空档（--since last 用）。"""
from datetime import date

from shared.note_dates import account_note_dirs, gap_before, note_date_bounds, note_dates


def _write(root, rel):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x", encoding="utf-8")


def test_note_dates_reads_wechat_account_folder(tmp_path):
    vault = tmp_path / "vault"
    _write(vault, "【监控】/公众号/测试号/日更/20261211_最新.md")
    _write(vault, "【监控】/公众号/测试号/日更/20260928_最早.md")
    _write(vault, "【监控】/公众号/测试号/README.md")
    _write(vault, "【监控】/公众号/测试号/日更/20261340_坏日期.md")

    assert note_dates(vault, "测试号") == [date(2026, 9, 28), date(2026, 12, 11)]
    assert note_date_bounds(vault, "测试号") == (date(2026, 9, 28), date(2026, 12, 11))


def test_note_dates_reads_other_monitor_folder(tmp_path):
    vault = tmp_path / "vault"
    _write(vault, "【监控】/生财有术/20260101_一篇文章.md")

    assert account_note_dirs(vault, "生财有术") == [vault / "【监控】" / "生财有术"]
    assert note_date_bounds(vault, "生财有术") == (date(2026, 1, 1), date(2026, 1, 1))


def test_note_dates_missing_account_returns_empty(tmp_path):
    assert note_date_bounds(tmp_path / "vault", "不存在") == (None, None)
    assert note_dates(tmp_path / "vault", "不存在") == []


def test_gap_before_uses_the_gap_before_boundary(tmp_path):
    vault = tmp_path / "vault"
    for stamp in ("20260115", "20260722", "20260928", "20261211"):
        _write(vault, f"【监控】/公众号/测试号/日更/{stamp}_x.md")

    # --since last：边界是最新笔记 12-11；它前面最近的笔记是 9-28 → 空档 9-28..12-10
    assert gap_before(vault, "测试号", date(2026, 12, 11)) == (
        date(2026, 9, 28), date(2026, 12, 11), 74)
    # 默认 30 天（边界 11-13）：只看到边界前的笔记，空档 9-28..11-12
    assert gap_before(vault, "测试号", date(2026, 11, 13)) == (
        date(2026, 9, 28), date(2026, 11, 13), 46)
    # 边界正好是一篇笔记：空档是上一篇→这一篇
    assert gap_before(vault, "测试号", date(2026, 9, 28)) == (
        date(2026, 7, 22), date(2026, 9, 28), 68)
    # 边界紧挨着最新笔记：空档只有 1 天
    assert gap_before(vault, "测试号", date(2026, 9, 29)) == (
        date(2026, 9, 28), date(2026, 9, 29), 1)
    # 边界之前没有笔记
    assert gap_before(vault, "测试号", date(2026, 1, 1)) is None
