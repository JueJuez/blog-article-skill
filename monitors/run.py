"""monitors/run.py — 订阅监控命令行入口。

默认模式（发现）：检查所有订阅源，输出「新内容」JSON 列表，供上层 AI 调用总结管线。
  python monitors/run.py

应用模式（直接总结）：发现新内容后直接调 articles/videos 管线落盘。
  python monitors/run.py --apply

订阅配置：monitors/subscriptions.json（参考 subscriptions.example.json）
  {
    "wechat":   [{"mp_id": "MP_XXX", "name": "中金研究"}],
    "bilibili": [{"uid": "22675713"}]
  }

认证：B站用根目录 .env 的 BILI_COOKIE（登录态 Cookie，动态接口硬性要求，缺失则降级游客态并告警）；
      公众号用 monitors/.wechat_auth.json 里的 JWT（weread.111965.xyz 转发服务器签发，数小时失效，
      run.py 检测到失效会自动弹码并阻塞等待扫码续期，扫到即自动继续抓取公众号源、无需手动重跑；
      超时或 WECHAT_RELOGIN_WAIT=0 才退回「本次跳过、下次恢复」；B站照常不受影响）。
"""
import sys
import os
import re
import json
import time
import random
import argparse
import subprocess
from datetime import date

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

# 加载 .env（使 WEREAD_SOURCE_ENABLED / BILI_COOKIE 等配置生效；load_dotenv 默认不覆盖已 export 的环境变量）。
# 历史坑：run.py 曾从不加载 .env，导致 .env 中已设好的 WEREAD_SOURCE_ENABLED=1 不生效，
# 公众号源退化去执行旧 wewe-rss 代理废墟代码（其停用提示文案误称"等代理源站恢复"），新路径形同虚设。
try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(BASE_DIR, ".env"))
except Exception:
    pass

# 状态 Ledger（P0, PLAN-20260828-parallel-monitor）：每源结果可查询/重驱；
# 同目录模块，run.py 作为脚本执行时 monitors/ 已在 sys.path[0]。
from status_store import (  # noqa: E402
    new_run_id, record_task, finalize_run,
    detect_asr_max_concurrency,
)
from prompts.classify import classify_note_type  # noqa: E402
from prompts.templates import (  # noqa: E402
    NOTE_TEMPLATES, QUALITY_GATE_SELFCHECK, get_note_prompt, source_chars_of,
)

def _ledger_record_discover(run_id: str, items: list) -> None:
    """发现阶段：按源聚合记录 discovered 计数（P0 仅每源结果，不逐条）。"""
    counts: dict = {}
    for it in items:
        src = it.get("source") or it.get("route") or "unknown"
        key = "wechat" if src == "wechat" else ("bili" if src in ("bili", "bilibili") else src)
        c = counts.setdefault(key, 0)
        c += 1
    for src, n in counts.items():
        record_task(run_id, src, f"discover:{src}", "discover", "ok", title=f"discovered {n}")


def _ledger_record_land(run_id: str, stats: dict, scys_pending_n: int = 0) -> None:
    """落盘阶段：从 apply_summaries 的 stats 聚合每源 landed/skipped，scys 单独记 pending。"""
    record_task(run_id, "bili", "land:bili", "land", "ok",
                title=f"video={stats.get('video',0)} dynamic={stats.get('dynamic_full',0)+stats.get('dynamic_light',0)} "
                      f"charging_skip={stats.get('video_charging_skip',0)} short_skip={stats.get('short_skip',0)} "
                      f"video_short_skip={stats.get('video_short_skip',0)}")
    record_task(run_id, "wechat", "land:wechat", "land", "ok",
                title=f"article={stats.get('article',0)} ad_skip={stats.get('ad_skip',0)}")
    if stats.get("error", 0):
        record_task(run_id, "pipeline", "land:error", "land", "error",
                    error=f"{stats['error']} 条处理异常", title=f"errors={stats['error']}")
    if stats.get("refetch_pending", 0):
        record_task(run_id, "pipeline", "land:refetch", "land", "retry",
                    title=f"refetch_pending={stats['refetch_pending']}")
    if scys_pending_n:
        record_task(run_id, "scys", "land:scys", "land", "ok",
                    title=f"scys pending {scys_pending_n}")


def _build_summary(stats: dict, scys_pending_n: int) -> dict:
    """把 apply_summaries 的 stats 折算成 ledger 的 per_source 汇总（P0 每源结果）。"""
    out = {
        "bili": {
            "landed": stats.get("video", 0) + stats.get("dynamic_full", 0) + stats.get("dynamic_light", 0),
            "skipped": stats.get("video_charging_skip", 0) + stats.get("short_skip", 0)
                     + stats.get("video_short_skip", 0),
        },
        "wechat": {
            "landed": stats.get("article", 0),
            "skipped": stats.get("ad_skip", 0),
        },
        "pipeline": {
            "error": stats.get("error", 0),
            "refetch_pending": stats.get("refetch_pending", 0),
        },
    }
    if scys_pending_n:
        out["scys"] = {"pending": scys_pending_n}
    return out


def _load_env():
    """依赖无关地解析项目根 .env 到 os.environ（仅 setdefault，不覆盖已有值）。

    确保 BILI_COOKIE 等变量在导入 monitors 前就位（bilibili 在模块加载时读取 cookie）。
    """
    env_path = os.path.join(BASE_DIR, ".env")
    try:
        with open(env_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k, v = k.strip(), v.strip().strip('"').strip("'")
                os.environ.setdefault(k, v)
    except FileNotFoundError:
        pass


_load_env()

from monitors.state import load_state, save_state  # noqa: E402
from monitors.wechat import (  # noqa: E402
    WereadClient, WechatSource, trigger_relogin,
)
from monitors.bilibili import BilibiliSource, _SOURCE_GAP  # noqa: E402
from monitors import bilibili as _bili_mod  # noqa: E402  健康度行读 LAST_COOKIE_EVENT 用模块引用
from monitors.ad_filter import is_fully_ad, purify_content  # noqa: E402

SUB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "subscriptions.json")
AUTH_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".wechat_auth.json")
# 公众号正文限流重试队列：正文抓空（疑似微信限流）的文章暂存于此，下次运行优先重抓
PENDING_REFETCH_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pending_refetch.json")
# 降级待总结队列：无外部 AI 时抓到的原文（raw 文件）在此排队，由 filter_pending 刷新
# prompt/装配材料包、派子 Agent 写稿后经 save_pending 落盘（含 folder 归档），完成降级闭环
PENDING_SUMMARY_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pending_summaries.json")
# 每类型「安全上限」（防极端 UP 单窗口发几百条刷爆笔记）；真正的内容量由
# 时间窗口（BILI_FIRST_WINDOW_DAYS / BILI_DAILY_WINDOW_DAYS）约束，不是这个 count。
FIRST_RUN_LIMIT = int(os.environ.get("FIRST_RUN_LIMIT", "50"))
# 短动态轻量化阈值：正文去广告净化后长度 <= 此值，走「短动态速览」（直接存原文，不调重 LLM 总结模板）
SHORT_DYNAMIC_MAX = int(os.environ.get("BILI_SHORT_DYNAMIC_MAX", "80"))
# 公众号逐篇抓正文的间隔秒数（+0~3s 抖动）。2026-07-23 实测：无间隔连抓 25 篇，
# 第 5 篇起被微信限流返回空正文页——这个间隔是硬保护，不要调 0。
WECHAT_GAP = float(os.environ.get("WECHAT_GAP", "6"))
# 公众号 token 失效触发重新登录后，主进程阻塞等待用户扫码续期的时长（秒）。
# 扫到即自动继续抓取公众号（无需手动重跑）；超时则本次跳过、下次恢复。
# 设为 0 可恢复「本次跳过、下次恢复」旧行为（适合无人值守定时任务）。
WECHAT_RELOGIN_WAIT = int(os.environ.get("WECHAT_RELOGIN_WAIT", "180"))
# 正文短于此值视为「限流空页/无正文」，不落 raw、进重试队列（下次运行优先重抓）
MIN_CONTENT_LEN = int(os.environ.get("WECHAT_MIN_CONTENT_LEN", "100"))
# 正文极短（低于此值）才疑似「限流/空壳」值得重试；介于 EMPTY_SHELL_LEN 与 MIN_CONTENT_LEN
# 之间的是「真短文」（确已抓到、有内容），不再当限流重试，归类为短文跳过（见 empty-retry 拆分）。
EMPTY_SHELL_LEN = int(os.environ.get("WECHAT_EMPTY_SHELL_LEN", "15"))
# 监控产出默认归档分类（Obsidian/飞书目录第一级）；订阅条目可用 "category" 字段覆盖
DEFAULT_CATEGORY = os.environ.get("MONITOR_DEFAULT_CATEGORY", "投资交易")
# 公众号文章连续抓取正文为空（限流空页 / 微信扫码墙 / 文章已删除）达到此次数，
# 判定为「不可抓取」，移出重试队列并明确上报（不再无限重试刷虚假告警）。可调。
WECHAT_MAX_REFETCH = int(os.environ.get("WECHAT_MAX_REFETCH", "3"))
# 公众号源总开关。置 0 = 整个微信公众号「发现新文」链路停摆（不再探代理、不弹二维码、
# 不尝试补抓），B站/scys 照常。用于代理源站长期不可用时把每日增量从无意义的等待中摘出来。
# 2026-09-18 起默认 0：weread 代理源站 502（8-28 起死），详见 monitors/PROXY_NOTES.md §9。
# 注意：只停「列表发现」；手工贴 mp.weixin.qq.com 链接落盘不受此开关影响（正文直连仍可用）。
WECHAT_SOURCE_ENABLED = os.environ.get("WECHAT_SOURCE_ENABLED", "0") == "1"
# weread 直连公众号源总开关（PLAN-20260919，wewe-rss 死代理的接替）。默认 0：
# 微信读书列表接口需扫码登录态，且每日多打 4 个列表请求，经用户显式开启才参与每日增量。
# 开启后：订阅名单仍取 subscriptions.json 的 wechat 列表，bookId 映射独立维护在
# monitors/weread.py（BOOK_ID_FALLBACK + .mp_cache.json + .mp_bookid_cache.json）；
# 正文走 mp 直链，不经 weread。
WEREAD_SOURCE_ENABLED = os.environ.get("WEREAD_SOURCE_ENABLED", "0") == "1"
# ---- 微信客户端源：身份拦截（2026-12-12）----
# 客户端靠「搜一搜 → 点账号卡」进主页，标题是弱键：进错号曾是静默错误（进了别的号也算成功，
# mp_name 写的是请求名）。apply_summaries 抓到正文后、总结前做一次终检：页面真实号名既不等于
# 订阅名、也不在别名里 → 不总结、记一笔。默认开；WECHAT_IDENTITY_GATE=0 关闭。
WECHAT_IDENTITY_GATE = os.environ.get("WECHAT_IDENTITY_GATE", "1") != "0"
# 错号条目的留痕文件（按 url 去重，供事后核对/补订阅别名）
IDENTITY_MISMATCH_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), ".wxclient_identity_mismatch.json")
_SECONDS_PER_DAY = 86400
# 客户端预览（纯计数）时每号最多打印多少条计划，超出注明总条数
_CLIENT_PLAN_PRINT_MAX = 60
# ---- scys（生财有术）日常监控（「跑一下」第三源，2026-08-20 接入） ----
# 复用 scripts/scys_batch_fetch.py 入口按领域增量抓新帖。窗口默认 7 天而非 1 天：
# 新帖常在发布数日后才被标精华（互动也要时间发酵），窗口太窄会永久漏掉
# 「晚精华/晚高互动」帖；重复抓由其 state.json 的 done 列表去重兜底，窗口放大
# 只多翻列表页、不多抓正文。传 --no-digested-only：精华直通 + 非精华按互动门槛
# （投锚≥30 或 点赞≥80，阈值在 scys_projects.json）过滤，兼顾官方指南污染问题。
SCYS_CONFIG_PATH = os.path.join(BASE_DIR, "scripts", "scys_projects.json")
SCYS_PENDING_PATH = os.path.join(BASE_DIR, "notes", "_scraped", "scys", "pending_summaries.json")
SCYS_DAILY_WINDOW_DAYS = int(os.environ.get("SCYS_DAILY_WINDOW_DAYS", "7"))
SCYS_FIRST_WINDOW_DAYS = int(os.environ.get("SCYS_FIRST_WINDOW_DAYS", "7"))
SCYS_DAILY_LIST_PAGES = int(os.environ.get("SCYS_DAILY_LIST_PAGES", "2"))


def _scys_daily_cmd(project: str, since_days: int) -> list:
    return [sys.executable, os.path.join(BASE_DIR, "scripts", "scys_batch_fetch.py"),
            "--project", project, "--since-days", str(since_days),
            "--pages", str(SCYS_DAILY_LIST_PAGES),
            "--no-digested-only"]


