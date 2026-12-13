"""monitors/wechat_client.py — 微信公众号客户端监控源（2026-12-11）。

数据源不是接口，而是 Windows 微信桌面客户端（`wechat-content` 的 client 通道）：
  1. 搜一搜结果页点公众号卡 → 公众号主页；
  2. 首跑默认跨页抓最近 N 篇（N=WECHAT_CLIENT_FIRST_RUN_LIMIT，默认 20）并交给
     apply_summaries；URL 已在总结登记表的条目不重复入队（存量排除）。
     baseline_only=True 可恢复“只写首屏 baseline/seen、不产条目”的旧行为；
  3. 增量从顶部逐页扫，遇到 baseline/seen 标题即视为“已到上次边界”；
  4. 对未见标题逐篇 `open --title --copy-url --close` 取 mp 直链，再复用
     `monitors/run.py:apply_summaries` 的 article 管线抓正文/总结/落盘。

2026-12-12 起默认走 collect 流程（WECHAT_CLIENT_FLOW=collect，先数后取）：
  search → `open --collect` 只滚不点拿逐屏清单 → 项目侧把逐屏条目合并成有序清单、
  日期接龙、定计划（首跑 / 增量 / 按日期补齐）→ 再按块批量取链接。上面 1–4 描述的是
  旧流程（WECHAT_CLIENT_FLOW=legacy），真机验收通过前原样保留、可随时回退。

硬边界：
  - 必须 Windows 前台微信窗口；运行期间不能同时用鼠标键盘；只用于人工触发的
    `run.py --mode wechat-client`，不进入 `--mode auto` / `--parallel`。
  - 只读：只点击/按键/滚轮/复制链接，不改窗口尺寸、不发布、不留言。
  - 标题是弱去重键（客户端列表没有文章 ID/URL）；标题被改/OCR 截断时可能重复打开，
    最终由落盘 URL 去重兜底。只有拿到合法 mp URL 且 verified/closed 才 mark_seen。
"""
from __future__ import annotations

import calendar
import json
import os
import re
import time
from datetime import date, datetime, timedelta

from monitors.state import get_seen, mark_seen
from shared import wechat_skills as wx

# 首跑默认抓最近 N 篇（跨页；--client-baseline-only 时只写首屏 baseline）
WECHAT_CLIENT_FIRST_RUN_LIMIT = int(os.environ.get("WECHAT_CLIENT_FIRST_RUN_LIMIT", "20"))
# 单号单次增量最多翻多少页（1 页约 20 条；20 页≈400 条，防 UI 失控）
WECHAT_CLIENT_MAX_PAGES = int(os.environ.get("WECHAT_CLIENT_MAX_PAGES", "20"))
# 每页返回的候选条数 / 标题最短长度（与技能默认对齐）
WECHAT_CLIENT_PAGE_ITEMS = int(os.environ.get("WECHAT_CLIENT_PAGE_ITEMS", "20"))
WECHAT_CLIENT_MIN_TITLE_LEN = int(os.environ.get("WECHAT_CLIENT_MIN_TITLE_LEN", "8"))
# 号间/篇间停顿（秒），给微信 UI 与 OCR 留出稳定时间
WECHAT_CLIENT_ACCOUNT_GAP = float(os.environ.get("WECHAT_CLIENT_ACCOUNT_GAP", "3"))
WECHAT_CLIENT_ARTICLE_GAP = float(os.environ.get("WECHAT_CLIENT_ARTICLE_GAP", "2"))
# 连续多少篇失败即中止该号（窗口/OCR 可能已异常，继续点只会更乱）。
# 2026-12-12 默认 2 → 4：新流程里「批量中途没执行到的篇」不再算失败，剩下的大多是
# 「关上一篇后视口变了 → 主页未找到标题」这类单篇失败，2 篇就连坐整号过于激进。
WECHAT_CLIENT_MAX_ARTICLE_FAILS = int(os.environ.get("WECHAT_CLIENT_MAX_ARTICLE_FAILS", "4"))
# 焦点/遮挡类失败的有界重试次数（P0）；只在可恢复错误上重试，不掩盖真实异常。
WECHAT_CLIENT_FOCUS_RETRIES = int(os.environ.get("WECHAT_CLIENT_FOCUS_RETRIES", "2"))
# 运行期把微信窗口置顶（P0）；显式 0 可关闭。
WECHAT_CLIENT_TOPMOST = os.environ.get("WECHAT_CLIENT_TOPMOST", "1") != "0"
# 点账号卡时按 Ctrl（实验项，默认关）：微信主页更像同窗口导航而非新标签，
# 保住搜一搜窗口靠 search 的后退恢复，不靠 Ctrl+Click。
WECHAT_CLIENT_CTRL_CLICK = os.environ.get("WECHAT_CLIENT_CTRL_CLICK", "0") != "0"

# ---------------------------------------------------------------------------
# 2026-12-12 collect 新流程（先数后取）与按日期补齐
# ---------------------------------------------------------------------------
# 流程：collect（默认）= 只滚不点拿清单 → 项目侧定计划 → 再批量取链接；
#       legacy = 2026-12-11 的旧流程（原样保留，WECHAT_CLIENT_FLOW=legacy 回退）。
WECHAT_CLIENT_FLOW = os.environ.get("WECHAT_CLIENT_FLOW", "collect").strip().lower() or "collect"
# 一次批量取链接调用的篇数上限；超出的分块，后续块用 --no-top 接着上一块往下找
WECHAT_CLIENT_BATCH_CHUNK = int(os.environ.get("WECHAT_CLIENT_BATCH_CHUNK", "40"))
# 增量 / 首跑一次 collect 最多扫多少屏（1 屏约 20 条）
WECHAT_CLIENT_COLLECT_SCREENS = int(os.environ.get("WECHAT_CLIENT_COLLECT_SCREENS", "12"))
# 按日期补齐一次 collect 最多扫多少屏（够不够以技能返回的 stopped_because 自报）
WECHAT_CLIENT_BACKFILL_SCREENS = int(os.environ.get("WECHAT_CLIENT_BACKFILL_SCREENS", "200"))
# collect 原始条数上限。相邻屏有重叠、原始条数多于合并后的清单，所以取得宽松：
# 实际闸门是屏数；真撞到会以 stopped_because=max_items 告警。
WECHAT_CLIENT_COLLECT_MAX_ITEMS = int(os.environ.get("WECHAT_CLIENT_COLLECT_MAX_ITEMS", "10000"))
# 一次批量里最多向下滚多少屏找标题（透传技能 --max-scroll-down）
WECHAT_CLIENT_MAX_SCROLL_DOWN = int(os.environ.get("WECHAT_CLIENT_MAX_SCROLL_DOWN", "12"))
# 补齐断点文件（按账号记录 since/until、已取、失败、是否完成）；env 可覆盖
WECHAT_CLIENT_BACKFILL_STATE = os.environ.get("WECHAT_CLIENT_BACKFILL_STATE") or os.path.join(
    os.path.dirname(os.path.abspath(__file__)), ".wxclient_backfill.json")
# UIA 探针（默认关）：1 时把探针文件路径传给 collect，落在 %LOCALAPPDATA%\wechat-content\logs\
WECHAT_CLIENT_UIA_PROBE = os.environ.get("WECHAT_CLIENT_UIA_PROBE", "0") == "1"
# --client-backfill 没给 --since 时的默认窗口（天）
WECHAT_CLIENT_BACKFILL_DAYS = int(os.environ.get("WECHAT_CLIENT_BACKFILL_DAYS", "30"))
# 补齐停滚 token 的生成上限：相对 token（N天前）最多生成到多少天
STOP_DATE_MAX_DAYS = 400
# 列表「N个月前」按多少天折算。只是近似值——精确筛选在下游用正文页的真实发布时间。
LIST_MONTH_DAYS = 30

_FOCUS_MARKERS = (
    "失去焦点", "不在前台", "未取得前台焦点", "找不到可操作的微信主窗口",
    "未识别到搜索框", "窗口未取得前台", "微信窗口已失去焦点",
)


def _is_focus_error(exc: BaseException) -> bool:
    text = str(exc or "")
    return any(marker in text for marker in _FOCUS_MARKERS)

_MP_URL_RE = re.compile(r"^https?://mp\.weixin\.qq\.com/s")
_TIME_RE = re.compile(
    r"^(?:\d+(?:分钟|小时|天|周|个月)前|昨天|今天|前天|"
    r"\d{1,2}月\d{1,2}日|\d{4}[-/]\d{1,2}[-/]\d{1,2})$"
)
_META_RE = re.compile(r"^(?:\d+(?:阅读|赞|分享|留言)|个内容|置顶|原创内容|视频号)$")
_META_EXACT = {"全部", "文章", "视频号", "关注", "原创内容", "置顶", "阅读", "赞", "分享", "留言"}


class WechatClientError(RuntimeError):
    """客户端监控的单号失败；由 discover 记入 health，不崩整轮。"""


class WechatClientUnavailable(WechatClientError):
    """微信窗口/技能不可用；本轮所有号停手，不做任何点击。"""


class WechatClientRoundStop(WechatClientUnavailable):
    """本轮立即停手（如 WX_NO_SEARCH_WINDOW：微信收在托盘、搜一搜窗口没出现）。

    继承 Unavailable 是为了不被 _retry_focus 当成可重试错误；本轮后续账号全部 skipped。
    ``kind`` 是记进 health 的错误类别，``hint`` 是给用户的可操作提示。
    """

    def __init__(self, message: str, kind: str = "no_search_window", hint: str = ""):
        super().__init__(message)
        self.kind = kind
        self.hint = hint or NO_SEARCH_WINDOW_HINT


class WechatClientSkip(WechatClientError):
    """该号跳过：不改 state、不重试（进错号 / 进了视频号 / 找不到账号卡）。

    ``kind`` 取 identity / video_channel / card_not_found；本号已取到的结果一律丢弃。
    """

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


def _norm_title(title: str) -> str:
    """判重用规范化：必须用 articles.dedup 的实现，不能用 shared.title_norm。"""
    try:
        from articles.dedup import normalize_title_for_match
        return normalize_title_for_match(title or "")
    except Exception:
        return re.sub(r"[\s\W_]+", "", title or "").lower()


def _is_title(text: str) -> bool:
    t = (text or "").strip()
    if len(t) < WECHAT_CLIENT_MIN_TITLE_LEN:
        return False
    compact = re.sub(r"\s+", "", t)
    if not compact:
        return False
    if compact in _META_EXACT:
        return False
    if re.match(r"^全部.*文章", compact):
        return False
    if _TIME_RE.match(compact) or _META_RE.match(compact):
        return False
    return True


def _parse_items(payload: dict, account: str, health: dict | None = None) -> list[dict]:
    """技能 JSON → [{text, norm, pinned}]；按 norm 去重并保留页面顺序。

    付费文章（列表带「付费」标记）跳过：正文不可见，抓了也无法总结（2026-12-11）。
    """
    out: list[dict] = []
    seen: set[str] = set()
    for raw in (payload or {}).get("items") or []:
        if not isinstance(raw, dict):
            continue
        text = str(raw.get("text") or "").strip()
        if not _is_title(text) or text == account:
            continue
        if raw.get("paid"):
            if health is not None:
                health["paid_skip"] = int(health.get("paid_skip") or 0) + 1
            continue
        norm = _norm_title(text)
        if not norm or norm in seen:
            continue
        seen.add(norm)
        out.append({"text": text, "norm": norm, "pinned": bool(raw.get("pinned"))})
    return out


def _source_key(entry: dict) -> str:
    ident = (entry.get("share_url") or entry.get("mp_id") or entry.get("name") or "").strip()
    return f"wxclient:{ident}"


def _get_baseline(state: dict, key: str) -> list[str]:
    src = (state.get("sources") or {}).get(key) or {}
    return [str(x) for x in (src.get("baseline") or []) if str(x).strip()]


def _set_baseline(state: dict, key: str, titles: list[str]) -> None:
    src = state.setdefault("sources", {}).setdefault(key, {})
    src["baseline"] = list(dict.fromkeys(titles))


def _touch(state: dict, key: str) -> None:
    state.setdefault("sources", {}).setdefault(key, {})["last_check"] = int(time.time())


