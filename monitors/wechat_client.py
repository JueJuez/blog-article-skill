"""monitors/wechat_client.py — 微信公众号客户端监控源（2026-12-11）。

数据源不是接口，而是 Windows 微信桌面客户端（`wechat-content` 的 client 通道）：
  1. 搜一搜结果页点公众号卡 → 公众号主页；
  2. 首跑默认跨页抓最近 N 篇（N=WECHAT_CLIENT_FIRST_RUN_LIMIT，默认 20）并交给
     apply_summaries；URL 已在总结登记表的条目不重复入队（存量排除）。
     baseline_only=True 可恢复“只写首屏 baseline/seen、不产条目”的旧行为；
  3. 增量从顶部逐页扫，遇到 baseline/seen 标题即视为“已到上次边界”；
  4. 对未见标题逐篇 `open --title --copy-url --close` 取 mp 直链，再复用
     `monitors/run.py:apply_summaries` 的 article 管线抓正文/总结/落盘。

硬边界：
  - 必须 Windows 前台微信窗口；运行期间不能同时用鼠标键盘；只用于人工触发的
    `run.py --mode wechat-client`，不进入 `--mode auto` / `--parallel`。
  - 只读：只点击/按键/滚轮/复制链接，不改窗口尺寸、不发布、不留言。
  - 标题是弱去重键（客户端列表没有文章 ID/URL）；标题被改/OCR 截断时可能重复打开，
    最终由落盘 URL 去重兜底。只有拿到合法 mp URL 且 verified/closed 才 mark_seen。
"""
from __future__ import annotations

import os
import re
import time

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
# 连续多少篇失败即中止该号（窗口/OCR 可能已异常，继续点只会更乱）
WECHAT_CLIENT_MAX_ARTICLE_FAILS = int(os.environ.get("WECHAT_CLIENT_MAX_ARTICLE_FAILS", "2"))
# 焦点/遮挡类失败的有界重试次数（P0）；只在可恢复错误上重试，不掩盖真实异常。
WECHAT_CLIENT_FOCUS_RETRIES = int(os.environ.get("WECHAT_CLIENT_FOCUS_RETRIES", "2"))
# 运行期把微信窗口置顶（P0）；显式 0 可关闭。
WECHAT_CLIENT_TOPMOST = os.environ.get("WECHAT_CLIENT_TOPMOST", "1") != "0"
# 点账号卡时按 Ctrl（实验项，默认关）：微信主页更像同窗口导航而非新标签，
# 保住搜一搜窗口靠 search 的后退恢复，不靠 Ctrl+Click。
WECHAT_CLIENT_CTRL_CLICK = os.environ.get("WECHAT_CLIENT_CTRL_CLICK", "0") != "0"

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

    def open_articles(self, titles: list[str], page: int = 0) -> dict:
        """单进程批量取链接（P1）；失败时返回技能的部分结果。"""
        return wx.client_open_articles(
            titles, page=page, topmost=WECHAT_CLIENT_TOPMOST, skip_text=True,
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
        "timings": {"search": 0.0, "account": 0.0, "batch": 0.0, "pages": 0.0},
        "accounts_detail": [],
    }


def format_health(health: dict) -> str:
    seg = f"账号 {health.get('ok', 0)} · 新文 {health.get('new', 0)}"
    if health.get("opened"):
        seg += f" · 打开 {health['opened']}"
    if health.get("pages"):
        seg += f" · 扫描 {health['pages']} 页"
    if health.get("baseline"):
        seg += f" · 首跑基线 {'/'.join(health['baseline'])}"
    if health.get("first_run"):
        seg += f" · 首跑抓取 {health['first_run']}"
    if health.get("stock_skip"):
        seg += f" · 存量跳过 {health['stock_skip']}"
    if health.get("paid_skip"):
        seg += f" · 付费跳过 {health['paid_skip']}"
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
    timings = health.get("timings") or {}
    if timings and any(float(v or 0) > 0 for v in timings.values()):
        seg += (f" · 耗时 搜索{float(timings.get('search') or 0):.0f}s"
                f"/主页{float(timings.get('account') or 0):.0f}s"
                f"/取链接{float(timings.get('batch') or 0):.0f}s")
    if health.get("elapsed"):
        seg += f" · 总用时 {health['elapsed']}s"
    return seg


def _article_item(account: str, title: str, url: str, category: str = "") -> dict:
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
    """焦点/遮挡类失败的有界重试；重试前确保搜一搜窗口在前台。"""
    attempts = WECHAT_CLIENT_FOCUS_RETRIES if attempts is None else max(0, int(attempts))
    last: Exception | None = None
    for attempt in range(attempts + 1):
        try:
            return fn()
        except WechatClientUnavailable:
            raise
        except Exception as exc:
            last = exc
            if attempt >= attempts or not _is_focus_error(exc):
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
                           runner: ClientRunner | None = None) -> tuple[list[dict], dict]:
    """扫订阅号主页，返回 (items, health)；state 只在内存变更，由 run.py --apply 落盘。

    首跑（无 seen/baseline）默认跨页抓最近 first_run_limit（默认 20）篇并交给
    apply_summaries；URL 已在总结登记表的条目不重复入队（存量排除）。
    baseline_only=True 恢复旧行为：只把首屏标题写 baseline/seen，不打开文章。
    include_baseline 为兼容旧调用保留，不再改变行为。
    """
    started = time.time()
    health = _new_health()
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
                if not page_items and first_run:
                    # 首跑首屏偶发 OCR 空（页面还在渲染）：补一次开局页，避免漏掉置顶/首篇。
                    time.sleep(0.5)
                    first_payload = _retry_focus(runner, lambda: runner.open_account(account))
                    page_items = _parse_items(first_payload, account, health)
                if not page_items and not first_payload.get("ok"):
                    raise WechatClientError("主页未打开或没有识别到文章标题")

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