def run_scys_daily(entries: list, mode: str = "auto", session=None) -> None:
    """「跑一下」的 scys 分支：按 subscriptions.json 的 scys 列表逐领域增量抓新帖。

    复用 scys_batch_fetch.py 全链路（列表 → 窗口/精华过滤 → 限速抓取 → 入 scys
    待总结队列），去重靠其 state.json；CDP 不可用 / 单领域失败 → 告警跳过，
    不影响公众号与 B站结果。领域必须存在于 scripts/scys_projects.json。

    会话复用：传入 session（SharedCdpSession）时，scys 在同进程内复用该会话
    （与公众号/重试同一 CDP，Chrome 最多杀一次）；不传则回退子进程（旧行为）。
    """
    try:
        with open(SCYS_CONFIG_PATH, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        known = cfg.get("projects", {})
        defaults = cfg.get("defaults", {})
    except Exception:
        known, defaults = {}, {}
    default_days = SCYS_FIRST_WINDOW_DAYS if mode == "first" else SCYS_DAILY_WINDOW_DAYS
    for s in entries:
        project = s.get("project", "")
        if project not in known:
            print(f"[warn] scys 领域「{project}」不在 scripts/scys_projects.json，跳过", file=sys.stderr)
            continue
        days = int(s.get("since_days") or default_days)
        print(f"\n[scys] 领域「{project}」增量抓取（近 {days} 天窗口，精华过滤按配置默认）...")
        try:
            if session is not None:
                # 同进程复用共享会话：scys / 公众号 / 重试 共用同一 CDP 会话
                import sys as _sys
                _scripts_dir = os.path.join(BASE_DIR, "scripts")
                if _scripts_dir not in _sys.path:
                    _sys.path.insert(0, _scripts_dir)
                from scys_batch_fetch import ScysBatchFetcher
                engagement = {
                    "min_coin": int(defaults.get("nondigested_min_coin", 30)),
                    "min_like": int(defaults.get("nondigested_min_like", 80)),
                    "coin_floor": int(defaults.get("nondigested_coin_floor", 10)),
                }
                fetcher = ScysBatchFetcher(
                    project, known[project], 0, SCYS_DAILY_LIST_PAGES,
                    since_days=days, digested_only=False, min_reading=0,
                    engagement=engagement,
                )
                fetcher.run(session=session)
            else:
                r = subprocess.run(_scys_daily_cmd(project, days), cwd=BASE_DIR)
                if r.returncode != 0:
                    print(f"[warn] scys {project} 抓取退出码 {r.returncode}"
                          f"（可能 CDP 不可用 / 已有 scys 抓取进程在跑），跳过该领域", file=sys.stderr)
        except Exception as e:
            print(f"[warn] scys {project} 执行失败: {e}", file=sys.stderr)
            continue
        time.sleep(3)


def _decide_retry_or_drop(it: dict, max_retry: int, drop_reason=None):
    """抓取正文失败后的处置决策。返回 ("retry", item_with_count) 或 ("drop", reason)。

    - 累计失败次数 < max_retry：继续重试（写入 refetch_next，下次优先重抓）
    - 累计失败次数 >= max_retry：判定不可抓取，移出队列并给出原因（由调用方上报用户）
    - drop_reason：可选，接收累计次数、返回原因文案的函数；缺省为公众号扫码墙口径，
      B站 ASR 分支传自己的文案（2026-12-06）
    """
    cnt = int(it.get("refetch_count", 0)) + 1
    if cnt >= max_retry:
        reason = (drop_reason(cnt) if drop_reason else
                  f"连续 {cnt} 次抓取正文为空（疑似微信扫码墙 / 限流 / 文章已删除），"
                  f"已停止自动重试")
        return ("drop", reason)
    new_it = {k: it[k] for k in it if k != "content"}
    new_it["refetch_count"] = cnt
    return ("retry", new_it)


def _load_json(path: str, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _save_json(path: str, data) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def _stamp_refetch_enqueued_at(items: list, now: int = None) -> list:
    """给待重试条目补 enqueued_at 入队时间戳（仅对缺字段的条目注入）。

    恢复自历史队列的条目保留最初入队时间，本轮新失败条目统一打本批写入时刻，
    供下游区分「本轮新增待重试」与历史遗留，避免跨轮误对齐具体条目。原地修改并返回。
    """
    enq = now if now is not None else int(time.time())
    for it in items:
        it.setdefault("enqueued_at", enq)
    return items


def _item_folder(it: dict) -> str:
    """统一路由器：监控内容归档到 【监控】/<平台>/<账号名>（或系列课子节点）。

    单一真相源见 shared/routing.resolve_folder；不再用旧的「分类/账号」扁平路径。
    """
    from shared.routing import resolve_folder
    return resolve_folder({
        "author": it.get("mp_name") or it.get("sub_name"),
        "mp_name": it.get("mp_name"),
        "sub_name": it.get("sub_name"),
        "title": it.get("title"),
        "source": it.get("source"),
        "route": it.get("route"),
        "url": it.get("url"),
        "category": it.get("category"),
    })


# 账号/周刊通称后缀：命中这些词时，列表标题视为「无实质主题」，需从正文提炼真实标题
_ACCOUNT_GENERIC_SUFFIXES = (
    # 单字/双字通称
    "研究", "精选", "周报", "日报", "晨报", "晚报", "周评", "月报",
    "季报", "年报", "热点", "要闻", "资讯", "动态", "合集", "专辑",
    "目录", "汇总", "回顾", "前瞻", "观察", "点评", "解读", "聚焦",
    # 常见组合
    "本周精选", "本月精选", "本周热点", "本周要闻", "本周资讯", "本周动态",
    "本周汇总", "本周回顾", "本周前瞻", "本周观察", "本周点评", "本周解读",
    "今日热点", "今日要闻", "今日资讯", "今日精选",
    "本周研究", "本周研报", "行业研究", "市场点评", "策略点评",
)


def _is_account_generic_title(title: str) -> bool:
    """标题等于监控账号名/alias，或「账号名/alias + 通称后缀」时，判为泛化。"""
    t = (title or "").strip()
    if not t:
        return True
    try:
        from shared.routing import load_account_registry
        reg = load_account_registry()
    except Exception:
        reg = {}
    for name, info in reg.items():
        aliases = [name] + list(info.get("aliases") or [])
        for a in aliases:
            a = (a or "").strip()
            if not a:
                continue
            if t == a:
                return True
            for suf in _ACCOUNT_GENERIC_SUFFIXES:
                if t == a + suf or t == suf:
                    return True
    return False


# 泛化/问候型列表标题：这些标题在多个不同推文里重复使用，列表不可区分，
# 必须改从正文首句提炼真标题（如「大家好，我是哥飞。」是哥飞真实推文标题，
# 但每篇都叫这名；中金也常把不同文章都叫「中金研究」）。
_GENERIC_RE = re.compile(
    r'^(大家好[，, ]*我是|各位[好呀]?|哈喽|嗨[，, ]|hi[\s,，]|hello[\s,，]|'
    r'亲爱的(朋友|读者)|朋友[们]?：)',
    re.IGNORECASE,
)


def _is_generic_title(title: str) -> bool:
    t = (title or "").strip()
    if not t:
        return True
    if _GENERIC_RE.match(t):
        return True
    # 自报式标题「大家好，我是XXX」整体作为标题
    if re.match(r'^大家好，我是', t):
        return True
    # 过短且无实质中文（如纯账号名/符号）
    if len(t) <= 6 and not re.search(r'[\u4e00-\u9fff]{4,}', t):
        return True
    # 账号名/alias + 通称后缀（如「中金研究」「中金点睛本周精选」）也需从正文提炼
    if _is_account_generic_title(t):
        return True
    return False


def derive_title_from_body(raw_file: str, list_title: str, max_len: int = 36) -> str:
    """列表标题是泛化/问候型时，从正文首句提炼更有信息量的标题。

    规则（确定性，无外部 AI）：
      - 列表标题不泛化 → 原样返回（保留高质量标题，如「7月19日哥飞的朋友们…」）。
      - 泛化 → 读 raw 正文，跳过与列表标题相同的问候首行、引用块、分隔线，
        取首个实质段落的首句（到句末标点）作为标题，过长则截断加省略号。
      - 任何异常或提炼失败 → 退回列表标题，绝不静默丢标题。
    """
    if not _is_generic_title(list_title):
        return list_title.strip()
    if not raw_file or not os.path.exists(raw_file):
        return list_title.strip()
    try:
        text = open(raw_file, encoding="utf-8").read()
    except Exception:
        return list_title.strip()
    in_body = False
    for ln in text.splitlines():
        if ln.strip() == "---":
            in_body = True
            continue
        if not in_body:
            continue
        s = ln.strip()
        if not s or s.startswith(">") or s == list_title.strip():
            continue
        m = re.search(r'[。！？!?]', s)
        cand = s[: m.end()] if m else s
        cand = cand.strip()
        if len(cand) > max_len:
            cand = cand[:max_len].rstrip("，,、；;") + "…"
        if cand and cand != list_title.strip():
            return cand
    return list_title.strip()


def _queue_pending_summary(it: dict, res: dict) -> None:
    """AI 降级时把待总结条目入队（按 url 去重），供外层执行模型接单。

    落盘路径可被 env MON_PENDING_SUMMARY_PATH 覆盖：并行模式下各 worker 写各自 staging
    文件，避免多进程并发读写同一 pending_summaries.json 造成静默丢数据（由父进程合并）。
    """
    if not isinstance(res, dict) or not res.get("need_continue_summary"):
        return
    _path = os.environ.get("MON_PENDING_SUMMARY_PATH", PENDING_SUMMARY_PATH)
    pending = _load_json(_path, [])
    url = it.get("url", "")
    if url and any(p.get("url") == url for p in pending):
        return
    # 机械前置①（DECISION-20260825）：已总结过的 URL 不入队，省 AI 总结 token
    if url:
        from articles import dedup as _dedup
        if _dedup.is_summarized(url=url):
            print(f"[need-summary] 跳过入队（已总结过）: {url}")
            return
    # 标题从正文提炼：列表标题若泛化（如「大家好，我是哥飞。」），改从 body 首句取名
    list_title = res.get("original_title") or it.get("title", "")
    entry_title = derive_title_from_body(res.get("raw_file", ""), list_title)
    # note_type 兜底分类 + prompt 预计算（与 fetch_up_range/scys 队列统一口径）：
    # res 未带 note_type（或为 dynamic 等非模板类型）时按标题+正文开头补判，
    # 保证子 Agent 读队列条目直接按 prompt 总结，无需自调任何 CLI
    note_type = res.get("note_type") or ""
    # 读全文：既供分类器判类型（只用前 4000 字），也供 source_chars_of 算篇幅目标
    raw_text = ""
    raw_path = res.get("raw_file", "")
    if raw_path and os.path.exists(raw_path):
        try:
            with open(raw_path, encoding="utf-8") as f:
                raw_text = f.read()
        except OSError:
            raw_text = ""
    from prompts.provenance import dispatch_fields
    if note_type not in NOTE_TEMPLATES:
        fields = dispatch_fields(entry_title, raw_text)
    else:
        # 已有类型不等于人工指定；来源不明的上游结果保留legacy。
        origin = res.get("generation_context", {}).get("type_origin", "legacy")
        fields = dispatch_fields(entry_title, raw_text, note_type, origin)
    entry = {
        "url": url,
        "title": entry_title,
        "author": res.get("author") or it.get("mp_name", ""),
        **fields,
        "tags": res.get("tags") or [],
        "publish_time": it.get("publish_time", 0),
        "folder": res.get("folder") or _item_folder(it),
        "raw_file": res.get("raw_file", ""),
        "queued_at": int(time.time()),
    }
    pending.append(entry)
    _save_json(_path, pending)
    print(f"[need-summary] 已入降级队列（prompt 已预计算）: {entry_title} -> {entry['raw_file']}")


def _promote_empty_summaries() -> int:
    """不变量保护：pending_summaries 中的条目必须携带真实正文。
    若某条的 raw_file 缺失/正文过短（限流空壳），将其提升回 pending_refetch
    （正文重试队列），使 --refetch-only 成为唯一抓取重试入口，无需 refetch_recover 之类补丁脚本。
    返回提升条数。"""
    s = _load_json(PENDING_SUMMARY_PATH, [])
    if not s:
        return 0
    keep, move = [], []
    for x in s:
        rf = x.get("raw_file", "")
        empty = True
        if rf and os.path.exists(rf):
            try:
                t = open(rf, encoding="utf-8").read()
                body = t.split("\n---\n", 1)[-1] if "\n---\n" in t else t
                body = re.split(r"原文链接", body)[0].replace("> 原始文章内容（自动暂存）", "").strip()
                empty = len(body) < MIN_CONTENT_LEN
            except Exception:
                empty = True
        if empty:
            move.append({k: x[k] for k in x if k != "content"})
        else:
            keep.append(x)
    if move:
        _save_json(PENDING_SUMMARY_PATH, keep)
        ref = _load_json(PENDING_REFETCH_PATH, [])
        seen = {r.get("url") for r in ref}
        for m in move:
            if m.get("url") not in seen:
                ref.append(m)
        _save_json(PENDING_REFETCH_PATH, ref)
    return len(move)


def load_subscriptions() -> dict:
    if os.path.exists(SUB_PATH):
        with open(SUB_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"wechat": [], "bilibili": []}


def write_subscriptions(subs: dict) -> None:
    with open(SUB_PATH, "w", encoding="utf-8") as f:
        json.dump(subs, f, ensure_ascii=False, indent=2)
        f.write("\n")


def find_subscription(subs: dict, query: str):
    """机械查重：某 UP/公众号/scys 是否已在监控名单。

    返回 (platform, entry) 或 None。query 匹配：B站按 uid/name/aliases；
    公众号按 name/aliases/share_url/mp_id；scys 按 project。大小写不敏感、精确匹配。
    用于「新增订阅前先查重」，杜绝手搓 JSON 导致的重复添加（不再靠记忆）。
    """
    q = (query or "").strip().lower()
    if not q:
        return None

    def _hit(entry: dict) -> bool:
        for key in ("uid", "name", "mp_id", "project", "share_url"):
            v = entry.get(key)
            if v is not None and str(v).lower() == q:
                return True
        for alias in entry.get("aliases", []) or []:
            if str(alias).lower() == q:
                return True
        return False

    for b in subs.get("bilibili", []):
        if _hit(b):
            return ("bilibili", b)
    for w in subs.get("wechat", []):
        if _hit(w):
            return ("wechat", w)
    for s in subs.get("scys", []):
        if _hit(s):
            return ("scys", s)
    return None


def add_wechat_entry(subs: dict, name: str, category: str = "") -> tuple[bool, dict]:
    """新增公众号监控条目；同名/别名已在 wechat 列表则返回 (False, 现有条目)。

    只做纯内存变更，落盘由调用方 write_subscriptions；别名匹配忽略大小写/首尾空格。
    """
    q = (name or "").strip()
    if not q:
        raise ValueError("公众号名不能为空")
    for w in subs.get("wechat", []):
        names = [str(w.get("name") or "")] + [str(a) for a in (w.get("aliases") or [])]
        if any(n.strip().lower() == q.lower() for n in names):
            return False, w
    entry = {"name": q}
    if (category or "").strip():
        entry["category"] = category.strip()
    subs.setdefault("wechat", []).append(entry)
    return True, entry


def cmd_subscribe(args, subs: dict) -> None:
    """机械新增 B站UP 监控：先查重，已在名单则回『已在监控名单内』且不修改；
    不在则按窗口参数追加到 subscriptions.json 并落盘。

    窗口语义（对齐「监控新增 / 首抓逻辑」总纲）：
      --sub-all       → 首跑全量（all_videos:true，抓整门课/全部视频）
      --sub-window N  → 首跑窗口 N 天（N个月=N*30；1年=365；2年=730）
      都不传          → 首跑默认 30 天（靠 _BILI_FIRST_WINDOW_DAYS 常量）
    """
    uid = (args.uid or "").strip()
    name = (args.name or "").strip()
    if not uid or not name:
        print("❌ --subscribe 需同时提供 --uid 与 --name", file=sys.stderr)
        return
    # 查重：按 name 或 uid 任一命中即视为已监控
    hit = find_subscription(subs, name) or find_subscription(subs, uid)
    if hit:
        platform, entry = hit
        print(f"✅ 「{name}」已在监控名单内（{platform}），无需重复添加。"
              f"如需按指定窗口一次性抓取，请显式说明。")
        return
    entry = {"name": name, "uid": uid}
    if args.category:
        entry["category"] = args.category
    if args.sub_all:
        entry["all_videos"] = True
    elif args.sub_window:
        entry["window_days"] = args.sub_window
    subs.setdefault("bilibili", []).append(entry)
    write_subscriptions(subs)
    if args.sub_all:
        win_desc = "首跑全量(all_videos)"
    elif args.sub_window:
        win_desc = f"首跑窗口 {args.sub_window} 天"
    else:
        win_desc = "首跑默认 30 天"
    print(f"➕ 已新增 B站监控：{name}（uid={uid}）— {win_desc}。")


def load_weread_auth() -> tuple:
    """优先取环境变量 WEREAD_TOKEN/WEREAD_VID，否则回落到扫码保存的 .wechat_auth.json。"""
    token = os.environ.get("WEREAD_TOKEN", "")
    vid = os.environ.get("WEREAD_VID", "")
    if not token and os.path.exists(AUTH_PATH):
        try:
            with open(AUTH_PATH, "r", encoding="utf-8") as f:
                d = json.load(f)
            token = d.get("token", "")
            vid = d.get("vid", "")
        except Exception:
            pass
    return token, vid


def _wait_for_token_refresh(old_token: str, timeout: int, interval: float = 3.0) -> tuple:
    """token 失效触发重新登录后，阻塞等待用户扫码续期。

    轮询 monitors/.wechat_auth.json + is_token_valid 探针，直到拿到与旧 token 不同的
    有效 token（用户扫完即返回）；超时返回 ("", "")。配合 trigger_relogin() 启动的
    后台 poll daemon 使用：daemon 扫到码写入文件，本函数检测到即让主流程继续抓取。

    timeout <= 0 时立即返回空（恢复「本次跳过」旧行为）。
    """
    if timeout <= 0:
        return "", ""
    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(interval)
        tok, vid = load_weread_auth()
        if tok and tok != old_token:
            try:
                if WereadClient(token=tok, vid=vid).is_token_valid():
                    return tok, vid
            except Exception:
                pass  # 代理可能刚写入尚未就绪，继续等
    return "", ""


def _discover_wechat_retry(src, state, mode, name, retries: int = 3) -> tuple:
    """带重试的公众号发现：瞬错（网络/401）重试，避免误触发整轮重登等待。

    weread 代理极不稳定，单次 discover 偶发 401/空——这些大多是瞬时抖动，
    重试即可恢复；只有「token 确实失效」才应在 discover_all 入口（已重试确认的
    is_token_valid=False，或全源零结果 + 持续 401）走阻塞扫码流程。此处永不阻塞。

    返回 (items, auth_failed)：auth_failed 仅在「重试耗尽后最后一次仍为 401」时置 True，
    用于 discover_all 区分「代理瞬错」与「token 真正过期」。
    """
    last_err = None
    auth_failed = False
    for attempt in range(1, retries + 1):
        try:
            return src.discover(state, first_run_limit=FIRST_RUN_LIMIT, mode=mode), False
        except Exception as e:
            last_err = e
            if "401" in str(e):
                if attempt < retries:
                    print(f"[retry] wechat {name} 第{attempt}次 discover 遇 401，"
                          f"{attempt}s 后重试({attempt}/{retries})...", file=sys.stderr)
                    time.sleep(attempt)  # 轻量退避
                    continue
                auth_failed = True  # 重试耗尽仍是 401 → 视为 token 过期
            break
    print(f"[warn] wechat {name} discover 失败（已重试{retries}次）: {last_err}",
          file=sys.stderr)
    return [], auth_failed


def discover_all(subs: dict, state: dict, mode: str = "auto",
                 force_all: bool = False, session_holder: dict = None,
                 include_weread: bool = False, client_names=None,
                 client_include_baseline: bool = False,
                 client_baseline_only: bool = False,
                 client_max_pages: int = None,
                 client_backfill_since: int = None,
                 client_backfill_until: int = None,
                 client_count_only: bool = False,
                 client_backfill_state: str = None) -> list:
    all_new: list = []

    # ---------- 微信公众号客户端源（2026-12-11，人在场前台 UI 自动化） ----------
    # 只跑公众号：不初始化 B站/scys/weread；首跑抓最近 N 篇，增量扫到已见边界。
    if mode == "wechat-client":
        from monitors.wechat_client import discover_wechat_client, format_health
        names = {n.strip() for n in (client_names or []) if str(n).strip()}
        items, health = discover_wechat_client(
            state, subs.get("wechat", []),
            names=names or None,
            include_baseline=client_include_baseline,
            baseline_only=client_baseline_only,
            max_pages=client_max_pages,
            # 2026-12-12：按日期补齐 / 纯计数（预览不点文章）；旧流程下 count_only 只告警不生效
            backfill_since=client_backfill_since,
            backfill_until=client_backfill_until,
            count_only=client_count_only,
            backfill_state_path=client_backfill_state,
        )
        print(f"📊 [wechat-client] {format_health(health)}")
        _print_client_plans(health)
        return items

    token, vid = load_weread_auth()

    # ---------- 微信源（token 自愈 + 扫码后自动续抓） ----------
    # 设计要点（首跑踩坑后固化，2026-07-28 又加固一次）：
    #   1) 仅在「token 缺失 / 经重试确认的 is_token_valid=False」时才阻塞等扫码
    #      （用户期望的「扫完自动续抓」）；token 有效时的 401 一律当瞬错重试，
    #      绝不误触发 180s 重登等待（否则代理抖动会卡死整轮并弹多余二维码）。
    #   2) 单号 discover 自带重试（_discover_wechat_retry，默认 3 次），
    #      返回 auth_failed 标记「重试耗尽仍为 401」以区分代理瞬错 vs token 过期。
    #   3) 发现阶段不落盘 state（见 main 的 --apply 守卫），预览不会「吃掉」待抓条目。
    #   4)【2026-07-28 加固】is_token_valid 探针改打 resolve_mp（过期 token 稳定 401），
    #      不再打 list_articles（过期返回 200 空、失明）。并新增兜底：预检误判有效、
    #      但全部源零结果且持续 401 时，仍触发重登并刷新后重试一轮——根治「过期却不弹码」。
    wechat_subs = subs.get("wechat", [])
    if wechat_subs and not WECHAT_SOURCE_ENABLED:
        # 旧 wewe-rss 代理已永久停用（2026-07-20 平台下线），此处仅负责「旧路径」开关；
        # 新路径由下方 WEREAD_SOURCE_ENABLED 段接管，启用时不打印任何误导提示。
        if not WEREAD_SOURCE_ENABLED:
            print("⏸ [旧代理] wewe-rss 公众号代理已永久停用（2026-07-20 平台下线）。"
                  "如需公众号源，请在 .env 设 WEREAD_SOURCE_ENABLED=1（微信读书直连新路径）。",
                  file=sys.stderr)
        wechat_subs = []
    if wechat_subs:
        # 选一个真实 share_url 作为探针：resolve_mp(force=True) 对过期 token 稳定 401，
        # 而 list_articles 对过期 token 返回 200 空，无法用于失效检测。
        probe_share = next((w.get("share_url") for w in wechat_subs if w.get("share_url")), "")
        client = WereadClient(token=token, vid=vid)
        token_valid = bool(token) and client.is_token_valid(probe_share_url=probe_share)
        relogin_triggered = False
        reason = client.last_auth_check.get("reason", "unknown")
        if (not token_valid) and reason == "proxy_error":
            # 代理 5xx/断网导致探针失败，非 token 过期：跳过公众号源、不弹码，B站照常（#10/D9）
            print("⚠️ [微信读书] 代理异常（探针失败，非 token 过期），本次跳过公众号源"
                  "（B站照常）；下次运行自动恢复。", file=sys.stderr)
            wechat_subs = []
        elif not token_valid:
            # 确为 token 过期（reason=expired）：弹码等扫码续期。
            # 弹窗前先探活代理：代理不可达时过期判定不可信，降级为代理异常跳过（D9）。
            if reason == "expired" and not client.is_proxy_reachable():
                print("⚠️ [微信读书] 代理不可达，过期判定不可信，本次跳过公众号源"
                      "（B站照常）；下次运行自动恢复。", file=sys.stderr)
                wechat_subs = []
            else:
                print("⚠️ [微信读书] 未检测到有效 token，自动触发重新登录并等待扫码...",
                      file=sys.stderr)
                qr_path = trigger_relogin()
                if not qr_path:
                    print("⚠️ 重新登录触发失败，本次跳过公众号源（B站照常）。", file=sys.stderr)
                    wechat_subs = []
                else:
                    print(f"RELOGIN_QR:{qr_path}", file=sys.stderr)
                    print(f"⏳ 已生成二维码，正在等待扫码（最长 {WECHAT_RELOGIN_WAIT}s）；"
                          f"扫到即自动继续抓取公众号，无需手动重跑。", file=sys.stderr)
                    new_tok, new_vid = _wait_for_token_refresh(token, WECHAT_RELOGIN_WAIT)
                    if new_tok:
                        print("✅ 扫码成功，token 已刷新，继续抓取公众号源。", file=sys.stderr)
                        token, vid = new_tok, new_vid
                        relogin_triggered = True
                    else:
                        print(f"⏰ 等待扫码超时（{WECHAT_RELOGIN_WAIT}s），本次跳过公众号源"
                              f"（B站照常）；下次运行自动恢复。", file=sys.stderr)
                        wechat_subs = []

        # 第一轮 discovery（预检通过或重登成功后）
        total_items = 0
        any_auth_fail = False
        for w in wechat_subs:
            try:
                client = WereadClient(token=token, vid=vid)
                src = WechatSource(client, mp_id=w.get("mp_id", ""),
                                   share_url=w.get("share_url", ""), name=w.get("name", ""))
                found, auth = _discover_wechat_retry(src, state, mode, w.get("name", ""))
                for it in found:
                    it["category"] = w.get("category", "")
                    it["sub_name"] = w.get("name", "")
                all_new.extend(found)
                total_items += len(found)
                any_auth_fail |= auth
                time.sleep(2)  # weread 代理频率退避，避免单号日内超次
            except Exception as e:
                # 兜底（2026-08-17 加）：单源 discover 异常（代理 401 未完全兜住等）
                # 不再让整轮 run.py 崩溃退出（旧 Exit 1 根因），跳过该源、记错误、继续其他源。
                print(f"[warn] wechat {w.get('name','?')} discover 失败，跳过该源: "
                      f"{type(e).__name__} {str(e)[:160]}", file=sys.stderr)
                any_auth_fail = True
                continue

        # 兜底：预检认为 token 有效，但全部源零结果且出现持续性 401 →
        # 说明 is_token_valid 仍漏判（极少数情况下过期 token 在 resolve_mp 也返回非 401）。
        # 此时真正触发重登，刷新后重试整轮，避免公众号静默全挂。
        if (not relogin_triggered) and token_valid and total_items == 0 and any_auth_fail:
            print("⚠️ [微信读书] 预检通过但全部源零结果且持续 401，判定 token 已过期，"
                  "自动触发重新登录并等待扫码...", file=sys.stderr)
            qr_path = trigger_relogin()
            if qr_path:
                print(f"RELOGIN_QR:{qr_path}", file=sys.stderr)
                print(f"⏳ 已生成二维码，正在等待扫码（最长 {WECHAT_RELOGIN_WAIT}s）...",
                      file=sys.stderr)
                new_tok, new_vid = _wait_for_token_refresh(token, WECHAT_RELOGIN_WAIT)
                if new_tok:
                    print("✅ 扫码成功，token 已刷新，重试抓取公众号源。", file=sys.stderr)
                    token, vid = new_tok, new_vid
                    for w in wechat_subs:
                        client = WereadClient(token=token, vid=vid)
                        src = WechatSource(client, mp_id=w.get("mp_id", ""),
                                           share_url=w.get("share_url", ""), name=w.get("name", ""))
                        found, _ = _discover_wechat_retry(src, state, mode, w.get("name", ""))
                        for it in found:
                            it["category"] = w.get("category", "")
                            it["sub_name"] = w.get("name", "")
                        all_new.extend(found)
                        time.sleep(2)
                else:
                    print(f"⏰ 等待扫码超时（{WECHAT_RELOGIN_WAIT}s），本次跳过公众号源"
                          f"（B站照常）；下次运行自动恢复。", file=sys.stderr)

    # ---------- weread 直连源（PLAN-20260919，wewe-rss 死代理的接替） ----------
    # 订阅名单复用 subscriptions.json 的 wechat 列表；bookId 映射独立维护在
    # monitors/weread.py。backfill 模式不参与（那是旧代理语义的历史回溯）。
    # 会话：调用方给了 session_holder（--apply 轮次）则惰性建一个共享会话，
    # 后续 apply_summaries / scys 复用（one-kill）；否则 weread 自管（预览模式）。
    _wr_health = None
    if include_weread and WEREAD_SOURCE_ENABLED and subs.get("wechat") \
            and os.environ.get("WECHAT_BACKFILL") != "1":
        try:
            from monitors.weread import discover_weread, resolve_book_ids, format_health
            wr_entries = resolve_book_ids(subs)
            if wr_entries:
                if session_holder is not None:
                    _wr_session = _acquire_session(session_holder)
                    if _wr_session is None:
                        _wr_health = {"ok": 0, "new": 0, "captcha": False,
                                      "errors": [("all", "cdp", "CDP 会话不可用")],
                                      "skipped": [e["name"] for e in wr_entries],
                                      "baseline": []}
                        wr_items = []
                    else:
                        wr_items, _wr_health = discover_weread(state, wr_entries,
                                                               session=_wr_session)
                else:
                    wr_items, _wr_health = discover_weread(state, wr_entries)
                all_new.extend(wr_items)
            else:
                _wr_health = {"ok": 0, "new": 0, "captcha": False,
                              "errors": [("all", "no_bookid", "订阅名单内无号有 bookId 映射")],
                              "skipped": [], "baseline": []}
        except Exception as e:
            print(f"[warn] weread 源失败，跳过: {type(e).__name__} {str(e)[:160]}", file=sys.stderr)
            _wr_health = None
        if _wr_health is not None:
            print(f"📊 [weread] {format_health(_wr_health)}")

    # B站 cookie 失效检测（2026-09-09）：失效表现是 -101/空数据而非 412，被动钩子不触发，
    # 轮次开始主动 nav 探测；失效自动 CDP 轮换（会短暂关闭 Chrome）。仅在有 B站订阅时运行。
    # 放在 discover_all（而非 main）里，串行与并行模式共用此入口，天然两态覆盖。
    # ⚠️ --mode weread 时整段跳过（公众号单独跑，B站/scys 不在此轮执行）。
    if mode != "weread" and subs.get("bilibili"):
        _cookie_evt = _bili_mod.refresh_cookie_if_dead()
        if _cookie_evt == "rotated":
            print("♻️ [B站] cookie 已失效并自动轮换（CDP 提取），本轮使用新 cookie。")
        elif _cookie_evt == "failed":
            print("⚠️ [B站] cookie 已失效且自动轮换未成功——动态接口大概率 -352；"
                  "请登录本机 Chrome 的 B站后重跑，或手动 python scripts/bili_cookie_refresh.py。",
                  file=sys.stderr)

    if mode != "weread":
        for b in subs.get("bilibili", []):
            src = BilibiliSource(b["uid"], types=b.get("types"),
                                 all_videos=b.get("all_videos", False),
                                 window_days=b.get("window_days"),
                                 force_all=force_all)
            try:
                found = src.discover(state, first_run_limit=FIRST_RUN_LIMIT, mode=mode)
                for it in found:
                    it["category"] = b.get("category", "")
                    it["sub_name"] = b.get("name", "")
                all_new.extend(found)
            except Exception as e:
                print(f"[warn] bilibili {b} 失败: {e}", file=sys.stderr)
            # B站频率退避，规避 -352/-412 风控。加 ±5s 抖动，避免固定周期被识别为脚本。
            time.sleep(max(5, _SOURCE_GAP + random.uniform(-5, 5)))

    return all_new


def _summarize_article(it: dict, title: str, content: str, obsidian: bool, stats: dict,
                       stat_key: str = "article") -> None:
    """把已抓到正文的文章送进总结管线（去广告 → 净化 → skill_main → 入队）。

    供「主循环直连/批量 CDP 兜底」与「B站完整动态」三处复用，逻辑单一事实源；
    `stat_key` 只决定计入哪个计数器（article / dynamic_full）。
    监控条目随后写 monitors 常驻队列，由 `filter_pending.py` 统一交接提炼与派单，
    这里显式 `_entry_handoff=False`，不重复登记一次性队列。
    """
    real_title = title or it.get("title", "")
    if is_fully_ad(real_title, content or ""):
        print(f"[ad-skip] {real_title}（整篇纯广告，跳过）")
        stats["ad_skip"] += 1
        return
    purified = purify_content(content or "")
    # 跨来源去重（公众号 ↔ scys）：同一篇帖子两边 URL 不同，URL 去重挡不住；
    # 生财有术双渠道订阅，公众号文章与 scys 站内归档按标题/正文前缀相似拦截。
    if it.get("mp_name") == "生财有术":
        try:
            from articles import dedup as _dedup
            dup = _dedup.find_cross_duplicate(title=real_title, content=purified)
        except Exception as _e:
            print(f"[cross-dedup-err] {_e}", file=sys.stderr)
            dup = {}
        if dup:
            print(f"[cross-dedup] {real_title}（与 scys 已归档《{dup['title']}》"
                  f"相似度 {dup['sim']}，经 {dup['via']} 命中，跳过）")
            stats["cross_dup_skip"] = stats.get("cross_dup_skip", 0) + 1
            return
    src_text = f"{purified}\n\n---\n原文链接：{it['url']}"
    try:
        from articles.main import skill_main
        _cat = it.get("category", "")
        res = skill_main({"content": src_text, "author": it.get("mp_name", ""),
                          "publish_time": it.get("publish_time", 0),
                          "original_title": real_title,
                          "tags": [c for c in [_cat] if c],
                          "folder": _item_folder(it), "obsidian": obsidian,
                          "_entry_handoff": False})
        msg = res.get("message", "") if isinstance(res, dict) else str(res)
        print(f"[{it['source']}] {it['title']}: {msg}")
        _queue_pending_summary(it, res if isinstance(res, dict) else {})
        stats[stat_key] += 1
    except Exception as e:
        print(f"[error] {it['title']}: {e}", file=sys.stderr)
        stats["error"] += 1


def pending_agent_hint(kind: str, path: str, count: int) -> str:
    """待总结队列的接单说明（三处打印的唯一真源，避免各自漂移回旧流程）。

    `kind` 为 "scys" 时用 scys 队列键与计数单位，其余（含未知值）按 monitors 处理。
    """
    is_scys = kind == "scys"
    head = ("🤖 NEED_AGENT_SCYS_SUMMARY: scys %d 篇待总结。清单见 %s\n" % (count, path)
            if is_scys else
            "🤖 NEED_AGENT_SUMMARY: %d 条内容已抓取，等待执行模型（Agent）总结。清单见 %s\n"
            % (count, path))
    queue = "scys --key <topicId>" if is_scys else "monitors --key <url>"
    emit = ('python scripts/distill_prepare.py --queue scys --emit' if is_scys
            else 'python scripts/distill_prepare.py --emit')
    return (head +
            "   处理路径：python scripts/filter_pending.py（刷新 prompt、清已总结）"
            "→ 条目报 needs_distill / incomplete / stale 时先 "
            + emit + " → 子 Agent 提炼 → --ingest --prepare；"
            "就绪后派子 Agent 按条目 prompt 写稿 → "
            "python scripts/save_pending.py --queue " + queue + " --file <稿件.md> "
            "→ 编排方统一再跑 filter_pending.py 出队。")


def _summarize_video_item(it: dict, obsidian: bool, stats: dict, transcript: str = None) -> None:
    """把一条 B站视频送进总结管线（供「CC 内联」与「ASR 批量成功」两处复用）。

    统一走 summarize_series_episode 五步管线（PLAN-20260908 阶段4.2）：登记表
    闸门 → 1 次 view API 拿系列名/全局集号 → 委托单视频管线；系列单集路由到
    【监控】/<平台>/<账号>/<系列> 容器，非系列单视频落日更，不再触碰贪婪整季抓取
    （该机制已退役，PLAN-20260908）。transcript 非空时直接喂转写文本
    （避免二次下载音频）；不预置 folder，落盘路由由管线内统一计算。
    """
    _inp = {"url": it["url"], "publish_time": it.get("publish_time", 0),
            "obsidian": obsidian,
            # 监控条目随后写常驻队列，由 filter_pending 统一交接；不重复登记一次性队列
            "_entry_handoff": False}
    # 系列排除名单（2026-09-19）：subscriptions.json 配 series_exclude 的账号，
    # 命中的 ugc_season 系列在管线内整体跳过（不总结/不入队）
    try:
        from shared.routing import load_series_exclude
        _inp["series_exclude"] = load_series_exclude().get(
            it.get("sub_name") or it.get("author", ""), [])
    except Exception:
        _inp["series_exclude"] = []
    if transcript is not None:
        _inp["transcript"] = transcript
        _inp["original_title"] = it.get("title", "")
        _inp["author"] = it.get("author", "")
        _inp["tags"] = [c for c in [it.get("category", "")] if c]
    try:
        from videos import summarize_series_episode
        res = summarize_series_episode(_inp["url"], _inp)
        msg = res.get("message", "") if isinstance(res, dict) else str(res)
        print(f"[bilibili] {it['title']}: {msg}")
        _queue_pending_summary(it, res if isinstance(res, dict) else {})
        stats["video"] += 1
    except Exception as e:
        print(f"[error] {it['title']}: {e}", file=sys.stderr)
        stats["error"] += 1


def _acquire_session(holder: dict, max_attempts: int = 2):
    """惰性获取共享 CDP 会话：优先复用 holder 中已有的；无则新建并存入 holder。

    用于「撞墙文出现时才建会话」——无撞墙文（或纯 B站/动态）的轮次完全不 kill Chrome。
    holder 在调用方（串行 apply 块）跨 apply_summaries 与 run_scys_daily 共享，保证 one-kill。

    2026-09-02 修复：playwright 驱动初始化偶发故障（sync_playwright().start() 瞬时失败）曾
    直接冒泡使整轮 run.py 进程崩溃，连带 B站/scys 已入队内容本轮没落盘。此处改为防御式——
    失败重试 max_attempts 次，仍不可用则返回 None，由调用方降级（跳过微信批量抓取、撞墙文
    退回 pending_refetch），不再崩整轮。
    """
    s = holder.get("obj") if isinstance(holder, dict) else None
    if s is not None:
        return s
    from shared.cdp_session import SharedCdpSession
    last_err = None
    for _att in range(max_attempts):
        try:
            s = SharedCdpSession()
            break
        except Exception as e:  # playwright 驱动初始化等瞬时故障
            last_err = e
            print(f"[warn] SharedCdpSession 初始化失败（第 {_att + 1}/{max_attempts} 次）: {e}",
                  file=sys.stderr)
            time.sleep(1.0)
    if s is None:
        print(f"[warn] CDP 会话不可用，跳过微信批量抓取与 scys（本轮不崩）：{last_err}",
              file=sys.stderr)
        return None
    if isinstance(holder, dict):
        holder["obj"] = s
    return s


# ---------------------------------------------------------------------------
# 微信客户端源（2026-12-12）：身份终检、补齐范围终筛、纯计数计划打印
# ---------------------------------------------------------------------------
def _norm_mp_name(name) -> str:
    """公众号名规范化（去空白与标点、小写），用于「订阅名/别名 vs 页面号名」比对。"""
    return re.sub(r"[\s\W_]+", "", str(name or "")).lower()


def _record_identity_mismatch(it: dict, nickname: str) -> None:
    """把错号条目追加到 IDENTITY_MISMATCH_PATH（按 url 去重）；写失败只告警，不影响本轮。"""
    try:
        rows = _load_json(IDENTITY_MISMATCH_PATH, [])
        if not isinstance(rows, list):
            rows = []
        url = it.get("url", "")
        if any(isinstance(row, dict) and row.get("url") == url for row in rows):
            return
        rows.append({"title": it.get("title", ""), "mp_name": it.get("mp_name", ""),
                     "nickname": nickname, "url": url})
        _save_json(IDENTITY_MISMATCH_PATH, rows)
    except Exception as e:
        print(f"[identity-block-err] 错号记录写入失败（不影响本轮）：{e}", file=sys.stderr)


def _identity_blocked(it: dict, stats: dict) -> bool:
    """客户端源条目的身份终检：页面号名既不等于订阅名、也不在别名里 → 拦截（返回 True）。

    身份取自 articles.fetch.get_mp_identity(url)：本进程内最近一次抓取该 URL 时、从页面
    ``var nickname = htmlDecode("…")`` 记下的真实号名。``og:article:author`` 是作者栏
    （如「中金研究」），不等于号名，不能用。取身份的接口不存在/异常 → 放行并告警，
    不让终检的缺失拖垮整轮。
    """
    if not WECHAT_IDENTITY_GATE:
        return False
    if it.get("source") != "wechat" or not it.get("mp_name"):
        return False
    try:
        from articles import fetch as _fetch
        identity = _fetch.get_mp_identity(it["url"])
    except Exception as e:
        print(f"[identity-warn] 取页面身份失败，放行：{it.get('title', '')}：{e}", file=sys.stderr)
        return False
    nickname = str((identity or {}).get("nickname") or "")
    if not nickname:
        return False
    page = _norm_mp_name(nickname)
    aliases = {_norm_mp_name(a) for a in (it.get("mp_aliases") or [])}
    if page and page != _norm_mp_name(it["mp_name"]) and page not in aliases:
        stats["identity_mismatch"] = stats.get("identity_mismatch", 0) + 1
        print(f"[identity-block] {it.get('title', '')}｜订阅名 {it['mp_name']}"
              f"｜页面号名 {nickname}｜{it.get('url', '')}")
        _record_identity_mismatch(it, nickname)
        return True
    return False


def _range_skip(it: dict, stats: dict, fetched_time=0) -> bool:
    """补齐模式的精确日期终筛：发布时间落在范围外 → 计数 + 打印，返回 True（调用方跳过不总结）。

    客户端列表的日期只是分组头，只能粗筛；这里用正文页的真实发布时间定筛
    （since 当天 00:00 ≤ 时间 < until 次日 00:00）。没拿到发布时间时不拦——宁可多总结一篇，
    也不静默丢。CDP 批量分支此前不回填 publish_time，这里顺手补上，否则终筛对它形同虚设。
    """
    bounds = it.get("client_backfill_range")
    if not bounds:
        return False
    since_ts, until_ts = bounds
    try:
        ts = int(it.get("publish_time") or 0)
    except (TypeError, ValueError):
        ts = 0
    if not ts and fetched_time:
        try:
            ts = int(fetched_time)
        except (TypeError, ValueError):
            ts = 0
        it["publish_time"] = ts
    if not ts:
        return False
    early = since_ts is not None and ts < since_ts
    late = until_ts is not None and ts >= until_ts + _SECONDS_PER_DAY
    if not (early or late):
        return False
    stats["out_of_range"] = stats.get("out_of_range", 0) + 1
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))
    print(f"[out-of-range] {it.get('title', '')}（发布于 {when}，"
          f"{'早于' if early else '晚于'}补齐范围，跳过不总结）")
    return True