class ClientRunner:
    """对 shared.wechat_skills 客户端函数的薄封装；测试注入 FakeRunner。"""

    def available(self) -> None:
        info = wx.client_check()
        client = info.get("client") or {}
        windows = client.get("windows") or {}
        if not (client.get("windows_ok") or windows.get("ok")):
            raise WechatClientUnavailable(
                f"微信窗口不可用（{windows.get('raw') or windows.get('error') or '未检测到'}）"
            )
        self._check = info

    def prepare(self) -> None:
        """清理上一轮/手工遗留的 AppEx 窗口，避免搜索脚本按面积选中旧主页。"""
        try:
            info = wx.client_check()
            windows = (info.get("client") or {}).get("windows") or {}
            appex = windows.get("appex") or []
            for _ in range(min(3, len(appex))):
                try:
                    wx.client_close_window()
                except Exception:
                    break
        except Exception:
            pass

    def preflight(self) -> dict:
        """开跑前检查窗口可见/未最小化/尺寸正常；不点击。"""
        info = wx.client_preflight(getattr(self, "_check", None))
        if not info.get("ok"):
            raise WechatClientUnavailable(str(info.get("reason") or "微信窗口不可用"))
        return info

    def ensure_search(self) -> dict:
        """确保有可复用的搜一搜窗口（P0：不再每次从主窗口搜索框进）。"""
        return wx.client_ensure_search(topmost=WECHAT_CLIENT_TOPMOST, no_text=True)

    def search_account(self, name: str) -> dict:
        # read_text=False：只用 UIA 标签页标题确认结果页，不读全文（省时且稳）。
        return wx.client_search_account(
            name, topmost=WECHAT_CLIENT_TOPMOST, read_text=False,
        )

    def open_account(self, name: str) -> dict:
        return wx.client_open_account(
            name, max_items=WECHAT_CLIENT_PAGE_ITEMS,
            min_title_len=WECHAT_CLIENT_MIN_TITLE_LEN,
            topmost=WECHAT_CLIENT_TOPMOST,
            ctrl_click=WECHAT_CLIENT_CTRL_CLICK,
        )

    def page(self, page: int) -> dict:
        if page <= 0:
            return wx.client_list_home(
                max_items=WECHAT_CLIENT_PAGE_ITEMS,
                min_title_len=WECHAT_CLIENT_MIN_TITLE_LEN,
            )
        return wx.client_scroll_home(
            page, max_items=WECHAT_CLIENT_PAGE_ITEMS,
            min_title_len=WECHAT_CLIENT_MIN_TITLE_LEN,
        )

    def scroll_next(self, steps: int = 4) -> dict:
        """原地向下滚一屏（不回顶部）：逐屏采集，避免来回上移下移。"""
        return wx.client_scroll_next(
            steps=steps, max_items=WECHAT_CLIENT_PAGE_ITEMS,
            min_title_len=WECHAT_CLIENT_MIN_TITLE_LEN,
        )

    def open_article(self, title: str) -> dict:
        return wx.client_open_article(title)

    def open_articles(self, titles: list[str], page: int = 0, *, profile_title: str = "",
                      allow_scroll_down: bool = False, no_top: bool = False,
                      max_scroll_down: int | None = None) -> dict:
        """单进程批量取链接（P1）；失败时返回技能的部分结果。

        2026-12-12 新增关键字参数：旧流程仍按位置调用（titles, page），命令行与原来一致；
        collect 流程显式传 profile_title / allow_scroll_down / no_top。
        """
        return wx.client_open_articles(
            titles, page=page, topmost=WECHAT_CLIENT_TOPMOST, skip_text=True,
            profile_title=profile_title, allow_scroll_down=allow_scroll_down, no_top=no_top,
            max_scroll_down=(WECHAT_CLIENT_MAX_SCROLL_DOWN if max_scroll_down is None
                             else max_scroll_down),
        )

    def collect(self, name: str, *, max_screens: int, max_items: int,
                stop_date_tokens=(), uia_probe_out: str = "") -> dict:
        """只滚不点、逐屏返回主页清单（2026-12-12）；跨屏合并由本模块 merge_screens 做。"""
        return wx.client_collect(
            name, max_screens=max_screens, max_items=max_items,
            stop_date_tokens=list(stop_date_tokens or ()),
            min_title_len=WECHAT_CLIENT_MIN_TITLE_LEN,
            topmost=WECHAT_CLIENT_TOPMOST, uia_probe_out=uia_probe_out,
        )

    def untop(self) -> dict:
        return wx.client_untop()

    def close_window(self) -> dict:
        return wx.client_close_window()

    def close_profile_tab(self) -> dict:
        """关闭当前公众号主页标签，留下搜一搜结果页给下一个号复用。"""
        return wx.client_close_tab()

    def restore_search_tab(self) -> dict:
        """失败/成功后恢复到搜一搜标签，避免遗留文章/主页标签阻断下一次搜索。"""
        return wx.client_restore_search()


def _new_health() -> dict:
    return {
        "ok": 0,
        "new": 0,
        "baseline": [],
        "errors": [],
        "warnings": [],
        "skipped": [],
        "pages": 0,
        "opened": 0,
        "first_run": 0,
        "stock_skip": 0,
        "paid_skip": 0,
        "elapsed": 0.0,
        # ---- 2026-12-12 collect 新流程 ----
        "dup_skip": 0,           # 同一轮里重复取到同一 URL 的篇（只入队一次）
        "calls": 0,              # 本轮技能调用次数
        "flow": "",              # 实际走的流程：collect / legacy
        "count_only": False,     # 纯计数/预览：不打开文章、不改 state
        "backfill_mode": False,  # 按日期补齐
        "backfill_state": "",    # 补齐断点文件路径（自报）
        "screens": 0,            # collect 一共扫了多少屏
        "merged": 0,             # 合并后的清单条数
        "gap_risk": [],          # 找不到相邻屏重叠的屏号（可能漏段）
        "plans": [],             # 每号的计划（预览打印用）
        "backfill": {},          # 补齐汇总 {账号: {in_range, collected_prev, newly, failed, remaining}}
        "config": {},            # 关键常量自报
        "timings": {"search": 0.0, "account": 0.0, "batch": 0.0, "pages": 0.0,
                    "collect": 0.0, "batch_open": 0.0, "batch_copy": 0.0, "batch_close": 0.0,
                    "restore": 0.0},
        "accounts_detail": [],
    }


# 耗时段的 (timings 键, 显示名)，按此顺序显示；有值才显示（2026-12-12）
_TIMING_LABELS = (
    ("search", "搜索"), ("collect", "清单"), ("account", "主页"),
    ("batch_open", "开"), ("batch_copy", "拷"), ("batch_close", "关"), ("batch", "取链接"),
    ("pages", "翻页"), ("restore", "恢复"),
)


def format_health(health: dict) -> str:
    seg = f"账号 {health.get('ok', 0)} · 新文 {health.get('new', 0)}"
    if health.get("opened"):
        seg += f" · 打开 {health['opened']}"
    if health.get("pages"):
        seg += f" · 扫描 {health['pages']} 页"
    if health.get("screens"):
        seg += f" · 清单 {health['screens']} 屏/{health.get('merged', 0)} 条"
    if health.get("gap_risk"):
        seg += f" · 对齐存疑 屏 {','.join(str(x) for x in health['gap_risk'])}"
    if health.get("baseline"):
        seg += f" · 首跑基线 {'/'.join(health['baseline'])}"
    if health.get("first_run"):
        seg += f" · 首跑抓取 {health['first_run']}"
    if health.get("stock_skip"):
        seg += f" · 存量跳过 {health['stock_skip']}"
    if health.get("paid_skip"):
        seg += f" · 付费跳过 {health['paid_skip']}"
    if health.get("dup_skip"):
        seg += f" · 重复跳过 {health['dup_skip']}"
    if health.get("count_only"):
        seg += " · 纯计数（未打开文章、未改 state）"
    backfill = health.get("backfill") or {}
    if backfill:
        total = {k: sum(int(v.get(k) or 0) for v in backfill.values())
                 for k in ("in_range", "collected_prev", "newly", "failed", "remaining")}
        seg += (f" · 补齐 范围内 {total['in_range']} · 断点已取 {total['collected_prev']}"
                f" · 本次新取 {total['newly']} · 失败 {total['failed']} · 剩 {total['remaining']}")
    if health.get("skipped"):
        seg += f" · 跳过 {'/'.join(health['skipped'])}"
    warnings = health.get("warnings") or []
    if warnings:
        detail = "；".join(
            f"{name}({kind}: {str(msg)[:80]})" for name, kind, msg in warnings
        )
        seg += f" · 警告 {detail}"
    errors = health.get("errors") or []
    if errors:
        detail = "；".join(f"{name}({kind}: {msg})" for name, kind, msg in errors)
        seg += f" · 异常 {detail}"
    if health.get("flow"):
        # 关键事实自报：流程、上限、断点路径、探针开关
        config = health.get("config") or {}
        if config:
            limits = (f"流程{health['flow']}/块{config.get('chunk')}"
                      f"/清单{config.get('collect_screens')}屏/熔断{config.get('max_article_fails')}")
            if health.get("backfill_mode"):
                limits += f"/补齐{config.get('backfill_screens')}屏"
            seg += f" · 配置 {limits}"
        else:
            seg += f" · 配置 流程{health['flow']}"
        if health.get("backfill_mode"):
            seg += f" · 断点 {health.get('backfill_state') or ''}"
        if config.get("uia_probe"):
            seg += " · UIA探针 开"
    if health.get("calls"):
        seg += f" · 调用 {health['calls']} 次"
    timings = health.get("timings") or {}
    parts = [f"{label}{float(timings.get(key) or 0):.0f}s"
             for key, label in _TIMING_LABELS if float(timings.get(key) or 0) > 0]
    if parts:
        seg += f" · 耗时 {'/'.join(parts)}"
    if health.get("elapsed"):
        seg += f" · 总用时 {health['elapsed']}s"
    return seg


def _article_item(account: str, title: str, url: str, category: str = "", *,
                  mp_aliases: list | None = None, list_date: str = "") -> dict:
    """监控条目（与 weread 源同形）。

    2026-12-12 新增两个下游要用的字段：
      - mp_aliases：订阅条目的别名（apply_summaries 的身份终检拿页面号名来比对）；
      - list_date：列表日期 token（接龙后的值）。列表日期只是分组头、只能粗筛，
        补齐范围的精确筛选在 apply_summaries 里用正文页的真实发布时间做。
    """
    return {
        "source": "wechat",
        "mp_name": account,
        "id": url,
        "title": title,
        "publish_time": 0,
        "url": url,
        "route": "article",
        "category": category,
        "sub_name": account,
        "mp_aliases": [str(a) for a in (mp_aliases or [])],
        "list_date": str(list_date or ""),
    }


def _is_summarized_url(url: str) -> bool:
    """存量排除：URL 已在总结登记表则跳过；查询失败放行（由 apply_summaries 兜底）。"""
    if not url:
        return False
    try:
        from articles import dedup as _dedup
        return bool(_dedup.is_summarized(url=url))
    except Exception:
        return False


def _validate_article(result: dict) -> str:
    """返回空串=通过；否则返回失败原因（不把错误 URL 写进 item）。

    只硬校验 mp URL + 关闭回主页；`verified/opened` 仅作诊断——客户端标题是 OCR
    文本（带空格/错字），用标题前缀校验文章页会大量假阴性（2026-12-11 实测）。
    """
    url = str((result or {}).get("url") or "").strip()
    if not _MP_URL_RE.match(url):
        return "未复制到合法 mp 链接"
    if not (result or {}).get("closed"):
        return "文章关闭失败"
    if not (result or {}).get("homepage"):
        return "关闭后未回到公众号主页"
    return ""


def _pick_candidates(items: list[dict], boundary: set[str], processed: set[str]) -> tuple[list[dict], bool, bool]:
    """在当前页里挑出边界前的未处理候选。

    返回 (candidates, hit_boundary, pinned_boundary)：
      - 第一条已见且带 pinned → 置顶，忽略该条继续；
      - 后续遇到已见标题 → 边界，边界后的旧文不再处理；
      - 页面无边界且无候选 → 调下一页。
    """
    boundary_idx = None
    pinned_boundary = False
    for idx, item in enumerate(items):
        norm = item["norm"]
        if norm not in boundary:
            continue
        if idx == 0 and item.get("pinned"):
            pinned_boundary = True
            continue
        boundary_idx = idx
        break

    limit = boundary_idx if boundary_idx is not None else len(items)
    candidates = [
        item for idx, item in enumerate(items)
        if idx < limit and item["norm"] not in boundary and item["norm"] not in processed
    ]
    return candidates, boundary_idx is not None, pinned_boundary


