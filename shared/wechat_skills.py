"""shared/wechat_skills.py — 跨项目微信技能的项目薄入口（单一真源）。

能力所有权在用户级技能，本模块**不实现登录/接口/页面解析**，只做四件事：
  1. 定位已安装技能目录（``wechat-content`` / ``selfmedia-backend``）；
  2. 以子进程调用其 CLI 并解析 stdout JSON；
  3. 维护 bookId 缓存 ``monitors/.mp_bookid_cache.json``（解析结果落盘）；
  4. 把技能错误归类成项目内可处理的异常。

为什么需要它：2026-12-10 brain 把 ``wechat-cdp`` + ``wechat-search`` 合并为
``content/wechat-content``（web/client 两条通道），公众号后台能力拆到
``ops/selfmedia-backend``。项目侧此前散落着旧技能路径与 P0 探针，现统一从这里消费，
避免再次出现「文档指向已删除技能」与重复实现平台接口。

边界：
  - ``wechat-content`` 的 ``fetch`` / ``quota`` / ``login`` 子命令在统一入口里
    因 ``argparse.REMAINDER`` 遇首个 ``--xxx`` 会报 unrecognized（2026-12-10 实测），
    所以这里直接调用其 ``scripts/wechat_search.py``，不走 ``wechat_content.py`` 包装层。
  - 本模块不落盘 cookie/token；缓存只存 bookId/fakeid/昵称/解析时间。
  - 网络请求的频控与预算仍由技能负责（搜索 20/天、正文 10/天为本地护栏）。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Iterable

ROOT = Path(__file__).resolve().parent.parent
BOOKID_CACHE_PATH = ROOT / "monitors" / ".mp_bookid_cache.json"
BOOK_ID_RE = re.compile(r"^MP_WXS_\d+$")

WECHAT_CONTENT_DIR_ENV = "WECHAT_CONTENT_SKILL_DIR"
SELFMEDIA_BACKEND_DIR_ENV = "SELFMEDIA_BACKEND_SKILL_DIR"
SKILL_PYTHON_ENV = "WECHAT_SKILL_PYTHON"


class WechatSkillError(RuntimeError):
    """技能调用失败/输出不可解析；调用方按普通告警处理。"""


class WechatSkillMissing(WechatSkillError):
    """技能未安装或目录不符；需要用户安装/修正环境变量。"""


def _tail(text: str, limit: int = 400) -> str:
    text = (text or "").strip()
    if not text:
        return ""
    return text[-limit:].replace("\n", " | ")


# 技能失败文本里的 ASCII 错误标记（2026-12-12 与技能侧约定；标记→类别的对照在
# monitors/wechat_client.classify_skill_error）。标记**不一定在行首**：Python 入口打印的是
# 「[error] WX_…」，PowerShell 原始报错是「<脚本路径> : WX_…」，所以按「行内出现」找。
_ERROR_MARK_RE = re.compile(r"WX_[A-Z_]+")


def _error_text(stderr: str) -> str:
    """技能失败文本 = WX_* 标记行 + 末尾片段。

    PowerShell 报错动辄上千字符：只用 _tail 会把带标记的那行截掉，调用方就分不清
    「进错号 / 微信在托盘 / 失焦 / 窗口状态未知」。标记行按首次出现的顺序去重，各截 160 字。
    """
    text = (stderr or "").strip()
    if not text:
        return ""
    marks: list[str] = []
    seen: set[str] = set()
    for line in text.splitlines():
        found = _ERROR_MARK_RE.search(line)
        if found and found.group(0) not in seen:
            seen.add(found.group(0))
            marks.append(line.strip()[:160])
    if not marks:
        return _tail(text)  # 没有标记：与旧行为逐字一致
    tail = _tail(text, 200)
    return " | ".join(marks + [tail]) if tail else " | ".join(marks)


def python_exe() -> str:
    return os.environ.get(SKILL_PYTHON_ENV) or sys.executable


def _skill_dir(name: str, marker: str, env_name: str) -> Path:
    """按 env → ZCode → 跨工具共享的顺序定位技能目录。

    显式设置 env 时只认该目录：配置错了要立刻报错，不能静默回退到另一份安装，
    否则会在错误版本上做写缓存等副作用。
    """
    env = os.environ.get(env_name)
    if env:
        root = Path(env).expanduser()
        if (root / marker).is_file():
            return root
        raise WechatSkillMissing(f"{env_name}={root} 下找不到 {marker}")
    home = Path.home()
    for root in (home / ".zcode" / "skills" / name,
                 home / ".agents" / "skills" / name):
        if (root / marker).is_file():
            return root
    raise WechatSkillMissing(
        f"未安装技能 {name}（找 {marker}）；请用 skill-installer 安装，"
        f"或设置 {env_name} 指向技能目录"
    )


def wechat_content_dir() -> Path:
    return _skill_dir("wechat-content", "scripts/wechat_search.py", WECHAT_CONTENT_DIR_ENV)


def selfmedia_backend_dir() -> Path:
    return _skill_dir("selfmedia-backend", "scripts/backend.py", SELFMEDIA_BACKEND_DIR_ENV)


def _run(cmd: list[str], *, cwd: Path, timeout: int) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    # Windows 子进程默认按控制台代码页（GBK）编码 stdout；强制 UTF-8 保证 JSON 中文可解析。
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("PYTHONUTF8", "1")
    try:
        return subprocess.run(
            cmd,
            cwd=str(cwd),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise WechatSkillError(f"技能调用超时（{timeout}s）：{Path(cmd[1]).name}") from exc
    except OSError as exc:
        raise WechatSkillError(f"技能无法启动：{exc}") from exc


def _json_stdout(proc: subprocess.CompletedProcess, what: str):
    # 失败文本走 _error_text 而不是 _tail：搜索 / 进主页等单步调用的错误同样带 WX_* 标记
    # （WX_NO_SEARCH_WINDOW、WX_IDENTITY_MISMATCH…），截尾会把它截掉，上层就分不清类别。
    text = (proc.stdout or "").strip().lstrip("\ufeff")
    err = _error_text(proc.stderr)
    if not text:
        raise WechatSkillError(
            f"{what} 无 JSON 输出（exit={proc.returncode}）" + (f"：{err}" if err else "")
        )
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise WechatSkillError(
            f"{what} 输出不是合法 JSON（exit={proc.returncode}）：{text[:300]!r}"
            + (f" | {err}" if err else "")
        ) from exc


def _parse_json_object(text: str):
    """stdout 文本 → dict；空 / 不是 JSON / 不是对象 → None（是否回读落点文件由调用方决定）。"""
    stripped = (text or "").strip().lstrip("\ufeff")
    if not stripped:
        return None
    try:
        payload = json.loads(stripped)
    except json.JSONDecodeError:
        return None
    return payload if isinstance(payload, dict) else None


# --------------------------------------------------------------------------- bookId 缓存


def bookid_cache_path() -> Path:
    env = os.environ.get("WECHAT_BOOKID_CACHE")
    return Path(env).expanduser() if env else BOOKID_CACHE_PATH


def load_bookid_cache(path: Path | str | None = None) -> dict[str, dict]:
    """读取 bookId 缓存；容忍旧版扁平映射与损坏文件。"""
    target = Path(path) if path else bookid_cache_path()
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except Exception:
        return {}
    if not isinstance(raw, dict):
        return {}
    entries = raw.get("entries") if isinstance(raw.get("entries"), dict) else raw
    result: dict[str, dict] = {}
    for name, value in entries.items():
        if not isinstance(name, str):
            continue
        if isinstance(value, str) and BOOK_ID_RE.match(value):
            result[name] = {"book_id": value}
        elif isinstance(value, dict) and BOOK_ID_RE.match(str(value.get("book_id") or "")):
            result[name] = dict(value)
    return result


def save_bookid_cache(entries: dict[str, dict], path: Path | str | None = None) -> Path:
    target = Path(path) if path else bookid_cache_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {"version": 1, "entries": entries}
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, target)
    return target


def cache_bookid(name: str, record: dict) -> Path:
    entries = load_bookid_cache()
    entries[name] = dict(record)
    return save_bookid_cache(entries)


# --------------------------------------------------------------------------- 公众号后台


def backend_state(timeout: int = 120) -> dict:
    """公众号后台登录态（只读，会打开 CDP 页面）。"""
    root = selfmedia_backend_dir()
    cmd = [python_exe(), str(root / "scripts" / "backend.py"), "run", "wechat", "state", "--json"]
    proc = _run(cmd, cwd=root, timeout=timeout)
    payload = _json_stdout(proc, "公众号后台 state")
    payload["_exit"] = proc.returncode
    return payload


def backend_login(wait: int = 600, timeout: int | None = None) -> subprocess.CompletedProcess:
    """公众号后台扫码登录（交互；QR 路径由技能打印）。"""
    root = selfmedia_backend_dir()
    cmd = [python_exe(), str(root / "scripts" / "backend.py"), "login",
           "--platform", "wechat", "--wait", str(wait)]
    return _run(cmd, cwd=root, timeout=timeout or max(wait + 120, 180))


def resolve_book_id(name: str, *, refresh: bool = False, timeout: int = 180) -> dict:
    """按公众号名称解析 weread bookId；成功才写缓存。

    返回 ``{book_id, fakeid, nickname, alias, matches, ambiguous, source}``。
    ``ambiguous=True`` 表示没有精确同名且命中多个候选，此时不写缓存，避免把错号固化。
    """
    name = (name or "").strip()
    if not name:
        raise ValueError("公众号名称不能为空")
    if not refresh:
        cached = load_bookid_cache().get(name)
        if cached:
            return {**cached, "source": "cache", "ambiguous": False}

    root = selfmedia_backend_dir()
    cmd = [python_exe(), str(root / "scripts" / "backend.py"), "run", "wechat",
           "resolve", "--name", name, "--json"]
    proc = _run(cmd, cwd=root, timeout=timeout)
    payload = _json_stdout(proc, f"解析 bookId（{name}）")
    book_id = str(payload.get("book_id") or "")
    if not BOOK_ID_RE.match(book_id):
        matches = payload.get("matches") or []
        names = [str(item.get("nickname") or "") for item in matches if isinstance(item, dict)]
        raise WechatSkillError(
            f"「{name}」未解析出有效 bookId（返回昵称 {payload.get('nickname')!r}）"
            + (f"；候选：{'、'.join(filter(None, names))}" if names else "")
        )

    matches = payload.get("matches") or []
    ambiguous = bool(matches) and len(matches) > 1 and payload.get("nickname") != name
    record = {
        "book_id": book_id,
        "fakeid": payload.get("fakeid") or "",
        "nickname": payload.get("nickname") or "",
        "alias": payload.get("alias") or "",
        "resolved_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    if not ambiguous:
        cache_bookid(name, record)
    return {**record, "matches": matches, "ambiguous": ambiguous, "source": "online"}


def backend_list(*, name: str = "", fakeid: str = "", begin: int = 0,
                 count: int = 20, gap: int = 10, timeout: int = 240) -> dict:
    """读公众号历史文章一页（appmsgpublish，实验；新号可能 200013 频控）。"""
    if not name and not fakeid:
        raise ValueError("需要 name 或 fakeid")
    root = selfmedia_backend_dir()
    cmd = [python_exe(), str(root / "scripts" / "backend.py"), "run", "wechat", "list",
           "--begin", str(begin), "--count", str(count), "--json"]
    if fakeid:
        cmd += ["--fakeid", fakeid]
    else:
        cmd += ["--name", name, "--gap", str(gap)]
    proc = _run(cmd, cwd=root, timeout=timeout)
    payload = _json_stdout(proc, f"公众号历史列表（{name or fakeid}）")
    payload["_exit"] = proc.returncode
    payload["freq_control"] = str(payload.get("ret")) == "200013"
    return payload


# --------------------------------------------------------------------------- wechat-content web


def search_articles(query: str, *, pages: int = 1, sort: str = "default",
                    since: str = "", force: bool = False, timeout: int = 300) -> dict:
    """搜一搜 web 通道：关键词 → 结构化文章列表（标题/公众号/时间/mp 直链）。"""
    query = (query or "").strip()
    if not query:
        raise ValueError("搜索关键词不能为空")
    root = wechat_content_dir()
    cmd = [python_exe(), str(root / "scripts" / "wechat_search.py"), "search",
           "--query", query, "--pages", str(max(1, int(pages))), "--sort", sort, "--json"]
    if since:
        cmd += ["--since", since]
    if force:
        cmd += ["--force"]
    proc = _run(cmd, cwd=root, timeout=timeout)
    payload = _json_stdout(proc, f"微信搜一搜（{query}）")
    if str(payload.get("ret")) not in ("0", "None"):
        raise WechatSkillError(
            f"搜一搜失败 ret={payload.get('ret')} err_msg={payload.get('err_msg')!r}"
        )
    return payload


def fetch_articles(urls: Iterable[str], *, limit: int = 5, out_dir: str = "",
                   force: bool = False, timeout: int = 300) -> list[dict]:
    """抓 mp 正文（公开页面，不占 weread 搜索配额）；返回技能的结果数组。"""
    unique: list[str] = []
    for url in urls:
        if url and url not in unique:
            unique.append(url)
    if not unique:
        raise ValueError("需要至少一个 mp.weixin.qq.com/s 链接")
    root = wechat_content_dir()
    cmd = [python_exe(), str(root / "scripts" / "wechat_search.py"), "fetch",
           "--limit", str(max(1, min(int(limit), 10))), "--json"]
    for url in unique:
        cmd += ["--url", url]
    if out_dir:
        cmd += ["--out-dir", out_dir]
    if force:
        cmd += ["--force"]
    proc = _run(cmd, cwd=root, timeout=timeout)
    payload = _json_stdout(proc, "抓取 mp 正文")
    if not isinstance(payload, list):
        raise WechatSkillError(f"抓取正文返回结构异常：{type(payload).__name__}")
    return payload


def check() -> dict:
    """自检技能安装位置与解释器；不联网、不发请求。"""
    info: dict = {
        "python": python_exe(),
        "bookid_cache": str(bookid_cache_path()),
        "wechat_content": None,
        "selfmedia_backend": None,
    }
    for key, finder in (("wechat_content", wechat_content_dir),
                        ("selfmedia_backend", selfmedia_backend_dir)):
        try:
            root = finder()
            info[key] = {"dir": str(root), "ok": True}
        except WechatSkillMissing as exc:
            info[key] = {"dir": "", "ok": False, "error": str(exc)}
    info["ok"] = bool(info["wechat_content"] and info["wechat_content"].get("ok")
                      and info["selfmedia_backend"] and info["selfmedia_backend"].get("ok"))
    return info


# --------------------------------------------------------------------------- wechat-content client

MP_ARTICLE_URL_RE = re.compile(r"^https?://mp\.weixin\.qq\.com/s")


def _client_call(args: list[str], what: str, timeout: int = 180) -> dict:
    """调用 wechat_content.py 客户端命令；stdout 必须是单个 JSON 对象。"""
    root = wechat_content_dir()
    cmd = [python_exe(), str(root / "scripts" / "wechat_content.py"), *args]
    proc = _run(cmd, cwd=root, timeout=timeout)
    payload = _json_stdout(proc, what)
    if not isinstance(payload, dict):
        raise WechatSkillError(f"{what} 返回结构异常：{type(payload).__name__}")
    return payload


def client_check(timeout: int = 60) -> dict:
    """客户端依赖/窗口自检（会枚举微信窗口，但不点击）。"""
    return _client_call(["check", "--json"], "微信客户端自检", timeout=timeout)


def client_available() -> tuple[bool, str]:
    """微信主窗口/AppEx 是否可操作；失败返回原因，供监控预检直接停手。"""
    try:
        info = client_check()
    except WechatSkillError as exc:
        return False, str(exc)
    client = info.get("client") or {}
    windows = client.get("windows") or {}
    if client.get("windows_ok") or windows.get("ok"):
        return True, ""
    return False, f"微信窗口不可用（{windows.get('raw') or windows.get('error') or '未检测到'}）"


def client_preflight(info: dict | None = None) -> dict:
    """开跑前检查微信窗口是否可操作；返回 {ok, reason, windows}。

    `check` 只枚举窗口；这里补“最小化/尺寸过小/只剩登录浮层”的判断，
    避免带着遮挡/最小化窗口进入点击流程。传入已取到的 check 结果可省一次子进程。
    """
    info = info if isinstance(info, dict) else client_check()
    windows = (info.get("client") or {}).get("windows") or {}
    weixin = [w for w in (windows.get("weixin") or []) if isinstance(w, dict)]
    appex = [w for w in (windows.get("appex") or []) if isinstance(w, dict)]
    # 主窗口标题固定是「微信」；登录/账号浮层标题不同或尺寸更小。
    mains = [w for w in weixin if str(w.get("title") or "").strip() == "微信"]
    if mains:
        main = max(mains, key=lambda w: int(w.get("area") or 0))
        if main.get("minimized"):
            return {"ok": False,
                    "reason": "微信主窗口已最小化；请恢复主窗口（不是只开登录/账号浮层）后再跑",
                    "windows": windows}
    else:
        candidates = [w for w in weixin if not w.get("minimized")]
        if not candidates and appex:
            candidates = [w for w in appex if not w.get("minimized")]
        if not candidates:
            if weixin:
                return {"ok": False, "reason": "微信主窗口已最小化；请恢复主窗口后再跑", "windows": windows}
            return {"ok": False, "reason": "未找到微信主窗口（Weixin.exe）", "windows": windows}
        main = max(candidates, key=lambda w: int(w.get("area") or 0))
    area = int(main.get("area") or 0)
    if area < 450 * 400:
        return {"ok": False,
                "reason": f"微信窗口太小（{area}px²），可能只剩登录/账号浮层；请展开主窗口",
                "windows": windows}
    return {"ok": True, "reason": "", "windows": windows, "main": main}


def client_ensure_search(*, topmost: bool = True, no_text: bool = False,
                         timeout: int = 180) -> dict:
    """确保有一个可复用的搜一搜窗口；优先复用 existing_search。

    no_text=True 时用 UIA 标签页标题判断，跳过 Ctrl+A/C 读全文（监控快路径）。
    """
    args = ["ensure-search", "--json"]
    if topmost:
        args.append("--topmost")
    if no_text:
        args.append("--no-text")
    return _client_call(args, "确保搜一搜窗口", timeout=timeout)


def client_search_account(name: str, *, rounds: int = 1, topmost: bool = False,
                          read_text: bool = True, timeout: int = 240) -> dict:
    """打开/复用搜一搜结果页，查询公众号名；返回技能 JSON（客户端结果/articles 可能为 0）。

    read_text=False 时只要求页面就位（UIA 标签页标题校验），不读全文/不解析；
    监控只需要结果页，可省 2-3s 且避开搜索框焦点导致的复制失败。
    """
    if not (name or "").strip():
        raise ValueError("公众号名称不能为空")
    args = ["search", "--query", name.strip(), "--via", "client",
            "--rounds", str(max(1, int(rounds))), "--json"]
    if topmost:
        args.append("--topmost")
    if not read_text:
        args.append("--no-text")
    return _client_call(args, f"微信搜一搜（{name}）", timeout=timeout)


def client_close_tab(*, timeout: int = 60) -> dict:
    """关闭当前公众号主页标签（Ctrl+W）；当前是搜一搜页时不动。"""
    return _client_call(["open", "--close-tab"], "关闭公众号主页标签", timeout=timeout)


def client_restore_search(*, timeout: int = 60) -> dict:
    """把 AppEx 恢复到搜一搜标签：最多关 3 个非搜一搜标签（文章/公众号主页）。"""
    return _client_call(["open", "--restore-search"], "恢复搜一搜标签", timeout=timeout)


def client_open_account(name: str, *, max_items: int = 20, min_title_len: int = 8,
                        topmost: bool = False, ctrl_click: bool = False,
                        timeout: int = 180, assume_search: bool = True) -> dict:
    """在搜一搜结果页点击公众号卡，返回主页可见文章候选（无 URL）。

    2026-12-12 起成功返回另带 ``profile_name``（主页显示的号名）与 ``identity``
    （``ok``=技能已校验是请求的号 / ``unverified``=未能校验）。进了别的号时技能 exit≠0，
    错误文本带 ``WX_IDENTITY_MISMATCH``。
    """
    if not (name or "").strip():
        raise ValueError("公众号名称不能为空")
    args = ["open", "--account", name.strip(),
            "--max-items", str(max(1, int(max_items))),
            "--min-title-len", str(max(1, int(min_title_len)))]
    if topmost:
        args.append("--topmost")
    if ctrl_click:
        args.append("--ctrl-click")
    if assume_search:
        # 项目入口在打开账号前已经搜索过目标号；跳过技能内的自动搜索，避免重复。
        args.append("--assume-search")
    return _client_call(args, f"打开公众号主页（{name}）", timeout=timeout)


def client_list_home(*, max_items: int = 20, min_title_len: int = 8,
                     timeout: int = 120) -> dict:
    """只读当前公众号主页可见文章（不点击）。"""
    return _client_call(
        ["open", "--list", "--max-items", str(max(1, int(max_items))),
         "--min-title-len", str(max(1, int(min_title_len)))],
        "读取公众号主页列表", timeout=timeout,
    )


def client_scroll_home(page: int, *, steps: int = 4, max_items: int = 20,
                       min_title_len: int = 8, timeout: int = 180) -> dict:
    """从主页顶部重新定位到第 page 页并返回可见文章（page=0 即顶部）。"""
    return _client_call(
        ["open", "--scroll-page", str(max(0, int(page))),
         "--scroll-steps", str(max(1, int(steps))),
         "--max-items", str(max(1, int(max_items))),
         "--min-title-len", str(max(1, int(min_title_len)))],
        f"滚动公众号主页第 {page} 页", timeout=timeout,
    )


def client_scroll_next(*, steps: int = 4, max_items: int = 20,
                       min_title_len: int = 8, timeout: int = 120) -> dict:
    """原地向下滚一屏（不回顶部），返回当前可见文章。"""
    return _client_call(
        ["open", "--scroll-next",
         "--scroll-steps", str(max(1, int(steps))),
         "--max-items", str(max(1, int(max_items))),
         "--min-title-len", str(max(1, int(min_title_len)))],
        "公众号主页向下滚一屏", timeout=timeout,
    )


def client_open_article(title: str, *, timeout: int = 240) -> dict:
    """点开主页文章 → 复制 mp 链接 → 关闭返回主页。"""
    if not (title or "").strip():
        raise ValueError("文章标题不能为空")
    return _client_call(
        ["open", "--title", title.strip(), "--copy-url", "--close"],
        f"打开文章并取链接（{title[:20]}）", timeout=timeout,
    )


def client_close_window(timeout: int = 60) -> dict:
    """关闭当前公众号主页 AppEx 窗口（清理残留窗口）。"""
    return _client_call(["open", "--close-window"], "关闭公众号主页窗口", timeout=timeout)


def client_open_articles(titles: list[str], *, page: int = 0, topmost: bool = True,
                         skip_text: bool = True, timeout: int = 900,
                         profile_title: str = "", allow_scroll_down: bool = False,
                         no_top: bool = False, max_scroll_down: int = 12) -> dict:
    """单进程批量取链接：返回 {results:[{index,title,url,closed,homepage,error,open_ms,copy_ms,close_ms}],
    items, fatal, stopped_because, timings}。

    崩溃兜底：技能进程被强杀时 stdout 可能为空，批量脚本每篇都会写 `--batch-out`；
    这里优先读回那份部分结果，避免整批丢失。

    2026-12-12 新增参数**只有显式传入才会出现在命令行**，旧调用（monitor 旧流程、一次性脚本）
    的命令行与行为保持原样：
      - profile_title → `--profile-title`：主页身份校验用的号名（空串不传）；
      - allow_scroll_down → `--allow-scroll-down --max-scroll-down N`：一次批量可跨屏向下找标题；
      - no_top → `--no-top`：不回顶部，从当前视口接着上一块往下找。

    results 每条的 ``index`` 是输入下标（0 起）；批量中途 fatal 时，剩余篇没有 result 条目
    （调用方按 index 回配，缺失的算「未执行」而不是失败）。
    """
    cleaned = [str(t).strip() for t in titles or [] if str(t).strip()]
    if not cleaned:
        return {"ok": True, "results": [], "items": [], "fatal": ""}
    root = wechat_content_dir()
    tmpdir = Path(tempfile.mkdtemp(prefix="wxclient-batch-"))
    batch_path = tmpdir / "titles.json"
    out_path = tmpdir / "results.json"
    batch_path.write_text(json.dumps(cleaned, ensure_ascii=False), encoding="utf-8")
    cmd = [python_exe(), str(root / "scripts" / "wechat_content.py"),
           "open", "--batch", str(batch_path), "--batch-out", str(out_path),
           "--batch-page", str(max(0, int(page)))]
    if topmost:
        cmd.append("--topmost")
    if skip_text:
        cmd.append("--skip-text")
    profile_title = str(profile_title or "").strip()
    if profile_title:  # 空串/纯空白不传，交给技能用自己的校验
        cmd += ["--profile-title", profile_title]
    if allow_scroll_down:
        cmd += ["--allow-scroll-down", "--max-scroll-down", str(max(1, int(max_scroll_down)))]
    if no_top:
        cmd.append("--no-top")
    try:
        try:
            proc = _run(cmd, cwd=root, timeout=timeout)
            payload = None
            text = (proc.stdout or "").strip().lstrip("\ufeff")
            if text:
                try:
                    payload = json.loads(text)
                except json.JSONDecodeError:
                    payload = None
            returncode = proc.returncode
            stderr = proc.stderr
        except WechatSkillError as exc:
            # 超时/进程异常：批量脚本仍可能已写出前几篇的部分结果。
            payload = None
            returncode = -1
            stderr = str(exc)
        err_text = _error_text(stderr)
        if payload is None and out_path.is_file():
            try:
                payload = json.loads(out_path.read_text(encoding="utf-8"))
            except Exception:
                payload = None
        if isinstance(payload, dict):
            if returncode != 0:
                payload.setdefault("_error", err_text or f"exit={returncode}")
            return payload
        raise WechatSkillError(
            f"批量取链接无 JSON 输出（exit={returncode}）" + (f"：{err_text}" if err_text else "")
        )
    finally:
        for path in (batch_path, out_path):
            try:
                path.unlink()
            except Exception:
                pass
        try:
            tmpdir.rmdir()
        except Exception:
            pass


def client_collect(account: str, *, max_screens: int, max_items: int,
                   stop_date_tokens: Iterable[str] = (), scroll_steps: int = 4,
                   min_title_len: int = 8, topmost: bool = True,
                   uia_probe_out: str = "", timeout: int = 300,
                   assume_search: bool = True) -> dict:
    """只滚不点、逐屏返回公众号主页清单（2026-12-12；监控「先数后取」的第一步）。

    调用 ``wechat_content.py open --collect --account <名> --collect-plan <abs>
    --collect-out <abs> [--topmost]``。计划写进临时目录的 JSON（UTF-8）：
    ``{max_screens, max_items, stop_date_tokens, scroll_steps, min_title_len, uia_probe_out}``；
    stdout 是单个 JSON，stdout 缺失/不是 JSON 时回读 ``--collect-out`` 文件；最后清理临时文件。

    返回::

        {"ok": true, "mode": "collect", "account", "profile_name",
         "identity": "ok"|"unverified",
         "stopped_because": "max_screens"|"max_items"|"stop_date"|"no_progress"|"empty",
         "screens": [{"index": 0, "items": [{"text","y","date","pinned","paid"}], "image_posts": 0}],
         "item_total", "elapsed_ms", "timings"}

    技能只逐屏返回原始条目（相邻屏有重叠），**不点任何文章**；跨屏合并/去重/日期接龙由
    项目侧（``monitors/wechat_client.py``）做。进了别的号时技能 exit≠0，错误文本带
    ``WX_IDENTITY_MISMATCH``；exit≠0 但已写出部分清单时，返回那份清单并带 ``_error``。
    """
    if not (account or "").strip():
        raise ValueError("公众号名称不能为空")
    root = wechat_content_dir()
    tmpdir = Path(tempfile.mkdtemp(prefix="wxclient-collect-"))
    plan_path = tmpdir / "collect_plan.json"
    out_path = tmpdir / "collect_out.json"
    plan = {
        "max_screens": int(max_screens),
        "max_items": int(max_items),
        "stop_date_tokens": [str(t) for t in (stop_date_tokens or ())],
        "scroll_steps": int(scroll_steps),
        "min_title_len": int(min_title_len),
        "uia_probe_out": str(uia_probe_out or ""),
    }
    plan_path.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
    cmd = [python_exe(), str(root / "scripts" / "wechat_content.py"),
           "open", "--collect", "--account", account.strip(),
           "--collect-plan", str(plan_path), "--collect-out", str(out_path)]
    if topmost:
        cmd.append("--topmost")
    if assume_search:
        # 项目入口在 collect 前已经搜索过目标号；跳过技能内的自动搜索，避免重复。
        cmd.append("--assume-search")
    try:
        try:
            proc = _run(cmd, cwd=root, timeout=timeout)
            payload = _parse_json_object(proc.stdout)
            returncode = proc.returncode
            stderr = proc.stderr
        except WechatSkillError as exc:
            # 超时/进程异常：技能仍可能已逐屏写出部分清单。
            payload = None
            returncode = -1
            stderr = str(exc)
        err_text = _error_text(stderr)
        if not isinstance(payload, dict) and out_path.is_file():
            try:
                payload = json.loads(out_path.read_text(encoding="utf-8"))
            except Exception:
                payload = None
        if isinstance(payload, dict):
            if returncode != 0:
                payload.setdefault("_error", err_text or f"exit={returncode}")
            return payload
        raise WechatSkillError(
            f"collect 无 JSON 输出（exit={returncode}）" + (f"：{err_text}" if err_text else "")
        )
    finally:
        for path in (plan_path, out_path):
            try:
                path.unlink()
            except Exception:
                pass
        try:
            tmpdir.rmdir()
        except Exception:
            pass


def client_untop(timeout: int = 60) -> dict:
    """清除微信窗口置顶（批量进程被强杀后的兜底）。"""
    return _client_call(["open", "--untop"], "清除微信窗口置顶", timeout=timeout)