def _print_client_plans(health: dict) -> None:
    """纯计数 / 预览：打印每号的计划清单（每号最多前 _CLIENT_PLAN_PRINT_MAX 条，超出注明总条数）。

    只在 collect 流程产生了计划（health["plans"]）时输出；旧流程的 health 没有这个键。
    """
    for plan in health.get("plans") or []:
        account = plan.get("account", "")
        mode = plan.get("mode") or ""
        label = {"backfill": "补齐", "first_run": "首跑", "incremental": "增量"}.get(mode, mode)
        rows = plan.get("rows") or []
        notes = []
        if plan.get("paid"):
            notes.append(f"付费 {plan['paid']}")
        if plan.get("undated"):
            notes.append(f"未标日期不计 {plan['undated']}")
        if plan.get("undated_top"):
            notes.append(f"顶部无日期按最新纳入 {plan['undated_top']}")
        if plan.get("dates_missing"):
            notes.append("列表日期全部缺失，无法按日期截断，只取顶部条目")
        note = f"（{' · '.join(notes)}）" if notes else ""
        if mode == "backfill":
            print(f"📋 [client-backfill 计划] {account}：范围内 {plan.get('in_range', 0)} 篇{note}"
                  f" · 断点已取 {plan.get('collected_prev', 0)} · 本次待取 {plan.get('to_fetch', 0)}")
        else:
            where = ""
            if mode == "incremental":
                where = " · 已到已见边界" if plan.get("boundary") else " · 未到已见边界"
            print(f"📋 [client 计划] {account}：{label} · 本次待取 {plan.get('to_fetch', 0)} 篇{where}")
        if plan.get("stopped_because"):
            print(f"   清单停止原因：{plan['stopped_because']}")
        if plan.get("gap_risk"):
            print(f"   [注意] 相邻屏对齐存疑：{'、'.join(plan['gap_risk'])}（两屏之间可能漏段）")
        for number, row in enumerate(rows[:_CLIENT_PLAN_PRINT_MAX], 1):
            marks = ""
            if row.get("paid"):
                marks += "[付费]"
            if row.get("pinned"):
                marks += "[置顶]"
            if row.get("collected"):
                marks += "[已取]"
            if row.get("failed"):
                marks += "[上次失败]"
            when = row.get("date") or "-"
            print(f"   {number:>3}. {when:<11} {row.get('text', '')} {marks}")
        if len(rows) > _CLIENT_PLAN_PRINT_MAX:
            print(f"   …共 {len(rows)} 条")