def _retry_focus(runner, fn, *, attempts: int | None = None):
    """焦点/遮挡类失败的有界重试；重试前确保搜一搜窗口在前台。

    只对 ``focus`` 类重试：2026-12-12 起用 classify_skill_error 判定（WX_FOCUS_LOST 标记，
    或原有的中文失焦文案），对其余类别不重试——「微信在托盘 / 进错号 / 窗口状态未知」
    重试只会把页面点得更乱。
    """
    attempts = WECHAT_CLIENT_FOCUS_RETRIES if attempts is None else max(0, int(attempts))
    last: Exception | None = None
    for attempt in range(attempts + 1):
        try:
            return fn()
        except WechatClientUnavailable:
            raise
        except Exception as exc:
            last = exc
            if attempt >= attempts or classify_skill_error(exc) != "focus":
                raise
            ensure = getattr(runner, "ensure_search", None)
            if ensure:
                try:
                    ensure()
                except Exception:
                    pass
            time.sleep(0.8)
    raise last  # pragma: no cover


def discover_wechat_client(state: dict, entries: list[dict], *,
                           names: set[str] | None = None,
                           include_baseline: bool = False,
                           baseline_only: bool = False,
                           first_run_limit: int | None = None,
                           max_pages: int | None = None,
                           runner: ClientRunner | None = None,
                           backfill_since: int | None = None,
                           backfill_until: int | None = None,
                           count_only: bool = False,
                           backfill_state_path: str | None = None) -> tuple[list[dict], dict]:
    """扫订阅号主页，返回 (items, health)；state 只在内存变更，由 run.py --apply 落盘。

    首跑（无 seen/baseline）默认跨页抓最近 first_run_limit（默认 20）篇并交给
    apply_summaries；URL 已在总结登记表的条目不重复入队（存量排除）。
    baseline_only=True 恢复旧行为：只把首屏标题写入 seen+baseline，不打开文章。
    include_baseline 为兼容旧调用保留，不再改变行为。

    2026-12-12 新增（只在 collect 流程下生效，见下面的「流程分派」）：
      backfill_since / backfill_until  按日期补齐的范围（epoch 秒；给了任一即补齐模式）：
          不改 seen/baseline，进度记在断点文件里；
      count_only                       纯计数：只到「定计划」为止，不打开文章、不改 state；
      backfill_state_path              断点文件路径，缺省取 WECHAT_CLIENT_BACKFILL_STATE。
    """
    # ---- 2026-12-12 流程分派：collect（默认）先数后取；其余走下面的旧流程（原样保留） ----
    runner = runner or ClientRunner()
    flow, flow_ok = _resolve_flow()
    has_collect = callable(getattr(runner, "collect", None))
    # 已安装技能还不认识 open --collect（技能侧没同步）→ 开跑前就退回旧流程：日常监控不受影响，
    # 不用等第一个号点进去才停手。测试的假 runner 不做这项检查（单测不依赖本机装了哪版技能）。
    skill_old = has_collect and flow == "collect" and not _runner_supports_collect(runner)
    use_collect = flow == "collect" and has_collect and not skill_old
    if not use_collect and (backfill_since is not None or backfill_until is not None):
        # 按日期补齐依赖 collect 清单里的日期；旧流程没有日期，直接拒绝，不悄悄当普通增量跑。
        health = _new_health()
        health["flow"] = flow
        health["errors"].append(("all", "flow", (
            "按日期补齐需要 collect 流程，但已安装的 wechat-content 技能不认识 open --collect："
            "请先更新技能" if skill_old else
            "按日期补齐需要 collect 流程：请设 WECHAT_CLIENT_FLOW=collect（当前 legacy）")))
        health["skipped"] = _account_names(_select_accounts(entries, names))
        return [], health
    if use_collect:
        return _discover_collect(
            state, entries, names=names, first_run_limit=first_run_limit,
            baseline_only=baseline_only, count_only=count_only,
            backfill_since=backfill_since, backfill_until=backfill_until,
            backfill_state_path=backfill_state_path, runner=runner,
        )
    started = time.time()
    health = _new_health()
    health["flow"] = "legacy" if skill_old else flow  # 自报实际走的流程；以下为旧流程，原样保留
    if not flow_ok:
        health["warnings"].append((
            "all", "flow",
            f"WECHAT_CLIENT_FLOW={WECHAT_CLIENT_FLOW} 无法识别（可选 collect/legacy），已按 legacy 执行"))
    if skill_old:
        health["warnings"].append((
            "all", "skill_unsupported",
            "已安装的 wechat-content 技能不认识 open --collect，已自动退回旧流程；更新技能后自动启用新流程"))
    if count_only:
        health["warnings"].append((
            "all", "count_only", "legacy 流程不支持纯计数：预览仍会打开文章取链接（不落 state）"))
    pages_cap = max(1, int(max_pages or WECHAT_CLIENT_MAX_PAGES))
    run_limit = max(1, int(first_run_limit or WECHAT_CLIENT_FIRST_RUN_LIMIT))
    runner = runner or ClientRunner()

    wanted = []
    for entry in entries or []:
        account = str((entry or {}).get("name") or "").strip()
        if not account:
            continue
        if names and account not in names:
            continue
        wanted.append(entry)
    if not wanted:
        health["errors"].append(("all", "no_accounts", "订阅名单为空或 --names 未命中"))
        health["elapsed"] = round(time.time() - started, 1)
        return [], health

    try:
        runner.available()
    except WechatClientError as exc:
        health["errors"].append(("all", "unavailable", str(exc)))
        health["skipped"] = [str((e or {}).get("name") or "") for e in wanted]
        health["elapsed"] = round(time.time() - started, 1)
        return [], health

    preflight = getattr(runner, "preflight", None)
    if preflight:
        try:
            preflight()
        except WechatClientUnavailable as exc:
            health["errors"].append(("all", "preflight", str(exc)))
            health["skipped"] = [str((e or {}).get("name") or "") for e in wanted]
            health["elapsed"] = round(time.time() - started, 1)
            return [], health
        except Exception as exc:
            health["warnings"].append(("all", "preflight", str(exc)[:200]))

    # 先尝试复用现有搜一搜窗口；只有复用它失败时才清理遗留 AppEx 再重试。
    # 顺序反了会把用户已有的搜索窗口一起关掉（2026-12-11 P0）。
    prepare = getattr(runner, "prepare", None)
    ensure = getattr(runner, "ensure_search", None)
    if ensure:
        t0 = time.time()
        first_error = None
        try:
            ensure()
        except Exception as exc:
            first_error = exc
        if first_error is not None:
            if prepare:
                try:
                    prepare()
                except Exception as exc:
                    health["warnings"].append(("all", "prepare", str(exc)[:200]))
            try:
                ensure()
            except Exception as exc:
                # 不致命：第一个号仍会尝试 search；失败原因留在警告里。
                health["warnings"].append(("all", "ensure_search", str(exc)[:200]))
        health["timings"]["search"] += time.time() - t0
    elif prepare:
        try:
            prepare()
        except Exception as exc:
            health["warnings"].append(("all", "prepare", str(exc)[:200]))

    items: list[dict] = []
    try:
        for index, entry in enumerate(wanted):
            account = str(entry.get("name") or "").strip()
            key = _source_key(entry)
            seen = get_seen(state, key)
            baseline = set(_get_baseline(state, key))
            first_run = not seen and not baseline
            account_started = time.time()
            new_before = health["new"]
            try:
                t0 = time.time()
                _retry_focus(runner, lambda: runner.search_account(account))
                health["timings"]["search"] += time.time() - t0

                t0 = time.time()
                first_payload = _retry_focus(runner, lambda: runner.open_account(account))
                health["timings"]["account"] += time.time() - t0
                page_items = _parse_items(first_payload, account, health)
                if not page_items:
                    # 首屏偶发 OCR 空（页面还在渲染）或解析失败：补一次开局页。
                    # 仍为空则报错，不能把「没解析到」当「0 新文」记成功
                    # （2026-12-11：空解析 + ok 被静默放过，整号漏抓）。
                    time.sleep(0.5)
                    first_payload = _retry_focus(runner, lambda: runner.open_account(account))
                    page_items = _parse_items(first_payload, account, health)
                if not page_items:
                    raise WechatClientError("主页未识别到文章标题（未渲染或 OCR/解析失败）")

                if first_run and baseline_only:
                    baseline_titles = [item["norm"] for item in page_items[:run_limit]]
                    mark_seen(state, key, baseline_titles, last_check=int(time.time()))
                    _set_baseline(state, key, baseline_titles)
                    health["baseline"].append(account)
                    health["ok"] += 1
                    continue

                boundary = seen | baseline
                processed: set[str] = set()
                current_page = 0
                current_items = page_items
                account_pages = 1
                page_cap = pages_cap
                consecutive_failures = 0
                first_article = True
                first_run_attempted = 0
                first_run_titles: list[str] = []

                while True:
                    if first_run and first_run_attempted >= run_limit:
                        break
                    candidates, hit_boundary, pinned_boundary = _pick_candidates(
                        current_items, boundary, processed
                    )
                    if candidates:
                        if first_run:
                            remaining = run_limit - first_run_attempted
                            candidates = candidates[:remaining]
                        batch_fn = getattr(runner, "open_articles", None)
                        if batch_fn:
                            # P1：一页内所有候选一次进程处理，减少抢焦点/进程启动次数。
                            titles = [c["text"] for c in candidates]
                            if first_run:
                                first_run_attempted += len(titles)
                            t0 = time.time()
                            payload = _retry_focus(
                                runner, lambda: batch_fn(titles, current_page)
                            )
                            health["timings"]["batch"] += time.time() - t0
                            results = payload.get("results") or []
                            by_title = {
                                str(r.get("title") or ""): r
                                for r in results if isinstance(r, dict)
                            }
                            fatal = str(payload.get("fatal") or "")
                            batch_error = str(payload.get("_error") or "")
                            for cand in candidates:
                                processed.add(cand["norm"])
                                res = by_title.get(cand["text"])
                                if not res:
                                    consecutive_failures += 1
                                    health["errors"].append(
                                        (account, "article", f"{cand['text'][:30]}：批量结果缺失")
                                    )
                                    if consecutive_failures >= WECHAT_CLIENT_MAX_ARTICLE_FAILS:
                                        raise WechatClientError(
                                            f"连续 {consecutive_failures} 篇取链接失败，中止该号"
                                        )
                                    continue
                                problem = str(res.get("error") or "").strip() or _validate_article(res)
                                if problem:
                                    consecutive_failures += 1
                                    health["errors"].append(
                                        (account, "article", f"{cand['text'][:30]}：{problem}")
                                    )
                                    if "关闭失败" in problem or "未回到公众号主页" in problem:
                                        raise WechatClientError(problem)
                                    if consecutive_failures >= WECHAT_CLIENT_MAX_ARTICLE_FAILS:
                                        raise WechatClientError(
                                            f"连续 {consecutive_failures} 篇取链接失败，中止该号"
                                        )
                                    continue
                                url = str(res.get("url") or "").strip()
                                mark_seen(state, key, [cand["norm"]], last_check=int(time.time()))
                                if first_run:
                                    first_run_titles.append(cand["norm"])
                                health["opened"] += 1
                                # 存量排除：URL 已在总结登记表则只 mark_seen，不重复入队。
                                if _is_summarized_url(url):
                                    health["stock_skip"] += 1
                                    consecutive_failures = 0
                                    continue
                                items.append(_article_item(
                                    account, cand["text"], url, entry.get("category", "")
                                ))
                                consecutive_failures = 0
                                health["new"] += 1

                            if batch_error and not results:
                                raise WechatClientError(f"批量取链接失败：{batch_error}")
                            # 批量脚本关闭后已带回主页列表，不再为刷新另起进程。
                            current_items = _parse_items(
                                {"items": payload.get("items") or []}, account, health
                            )
                            if not current_items:
                                t0 = time.time()
                                current_items = _refresh_page(
                                    runner, account, current_page, current_items
                                )
                                health["timings"]["pages"] += time.time() - t0
                            if fatal:
                                raise WechatClientError(fatal)
                            first_article = False
                            continue

                        # 兼容没有批量能力的 runner（测试/旧实现）：逐篇处理。
                        item = candidates[0]
                        if first_run:
                            first_run_attempted += 1
                        if not first_article:
                            time.sleep(WECHAT_CLIENT_ARTICLE_GAP)
                        first_article = False
                        try:
                            result = _retry_focus(
                                runner, lambda: runner.open_article(item["text"])
                            )
                            problem = _validate_article(result)
                            if problem:
                                raise WechatClientError(problem)
                        except WechatClientError as exc:
                            consecutive_failures += 1
                            health["errors"].append((account, "article", f"{item['text'][:30]}：{exc}"))
                            # 关闭失败/窗口状态未知时立即中止该号，避免继续在错误页面上点。
                            if "关闭失败" in str(exc) or "未回到公众号主页" in str(exc):
                                raise
                            if consecutive_failures >= WECHAT_CLIENT_MAX_ARTICLE_FAILS:
                                raise WechatClientError(
                                    f"连续 {consecutive_failures} 篇取链接失败，中止该号"
                                ) from exc
                            processed.add(item["norm"])  # 本轮跳过，不 mark_seen，下次重试
                            current_items = _refresh_page(runner, account, current_page, current_items)
                            continue

                        url = str(result.get("url") or "").strip()
                        mark_seen(state, key, [item["norm"]], last_check=int(time.time()))
                        if first_run:
                            first_run_titles.append(item["norm"])
                        processed.add(item["norm"])
                        health["opened"] += 1
                        # 存量排除：URL 已在总结登记表则只 mark_seen，不重复入队。
                        if _is_summarized_url(url):
                            health["stock_skip"] += 1
                            consecutive_failures = 0
                            current_items = _refresh_page(runner, account, current_page, current_items)
                            continue
                        items.append(_article_item(account, item["text"], url, entry.get("category", "")))
                        consecutive_failures = 0
                        health["new"] += 1
                        current_items = _refresh_page(runner, account, current_page, current_items)
                        continue

                    # 当前页没有可处理候选：到边界就停；否则翻下一页。
                    if hit_boundary or pinned_boundary:
                        break
                    if current_page + 1 >= page_cap:
                        if page_cap >= pages_cap and pages_cap > 1:
                            health["errors"].append(
                                (account, "page_cap", f"达到单号 {page_cap} 页上限，可能还有更早未扫内容")
                            )
                        break
                    current_page += 1
                    account_pages += 1
                    t0 = time.time()
                    next_fn = getattr(runner, "scroll_next", None)
                    if next_fn:
                        # 原地向下滚一屏，不回顶部（2026-12-11 用户口径）：
                        # 避免来回上移下移，也减少发帖位移导致的深页错位。
                        current_items = _parse_items(next_fn(), account, health)
                    else:
                        current_items = _parse_items(runner.page(current_page), account, health)
                    health["timings"]["pages"] += time.time() - t0
                    if not current_items:
                        break

                if first_run and first_run_titles:
                    # 首跑把成功/存量跳过的标题写成初始边界；失败标题不写，下次仍可重试。
                    _set_baseline(state, key, first_run_titles)
                    health["baseline"].append(account)
                    health["first_run"] += first_run_attempted
                health["pages"] += account_pages
                health["ok"] += 1
                _touch(state, key)
            except WechatClientUnavailable:
                raise
            except Exception as exc:  # 单号失败不拖累其他号
                health["errors"].append((account, type(exc).__name__, str(exc)[:200]))
                health["skipped"].append(account)
            finally:
                # 无论成败都恢复到搜一搜标签：失败时可能遗留文章/主页标签，
                # 会让下一次搜索只看到“非搜一搜”活动标签而误判。
                restore = getattr(runner, "restore_search_tab", None)
                if restore:
                    try:
                        restore()
                    except Exception as exc:
                        health["warnings"].append((account, "restore_search", str(exc)[:120]))
                acct_elapsed = round(time.time() - account_started, 1)
                acct_new = health["new"] - new_before
                health["accounts_detail"].append(
                    {"account": account, "elapsed": acct_elapsed, "new": acct_new}
                )
                print(f"[wechat-client] {account}: {acct_elapsed}s · 新文 {acct_new}")
            # 不在这里 close_window：公众号主页和搜一搜常驻同一 AppEx 窗口，
            # 每号关闭会把下一号要复用的搜索页一起关掉（P0 常驻搜索窗口）。
            if index < len(wanted) - 1:
                time.sleep(WECHAT_CLIENT_ACCOUNT_GAP)
    finally:
        untop = getattr(runner, "untop", None)
        if untop:
            try:
                untop()
            except Exception:
                pass

    health["elapsed"] = round(time.time() - started, 1)
    return items, health


