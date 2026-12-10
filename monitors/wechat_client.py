"""monitors/wechat_client.py — 微信公众号客户端监控源（2026-12-11）。

数据源不是接口，而是 Windows 微信桌面客户端（`wechat-content` 的 client 通道）：
  1. 搜一搜结果页点公众号卡 → 公众号主页；
  2. 首跑只取主页首屏最近 N 篇，写 baseline/seen，不产 item；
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

# 首跑只建基线：最近 N 篇（客户端主页首屏约 20 条）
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


def _parse_items(payload: dict, account: str) -> list[dict]:
    """技能 JSON → [{text, norm, pinned}]；按 norm 去重并保留页面顺序。"""
    out: list[dict] = []
    seen: set[str] = set()
    for raw in (payload or {}).get("items") or []:
        if not isinstance(raw, dict):
            continue
        text = str(raw.get("text") or "").strip()
        if not _is_title(text) or text == account:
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
        ok, reason = wx.client_available()
        if not ok:
            raise WechatClientUnavailable(reason)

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

    def search_account(self, name: str) -> dict:
        return wx.client_search_account(name)

    def open_account(self, name: str) -> dict:
        return wx.client_open_account(
            name, max_items=WECHAT_CLIENT_PAGE_ITEMS,
            min_title_len=WECHAT_CLIENT_MIN_TITLE_LEN,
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

    def open_article(self, title: str) -> dict:
        return wx.client_open_article(title)

    def close_window(self) -> dict:
        return wx.client_close_window()


def _new_health() -> dict:
    return {
        "ok": 0,
        "new": 0,
        "baseline": [],
        "errors": [],
        "skipped": [],
        "pages": 0,
        "opened": 0,
        "elapsed": 0.0,
    }


def format_health(health: dict) -> str:
    seg = f"账号 {health.get('ok', 0)} · 新文 {health.get('new', 0)}"
    if health.get("opened"):
        seg += f" · 打开 {health['opened']}"
    if health.get("pages"):
        seg += f" · 扫描 {health['pages']} 页"
    if health.get("baseline"):
        seg += f" · 首跑基线 {'/'.join(health['baseline'])}"
    if health.get("skipped"):
        seg += f" · 跳过 {'/'.join(health['skipped'])}"
    errors = health.get("errors") or []
    if errors:
        detail = "；".join(f"{name}({kind}: {msg})" for name, kind, msg in errors)
        seg += f" · 异常 {detail}"
    if health.get("elapsed"):
        seg += f" · 用时 {health['elapsed']}s"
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


def discover_wechat_client(state: dict, entries: list[dict], *,
                           names: set[str] | None = None,
                           include_baseline: bool = False,
                           max_pages: int | None = None,
                           runner: ClientRunner | None = None) -> tuple[list[dict], dict]:
    """扫订阅号主页，返回 (items, health)；state 只在内存变更，由 run.py --apply 落盘。"""
    started = time.time()
    health = _new_health()
    pages_cap = max(1, int(max_pages or WECHAT_CLIENT_MAX_PAGES))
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

    items: list[dict] = []
    for index, entry in enumerate(wanted):
        account = str(entry.get("name") or "").strip()
        key = _source_key(entry)
        seen = get_seen(state, key)
        baseline = set(_get_baseline(state, key))
        first_run = not seen and not baseline
        try:
            prepare = getattr(runner, "prepare", None)
            if prepare:
                prepare()
            runner.search_account(account)
            first_payload = runner.open_account(account)
            page_items = _parse_items(first_payload, account)
            if not page_items and not first_payload.get("ok"):
                raise WechatClientError("主页未打开或没有识别到文章标题")

            if first_run and not include_baseline:
                baseline_titles = [item["norm"] for item in page_items[:WECHAT_CLIENT_FIRST_RUN_LIMIT]]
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
            page_cap = 1 if (first_run and include_baseline) else pages_cap
            consecutive_failures = 0
            first_article = True

            if include_baseline and first_run:
                # 首跑把首屏也总结：只处理第 0 页，处理成功后 seen 自然成为下次边界。
                page_cap = 1

            while True:
                candidates, hit_boundary, pinned_boundary = _pick_candidates(
                    current_items, boundary, processed
                )
                if candidates:
                    item = candidates[0]
                    if not first_article:
                        time.sleep(WECHAT_CLIENT_ARTICLE_GAP)
                    first_article = False
                    try:
                        result = runner.open_article(item["text"])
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
                    items.append(_article_item(account, item["text"], url, entry.get("category", "")))
                    mark_seen(state, key, [item["norm"]], last_check=int(time.time()))
                    processed.add(item["norm"])
                    consecutive_failures = 0
                    health["new"] += 1
                    health["opened"] += 1
                    current_items = _refresh_page(runner, account, current_page, current_items)
                    continue

                # 当前页没有可处理候选：到边界就停；否则翻下一页。
                if hit_boundary or pinned_boundary or first_run and include_baseline:
                    break
                if current_page + 1 >= page_cap:
                    if page_cap >= pages_cap and pages_cap > 1:
                        health["errors"].append(
                            (account, "page_cap", f"达到单号 {page_cap} 页上限，可能还有更早未扫内容")
                        )
                    break
                current_page += 1
                account_pages += 1
                current_items = _parse_items(runner.page(current_page), account)
                if not current_items:
                    break

            health["pages"] += account_pages
            health["ok"] += 1
            _touch(state, key)
        except WechatClientUnavailable:
            raise
        except Exception as exc:  # 单号失败不拖累其他号
            health["errors"].append((account, type(exc).__name__, str(exc)[:200]))
            health["skipped"].append(account)
        finally:
            try:
                runner.close_window()
            except Exception:
                pass
        if index < len(wanted) - 1:
            time.sleep(WECHAT_CLIENT_ACCOUNT_GAP)

    health["elapsed"] = round(time.time() - started, 1)
    return items, health


def _refresh_page(runner: ClientRunner, account: str, page: int,
                  fallback: list[dict]) -> list[dict]:
    """关闭文章后把主页重新定位到当前页；失败时重开一次公众号主页。"""
    try:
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