def apply_summaries(items: list, obsidian: bool = False, session=None,
                    session_holder: dict = None, consume_prev_refetch: bool = True,
                    since_ts: int = None, until_ts: int = None) -> None:
    """抓正文 → 总结 → 入队。since_ts/until_ts（2026-12-12）给了即补齐模式：用正文页的
    真实发布时间做范围终筛，只作用于本次传入的条目。"""
    from articles.fetch import fetch_web_content, NEEDS_CDP, fetch_wechat_batch
    # 健康度统计：每轮运行结束打印一行，便于一眼看出监控是否健康
    stats = {
        "video": 0, "video_charging_skip": 0,
        "dynamic_full": 0, "dynamic_light": 0,
        "article": 0, "ad_skip": 0, "short_skip": 0, "error": 0,
        "video_short_skip": 0,
        "empty_retry": 0, "short_content": 0,
        "identity_mismatch": 0, "out_of_range": 0,
    }
    # 范围随条目进入正文重试队列。已有重试条目继续用自己的范围，日常条目没有范围限制。
    if since_ts is not None or until_ts is not None:
        for it in items:
            it["client_backfill_range"] = [since_ts, until_ts]
    # session_holder 由调用方提供时（串行 apply 块 / 并行 worker），会话所有权归调用方；
    # 未提供（refetch-only / backfill 等单进程模式）则用本地 holder 兜底，函数末尾负责关闭。
    _holder = session_holder if session_holder is not None else {}
    # 上次运行被限流抓空的文章：优先重抓（发现阶段已 mark seen，不重试就永久漏）。
    # 并行模式下该职责上移到父进程（按路由拆分给各 worker），worker 不再自行加载，避免
    # 多 worker 并发读写同一 pending_refetch.json 造成覆盖丢失。
    refetch_prev = []
    if consume_prev_refetch:
        refetch_prev = _load_json(PENDING_REFETCH_PATH, [])
        if refetch_prev:
            print(f"[refetch] 恢复上次限流未抓到正文的 {len(refetch_prev)} 篇，优先重抓")
            # 上次在正文重试队列已写入、补齐断点尚未确认时被中断，保留已入队条目的重试次数。
            queued = {(it.get("url"), tuple(it.get("client_backfill_range") or ()))
                      for it in refetch_prev}
            items = [it for it in items if not it.get("client_backfill_range")
                     or (it.get("url"), tuple(it["client_backfill_range"])) not in queued]
            items = refetch_prev + items
    # 按发布时间倒序处理：新的先创建，使飞书 wiki 默认列表呈现「日期近在前，旧在后」
    items.sort(key=lambda x: x.get("publish_time", 0) or 0, reverse=True)
    refetch_next = []  # 本轮仍抓空的，写回队列下次再试
    cdp_deferred = []  # 直连撞墙、留待本轮末尾「一次 CDP 批量抓取」的微信文
    asr_deferred = []  # 无 CC 字幕、留待本轮末尾「有界 ASR 池批量转写」的 B站视频
    dropped = []  # 连续多次抓不到（墙文/已删除/持续限流），移出队列待上报
    _first_article = True
    # 登记表批量闸门（PLAN-20260908 阶段3.1）：遍历前一次 IO 批量查 dedup 登记表，
    # 已总结条目在「抓取/总结」之前剔除，省 AI token 与重复落盘；失败放行原列表。
    try:
        from articles import dedup as _dedup_gate
        _reg_hits = _dedup_gate.batch_is_summarized([it.get("url", "") for it in items])
        if _reg_hits:
            kept = [it for it in items if it.get("url", "") not in _reg_hits]
            stats["registry_skip"] = len(items) - len(kept)
            print(f"[registry-gate] 登记表命中 {len(_reg_hits)} 条已总结，抓取/总结前剔除")
            items = kept
    except Exception as _reg_err:
        print(f"[registry-err] 登记表批量预查失败（放行原列表）：{_reg_err}")
    for it in items:
        if it["route"] in ("article", "cv"):
            # 逐篇间隔（硬保护）：无间隔连抓会触发微信限流返回空正文页
            if not _first_article:
                time.sleep(WECHAT_GAP + random.uniform(0, 3))
            _first_article = False
            # 自抓正文（一手自动补抓，2026-08-17 升级）：
            # 微信对直连 mp.weixin.qq.com 有频控，单次抓取常返回空页/墙页（生财外链帖尤甚，
            # 表现为正文只有「原文链接：https://...」壳）。此处同一次运行内退避重试
            # WECHAT_MAX_REFETCH 次，命中即继续总结；重试耗尽仍空才降级到跨轮 refetch 队列/丢弃。
            fetched = None
            last_err = None
            title = it.get("title", "")
            content = ""
            for _att in range(WECHAT_MAX_REFETCH + 1):
                try:
                    fetched = fetch_web_content(it["url"], cdp_on_fail=False)
                except Exception as e:
                    fetched = None
                    last_err = e
                if fetched is NEEDS_CDP:
                    # 直连撞墙且批量模式：本篇交本轮末尾的「一次 CDP 批量抓取」处理，
                    # 不在此内联 CDP、也不重复直连重试
                    cdp_deferred.append(it)
                    break
                if isinstance(fetched, tuple):
                    title = fetched[0] or title
                    content = fetched[1] or ""
                    # 客户端源列表没有发布时间：文章页抓到真实时间时回填，避免笔记日期缺失。
                    if len(fetched) > 2 and fetched[2] and not it.get("publish_time"):
                        it["publish_time"] = int(fetched[2])
                else:
                    content = ""
                if len((content or "").strip()) >= MIN_CONTENT_LEN:
                    break  # 拿到正文，立即跳出重试
                # 壳/限流空页：退避后重试（一手补抓）
                if _att < WECHAT_MAX_REFETCH:
                    time.sleep(6 * (_att + 1) + random.uniform(0, 3))
            # 已交批量 CDP 的篇，跳过本篇后续处理（末尾统一抓取）
            if fetched is NEEDS_CDP:
                continue
            # 重试耗尽仍空：走原有跨轮重试/丢弃逻辑（fetch 异常 or 正文过短）
            if fetched is None or len((content or "").strip()) < MIN_CONTENT_LEN:
                if fetched is None:
                    print(f"[fetch-err] {it['title']}: {last_err}", file=sys.stderr)
                    stats["error"] += 1
                    refetch_next.append({k: it[k] for k in it if k != "content"})
                    continue
                # 正文过短：区分「真·空壳（疑似限流返回空）」与「真·短文（确已抓到、有内容）」
                clen = len((content or "").strip())
                if clen < EMPTY_SHELL_LEN:
                    # 极短 → 疑似限流/空壳，继续重试（原 empty-retry 语义）
                    decision, payload = _decide_retry_or_drop(it, WECHAT_MAX_REFETCH)
                    stats["empty_retry"] += 1
                    if decision == "drop":
                        dropped.append({
                            "title": it.get("title", ""),
                            "mp_name": it.get("mp_name", "") or it.get("sub_name", ""),
                            "url": it.get("url", ""),
                            "reason": payload,
                        })
                        print(f"[drop-gate] {it['title']}（{payload}）")
                    else:
                        refetch_next.append(payload)
                        print(f"[empty-retry] {it['title']}（正文 {clen} 字，"
                              f"疑似限流/空壳，已入重试队列 {payload.get('refetch_count')}/{WECHAT_MAX_REFETCH}）")
                    continue
                # EMPTY_SHELL_LEN <= 字数 < MIN_CONTENT_LEN：确为短文（已抓到、非限流），
                # 无总结价值，不再当限流重试，归类为短文跳过（不落盘）。
                stats["short_content"] += 1
                print(f"[short-content] {it['title']}（正文 {clen} 字，确为短文非限流，跳过不落盘）")
                continue
            # 2026-12-12：抓到正文之后、总结之前——补齐范围终筛 + 客户端源身份终检
            if _range_skip(it, stats):
                continue
            if _identity_blocked(it, stats):
                continue
            _summarize_article(it, title, content, obsidian, stats)
        elif it["route"] == "video":
            if it.get("is_charging"):
                badge = it.get("charging_badge") or "充电专属"
                print(f"[bili-charging-skip] {it['title']}（{badge}，付费内容未抓取正文）")
                stats["video_charging_skip"] += 1
                continue
            # 短视频跳过：低于阈值（默认 60s，BILI_MIN_DURATION_SECS 可调）的碎片视频
            # 写不出 ≥MIN_WORDS 的有据笔记，且无 CC 时会白耗一次 ASR；-1 表示列表接口未给时长，不拦。
            _min_secs = int(os.environ.get("BILI_MIN_DURATION_SECS", "60"))
            _dur = it.get("duration_secs")
            if isinstance(_dur, int) and 0 <= _dur < _min_secs:
                print(f"[bili-short-skip] {it['title']}（{_dur}s < {_min_secs}s，短视频跳过不抓取）")
                stats["video_short_skip"] += 1
                continue
            # 先探测是否有 CC 字幕：有 → 内联快路径总结；无 → 收集到 asr_deferred，
            # 本轮末尾统一走「有界 ASR 池」批量转写（避免同步 ASR 阻塞整轮抓取，
            # 与公众号「撞墙篇收集→一次 CDP 批量」同范式）。
            try:
                from videos.fetch import fetch_transcript
                _cc = fetch_transcript(it["url"])
            except Exception:
                _cc = "ERR"
            if _cc is None or _cc == "ERR":
                asr_deferred.append(it)
                continue
            _summarize_video_item(it, obsidian, stats)
        elif it["route"] == "dynamic":
            # 动态正文直接来自 API（it["content"]），净化后喂总结，不重复抓网
            text = it.get("content", "")
            if is_fully_ad(it.get("title", ""), text):
                print(f"[ad-skip] {it['title']}（整篇纯广告，跳过）")
                stats["ad_skip"] += 1
                continue
            purified = purify_content(text)
            if len(purified.strip()) < 20:
                print(f"[skip] {it['title']}（动态正文过短，跳过）")
                stats["short_skip"] += 1
                continue
            # 短动态轻量化：正文较短不走重 LLM 总结模板，直接存「短动态速览」（原文+元信息），
            # 省 token 且避免笔记库被短评灌水；新鲜度标签由 save_summarized_article 统一追加。
            if len(purified) <= SHORT_DYNAMIC_MAX:
                try:
                    from articles.main import save_summarized_article
                    save_summarized_article(
                        f"（短动态速览 · 未做深度总结）\n\n{purified}",
                        original_url=it["url"], author=it.get("mp_name", ""),
                        tags=["动态速览", "短动态"] + [c for c in [it.get("category", "")] if c],
                        original_title=it.get("title", ""),
                        note_type="dynamic", publish_time=it.get("publish_time", 0),
                        folder=_item_folder(it), obsidian=obsidian,
                    )
                    print(f"[bilibili-动态-速览] {it['title']}: 已存短动态速览")
                    stats["dynamic_light"] += 1
                except Exception as e:
                    print(f"[error] {it['title']}: {e}", file=sys.stderr)
                    stats["error"] += 1
                continue
            # 完整动态与文章走同一总结入口（不重复登记一次性队列，计数器另计）
            _summarize_article(it, it.get("title", ""), purified, obsidian, stats,
                               stat_key="dynamic_full")
        else:
            continue

    # 微信撞墙篇：本轮统一「一次 CDP 会话」批量抓取（避免逐篇 kill/重启 Chrome）
    if cdp_deferred:
        # 惰性建会话：仅当真有撞墙文时才 kill Chrome；worker 已持有共享会话则直接复用
        if session is None:
            session = _acquire_session(_holder)
        if session is None:
            # 2026-09-02 修复：CDP 会话不可用（playwright 偶发故障）时不再冒泡崩整轮——
            # 撞墙文退回 pending_refetch 下轮再试，本轮继续落 B站/scys，不连带放弃。
            print(f"[warn] CDP 会话不可用，{len(cdp_deferred)} 篇微信撞墙文退回 pending_refetch 下轮再试")
            refetch_next.extend(cdp_deferred)
        else:
            print(f"\n🔐 本轮 {len(cdp_deferred)} 篇微信直连撞墙，启动一次批量 CDP 抓取"
                  f"（单次 Chrome 会话访问全部 URL）")
            _urls = [it["url"] for it in cdp_deferred]
            try:
                # session 非空 → 复用 run.py 的单一共享会话（与 scys/重试同一 CDP，Chrome 最多杀一次）；
                # session 为空（独立调用/refetch_only 且未撞墙）→ 自建一次性会话，行为不变
                _batch = fetch_wechat_batch(_urls, session=session)
            except Exception as e:
                print(f"[batch-cdp-err] 批量 CDP 抓取异常: {e}", file=sys.stderr)
                _batch = {}
            for it in cdp_deferred:
                res = _batch.get(it["url"])
                if not res or len((res[1] or "").strip()) < MIN_CONTENT_LEN:
                    if not res:
                        # CDP 连接/抓取失败（撞墙）→ 真失败，继续重试
                        decision, payload = _decide_retry_or_drop(it, WECHAT_MAX_REFETCH)
                        stats["empty_retry"] += 1
                        if decision == "drop":
                            dropped.append({
                                "title": it.get("title", ""),
                                "mp_name": it.get("mp_name", "") or it.get("sub_name", ""),
                                "url": it.get("url", ""),
                                "reason": payload,
                            })
                            print(f"[drop-gate] {it['title']}（{payload}）")
                        else:
                            refetch_next.append(payload)
                            print(f"[empty-retry] {it['title']}（CDP 批量仍撞墙，已入重试队列"
                                  f"{payload.get('refetch_count')}/{WECHAT_MAX_REFETCH}）")
                        continue
                    # CDP 抓到但正文过短：区分空壳 vs 短文
                    clen = len((res[1] or "").strip())
                    if clen < EMPTY_SHELL_LEN:
                        # 极短 → 疑似限流/空壳，继续重试
                        decision, payload = _decide_retry_or_drop(it, WECHAT_MAX_REFETCH)
                        stats["empty_retry"] += 1
                        if decision == "drop":
                            dropped.append({
                                "title": it.get("title", ""),
                                "mp_name": it.get("mp_name", "") or it.get("sub_name", ""),
                                "url": it.get("url", ""),
                                "reason": payload,
                            })
                            print(f"[drop-gate] {it['title']}（{payload}）")
                        else:
                            refetch_next.append(payload)
                            print(f"[empty-retry] {it['title']}（CDP 抓到 {clen} 字，"
                                  f"疑似限流/空壳，已入重试队列 {payload.get('refetch_count')}/{WECHAT_MAX_REFETCH}）")
                        continue
                    # 真短文：跳过不落盘（非限流）
                    stats["short_content"] += 1
                    print(f"[short-content] {it['title']}（CDP 抓到 {clen} 字短文，确为短文非限流，跳过不落盘）")
                    continue
                # CDP 成功 → 走常规总结管线（2026-12-12：先过补齐范围与身份终检；
                # CDP 批量此前不回填 publish_time，把 res 里的发布时间交给 _range_skip 补）
                if _range_skip(it, stats, res[2] if len(res) > 2 else 0):
                    continue
                if _identity_blocked(it, stats):
                    continue
                _summarize_article(it, res[0], res[1], obsidian, stats)

    # B站无字幕视频：本轮统一「有界 ASR 池」批量转写（不阻塞公众号 CDP 批次 / 重试 / 其他源）。
    # ASR 不需要 CDP/Chrome，与微信 CDP 批次互不干扰；失败项入 pending_refetch 状态机重试。
    if asr_deferred:
        _asr_max = detect_asr_max_concurrency()
        print(f"\n🎙️ 本轮 {len(asr_deferred)} 条 B站无字幕，启动有界 ASR 池（并发={_asr_max}）"
              f"批量转写，完成后统一总结")
        try:
            from asr_pool import run_asr_batch
            _asr_results, _asr_failures = run_asr_batch(asr_deferred, _asr_max)
        except Exception as e:
            print(f"[asr-batch-err] ASR 池异常: {e}", file=sys.stderr)
            _asr_results, _asr_failures = {}, [it["url"] for it in asr_deferred]
        for it in asr_deferred:
            _txt = _asr_results.get(it["url"])
            if not _txt:
                # ASR 兜底也失败 → 走与公众号同一套有界重试状态机（pending_refetch），不静默丢弃。
                # 2026-12-06 修复：此前这里直接回写、不计失败次数，源无人声的动画/音乐短片
                # （任何 ASR 都无解，RULES §4.4）会每轮重下重转、永远重试；现在到上限即移出并上报。
                _decision, _payload = _decide_retry_or_drop(
                    it, WECHAT_MAX_REFETCH,
                    drop_reason=lambda n: (f"连续 {n} 轮 ASR 无结果（视频无 CC 字幕，疑似无人声的"
                                           f"动画/音乐短片，或音频不可转写），已停止自动重试"))
                stats["error"] += 1
                if _decision == "drop":
                    dropped.append({"title": it.get("title", ""),
                                    "mp_name": it.get("mp_name", "") or it.get("sub_name", ""),
                                    "url": it.get("url", ""), "reason": _payload})
                    print(f"[asr-drop] {it['title']}（{_payload}）")
                    continue
                print(f"[asr-fail] {it['title']}（ASR 兜底失败，入重试队列 "
                      f"{_payload.get('refetch_count')}/{WECHAT_MAX_REFETCH}）")
                refetch_next.append(_payload)
                continue
            # ASR 成功 → 用转写文本走 P1 路径总结（避免二次下载音频）
            _summarize_video_item(it, obsidian, stats, transcript=_txt)

    # 限流/失败的文章写回重试队列（下次运行优先重抓；空队列则清掉文件内容）。
    # 路径可被 env MON_PENDING_REFETCH_PATH 覆盖：并行模式下各 worker 写各自 staging 文件，
    # 由父进程合并，避免多进程并发读写同一 pending_refetch.json 造成覆盖丢失。
    _refetch_out = os.environ.get("MON_PENDING_REFETCH_PATH", PENDING_REFETCH_PATH)
    _stamp_refetch_enqueued_at(refetch_next)
    _save_json(_refetch_out, refetch_next)
    if refetch_next:
        print(f"\n⏳ {len(refetch_next)} 篇正文未抓到（限流/失败），已存重试队列，下次运行自动重抓")

    # 不可抓取（墙文/已删除/持续限流）明确上报，避免静默丢失用户订阅内容
    if dropped:
        print(f"\n⚠️ 以下 {len(dropped)} 篇连续 {WECHAT_MAX_REFETCH} 次拿不到正文（抓取为空 / ASR 无结果），"
              f"已移出重试队列（不再自动重试；如需总结请手动粘贴原文或字幕）：")
        for d in dropped:
            print(f"   - 《{d['title']}》｜{d['mp_name']}｜{d['url']}")
            print(f"     └ 原因：{d['reason']}")

    # B站 cookie 检测结果并入健康度行（仅异常态展示，正常态静默）
    _cookie_label = _bili_mod.cookie_health_label()
    _cookie_seg = f" · {_cookie_label}" if _cookie_label else ""
    # 客户端源的两个新计数只在有值时显示（2026-12-12）
    _identity_seg = f" · 错号拦截 {stats['identity_mismatch']}" if stats.get("identity_mismatch") else ""
    _range_seg = f" · 范围外跳过 {stats['out_of_range']}" if stats.get("out_of_range") else ""

    # 📊 健康度一行：视频 / 动态（速览·完整）/ 文章 / 跳过项，异常时一眼可见
    print(
        f"\n📊 本轮健康度：视频 {stats['video']}（充电跳过 {stats['video_charging_skip']}）"
        f" / 动态 {stats['dynamic_full'] + stats['dynamic_light']}"
        f"（速览 {stats['dynamic_light']} · 完整 {stats['dynamic_full']}）"
        f" / 文章 {stats['article']}"
        f" | 广告跳过 {stats['ad_skip']} · 过短跳过 {stats['short_skip']}"
        f" · 短视频跳过 {stats.get('video_short_skip', 0)}"
        f" · 短文跳过 {stats.get('short_content', 0)}"
        f" · scys重复 {stats.get('cross_dup_skip', 0)}"
        f" · 登记表跳过 {stats.get('registry_skip', 0)}"
        f" · 限流待重试 {len(refetch_next)} · 墙文移除 {len(dropped)} · 错误 {stats['error']}"
        f"{_cookie_seg}{_identity_seg}{_range_seg}"
    )

    # Agent 待总结队列提示：由 WorkBuddy 执行模型（主 Agent / 子 Agent）接单处理
    _summary_path = os.environ.get("MON_PENDING_SUMMARY_PATH", PENDING_SUMMARY_PATH)
    pending = _load_json(_summary_path, [])
    if pending:
        print("\n" + pending_agent_hint("monitors", _summary_path, len(pending)))

    # P0 Ledger：把限流待重试篇数并入 stats，供 main 聚合记录
    stats["refetch_pending"] = len(refetch_next)
    # 本地 holder 兜底创建的会话（无外部 session_holder 时）在此关闭，避免会话泄漏
    if session_holder is None and _holder.get("obj") is not None:
        try:
            _holder["obj"].close()
        except Exception:
            pass
    return stats