def _refresh_page(runner: ClientRunner, account: str, page: int,
                  fallback: list[dict]) -> list[dict]:
    """关闭文章后重读当前可见列表。

    具备 scroll_next 的 runner（生产实现）走逐屏增量：只读当前视口、不回顶部；
    旧/测试 runner 没有 scroll_next 时保留按页号重定位的兼容语义。
    """
    try:
        if getattr(runner, "scroll_next", None):
            refreshed = _parse_items(runner.page(0), account)
        else:
            refreshed = _parse_items(runner.page(page), account)
        if refreshed:
            return refreshed
    except Exception:
        pass
    try:
        runner.search_account(account)
        reopened = _parse_items(runner.open_account(account), account)
        if reopened:
            return reopened
    except Exception:
        pass
    return fallback


# ===========================================================================
# 2026-12-12 collect 新流程（默认）：错误分类 → 日期 → 清单合并与计划 → 补齐断点 → 主干
# 流程选择见 discover_wechat_client 开头的「流程分派」。
# ===========================================================================


# ---------------------------------------------------------------------------
# 错误分类：技能失败文本开头的 ASCII 标记 → 项目内类别
# ---------------------------------------------------------------------------
# (标记, 类别)。没有标记时退回 _is_focus_error 的中文失焦匹配。
_SKILL_ERROR_MARKS = (
    ("WX_IDENTITY_MISMATCH", "identity"),
    ("WX_NO_SEARCH_WINDOW", "no_search_window"),
    ("WX_ACCOUNT_CARD_NOT_FOUND", "card_not_found"),
    ("WX_VIDEO_CHANNEL", "video_channel"),
    ("WX_FOCUS_LOST", "focus"),
    ("WX_WINDOW_STATE", "window_state"),
    ("WX_SEARCH_NOT_SUBMITTED", "search_not_submitted"),
)
# 进错页面的三类：该号跳过、不改 state、不重试，本号已取到的结果也丢弃
_SKIP_KINDS = ("identity", "video_channel", "card_not_found")
NO_SEARCH_WINDOW_HINT = "微信可能收在托盘：请点一下托盘/任务栏的微信图标把主窗口打开后重跑"
# 已安装的技能还是旧版、不认识 --collect（argparse 的固定报错是 unrecognized arguments）
SKILL_UNSUPPORTED_HINT = ("已安装的 wechat-content 技能不认识 --collect：请先更新技能，"
                          "或设 WECHAT_CLIENT_FLOW=legacy 回退旧流程")


def classify_skill_error(exc_text) -> str:
    """技能错误文本 → 类别（纯函数）。

    返回 identity / no_search_window / card_not_found / video_channel / focus /
    window_state / search_not_submitted；没有 WX_* 标记时保留原中文失焦匹配（focus），
    否则空串。
    """
    text = str(exc_text or "")
    for mark, kind in _SKILL_ERROR_MARKS:
        if mark in text:
            return kind
    if _is_focus_error(text):
        return "focus"
    return ""


def _raise_classified(exc: BaseException) -> None:
    """把已分类的技能异常换成项目内异常再抛；没分类的原样抛。只在 except 块里调用。"""
    kind = classify_skill_error(exc)
    if kind == "no_search_window":
        raise WechatClientRoundStop(str(exc)) from exc
    if kind in _SKIP_KINDS:
        raise WechatClientSkip(kind, str(exc)) from exc
    if kind == "window_state":
        # 关文章后回不到主页、窗口状态未知：停该号，不在不确定的页面上继续点。
        raise WechatClientError(f"WX_WINDOW_STATE {str(exc)}") from exc
    raise exc


# ---------------------------------------------------------------------------
# 日期：列表 token ↔ epoch
# ---------------------------------------------------------------------------
def _day_epoch(day: date) -> int:
    """某天本地 00:00 的 epoch 秒。"""
    return int(time.mktime(day.timetuple()))


def _now_dt(now=None) -> datetime:
    """now 给 epoch（秒）则按本地时区转换；缺省取当前时间。"""
    return datetime.fromtimestamp(now) if now is not None else datetime.now()


_LIST_DATE_PATTERNS = (
    (re.compile(r"^(\d{1,3})分钟前$"), "minute"),
    (re.compile(r"^(\d{1,2})小时前$"), "hour"),
    (re.compile(r"^(\d{1,4})天前$"), "day"),
    (re.compile(r"^(\d{1,3})周前$"), "week"),
    (re.compile(r"^(\d{1,3})个月前$"), "month"),
    (re.compile(r"^(\d{4})年(\d{1,2})月(\d{1,2})日$"), "ymd"),
    (re.compile(r"^(\d{1,2})月(\d{1,2})日$"), "md"),
)
_WEEKDAY_RE = re.compile(r"^星期([一二三四五六日天])$")


def parse_list_date(token, now=None) -> int | None:
    """列表日期 token → 当天本地 00:00 的 epoch；解析不了返回 None（纯函数）。

    token 形如 今天/昨天/前天/星期X/N天前/N小时前/N分钟前/N周前/N个月前/N月N日/YYYY年M月D日。
    「N月N日」不带年份：不晚于今天按今年，否则按去年（列表里不会出现未来日期）。
    """
    text = re.sub(r"\s+", "", str(token or ""))
    if not text:
        return None
    dt = _now_dt(now)
    today = dt.date()
    if text == "今天":
        return _day_epoch(today)
    if text == "昨天":
        return _day_epoch(today - timedelta(days=1))
    if text == "前天":
        return _day_epoch(today - timedelta(days=2))
    weekday = _WEEKDAY_RE.match(text)
    if weekday:
        index = 6 if weekday.group(1) in ("日", "天") else "一二三四五六".index(weekday.group(1))
        for back in range(2, 9):  # 今天/昨天/前天另有 token，从 2 天前起找最近的星期 X
            day = today - timedelta(days=back)
            if day.weekday() == index:
                return _day_epoch(day)
        return None
    for pattern, kind in _LIST_DATE_PATTERNS:
        matched = pattern.match(text)
        if not matched:
            continue
        numbers = [int(g) for g in matched.groups()]
        try:
            if kind == "minute":
                return _day_epoch((dt - timedelta(minutes=numbers[0])).date())
            if kind == "hour":
                return _day_epoch((dt - timedelta(hours=numbers[0])).date())
            if kind == "day":
                return _day_epoch(today - timedelta(days=numbers[0]))
            if kind == "week":
                return _day_epoch(today - timedelta(days=7 * numbers[0]))
            if kind == "month":
                return _day_epoch(today - timedelta(days=LIST_MONTH_DAYS * numbers[0]))
            if kind == "ymd":
                return _day_epoch(date(numbers[0], numbers[1], numbers[2]))
            day = None
            try:
                day = date(today.year, numbers[0], numbers[1])
            except ValueError:
                pass
            if day is None or day > today:
                try:
                    day = date(today.year - 1, numbers[0], numbers[1])
                except ValueError:
                    return None
            return _day_epoch(day)
        except (ValueError, OverflowError):
            return None
    return None