def main():
    parser = argparse.ArgumentParser(description="订阅监控")
    parser.add_argument("--apply", action="store_true", help="发现后直接调用总结管线")
    parser.add_argument("--mode", choices=["auto", "first", "weread", "wechat-client"], default="auto",
                        help="auto=首次抓最近N、之后增量抓最近N+去重(默认,每天调度用它)；"
                             "first=强制首跑(最近N,忽略已处理)；"
                             "weread=只跑公众号/weread 直连源（撞人机验证时需人在场过码）；"
                             "wechat-client=只跑公众号微信客户端源（Windows 前台微信，运行期间不能同时用电脑）")
    parser.add_argument("--first-run", action="store_true", help="等价 --mode first")
    parser.add_argument("--with-weread", action="store_true",
                        help="在 auto/first 模式下额外带上公众号/weread 源（默认 auto 不含 weread，"
                             "因其撞人机验证无法在无人值守时自动过码；需在人在场时单独用 --mode weread 跑）")
    parser.add_argument("--client-include-baseline", action="store_true",
                        help="[兼容] 客户端首跑抓取最近 N 篇；2026-12-11 起为默认，保留开关不改变行为")
    parser.add_argument("--client-baseline-only", action="store_true",
                        help="客户端首跑只写首屏 20 篇基线、不打开文章（旧行为）")
    parser.add_argument("--client-max-pages", type=int, default=0,
                        help="客户端模式单号最多扫描页数（默认取 WECHAT_CLIENT_MAX_PAGES，20 页≈400 条）")
    parser.add_argument("--refetch-only", action="store_true",
                        help="统一抓取重试入口：重抓 pending_refetch 中的限流文章，并把 pending_summaries 里 raw 为空的条目也提升回重试；重抓后自动重总结")
    parser.add_argument("--obsidian", action="store_true",
                        help="同时写入 Obsidian（默认只写飞书）")
    parser.add_argument("--parallel", action="store_true",
                        help="并行编排模式（run_parallel.py）：3 源 worker 子进程 + ASR 有界池，"
                             "故障隔离；保留旧串行路径（不加此开关即串行）回退")
    parser.add_argument("--all-videos", action="store_true",
                        help="事后强制全量重抓：无视首跑/seen 门禁，翻全部分页抓所有 B站视频。"
                             "仅用于『seen 已填充、想补历史』的显式场景；"
                             "已总结过的视频（dedup 索引命中）自动跳过，不会重复入队/重复落盘。"
                             "默认不传则首跑按各源配置（全抓=all_videos / 指定窗口 / 默认30天）、"
                             "之后增量（1~2天窗口、封顶30天 + seen 去重）只处理新增")
    # ---- 机械新增/查重订阅 ----
    parser.add_argument("--check-subscribed", type=str, default="",
                        help="机械查重：输入名字/uid，报告是否已在监控名单（bilibili/wechat/scys）")
    parser.add_argument("--subscribe", action="store_true",
                        help="机械新增 B站UP 监控：先查重，已在名单则回『已在监控名单内』不添加；"
                             "否则按窗口参数追加到 subscriptions.json")
    parser.add_argument("--uid", type=str, default="", help="--subscribe 用：B站UP主 uid")
    parser.add_argument("--name", type=str, default="", help="--subscribe 用：UP主名字")
    parser.add_argument("--category", type=str, default="",
                        help="--subscribe/--add-wechat 用：分类标签")
    parser.add_argument("--add-wechat", type=str, default="",
                        help="新增公众号监控：查重后写入 subscriptions.json 的 wechat 列表，"
                             "并跑该号首跑（默认跨页抓最近 WECHAT_CLIENT_FIRST_RUN_LIMIT=20 篇，"
                             "存量 URL 自动跳过）；需 --apply，隐含 --mode wechat-client")
    parser.add_argument("--sub-all", action="store_true",
                        help="--subscribe 用：首跑全量（all_videos:true，抓整门课/全部视频）")
    parser.add_argument("--sub-window", type=float, default=0,
                        help="--subscribe 用：首跑窗口天数（N个月=N*30；1年=365；2年=730）")
    # ---- 公众号历史回溯（续批）功能 ----
    parser.add_argument("--backfill", action="store_true",
                        help="公众号历史回溯（续批）模式：配合 --names/--since 入队，或 --drain 取队列 job")
    parser.add_argument("--names", type=str, default="",
                        help="回溯目标公众号名（逗号分隔）；客户端模式下也可用来限定本轮账号")
    parser.add_argument("--since", type=str, default="",
                        help="回溯起点：YYYY-MM-DD 或时间戳；早于该日期的文章不抓。"
                             "与 --client-backfill 同用时：YYYY-MM-DD；N/Nd=最近 N 天；"
                             "Nm/月=最近 N 个日历月；Nq/季度；Ny/年；半年；"
                             "last=该号最新笔记日期（需 --names，可加 --until）")
    parser.add_argument("--until", type=str, default="",
                        help="--client-backfill 用：补齐终点 YYYY-MM-DD（默认今天，含当天）")
    parser.add_argument("--batch", type=int, default=0,
                        help="每批最大入队篇数（默认 15），控制单次运行规模、便于自动续批")
    parser.add_argument("--weread-backfill", action="store_true",
                        help="weread 历史补全（公众号补到什么时候）：配合 --names/--since，"
                             "从最新往老翻到 since 为止全部入队；未翻到再跑一次即续批")
    parser.add_argument("--client-backfill", action="store_true",
                        help="公众号按日期补齐（微信客户端 collect 流程，隐含 --mode wechat-client）："
                             "按 --since/--until 的日期范围补齐（--since 可写 last = 该号最新笔记日期），"
                             "进度记在 monitors/.wxclient_backfill.json，可重复运行续跑。"
                             "不带 --apply = 纯计数（只滚不点文章，打印每号计划清单）；"
                             "带 --apply 才取链接并入队/总结")
    parser.add_argument("--drain", action="store_true",
                        help="从 backfill_targets.json 队列取第一个未完成 job 续批（自动化用）")
    parser.add_argument("--reset-backfill", type=str, default="",
                        help="重置指定公众号的回溯完成状态（逗号分隔名），便于重新往前翻")
    args = parser.parse_args()
    mode = "first" if args.first_run else args.mode
    subs = load_subscriptions()
    state = load_state()

    if args.add_wechat:
        if not args.apply:
            print("❌ --add-wechat 需要 --apply（会先写订阅，再跑首跑抓取）。", file=sys.stderr)
            return
        mode = "wechat-client"
        cat = (args.category or "").strip() or "待归类"
        try:
            added, entry = add_wechat_entry(subs, args.add_wechat, cat)
        except ValueError as exc:
            print(f"❌ {exc}", file=sys.stderr)
            return
        if added:
            write_subscriptions(subs)
            print(f"➕ 已新增公众号监控：{entry['name']}（分类：{entry.get('category', '')}）")
        else:
            if cat and not entry.get("category"):
                entry["category"] = cat
                write_subscriptions(subs)
                print(f"ℹ️ 已补充分类：{entry['name']} → {cat}")
            print(f"✅ 「{entry.get('name')}」已在公众号监控名单内，直接跑该号。")
        args.names = entry["name"]

    # ---- 公众号按日期补齐（2026-12-12，客户端 collect 流程）----
    # 范围解析放在任何微信操作之前：解析不了就直接退出，不碰窗口。
    client_backfill = bool(args.client_backfill)
    client_range: dict = {}
    if client_backfill:
        from monitors.wechat_client import parse_since, parse_until, WECHAT_CLIENT_BACKFILL_DAYS
        from shared.note_dates import gap_before, note_date_bounds
        mode = "wechat-client"  # 与 --add-wechat 同理：隐含客户端模式
        now = time.time()
        names = [n.strip() for n in str(args.names or "").split(",") if n.strip()]
        vault = os.getenv("OBSIDIAN_VAULT_PATH", "")
        last_mode = str(args.since or "").strip().lower() in ("last", "last-note", "上次", "上次记录")
        if last_mode:
            if not names:
                print("❌ --since last 需要配合 --names 指定公众号（逗号分隔）", file=sys.stderr)
                return
            if not vault:
                print("❌ --since last 需要 OBSIDIAN_VAULT_PATH（读取笔记日期）", file=sys.stderr)
                return
            bounds: dict[str, tuple[date, date]] = {}
            missing: list[str] = []
            for name in names:
                earliest, latest = note_date_bounds(vault, name)
                if latest is None:
                    missing.append(name)
                else:
                    bounds[name] = (earliest, latest)
            if missing:
                print(f"❌ 找不到这些公众号的带日期笔记：{', '.join(missing)}；请用 --since 显式指定",
                      file=sys.stderr)
                return
            # 多号时取“最早的那个最新笔记”，保证没有任何号被跳过。
            since_day = min(latest for _earliest, latest in bounds.values())
            since_ts = parse_since(since_day.isoformat(), now)
            print(f"ℹ️ --since last → {since_day}（{'、'.join(names)} 最新笔记；"
                  f"重跑/续跑请直接用 --since {since_day}，避免笔记更新后范围漂移）")
            for name in names:
                gap = gap_before(vault, name, since_day)
                if gap and gap[2] >= 7:
                    start, end, days = gap
                    until_hint = date.fromordinal(end.toordinal() - 1)
                    print(f"⚠️ {name}：{start}～{until_hint} 之间可能有空档（{days} 天）；"
                          f"如需补中间请用 --since {start} --until {until_hint}")
        elif args.since:
            since_ts = parse_since(args.since, now)
            if since_ts is None:
                print(f"❌ --since 无法解析：{args.since!r}（支持 YYYY-MM-DD；N/Nd=天；"
                      f"Nm/月=日历月；Nq/季度；Ny/年；半年；last=最新笔记）", file=sys.stderr)
                return
        else:
            since_ts = parse_since(str(WECHAT_CLIENT_BACKFILL_DAYS), now)
            print(f"ℹ️ --client-backfill 未给 --since，默认补最近 {WECHAT_CLIENT_BACKFILL_DAYS} 天")
            # 默认窗口容易“只补了近一个月、中间还有更早的空档”：只警告，不自动扩范围。
            if names and vault:
                since_day = date.fromtimestamp(since_ts)
                for name in names:
                    gap = gap_before(vault, name, since_day)
                    if gap and gap[2] >= 7:
                        start, end, days = gap
                        until_hint = date.fromordinal(end.toordinal() - 1)
                        print(f"⚠️ {name}：{start}～{until_hint} 之间可能有空档（{days} 天）；"
                              f"如需补中间请用 --since {start} --until {until_hint}")
        until_ts = parse_until(args.until, now)
        if until_ts is None:
            print(f"❌ --until 无法解析：{args.until!r}（支持 YYYY-MM-DD）", file=sys.stderr)
            return
        if until_ts < since_ts:
            print(f"❌ --until（{args.until}）早于 --since，补齐范围为空", file=sys.stderr)
            return
        client_range = {"since_ts": since_ts, "until_ts": until_ts}
        print("📥 客户端补齐范围：{} ～ {}（含两端）{}".format(
            time.strftime("%Y-%m-%d", time.localtime(since_ts)),
            time.strftime("%Y-%m-%d", time.localtime(until_ts)),
            "" if args.apply else " ｜ 未带 --apply：纯计数，只滚不点文章"))

    # 并行编排模式：转发到 run_parallel（保留旧串行路径回退）。weread/客户端模式不走并行（需人在场）。
    if args.parallel and mode not in ("weread", "wechat-client"):
        from monitors.run_parallel import run_parallel_main
        run_parallel_main(mode=mode, obsidian=args.obsidian, all_videos=args.all_videos)
        return

    if args.check_subscribed:
        hit = find_subscription(subs, args.check_subscribed)
        if hit:
            platform, entry = hit
            print(f"✅ 已在监控名单内（{platform}）：{entry.get('name', entry)}")
        else:
            print(f"ℹ️ 不在监控名单内：{args.check_subscribed}")
        return

    if args.subscribe:
        cmd_subscribe(args, subs)
        return

    if args.refetch_only:
        n = _promote_empty_summaries()
        if n:
            print(f"[refetch] 将 {n} 条 raw 为空的总结队列条目提升回正文重试队列")
        run_id = new_run_id()
        started = time.time()
        stats = apply_summaries([], args.obsidian)  # apply 内部自动合并 pending_refetch 队列并重抓+重总结
        _ledger_record_land(run_id, stats)
        finalize_run(run_id, started_ts=started, summary_counts=_build_summary(stats, 0),
                     overall_status="ok", notes="refetch_only")
        return

    if args.backfill:
        cmd_backfill(args, subs, state)
        return

    if args.weread_backfill:
        cmd_weread_backfill(args, subs, state)
        return

    # --mode weread：只跑公众号/weread 直连源（撞人机验证需人在场过码）。
    # 前置校验：WEREAD_SOURCE_ENABLED 必须开，否则等于空跑。
    if mode == "weread" and not WEREAD_SOURCE_ENABLED:
        print("❌ --mode weread 需要 .env 中 WEREAD_SOURCE_ENABLED=1（微信读书直连源开关）。"
              "请先开启后再跑。", file=sys.stderr)
        return
    if mode == "wechat-client":
        # 客户端源会抢微信前台焦点：加运行锁，防止两个监控进程同时点。
        from monitors.run_lock import acquire_run_lock, RunLockBusy
        try:
            _client_lock = acquire_run_lock()
        except RunLockBusy as exc:
            print(f"❌ 客户端监控需要独占运行锁：{exc}。请等上一轮结束或清理 "
                  f"monitors/.run.lock 后重试。", file=sys.stderr)
            return
    include_weread = (mode == "weread") or args.with_weread
    client_names = {n.strip() for n in args.names.split(",") if n.strip()} if args.names else set()

    # --apply 轮次：会话 holder 提前建好传给 discover_all（weread 直连源需要登录态页面），
    # weread 发现 / 撞墙文批量 / scys 复用同一会话，Chrome 全轮最多 kill 一次。
    # 预览（无 --apply）：传 None，weread 自管会话。
    _session_holder = {"obj": None} if args.apply else None
    # 客户端模式的预览（不带 --apply）在 collect 流程下就是「只列计划、不点文章」；
    # 旧流程下 discover 只告警、仍按老样子取链接（state 同样不落盘）。
    client_count_only = mode == "wechat-client" and not args.apply
    all_new = discover_all(subs, state, mode=mode, force_all=args.all_videos,
                           session_holder=_session_holder, include_weread=include_weread,
                           client_names=client_names,
                           client_include_baseline=args.client_include_baseline,
                           client_baseline_only=args.client_baseline_only,
                           client_max_pages=args.client_max_pages or None,
                           client_backfill_since=client_range.get("since_ts"),
                           client_backfill_until=client_range.get("until_ts"),
                           client_count_only=client_count_only,
                           client_backfill_state=None)

    if not all_new and not client_count_only:
        # 首跑踩坑：discover_all 返回 0 时容易被误认成「成功无新内容」，这里显式提示，
        # 便于第一时间发现「代理冷启动 / 限流 / 窗口内无更新 / 订阅源异常」。
        print("ℹ️ 本轮 discover_all 返回 0 条新内容（窗口内无更新 / 代理暂时无响应 / "
              "或订阅源异常）。若为异常，请稍后重试；未抓取时不落盘 state。",
              file=sys.stderr)

    if args.apply:
        # 仅在实际抓取时落盘 state（标记已发现条目），避免「仅预览」就把待抓条目标记为
        # 已处理，导致后续 --apply 永远抓不到它们（首跑已踩此坑：发现模式把中金点睛 3 篇
        # 标记为 seen，后续 --apply 直接去重成 0）。
        run_id = new_run_id()
        started = time.time()
        _ledger_record_discover(run_id, all_new)  # P0 Ledger：发现阶段每源计数
        if not client_backfill:
            # 按日期补齐不碰 seen/baseline（discover 在补齐模式下不改 state），不必重写 state.json
            save_state(state)
        # 单一共享 CDP 会话（惰性）：weread 直连源 / scys / 公众号撞墙文 / 重试 共用一个，
        # Chrome 最多杀一次。活 Chrome 带调试端口时本就 0 kill；无端口时只在「确有撞墙文」
        # 或「有 scys / weread 开启」才 kill 一次（profile_clone 路径），纯 B站/动态轮次
        # 完全不建会话、0 kill。holder 在 discover_all 前创建并被 weread 首用。
        scys_pending_n = 0
        stats = apply_summaries(
            all_new, args.obsidian, session=None, session_holder=_session_holder,
            **client_range,  # 补齐模式带上 since_ts/until_ts：总结前用真实发布时间做范围终筛
        )
        if client_backfill and all_new:
            from monitors.wechat_client import acknowledge_backfill_items
            acknowledge_backfill_items(all_new, **client_range)
        # scys（生财有术）日常增量：复用同一会话，抓到的原文进 scys 专属待总结队列
        # ⚠️ --mode weread / wechat-client 时跳过（公众号单独跑，scys 不在此轮执行）
        if mode not in ("weread", "wechat-client") and subs.get("scys"):
            _s = _session_holder["obj"]
            if _s is None:
                from shared.cdp_session import SharedCdpSession
                _s = SharedCdpSession()
                _session_holder["obj"] = _s
            run_scys_daily(subs["scys"], mode=mode, session=_s)
            scys_pending = _load_json(SCYS_PENDING_PATH, [])
            scys_pending_n = len(scys_pending)
            if scys_pending:
                print("\n" + pending_agent_hint("scys", SCYS_PENDING_PATH, scys_pending_n))
        if _session_holder["obj"] is not None:
            _session_holder["obj"].close()
        _ledger_record_land(run_id, stats, scys_pending_n)  # P0 Ledger：落盘阶段每源计数
        finalize_run(run_id, started_ts=started, summary_counts=_build_summary(stats, scys_pending_n),
                     overall_status="ok")
        print(f"\n📋 Ledger 已写入：monitors/run_status/{run_id}.*.tasks.jsonl"
              f"（查询：python monitors/status_cli.py summary）")
    else:
        print(json.dumps(all_new, ensure_ascii=False, indent=2))


def cmd_weread_backfill(args, subs: dict, state: dict) -> None:
    """weread 历史补全（「公众号补全 / 补到什么时候」，PLAN-20260919 用户定策）。

    python monitors/run.py --weread-backfill --names 哥飞 --since 2026-03-01 --apply
    - 时间语义：since 之内发布的未抓文章全部入队（与更新频率无关）；
    - weread 请求量 = 每号翻的页数（每页 20 条，间隔 ≥2s，--batch 限页数）；
    - 未翻到 since（页数上限截断）→ 再跑一次本命令即续批，seen 去重不重复入队；
    - 入队走与每日监控同一条 apply_summaries 管线（正文走 mp 直链）。
    """
    from monitors.weread import discover_weread_backfill, resolve_book_ids, format_health
    from monitors import backfill as bf
    names = [n.strip() for n in (args.names or "").split(",") if n.strip()]
    if not names:
        print("❌ --weread-backfill 需 --names <逗号名>（subscriptions.json wechat 名单内）",
              file=sys.stderr)
        return
    entries = [e for e in resolve_book_ids(subs) if e["name"] in names]
    missing = [n for n in names if n not in {e["name"] for e in entries}]
    if missing:
        print(f"[warn] 无 bookId 映射，跳过：{'/'.join(missing)}"
              f"（先跑 scripts/wechat_skill.py resolve --name <号> 在线解析）",
              file=sys.stderr)
    if not entries:
        return
    if args.since:
        since_ts = bf._parse_since(args.since)
    else:
        since_ts = int(time.time()) - 180 * 86400
        print("ℹ️ --since 未指定，默认补最近 180 天")
    max_pages = args.batch or 20
    print(f"📥 weread 补全：{'/'.join(e['name'] for e in entries)} | since "
          f"{time.strftime('%Y-%m-%d', time.localtime(since_ts))} | 每号最多翻 {max_pages} 页"
          f"（约 {max_pages * 20} 篇/号）")
    items, health = discover_weread_backfill(state, entries, since_ts, max_pages=max_pages)
    print(f"📊 [weread-backfill] {format_health(health)}"
          f" · 已入队 {len(items)} 篇")
    if not health.get("reached_since", True):
        print("⏳ 本轮页数上限内未翻到 since 起点，再跑一次本命令即续批（seen 去重不重复入队）")
    if args.apply:
        save_state(state)
        apply_summaries(items, args.obsidian, consume_prev_refetch=False)
    else:
        print(json.dumps(items, ensure_ascii=False, indent=2))