def stop_date_tokens(since_ts: int, now=None) -> set[str]:
    """生成「早于 since」的列表日期 token 集合（纯函数）。

    技能 collect 看到某条 date 落在集合里就停止向下滚。判定与 parse_list_date 同源：
    token 解析出的日期早于 since 当天才进集合，所以不会误停在范围内的日期上。
      - N天前：从满足条件的最小 N 起到 STOP_DATE_MAX_DAYS；
      - N周前 / N个月前：同一判定（since 很近时，N 较大的周/月 token 一样早于 since，
        不另按类别设门槛——漏掉只会让技能越过边界多滚几屏）；
      - M月D日 与 YYYY年M月D日：去年 1 月 1 日到 since 前一天（since 比去年 1 月 1 日
        还早时，往前多覆盖 STOP_DATE_MAX_DAYS 天，避免集合为空导致一路滚到底）。
    今天/昨天/前天/星期X 只表示最近几天，不进集合。
    """
    now_dt = _now_dt(now)
    stamp_now = now_dt.timestamp()
    today = now_dt.date()
    end = min(datetime.fromtimestamp(since_ts).date(), today)  # 只生成早于这一天的 token
    end_epoch = _day_epoch(end)

    def _older(token: str) -> bool:
        stamp = parse_list_date(token, stamp_now)
        return stamp is not None and stamp < end_epoch

    tokens: set[str] = set()
    for n in range(1, STOP_DATE_MAX_DAYS + 1):
        if _older(f"{n}天前"):
            tokens.add(f"{n}天前")
    for n in range(1, STOP_DATE_MAX_DAYS // 7 + 1):
        if _older(f"{n}周前"):
            tokens.add(f"{n}周前")
    for n in range(1, STOP_DATE_MAX_DAYS // LIST_MONTH_DAYS + 1):
        if _older(f"{n}个月前"):
            tokens.add(f"{n}个月前")
    # 不带年份的 M月D日 必须逐个回代校验：去年同月的某天可能被解析成今年（比 since 新），
    # 不能因为「去年的那一天早于 since」就把这个 token 放进停滚集合。
    day = min(date(today.year - 1, 1, 1), end - timedelta(days=STOP_DATE_MAX_DAYS))
    while day < end:
        short = f"{day.month}月{day.day}日"
        if _older(short):
            tokens.add(short)
        tokens.add(f"{day.year}年{day.month}月{day.day}日")
        day += timedelta(days=1)
    return tokens


_YMD_RE = re.compile(r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})$")


def _parse_ymd(text: str) -> int | None:
    """YYYY-MM-DD / YYYY/M/D → 当天本地 00:00 的 epoch；不是这种日期返回 None。"""
    matched = _YMD_RE.match((text or "").strip())
    if not matched:
        return None
    try:
        return _day_epoch(date(int(matched.group(1)), int(matched.group(2)), int(matched.group(3))))
    except ValueError:
        return None


def _shift_months(day: date, months: int) -> date:
    """按日历月平移；目标月没有该日时取该月最后一天（3-31 减 1 月 = 2-28/29）。"""
    total = day.year * 12 + (day.month - 1) - int(months)
    year, month0 = divmod(total, 12)
    month = month0 + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def parse_since(text: str, now=None) -> int | None:
    """--since → 补齐窗口起点（当天本地 00:00 的 epoch）；解析不了返回 None（纯函数）。

    支持：
      - YYYY-MM-DD / YYYY/M/D
      - N / Nd / N天(N日) = 最近 N 天
      - Nm / N月 / N个月 = 最近 N 个日历月
      - Nq / N季度 / 一季度 = 最近 N 个季度（3N 个月）
      - Ny / N年 / 一年 = 最近 N 个日历年；半年 = 6 个月
    日历月/年按“同一天”回退，目标月没有该日时取月末；含今天。
    """
    raw = (text or "").strip().lower()
    stamp = _parse_ymd(raw)
    if stamp is not None:
        return stamp
    today = _now_dt(now).date()

    def _months(n: int) -> int:
        return _day_epoch(_shift_months(today, n))

    days = re.fullmatch(r"(\d{1,5})\s*(?:d|day|days|天|日)?", raw)
    if days:
        return _day_epoch(today - timedelta(days=int(days.group(1))))
    matched = re.fullmatch(r"(\d{1,3})\s*(?:m|mo|month|months|月|个月)", raw)
    if matched:
        return _months(int(matched.group(1)))
    matched = re.fullmatch(r"(\d{1,3})\s*(?:q|quarter|quarters|季度)", raw)
    if matched:
        return _months(3 * int(matched.group(1)))
    if raw in ("一季度", "1季度", "1q"):
        return _months(3)
    if raw == "半年":
        return _months(6)
    matched = re.fullmatch(r"(\d{1,3})\s*(?:y|yr|year|years|年)", raw)
    if matched:
        return _months(12 * int(matched.group(1)))
    if raw in ("一年", "1年"):
        return _months(12)
    return None


def parse_until(text: str, now=None) -> int | None:
    """--until → 补齐窗口终点（当天本地 00:00 的 epoch，范围判定含当天）；空串 = 今天。"""
    raw = (text or "").strip()
    if not raw:
        return _day_epoch(_now_dt(now).date())
    return _parse_ymd(raw)


def carry_forward_dates(items: list[dict]) -> list[dict]:
    """日期接龙（纯函数，不改入参）：列表日期是分组头，头部滚出视口时卡片 date 为空。

    从上往下，遇到非空 date 即更新「当前日期」，其后 date 为空的条目继承它；
    第一个日期头之前（如置顶区）仍为空。
    """
    out: list[dict] = []
    current = ""
    for item in items or []:
        token = str((item or {}).get("date") or "").strip()
        if token:
            current = token
        row = dict(item or {})
        row["date"] = token or current
        out.append(row)
    return out


# ---------------------------------------------------------------------------
# 清单合并与计划
# ---------------------------------------------------------------------------
# 找相邻屏重叠时，只在合并清单尾部「本屏条数 × 该倍数」范围内找，
# 防止同标题的系列文对齐到更早的位置
_MERGE_TAIL_FACTOR = 2


def _screen_rows(screen: dict, account: str) -> list[dict]:
    """单屏原始条目 → 按 y 排序的行。丢掉空标题/时间/元信息噪声；同屏同名卡片都保留。"""
    rows: list[dict] = []
    for raw in (screen or {}).get("items") or []:
        if not isinstance(raw, dict):
            continue
        text = str(raw.get("text") or "").strip()
        norm = _norm_title(text) if _is_title(text) and text != account else ""
        if not norm:
            continue
        try:
            y = float(raw.get("y") or 0)
        except (TypeError, ValueError):
            y = 0.0
        rows.append({"text": text, "norm": norm, "date": str(raw.get("date") or "").strip(),
                     "pinned": bool(raw.get("pinned")), "paid": bool(raw.get("paid")), "y": y})
    rows.sort(key=lambda row: row["y"])
    return rows


def _merged_row(row: dict, screen: int) -> dict:
    return {"text": row["text"], "norm": row["norm"], "date": row["date"],
            "pinned": row["pinned"], "paid": row["paid"], "screen": screen}


def _find_overlap(merged: list[dict], rows: list[dict]) -> tuple[int | None, int | None]:
    """找本屏 rows 与 merged 尾部的重叠起点，返回 (merged 下标, rows 下标)，找不到 (None, None)。

    判定：rows[start] 在 merged 尾部命中，且其后至少再连续命中 1 条。只命中 1 条不算——
    同标题的系列文、置顶与正文同名时，单条命中会对齐到错误的位置。
    """
    if len(rows) < 2 or len(merged) < 2:
        return None, None
    low = max(0, len(merged) - _MERGE_TAIL_FACTOR * len(rows))
    norms = [item["norm"] for item in merged]
    for start in range(len(rows) - 1):
        for pos in range(len(merged) - 2, low - 1, -1):
            if norms[pos] == rows[start]["norm"] and norms[pos + 1] == rows[start + 1]["norm"]:
                return pos, start
    return None, None


def merge_screens(screens: list[dict], account: str = "", health: dict | None = None) -> list[dict]:
    """把 collect 的逐屏原始条目合并成一条按文档顺序的清单（相邻屏有重叠）。

    相邻屏靠「规范化标题」对齐（_find_overlap）；重叠段用后一屏的信息补齐空的 date 与
    置顶/付费标记，未命中的尾部追加。同一屏内标题相同的两张卡**不丢**——只在跨屏重叠处去重。
    找不到重叠：把尾部窗口里没出现过的条目直接追加，并在 health["gap_risk"] 记下该屏号
    （两屏之间可能漏了内容；如实上报，不假装对齐了）。
    """
    merged: list[dict] = []
    gap_risk: list[str] = []
    for order, screen in enumerate(screens or []):
        if not isinstance(screen, dict):
            continue
        try:
            index = order if screen.get("index") is None else int(screen.get("index"))
        except (TypeError, ValueError):
            index = order
        rows = _screen_rows(screen, account)
        if not rows:
            continue
        if not merged:
            merged = [_merged_row(row, index) for row in rows]
            continue
        pos, start = _find_overlap(merged, rows)
        if pos is None:
            low = max(0, len(merged) - _MERGE_TAIL_FACTOR * len(rows))
            tail_norms = {item["norm"] for item in merged[low:]}
            fresh = [row for row in rows if row["norm"] not in tail_norms]
            if fresh:
                gap_risk.append(f"{account}#屏{index}" if account else f"屏{index}")
                merged.extend(_merged_row(row, index) for row in fresh)
            continue
        for offset, row in enumerate(rows[start:]):
            if pos + offset >= len(merged):
                merged.append(_merged_row(row, index))
                continue
            hit = merged[pos + offset]
            # 同一位置：OCR 抖动会让两屏读出的标题差几个字，所以日期只在标题对得上时补
            if hit["norm"] == row["norm"] and not hit["date"] and row["date"]:
                hit["date"] = row["date"]
            hit["pinned"] = hit["pinned"] or row["pinned"]
            hit["paid"] = hit["paid"] or row["paid"]
    if health is not None and gap_risk:
        health.setdefault("gap_risk", []).extend(gap_risk)
    return merged


def build_plan(items: list[dict], *, seen=(), baseline=(), first_run_limit: int = 20,
               since_ts: int | None = None, until_ts: int | None = None,
               now=None) -> tuple[list[dict], dict]:
    """合并清单 → (计划行, 计划信息)。纯函数：不碰 runner / state / 文件。

    计划行是合并条目的拷贝再加 ``fetch``（True = 需要打开取链接）。
      - 永远跳过 paid；
      - 补齐（给了 since_ts / until_ts）：范围内 = since 当天 00:00 ≤ 列表日期 ≤ until 当天
        23:59:59。没有日期的条目分三种：**第一个日期头之前的**是最新几篇，除置顶旧文外都纳入
        （见下方说明）；夹在范围内条目之间的算范围内；其余不算。范围内的付费条目也列出来
        （fetch=False），纯计数时能如实展示；
      - 首跑（seen/baseline 都为空）：从顶部取前 first_run_limit 条；
      - 增量：从顶部往下遇到已见标题即到边界；首条且置顶的已见条目跳过不算边界
        （沿用 _pick_candidates 语义）。

    为什么顶部无日期的按最新纳入（2026-12-12 改）：列表顶部的相对日期头（今天/昨天/
    星期几）OCR 经常读不到——2026-12-11 哥飞实测顶部 4 条无日期、第 5 条起才是「12月3日」。
    按「无日期不算」会把最新的几篇漏掉。它们只会比下面第一条有日期的更新，所以先纳入，
    精确日期留给抓到正文后的终筛（页面真实发布时间）。全部条目都没有日期时无法判断范围：
    只取顶部 first_run_limit 条并置 dates_missing，由调用方告警。
    """
    seen = set(seen or ())
    baseline = set(baseline or ())
    info = {"mode": "", "count": 0, "paid_skip": sum(1 for it in items if (it or {}).get("paid")),
            "paid_in_range": 0, "undated_skip": 0, "undated_top": 0, "dates_missing": False,
            "boundary": False, "pinned_boundary": False}
    rows: list[dict] = []
    if since_ts is not None or until_ts is not None:
        info["mode"] = "backfill"
        low = _day_epoch(datetime.fromtimestamp(since_ts).date()) if since_ts is not None else None
        high = _day_epoch(datetime.fromtimestamp(until_ts).date()) if until_ts is not None else None
        stamps = [parse_list_date((it or {}).get("date"), now) for it in items]
        dated = [i for i, stamp in enumerate(stamps) if stamp is not None]
        first_dated = dated[0] if dated else None
        info["dates_missing"] = bool(items) and first_dated is None
        hits = [i for i, stamp in enumerate(stamps)
                if stamp is not None and (low is None or stamp >= low) and (high is None or stamp <= high)]
        hit_set = set(hits)
        top_cap = max(1, int(first_run_limit))
        for i, item in enumerate(items):
            if stamps[i] is None:
                if first_dated is None or i < first_dated:
                    # 顶部无日期 = 最新几篇，只会比下面第一条有日期的更新：置顶旧文不算；
                    # 第一条有日期的已晚于 until → 它们更晚，也不用开；全无日期时只取顶部 top_cap 条
                    newer_than_until = (first_dated is not None and high is not None
                                        and stamps[first_dated] > high)
                    if ((item or {}).get("pinned") or newer_than_until
                            or (first_dated is None and info["undated_top"] >= top_cap)):
                        info["undated_skip"] += 1
                        continue
                    info["undated_top"] += 1
                elif not hits or not (hits[0] < i < hits[-1]):
                    info["undated_skip"] += 1
                    continue
            elif i not in hit_set:
                continue
            row = dict(item)
            row["fetch"] = not row.get("paid")
            if row["paid"]:
                info["paid_in_range"] += 1
            rows.append(row)
    elif not seen and not baseline:
        info["mode"] = "first_run"
        for item in items:
            if len(rows) >= max(1, int(first_run_limit)):
                break
            if (item or {}).get("paid"):
                continue
            rows.append(dict(item, fetch=True))
    else:
        info["mode"] = "incremental"
        candidates, info["boundary"], info["pinned_boundary"] = _pick_candidates(
            list(items), seen | baseline, set())
        rows = [dict(item, fetch=True) for item in candidates if not item.get("paid")]
    info["count"] = sum(1 for row in rows if row["fetch"])
    return rows, info


# ---------------------------------------------------------------------------
# 补齐断点文件（JSON，按账号键）
#   {"<账号>": {"since": ts, "until": ts|null, "collected": {norm: url},
#               "failed": {norm: 原因}, "done": false, "updated_at": ts}}
# ---------------------------------------------------------------------------
def _load_backfill_book(path: str, health: dict | None = None) -> dict:
    """读断点文件；不存在 → {}，损坏 → {} 并告警（按空断点重跑，重复由落盘 URL 去重兜底）。"""
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return {}
    except Exception as exc:
        if health is not None:
            health["warnings"].append(("all", "backfill_state", f"断点文件读取失败，按空处理：{exc}"[:200]))
        return {}
    return data if isinstance(data, dict) else {}


def _save_backfill_book(path: str, book: dict) -> None:
    """原子写断点：先写临时文件再 os.replace，避免写一半被下次读到。"""
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(book, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _backfill_record(book: dict, account: str, since_ts, until_ts, now) -> dict:
    """取该号的断点记录；since/until 与记录里的不同（或记录残缺）→ 重置成一条新记录。"""
    record = book.get(account)
    wanted_since = int(since_ts) if since_ts is not None else None
    wanted_until = int(until_ts) if until_ts is not None else None
    valid = (
        isinstance(record, dict)
        and isinstance(record.get("collected"), dict)
        and isinstance(record.get("failed"), dict)
        and record.get("since") == wanted_since
        and record.get("until") == wanted_until
    )
    if not valid:
        record = {"since": wanted_since, "until": wanted_until, "collected": {},
                  "failed": {}, "done": False, "updated_at": int(now)}
        book[account] = record
    if not isinstance(record.get("pending"), dict):
        record["pending"] = {}
    return record


def acknowledge_backfill_items(items: list[dict], since_ts, until_ts, path: str | None = None) -> None:
    """正文交接完成后，清理本轮已交接的断点任务，保留取链记录供下次续跑。"""
    urls_by_account: dict[str, set[str]] = {}
    for item in items:
        urls_by_account.setdefault(item["mp_name"], set()).add(item["url"])
    if not urls_by_account:
        return
    path = path or WECHAT_CLIENT_BACKFILL_STATE
    book = _load_backfill_book(path)
    changed = False
    for account, urls in urls_by_account.items():
        record = book.get(account) or {}
        if (record.get("since"), record.get("until")) != (since_ts, until_ts):
            continue
        pending = record.get("pending") or {}
        for url in urls.intersection(pending):
            del pending[url]
            changed = True
    if changed:
        _save_backfill_book(path, book)


# ---------------------------------------------------------------------------
# collect 流程主干
# ---------------------------------------------------------------------------
def _invoke(health: dict, fn, *args, **kwargs):
    """调一次技能入口并计数（health["calls"] = 本轮技能调用次数）。"""
    health["calls"] = int(health.get("calls") or 0) + 1
    return fn(*args, **kwargs)


def _select_accounts(entries: list[dict], names) -> list[dict]:
    """A. 选号：按 --names 过滤出本轮要跑的订阅条目。"""
    wanted = []
    for entry in entries or []:
        account = str((entry or {}).get("name") or "").strip()
        if not account:
            continue
        if names and account not in names:
            continue
        wanted.append(entry)
    return wanted


def _account_names(wanted: list[dict]) -> list[str]:
    return [str((e or {}).get("name") or "").strip() for e in wanted]


def _new_account_ctx(entry: dict, state: dict) -> dict:
    """单号的运行上下文：步骤函数只往里写，state 的写回由调用方在成败之后统一做。"""
    key = _source_key(entry)
    return {
        "account": str(entry.get("name") or "").strip(),
        "key": key,
        "category": str(entry.get("category") or ""),
        "aliases": [str(a) for a in (entry.get("aliases") or [])],
        "seen": get_seen(state, key),
        "baseline": set(_get_baseline(state, key)),
        "first_run": not get_seen(state, key) and not _get_baseline(state, key),
        "norms": [],            # 成功取到链接的标题（norm）
        "items": [],            # 要交给 apply_summaries 的新条目
        "opened": 0, "stock": 0, "dup": 0, "attempted": 0,
        "urls": set(),          # 本号本轮取到的 URL（同一 URL 只入队一次）
        "consecutive_failures": 0,
        "profile_name": "", "identity": "", "stopped_because": "",
        "merged": [], "rows": [], "fetch_rows": [], "plan": {},
        "backfill": False, "count_only": False, "since_ts": None, "until_ts": None,
        "screens": 0, "rec": None, "checkpoint_written": False,
    }


def _stop_round(health: dict, wanted: list[dict], exc: WechatClientRoundStop,
                started: float) -> tuple[list[dict], dict]:
    """本轮立即停手：错误里带可操作提示，名单里的号全部记 skipped。"""
    health["errors"].append(("all", exc.kind, f"{exc}；{exc.hint}"))
    health["skipped"] = _account_names(wanted)
    health["elapsed"] = round(time.time() - started, 1)
    return [], health


def _round_preflight(runner, health: dict, wanted: list[dict]) -> bool:
    """B1. available + preflight：窗口不可用 → 本轮所有号跳过、不做任何点击（返回 False）。"""
    names = _account_names(wanted)
    try:
        _invoke(health, runner.available)
    except Exception as exc:
        # 不只是 WechatClientUnavailable：底层 client_check 在技能缺失/无输出时抛的是
        # WechatSkillError，新流程一律当「本轮不可用」处理，不让整轮崩掉。
        health["errors"].append(("all", "unavailable", str(exc)))
        health["skipped"] = names
        return False
    preflight = getattr(runner, "preflight", None)
    if preflight:
        try:
            _invoke(health, preflight)
        except WechatClientUnavailable as exc:
            health["errors"].append(("all", "preflight", str(exc)))
            health["skipped"] = names
            return False
        except Exception as exc:
            health["warnings"].append(("all", "preflight", str(exc)[:200]))
    return True


def _round_ensure_search(runner, health: dict) -> None:
    """B2. 先复用现有搜一搜窗口；复用失败才清理遗留 AppEx 再试。

    顺序不能反，反了会把用户已有的搜索窗口一起关掉（2026-12-11 P0，与旧流程同）。
    复用失败且报 WX_NO_SEARCH_WINDOW → 抛 WechatClientRoundStop，本轮停手。
    """
    prepare = getattr(runner, "prepare", None)
    ensure = getattr(runner, "ensure_search", None)
    t0 = time.time()
    try:
        if ensure:
            first_error = None
            try:
                _invoke(health, ensure)
            except Exception as exc:
                first_error = exc
            if first_error is not None:
                if classify_skill_error(first_error) == "no_search_window":
                    raise WechatClientRoundStop(str(first_error)) from first_error
                if prepare:
                    try:
                        _invoke(health, prepare)
                    except Exception as exc:
                        health["warnings"].append(("all", "prepare", str(exc)[:200]))
                try:
                    _invoke(health, ensure)
                except Exception as exc:
                    # 不致命：第一个号仍会尝试 search；失败原因留在警告里。
                    health["warnings"].append(("all", "ensure_search", str(exc)[:200]))
        elif prepare:
            try:
                _invoke(health, prepare)
            except Exception as exc:
                health["warnings"].append(("all", "prepare", str(exc)[:200]))
    finally:
        health["timings"]["search"] += time.time() - t0


def _uia_probe_path(account: str) -> str:
    """UIA 探针文件路径；开关关闭或 %LOCALAPPDATA% 未设置时返回空串（不传给技能）。"""
    if not WECHAT_CLIENT_UIA_PROBE:
        return ""
    base = os.environ.get("LOCALAPPDATA") or ""
    if not base:
        return ""
    return os.path.join(base, "wechat-content", "logs", f"uia_probe_{account}.txt")


def _step_search(runner, account: str, health: dict) -> None:
    """步骤 1：打开/复用搜一搜结果页（只有 focus 类错误由 _retry_focus 有界重试）。"""
    t0 = time.time()
    try:
        _retry_focus(runner, lambda: _invoke(health, runner.search_account, account))
    except Exception as exc:
        _raise_classified(exc)
    finally:
        health["timings"]["search"] += time.time() - t0


def _step_collect(runner, account: str, health: dict, *, backfill: bool,
                  since_ts: int | None, now) -> dict:
    """步骤 2：只滚不点拿逐屏清单；技能报错先按标记分类再决定停手 / 跳号 / 重试。"""
    screens = WECHAT_CLIENT_BACKFILL_SCREENS if backfill else WECHAT_CLIENT_COLLECT_SCREENS
    tokens = stop_date_tokens(since_ts, now) if (backfill and since_ts is not None) else set()
    t0 = time.time()
    try:
        payload = _retry_focus(runner, lambda: _invoke(
            health, runner.collect, account, max_screens=screens,
            max_items=WECHAT_CLIENT_COLLECT_MAX_ITEMS, stop_date_tokens=tokens,
            uia_probe_out=_uia_probe_path(account),
        ))
        payload = payload if isinstance(payload, dict) else {}
        error = str(payload.get("_error") or "").strip()
        if error or payload.get("ok") is False:
            raise WechatClientError(error or "collect 未返回清单（ok=false）")
    except Exception as exc:
        # 旧版技能不认识 --collect：第一个号就停手并给出回退办法，别让每个号都白搜一遍。
        if "unrecognized arguments" in str(exc) and "--collect" in str(exc):
            raise WechatClientRoundStop(
                str(exc), kind="skill_unsupported", hint=SKILL_UNSUPPORTED_HINT) from exc
        _raise_classified(exc)
    finally:
        health["timings"]["collect"] += time.time() - t0
    if str(payload.get("identity") or "") == "unverified":
        health["warnings"].append((
            account, "identity",
            f"主页身份未校验（profile_name={str(payload.get('profile_name') or '')!r}）",
        ))
    return payload


_COLLECT_TRUNCATED = ("max_screens", "max_items")


def _note_truncation(account: str, stopped_because: str, plan: dict, first_run_limit: int,
                     health: dict) -> None:
    """collect 被上限截断 = 还有更早的内容没扫到；只在真会影响结果时告警。"""
    if stopped_because not in _COLLECT_TRUNCATED:
        return
    if plan["mode"] == "incremental" and plan["boundary"]:
        return  # 已到已见边界，更早的不用扫
    if plan["mode"] == "first_run" and plan["count"] >= max(1, int(first_run_limit)):
        return  # 首跑的条数已凑够
    reason = {"backfill": "可能还没滚到 since，更早的内容本轮未扫",
              "first_run": f"不足首跑 {first_run_limit} 条",
              "incremental": "未到已见边界，可能还有更早未扫内容"}.get(plan["mode"], "")
    health["warnings"].append((
        account, "collect_cap", f"清单扫到 {stopped_because} 上限，{reason}"))


def _backfill_summary(ctx: dict) -> dict:
    """该号的补齐汇总：范围内 / 断点已取 / 本次新取 / 失败 / 剩余。

    「范围内」= 范围内且非付费的条目（含断点里已取的，以及顶部无日期、按最新纳入的）；
    付费与未标日期不计的不在其中。
    """
    rows = [row for row in ctx.get("rows") or [] if row.get("fetch")]
    record = ctx.get("rec") or {}
    collected = record.get("collected") or {}
    failed = record.get("failed") or {}
    return {
        "in_range": len(rows),
        "collected_prev": sum(1 for row in rows if row.get("collected")),
        "newly": ctx["opened"],
        "failed": sum(1 for row in rows if row["norm"] in failed and row["norm"] not in collected),
        "remaining": sum(1 for row in rows if row["norm"] not in collected),
    }


def _plan_entry(ctx: dict, rows: list[dict], gap_risk: list) -> dict:
    """预览打印用：计划摘要 + 逐行（标题/日期/置顶/付费/是否取链接/断点状态）。"""
    plan = ctx["plan"]
    fetchable = [row for row in rows if row.get("fetch")]
    return {
        "account": ctx["account"], "mode": plan["mode"], "in_range": len(fetchable),
        "paid": plan["paid_in_range"] if ctx["backfill"] else plan["paid_skip"],
        "undated": plan["undated_skip"], "to_fetch": len(ctx["fetch_rows"]),
        "undated_top": plan.get("undated_top", 0), "dates_missing": bool(plan.get("dates_missing")),
        "collected_prev": sum(1 for row in fetchable if row.get("collected")),
        "boundary": plan["boundary"], "pinned_boundary": plan["pinned_boundary"],
        "stopped_because": ctx["stopped_because"], "gap_risk": list(gap_risk),
        "rows": [{"text": row["text"], "date": row.get("date", ""),
                  "pinned": bool(row.get("pinned")), "paid": bool(row.get("paid")),
                  "fetch": bool(row.get("fetch")), "collected": bool(row.get("collected")),
                  "failed": bool(row.get("failed"))} for row in rows],
    }


def _collect_account(ctx: dict, runner, health: dict, *, first_run_limit: int, baseline_only: bool,
                     book: dict, backfill_state_path: str, now) -> None:
    """单号 collect 流程（线性主干；state 写回由调用方在成败之后统一做）。

    1 搜索 → 2 collect → 3 合并 + 日期接龙 + 定计划（count_only 到此为止）
    → 4 按块批量取链接 → 5 写补齐断点。
    """
    account = ctx["account"]
    # 1. 搜索
    _step_search(runner, account, health)
    # 2. collect 清单
    payload = _step_collect(runner, account, health, backfill=ctx["backfill"],
                            since_ts=ctx["since_ts"], now=now)
    ctx["profile_name"] = str(payload.get("profile_name") or "")
    ctx["identity"] = str(payload.get("identity") or "")
    ctx["stopped_because"] = str(payload.get("stopped_because") or "")
    # 3. 合并 → 日期接龙 → 定计划
    screens = [s for s in (payload.get("screens") or []) if isinstance(s, dict)]
    gap_before = len(health.get("gap_risk") or [])
    merged = merge_screens(screens, account, health)
    if not merged:
        # 空解析不能当「0 新文」记成功（2026-12-11 旧流程踩过的坑，新流程同样适用）
        raise WechatClientError(
            "主页未识别到文章标题（未渲染或 OCR/解析失败；stopped_because="
            f"{ctx['stopped_because'] or '?'}）")
    ctx["screens"] = len(screens)
    ctx["merged"] = carry_forward_dates(merged)
    health["screens"] += len(screens)
    health["merged"] += len(ctx["merged"])
    rows, plan = build_plan(
        ctx["merged"], seen=ctx["seen"], baseline=ctx["baseline"], first_run_limit=first_run_limit,
        since_ts=ctx["since_ts"], until_ts=ctx["until_ts"], now=now)
    ctx["plan"] = plan
    ctx["rows"] = rows
    health["paid_skip"] += plan["paid_skip"]
    _note_truncation(account, ctx["stopped_because"], plan, first_run_limit, health)
    if ctx["backfill"] and plan.get("dates_missing"):
        # 一条日期都没读到：补齐范围实际没生效，必须让人看见，不能悄悄按「顶部 N 条」跑完
        health["warnings"].append((
            account, "list_date",
            f"列表日期全部缺失（OCR 没读到日期头），无法按日期截断，只取了顶部 {len(rows)} 条；"
            "请先看预览清单确认"))
    if ctx["backfill"]:
        record = _backfill_record(book, account, ctx["since_ts"], ctx["until_ts"], now)
        ctx["rec"] = record
        # 运行前的断点快照：批量中途发现进错号时用它回滚
        ctx["rec_snapshot"] = {k: (dict(v) if isinstance(v, dict) else v) for k, v in record.items()}
        for row in rows:
            row["collected"] = row["norm"] in record["collected"]
            row["failed"] = row["norm"] in record["failed"]
        ctx["backfill_incomplete"] = bool(
            plan.get("dates_missing") or len(health.get("gap_risk") or []) > gap_before
            or ctx["stopped_because"] in (*_COLLECT_TRUNCATED, "empty"))
    # 待取 = 要打开且不在断点里；断点里 failed 的每次都重试，直到成功
    ctx["fetch_rows"] = [row for row in rows if row["fetch"] and not row.get("collected")]
    ctx["attempted"] = len(ctx["fetch_rows"])
    health["plans"].append(_plan_entry(ctx, rows, (health.get("gap_risk") or [])[gap_before:]))
    if ctx["backfill"]:
        health["backfill"][account] = _backfill_summary(ctx)
    if ctx["count_only"]:
        return  # 纯计数：只到「定计划」，不打开文章、不改 state
    if ctx["first_run"] and baseline_only and not ctx["backfill"]:
        # 旧行为：首跑只把首屏前 N 条写成 baseline/seen，不打开文章
        first_screen = ctx["merged"][0]["screen"]
        ctx["baseline_titles"] = [
            item["norm"] for item in ctx["merged"] if item["screen"] == first_screen
        ][:max(1, int(first_run_limit))]
        ctx["finished"] = True
        return
    # 4. 按块批量取链接（每块结束立即写断点）
    _step_fetch(ctx, runner, health, book=book, backfill_state_path=backfill_state_path, now=now)
    # 5. 断点收尾：没有任何待取（例如只剩付费）时也要把 done 落一次盘
    _write_checkpoint(ctx, health, book, backfill_state_path, now)
    ctx["finished"] = True  # 整号正常走完；中途抛异常时为 False（不写 last_check）


# 技能逐篇结果里的耗时字段（毫秒）→ health["timings"] 的键（秒）
_RESULT_MS_KEYS = (("open_ms", "batch_open"), ("copy_ms", "batch_copy"), ("close_ms", "batch_close"))


def _accumulate_result_timings(health: dict, results) -> None:
    """技能返回的逐篇耗时（毫秒）累加成秒；结果里没有这些字段就不计。"""
    for res in results or []:
        if not isinstance(res, dict):
            continue
        for ms_key, timing_key in _RESULT_MS_KEYS:
            try:
                ms = float(res.get(ms_key) or 0)
            except (TypeError, ValueError):
                ms = 0.0
            if ms > 0:
                health["timings"][timing_key] += ms / 1000.0


def _open_chunk(runner, health: dict, chunk: list[dict], *, profile_title: str, no_top: bool) -> dict:
    """调一次批量取链接；整批没结果时把技能的错误文本当异常交给 _retry_focus 分类。"""
    titles = [row["text"] for row in chunk]

    def _call():
        payload = runner.open_articles(
            titles, 0, profile_title=profile_title, allow_scroll_down=True, no_top=no_top)
        payload = payload if isinstance(payload, dict) else {}
        error = str(payload.get("_error") or "").strip()
        if error and not payload.get("results"):
            raise WechatClientError(error)
        return payload

    t0 = time.time()
    try:
        payload = _retry_focus(runner, lambda: _invoke(health, _call))
    except Exception as exc:
        _raise_classified(exc)
    finally:
        health["timings"]["batch"] += time.time() - t0
    _accumulate_result_timings(health, payload.get("results"))
    return payload


def _index_results(results: list) -> tuple[dict, dict]:
    """results → (按下标, 按标题)。带 index 的只进前者；不带 index（旧技能）的只进后者。"""
    by_index: dict = {}
    by_title: dict = {}
    for res in results:
        try:
            by_index.setdefault(int(res.get("index")), res)
            continue
        except (TypeError, ValueError):
            by_title.setdefault(str(res.get("title") or ""), res)
    return by_index, by_title


def _apply_chunk_results(ctx: dict, chunk: list[dict], payload: dict, health: dict) -> list[dict]:
    """把一块的批量结果按 index 回配到本块标题；返回「未执行」的行（没有 result 条目）。"""
    results = [r for r in (payload.get("results") or []) if isinstance(r, dict)]
    if any(classify_skill_error(r.get("error")) == "identity" for r in results):
        # 批量中途发现进错号：本号这一轮取到的全部作废（调用方丢弃 ctx）
        raise WechatClientSkip("identity", "批量取链接时技能报 WX_IDENTITY_MISMATCH，本号结果全部丢弃")
    by_index, by_title = _index_results(results)
    left: list[dict] = []
    for offset, row in enumerate(chunk):
        res = by_index.get(offset)
        if res is None:
            res = by_title.get(row["text"])  # 旧技能不带 index：回退按标题匹配
        if res is None:
            left.append(row)  # 未执行：不算失败、不计入熔断、不 mark_seen
            continue
        _accept_result(ctx, row, res, health)
    return left


def _accept_result(ctx: dict, row: dict, res: dict, health: dict) -> None:
    """处理一篇已执行的结果：失败记错误（不 mark_seen）；成功则登记 URL 与条目。"""
    account = ctx["account"]
    problem = str(res.get("error") or "").strip() or _validate_article(res)
    if problem:
        ctx["consecutive_failures"] += 1
        health["errors"].append((account, "article", f"{row['text'][:30]}：{problem}"))
        if ctx.get("rec") is not None:
            ctx["rec"]["failed"][row["norm"]] = problem[:200]
        # 关闭失败 / 回不到主页 / 窗口状态未知：立即停该号，不在不确定的页面上继续点
        if ("关闭失败" in problem or "未回到公众号主页" in problem
                or classify_skill_error(problem) == "window_state"):
            raise WechatClientError(problem)
        if ctx["consecutive_failures"] >= WECHAT_CLIENT_MAX_ARTICLE_FAILS:
            raise WechatClientError(f"连续 {ctx['consecutive_failures']} 篇取链接失败，中止该号")
        return
    url = str(res.get("url") or "").strip()
    ctx["consecutive_failures"] = 0
    ctx["norms"].append(row["norm"])
    ctx["opened"] += 1
    if ctx.get("rec") is not None:
        ctx["rec"]["collected"][row["norm"]] = url
        ctx["rec"]["failed"].pop(row["norm"], None)
    if url in ctx["urls"]:
        ctx["dup"] += 1  # 同一 URL 本号本轮已取过（同名卡 / OCR 变体），只入队一次
        return
    ctx["urls"].add(url)
    if _is_summarized_url(url):
        ctx["stock"] += 1
        return
    item = _article_item(
        account, row["text"], url, ctx["category"], mp_aliases=ctx["aliases"],
        list_date=row.get("date", ""))
    if ctx.get("rec") is not None:
        ctx["rec"]["pending"][url] = item
    else:
        ctx["items"].append(item)


def _open_and_apply(ctx: dict, runner, health: dict, chunk: list[dict], *, no_top: bool) -> list[dict]:
    """开一块并回配结果；批量级错误（fatal，或只在 _error 里）先按标记分类再决定去向。

    进错页面 → 整号作废（在应用到结果之前判）；还有没执行的篇时：窗口状态未知 → 停该号，
    微信在托盘 → 本轮停手。
    """
    payload = _open_chunk(runner, health, chunk, profile_title=ctx["profile_name"] or ctx["account"],
                          no_top=no_top)
    # 技能整批失败时原因可能在 fatal，也可能只在 _error（exit≠0 但落点文件里有部分结果）
    fatal = str(payload.get("fatal") or "") or str(payload.get("_error") or "")
    fatal_kind = classify_skill_error(fatal)
    if fatal_kind in _SKIP_KINDS:
        # 这一批是在错的页面上点的：即使还没有 result 条目，本号本轮结果也全部作废
        raise WechatClientSkip(fatal_kind, f"批量取链接时技能报错：{fatal[:200]}")
    left = _apply_chunk_results(ctx, chunk, payload, health)
    if left:
        if fatal_kind == "window_state":
            raise WechatClientError(f"WX_WINDOW_STATE {fatal[:200]}")
        if fatal_kind == "no_search_window":
            raise WechatClientRoundStop(fatal[:200])
    elif fatal:
        # 结果齐全但技能报了错：单篇的失败已经逐条记过，这里只留痕批级别的信息
        health["warnings"].append(
            (ctx["account"], "batch", f"批量返回带错误但结果齐全：{fatal[:120]}"))
    return left


def _step_fetch(ctx: dict, runner, health: dict, *, book: dict, backfill_state_path: str, now) -> None:
    """步骤 4：按 WECHAT_CLIENT_BATCH_CHUNK 分块批量取链接。

    第一块回顶部定位，后续块 --no-top 接着上一块往下找；每块结束立即写补齐断点。
    """
    chunk_size = max(1, WECHAT_CLIENT_BATCH_CHUNK)
    rows = ctx["fetch_rows"]
    try:
        for number, start in enumerate(range(0, len(rows), chunk_size)):
            chunk = rows[start:start + chunk_size]
            left = _open_and_apply(ctx, runner, health, chunk, no_top=number > 0)
            if left:
                # 未执行的篇再试一块（仅一次）。WX_WINDOW_STATE / 进错号的 fatal 上面已经停号，
                # 走到这里说明 fatal 为空或不是那两类；重试块回顶部重新定位，靠向下滚动找标题。
                left = _open_and_apply(ctx, runner, health, left, no_top=False)
            if left:
                raise WechatClientError(
                    f"{len(left)} 篇未执行（技能批量提前结束，重试一块后仍没有结果）")
            _write_checkpoint(ctx, health, book, backfill_state_path, now)
    except Exception:
        # 中途停号也把断点落一次盘：这一块里已经取到的 / 已记下失败的都要留到下一次续跑。
        # （非补齐模式 _write_checkpoint 不做任何事；进错号时调用方还会按快照回滚。）
        _write_checkpoint(ctx, health, book, backfill_state_path, now)
        raise


def _write_checkpoint(ctx: dict, health: dict, book: dict, backfill_state_path: str, now) -> None:
    """步骤 5：补齐断点写盘（原子写）。范围内条目全部取到 → done=true。非补齐 / 纯计数不动。"""
    record = ctx.get("rec")
    if record is None or ctx["count_only"]:
        return
    record["updated_at"] = int(now)
    record["done"] = (not ctx.get("backfill_incomplete")
                      and all(row["norm"] in record["collected"] for row in ctx["fetch_rows"]))
    path = backfill_state_path or WECHAT_CLIENT_BACKFILL_STATE
    _save_backfill_book(path, book)
    health["backfill_state"] = path
    ctx["checkpoint_written"] = True


def _discard_account(ctx: dict, health: dict, book: dict, backfill_state_path: str) -> None:
    """进错页面后的收尾：本号本轮写过的断点回滚到运行前的样子，作废的结果不进汇总。"""
    ctx["opened"] = 0                    # 作废的篇不计入「本次新取」
    if ctx.get("rec_snapshot") is not None:
        ctx["rec"] = ctx["rec_snapshot"]  # 汇总按回滚后的断点算
    if not ctx.get("checkpoint_written"):
        return
    snapshot = ctx.get("rec_snapshot")
    if snapshot is None:
        return
    book[ctx["account"]] = snapshot
    try:
        _save_backfill_book(backfill_state_path or WECHAT_CLIENT_BACKFILL_STATE, book)
    except Exception as exc:
        health["warnings"].append((ctx["account"], "backfill_state", f"断点回滚失败：{exc}"[:200]))


def _commit_account(ctx: dict, state: dict, health: dict) -> None:
    """把本号结果写回 health 与 state。

    纯计数 / 补齐模式不动 seen/baseline（增量监控的边界保持原样，重复由落盘 URL 去重兜底）；
    单号中途失败时，失败之前已成功取到链接的篇照常 mark_seen（与旧流程一致）。
    """
    health["opened"] += ctx["opened"]
    health["new"] += len(ctx["items"])
    health["stock_skip"] += ctx["stock"]
    health["dup_skip"] += ctx["dup"]
    if ctx["count_only"] or ctx["backfill"]:
        return
    if ctx.get("baseline_titles"):
        mark_seen(state, ctx["key"], ctx["baseline_titles"], last_check=int(time.time()))
        _set_baseline(state, ctx["key"], ctx["baseline_titles"])
        health["baseline"].append(ctx["account"])
        return
    if ctx["norms"]:
        mark_seen(state, ctx["key"], ctx["norms"], last_check=int(time.time()))
        if ctx["first_run"]:
            # 首跑把成功取到链接的标题写成初始边界；失败的下次仍可重试
            _set_baseline(state, ctx["key"], ctx["norms"])
            health["baseline"].append(ctx["account"])
    if ctx["first_run"]:
        health["first_run"] += ctx["attempted"]
    if ctx.get("finished"):
        _touch(state, ctx["key"])  # 与旧流程一致：整号正常走完才更新 last_check


def _resolve_flow() -> tuple[str, bool]:
    """(实际流程, 配置是否可识别)。无法识别的 WECHAT_CLIENT_FLOW 按 legacy 执行并告警。"""
    raw = str(WECHAT_CLIENT_FLOW or "").strip().lower()
    if raw in ("collect", "legacy"):
        return raw, True
    return "legacy", False


def _skill_supports_collect() -> bool:
    """已安装的 wechat-content 技能是否已带 open --collect（2026-12-12 技能侧新能力）。

    只读 scripts/wechat_content.py 源码里有没有 "--collect"：不起进程、不碰微信、不看窗口状态。
    读不到一律当不支持——退回旧流程总比点进第一个号才发现强。
    """
    try:
        cli = wx.wechat_content_dir() / "scripts" / "wechat_content.py"
        return "--collect" in cli.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return False


def _runner_supports_collect(runner) -> bool:
    """只有生产 ClientRunner 做技能能力检查；测试的假 runner 直接视为支持。

    单测因此不依赖本机装的是哪一版技能；生产则在开跑前就知道该不该退回旧流程。
    """
    if not isinstance(runner, ClientRunner):
        return True
    return _skill_supports_collect()


def _discover_collect(state: dict, entries: list[dict], *, names, first_run_limit: int,
                      baseline_only: bool, count_only: bool, backfill_since, backfill_until,
                      backfill_state_path, runner) -> tuple[list[dict], dict]:
    """collect 新流程（2026-12-12，默认）：先数后取。

    A 选号 → B 预检（available / preflight / 复用搜一搜窗口）→ C 逐号跑 _collect_account
    → D 收尾（untop）。返回 (items, health)；state 只在内存变更，由 run.py --apply 落盘。
    """
    started = time.time()
    now = int(started)
    health = _new_health()
    backfill = backfill_since is not None or backfill_until is not None
    health.update({
        "flow": "collect",
        "count_only": bool(count_only),
        "backfill_mode": backfill,
        "backfill_state": (backfill_state_path or WECHAT_CLIENT_BACKFILL_STATE) if backfill else "",
        "config": {
            "chunk": WECHAT_CLIENT_BATCH_CHUNK,
            "collect_screens": WECHAT_CLIENT_COLLECT_SCREENS,
            "backfill_screens": WECHAT_CLIENT_BACKFILL_SCREENS,
            "max_article_fails": WECHAT_CLIENT_MAX_ARTICLE_FAILS,
            "uia_probe": WECHAT_CLIENT_UIA_PROBE,
        },
    })
    # A. 选号
    wanted = _select_accounts(entries, names)
    if not wanted:
        health["errors"].append(("all", "no_accounts", "订阅名单为空或 --names 未命中"))
        health["elapsed"] = round(time.time() - started, 1)
        return [], health
    # B. 预检：窗口不可用 → 本轮所有号跳过、不做任何点击
    if not _round_preflight(runner, health, wanted):
        health["elapsed"] = round(time.time() - started, 1)
        return [], health
    try:
        _round_ensure_search(runner, health)
    except WechatClientRoundStop as exc:
        return _stop_round(health, wanted, exc, started)
    # C. 逐号
    book = _load_backfill_book(health["backfill_state"], health) if backfill else {}
    state_path = backfill_state_path or WECHAT_CLIENT_BACKFILL_STATE
    items: list[dict] = []
    round_stopped = False
    try:
        for index, entry in enumerate(wanted):
            account = str(entry.get("name") or "").strip()
            account_started = time.time()
            ctx = _new_account_ctx(entry, state)
            ctx["count_only"] = bool(count_only)
            ctx["backfill"] = backfill
            ctx["since_ts"], ctx["until_ts"] = backfill_since, backfill_until
            discard = False
            failed = False
            record = None
            try:
                record = (_backfill_record(book, account, backfill_since, backfill_until, now)
                          if backfill else None)
                if record is not None and not ctx["count_only"] and record.get("done"):
                    ctx["done"] = True  # 上次已补完且 since/until 没变：不再搜索/滚屏
                    ctx["rec"] = record
                else:
                    _collect_account(
                        ctx, runner, health,
                        first_run_limit=max(1, int(first_run_limit or WECHAT_CLIENT_FIRST_RUN_LIMIT)),
                        baseline_only=baseline_only, book=book, backfill_state_path=state_path, now=now)
            except WechatClientRoundStop as exc:
                round_stopped = True
                failed = True
                health["errors"].append((account, exc.kind, f"{exc}；{exc.hint}"))
                health["skipped"].append(account)
                for rest in wanted[index + 1:]:
                    name = str((rest or {}).get("name") or "")
                    health["skipped"].append(name)
                    health["errors"].append((name, exc.kind, "本轮已停手，未执行"))
            except WechatClientSkip as exc:
                discard = True
                failed = True
                health["errors"].append((account, exc.kind, str(exc)[:200]))
                health["skipped"].append(account)
            except Exception as exc:  # 单号失败不拖累其他号
                failed = True
                kind = classify_skill_error(exc) or type(exc).__name__
                health["errors"].append((account, kind, str(exc)[:200]))
                health["skipped"].append(account)
            finally:
                # 无论成败都恢复到搜一搜标签：遗留的文章/主页标签会让下一次搜索误判。
                # 断点已完成的号没有做过任何 UI 操作，不必多调一次技能。
                restore = getattr(runner, "restore_search_tab", None)
                if restore and not ctx.get("done"):
                    t0 = time.time()
                    try:
                        _invoke(health, restore)
                    except Exception as exc:
                        health["warnings"].append((account, "restore_search", str(exc)[:120]))
                    health["timings"]["restore"] += time.time() - t0
            if discard:
                _discard_account(ctx, health, book, state_path)
            else:
                if backfill and not ctx["count_only"] and record is not None:
                    ctx["items"].extend(record["pending"].values())
                _commit_account(ctx, state, health)
                items.extend(ctx["items"])
                if not failed and not round_stopped:
                    health["ok"] += 1  # 只有正常走完的号才算成功；失败/跳过的不计入
            if backfill and ctx.get("rows"):
                health["backfill"][account] = _backfill_summary(ctx)
            elif backfill and ctx.get("done"):
                done_n = len((ctx.get("rec") or {}).get("collected") or {})
                health["backfill"][account] = {"in_range": done_n, "collected_prev": done_n,
                                               "newly": 0, "failed": 0, "remaining": 0}
            acct_elapsed = round(time.time() - account_started, 1)
            health["accounts_detail"].append(_account_detail(ctx, acct_elapsed))
            print(_account_line(ctx, acct_elapsed, health))
            if round_stopped:
                break
            if index < len(wanted) - 1:
                time.sleep(WECHAT_CLIENT_ACCOUNT_GAP)
    finally:
        # 无论成败都清掉置顶（批量进程被强杀后的兜底）
        untop = getattr(runner, "untop", None)
        if untop:
            try:
                _invoke(health, untop)
            except Exception:
                pass
    # D. 收尾
    health["elapsed"] = round(time.time() - started, 1)
    return items, health


def _account_detail(ctx: dict, elapsed: float) -> dict:
    detail = {"account": ctx["account"], "elapsed": elapsed, "new": len(ctx["items"]),
              "flow": "collect"}
    if ctx.get("merged"):
        detail.update({"screens": ctx["screens"], "merged": len(ctx["merged"]),
                       "identity": ctx["identity"], "profile_name": ctx["profile_name"],
                       "stopped_because": ctx["stopped_because"],
                       "plan": ctx["plan"].get("mode", ""), "to_fetch": len(ctx["fetch_rows"])})
    return detail


def _account_line(ctx: dict, elapsed: float, health: dict) -> str:
    """每号一行：耗时 · 清单规模 · （补齐进度）· 新文 / 待取。"""
    account = ctx["account"]
    if ctx.get("done"):
        return f"[wechat-client] {account}: 取链断点已完成（done） · 待交接 {len(ctx['items'])} 篇"
    line = f"[wechat-client] {account}: {elapsed}s"
    if ctx["identity"]:
        line += f" · identity={ctx['identity']}"
    if ctx.get("merged"):
        line += f" · 清单 {ctx['screens']}屏/{len(ctx['merged'])}条"
    summary = (health.get("backfill") or {}).get(account)
    if summary:
        line += (f" · 范围内 {summary['in_range']} · 断点已取 {summary['collected_prev']}"
                 f" · 本次新取 {summary['newly']} · 失败 {summary['failed']}"
                 f" · 剩 {summary['remaining']}")
    if ctx["count_only"]:
        line += f" · 待取 {len(ctx['fetch_rows'])} 篇（纯计数）"
    else:
        line += f" · 新文 {len(ctx['items'])}"
    return line