def cmd_backfill(args, subs: dict, state: dict) -> None:
    """公众号历史回溯（续批）子命令。

    复用 discover_all 的全链路（token 预检/扫码续期/抓历史/seen 去重/apply 落盘闭环），
    仅通过 env 把范围限定到目标号、把窗口改成 since、把每批上限改成 batch；
    回溯游标（seen + state["backfill"][name]）必须落盘，否则无法跨运行续批。
    """
    from monitors import backfill as bf

    # 重置：清掉指定号的回溯完成标记，便于重新往前翻
    if args.reset_backfill:
        names = [n.strip() for n in args.reset_backfill.split(",") if n.strip()]
        bf.reset_backfill(state, names)
        save_state(state)
        print(f"♻️ 已重置回溯完成状态：{', '.join(names)}（下次 backfill 会重新往前翻）")
        return

    # 解析目标：--drain 从队列取第一个未完成 job；否则用 --names + --since
    if args.drain and not args.names:
        job = bf.first_pending_job()
        if not job:
            print("ℹ️ 回溯队列 backfill_targets.json 无未完成 job。")
            return
        names = job["names"]
        since = job["since"]
        batch = int(job.get("batch", bf.DEFAULT_BATCH))
        # 旧 job 若 since 深于稳定边界，直接夹到边界（避免队列里残留深历史 job 无限重试）
        job_ts = bf._parse_since(since)
        boundary_ts = bf.default_since()
        if job_ts < boundary_ts:
            since = time.strftime("%Y-%m-%d", time.localtime(boundary_ts))
            print(f"⚠️ job 的 since 深于稳定边界，已夹取到 {since}")
        print(f"📥 队列 job：{', '.join(names)} | since {since} | batch {batch}")
    elif args.names:
        names = [n.strip() for n in args.names.split(",") if n.strip()]
        # since 默认 = 稳定边界（最近 35 天），超过此边界不补；仍可显式指定 --since 临时覆盖。
        if args.since:
            since = args.since
            since_ts = bf._parse_since(since)
            boundary_ts = bf.default_since()
            if since_ts < boundary_ts:
                print(f"⚠️ 指定 since 深于稳定边界 {bf.DEFAULT_BACKFILL_DAYS} 天，"
                      "深历史代理不可靠，仍按你指定执行但请预期漏段。", file=sys.stderr)
        else:
            since = time.strftime("%Y-%m-%d", time.localtime(bf.default_since()))
            print(f"ℹ️ --since 未指定，使用默认稳定边界：{since}（最近 {bf.DEFAULT_BACKFILL_DAYS} 天）")
        batch = args.batch or bf.DEFAULT_BATCH
        bf.add_job(names, since, batch)
        print(f"📥 回溯：{', '.join(names)} | since {since} | batch {batch}")
    else:
        print("❌ --backfill 需 --names <逗号名> 或 --drain", file=sys.stderr)
        return

    since_ts = bf._parse_since(since)
    if not WECHAT_SOURCE_ENABLED:
        print("❌ 公众号源已停用（WECHAT_SOURCE_ENABLED=0，代理源站 502 自 2026-08-28 起），"
              "回溯无法执行。源站恢复后设 WECHAT_SOURCE_ENABLED=1 再跑。", file=sys.stderr)
        return
    # 设 env，复用 discover_all：只跑微信（bilibili=[] 避免混入日常动态/视频），
    # 范围限定到 names，窗口改 since，每批上限 = batch。
    os.environ["WECHAT_BACKFILL"] = "1"
    os.environ["WECHAT_BACKFILL_NAMES"] = ",".join(names)
    os.environ["WECHAT_BACKFILL_SINCE"] = str(since_ts)
    os.environ["FIRST_RUN_LIMIT"] = str(batch)
    wechat_only = {"wechat": subs.get("wechat", []), "bilibili": []}

    # 稳定窗口内短退避重试：代理偶发空窗，重试几次即可；深历史已不再追求，
    # 不需要 20 次×60s 的长重试。
    all_new = []
    max_attempts = int(os.environ.get("WECHAT_BACKFILL_ATTEMPTS", "5"))
    probe_share = next((w.get("share_url") for w in subs.get("wechat", []) if w.get("share_url")), "")
    for attempt in range(1, max_attempts + 1):
        # 中途 token 过期（weread token 寿命 ~2h）则弹码续上。
        tok, vid = load_weread_auth()
        if not (tok and WereadClient(token=tok, vid=vid).is_token_valid(probe_share_url=probe_share)):
            print("⚠️ [回溯] 检测到 token 失效，自动触发重新登录并等待扫码...", file=sys.stderr)
            qr = trigger_relogin()
            if qr:
                print(f"RELOGIN_QR:{qr}", file=sys.stderr)
                print(f"⏳ 已生成二维码，等待扫码（最长 {WECHAT_RELOGIN_WAIT}s）后继续回溯...",
                      file=sys.stderr)
                nt, nv = _wait_for_token_refresh(tok, WECHAT_RELOGIN_WAIT)
                if nt:
                    print("✅ 扫码成功，token 已刷新，继续回溯。", file=sys.stderr)
                    continue
                print(f"⏰ 等待扫码超时（{WECHAT_RELOGIN_WAIT}s），本次跳过公众号回溯。",
                      file=sys.stderr)
                break
            print("⚠️ 重新登录触发失败，本次跳过公众号回溯。", file=sys.stderr)
            break
        all_new = discover_all(wechat_only, state, mode="auto")
        if all_new:
            break
        if attempt < max_attempts:
            backoff = min(8 * attempt, 30)
            print(f"[backfill-retry] 第{attempt}次代理返回空（抖动），{backoff}s 后重试"
                  f"（最多 {max_attempts} 次）...", file=sys.stderr)
            time.sleep(backoff)
    if not all_new:
        print("⚠️ 回溯重试耗尽仍 0 条（代理持续空窗），本次跳过。",
              file=sys.stderr)

    # 游标（seen）只在真正入队（--apply）时落盘 —— 与日常监控一致：
    # 仅预览不落盘，避免把文章标记 seen 却未总结，导致后续漏抓。
    if args.apply:
        save_state(state)
        apply_summaries(all_new, args.obsidian)
        if args.drain and not args.names:
            bf.mark_job_done(state, names, note="shallow_backfill_run_completed")
    else:
        print(json.dumps(all_new, ensure_ascii=False, indent=2))
    bf.report_progress(state, names, since_ts)


if __name__ == "__main__":
    main()
