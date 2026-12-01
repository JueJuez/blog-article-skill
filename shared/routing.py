"""shared/routing.py — 统一内容归档路由器（单一真相源）。

所有落盘入口（监控 drain / 手贴文章 / 手贴视频 / 系列课 / scys）都通过 resolve_folder()
决定归档路径，消除「手贴路径不看作者、同一作者内容散落多处」的根因（用户 2026-08-23 决策）。

归档结构（详见项目 MEMORY 2026-08-23 / 2026-08-25）：
  【监控】/B站/<账号名>/日更/           监控 B站 UP 的非系列视频+动态（默认归档层，纯「日更」无括号，对齐飞书存量节点）
  【监控】/公众号/<账号名>/日更/        监控公众号的非系列文章
  【监控】/生财有术/<领域>/             scys（生财有术）按领域分子节点
  【监控】/B站/<账号名>/<系列名>/       系列课（标题命中 series_patterns 或官方系列）：归属监控账号时挂其下
  【监控】/公众号/<账号名>/<系列名>/    系列课（如 哥飞SEO教程 / 直播回放）：同上
  【我的总结】/系列课/<系列名>/         独立系列（无所属账号，手贴归我的总结；飞书内该节点由用户自行迁移整理）
  【我的总结】/作者/<名>/               手贴：识别出非监控常驻作者（含其系列课 作者/<名>/<系列>）
  【我的总结】/<分类>/                  手贴：无作者、有分类的散文（与 作者/ 同级兄弟）
  【待归类】/                           兜底收件箱（作者未知且无分类）
  <主题根>/<作者>/                      主题根覆盖（archive_overrides.json 登记的作者，如 销售/）

节点注册表 node_registry(state.json) 记录 作者→节点路径，路由优先复用已存在节点，
避免「先手贴后订阅」导致同作者内容分裂两处。
"""
import os
import re
import json

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

MONITOR_ROOT = "【监控】"
MYNOTES_ROOT = "【我的总结】"
INBOX = "【待归类】"
# 非系列课（单视频 / 动态 / 公众号文章）统一归档到账号下的「日更」节点；
# 用户 2026-08-25 决策：飞书 Wiki 节点无 sort_order，靠「日更」节点下的总览文档排序，
# 不依赖飞书左侧导航顺序。
# 注：飞书里既有节点命名为纯「日更」（无【】括号，多账号共用、含存量内容），
# 为不新建重复节点、复用存量，代码常量跟随既命名为 "日更"（不加括号）。
DAILY = "日更"

# 平台 → 文件夹名（平台比分类稳定：一个 UP 可能跨多个主题，且最贴「按账号名找」心智）
_PLATFORM_FOLDER = {"bilibili": "B站", "wechat": "公众号", "scys": "生财有术"}
_SCYS_AUTHOR = "生财有术"

# 「分类」提取时必须跳过的系统标签（纯元信息，不决定落盘目录）。
# 与 articles/main.py 2026-08-22 分类修复决策同源，此处为单一真源。
# 笔记类型标签（2026-09-13 起裸标签化，如 #结构化复盘）也作分类跳过项——
# 体裁维度与落盘「分类」（主题文件夹）正交，裸化后若某路径把最终标签传入 category 解析也不抢分类。
_TYPE_LABELS = {"结构化复盘", "要点提炼", "访谈实录", "选题合集",
                "读书笔记", "案例拆解", "观点随笔", "创作解剖"}
CATEGORY_SKIP_TAGS = {"文章总结", "转载", "总结", "笔记",
                      "动态速览", "短动态", "🔥当日", "本周", "更早"} | _TYPE_LABELS


def category_from_tags(tags) -> str:
    """从标签列表提取「分类」（首个非系统标签），空/全系统标签返回 ''。

    注意：tags 本身不参与 resolve_folder 路由；调用方须先用本函数把 tags
    折算成 category 字段再传入 item（B1/B9 修复，2026-09-05）。
    """
    for tag in (tags or []):
        # 跳过含 / 的命名空间标签（如 #投资/公司分析）：它们是 Obsidian 层级检索标签，
        # 绝不能当「分类」污染文件夹路由（方案 A，2026-09-13）。
        if tag and tag not in CATEGORY_SKIP_TAGS and "/" not in tag:
            return tag
    return ""


def _subs_path() -> str:
    return os.path.join(BASE_DIR, "monitors", "subscriptions.json")


def _overrides_path() -> str:
    return os.path.join(BASE_DIR, "monitors", "archive_overrides.json")


def _norm_root(root: str) -> str:
    return (root or "").strip().strip("/\\")


# 主题根不得占用系统根（否则会把【监控】/【我的总结】/【待归类】整棵树重定向掉）
_RESERVED_ROOTS = {MONITOR_ROOT, MYNOTES_ROOT, INBOX}


def _load_overrides_raw() -> dict:
    try:
        with open(_overrides_path(), encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    if not isinstance(data.get("themes"), dict):
        data["themes"] = {}
    if not isinstance(data.get("authors"), dict):
        data["authors"] = {}
    return data


def _save_overrides_raw(data: dict) -> None:
    path = _overrides_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def load_archive_overrides() -> dict:
    """作者 → 主题归档根（vault 内相对路径），配置见 monitors/archive_overrides.json。

    用途：把同一主题、跨平台/跨来源的账号收进同一个主题根（如「销售/」），
    不再按【监控】/<平台>/<账号> 或【我的总结】/作者/<名> 分裂。
    支持两种写法（可并存）：
      "themes":  {"销售": ["账号A", "账号B"]}   # 主题 → 账号清单（推荐，按主题登记）
      "authors": {"账号C": "销售"}             # 单作者直配（首版写法，继续兼容）
    同名冲突时 authors 优先；系统根（【监控】/【我的总结】/【待归类】）不作主题根。
    配置缺失或非法时返回 {}，退回原有路由，不阻断落盘。
    """
    data = _load_overrides_raw()
    out: dict = {}
    for theme, authors in (data.get("themes") or {}).items():
        root = _norm_root(theme)
        if not root or root in _RESERVED_ROOTS:
            continue
        if isinstance(authors, str):
            authors = [authors]
        for name in (authors or []):
            name = (name or "").strip() if isinstance(name, str) else ""
            if name:
                out[name] = root
    for name, root in (data.get("authors") or {}).items():
        name = (name or "").strip()
        root = _norm_root(root)
        if name and root and root not in _RESERVED_ROOTS:
            out[name] = root
    return out


def list_archive_themes() -> dict:
    """返回 主题根 → [账号, ...]（含两处写法，已做基本清洗，不去重账号）。"""
    data = _load_overrides_raw()
    out: dict = {}
    for theme, authors in (data.get("themes") or {}).items():
        root = _norm_root(theme)
        if not root or root in _RESERVED_ROOTS:
            continue
        if isinstance(authors, str):
            authors = [authors]
        out[root] = [(a or "").strip() for a in (authors or []) if isinstance(a, str) and (a or "").strip()]
    for name, root in (data.get("authors") or {}).items():
        name = (name or "").strip()
        root = _norm_root(root)
        if name and root and root not in _RESERVED_ROOTS:
            out.setdefault(root, [])
            if name not in out[root]:
                out[root].append(name)
    return out


class ArchiveThemeError(ValueError):
    """主题登记配置错误（空主题 / 系统根 / 归属冲突）。"""


def register_archive_author(author: str, theme: str, move: bool = False) -> str:
    """把作者登记到主题根，返回动作 added / already / moved。

    同一作者已在其他主题且 move=False 时抛 ArchiveThemeError，不静默改归属。
    """
    author = (author or "").strip()
    theme = _norm_root(theme)
    if not author:
        raise ArchiveThemeError("作者名为空")
    if not theme:
        raise ArchiveThemeError("主题根为空")
    if theme in _RESERVED_ROOTS:
        raise ArchiveThemeError(f"禁止用系统根作主题根: {theme}")
    existing = load_archive_overrides()
    if existing.get(author) == theme:
        return "already"
    if author in existing and not move:
        raise ArchiveThemeError(
            f"作者 {author} 已在主题 {existing[author]}；改归属需显式 move")
    data = _load_overrides_raw()
    for lst in (data.get("themes") or {}).values():
        if isinstance(lst, list) and author in lst:
            lst.remove(author)
    (data.get("authors") or {}).pop(author, None)
    lst = data.setdefault("themes", {}).setdefault(theme, [])
    if author not in lst:
        lst.append(author)
    _save_overrides_raw(data)
    return "moved" if author in existing else "added"


def unregister_archive_author(author: str) -> bool:
    """移除作者的主题登记（两处写法都清）。返回是否真的删掉了。"""
    author = (author or "").strip()
    if not author:
        return False
    data = _load_overrides_raw()
    removed = False
    for lst in (data.get("themes") or {}).values():
        if isinstance(lst, list) and author in lst:
            lst.remove(author)
            removed = True
    if (data.get("authors") or {}).pop(author, None) is not None:
        removed = True
    if removed:
        _save_overrides_raw(data)
    return removed


def _match_archive_override(author: str):
    """命中主题根覆盖时返回 (规范作者名, 根目录)；未命中返回 None。

    匹配口径与 _match_account 一致：全名 → 空格/下划线归一化 → 包含匹配。
    """
    if not author:
        return None
    overrides = load_archive_overrides()
    if not overrides:
        return None
    if author in overrides:
        return author, overrides[author]
    na = _norm_name(author)
    for name, root in overrides.items():
        if _norm_name(name) == na or name in author:
            return name, root
    return None


def _state_path() -> str:
    return os.path.join(BASE_DIR, "monitors", "state.json")


def load_account_registry() -> dict:
    """从 subscriptions.json 派生 作者→{platform, category, aliases, monitored}。

    账号名 = 注册表主键（用户明确要「以 UP主/公众号名建子节点」）。
    aliases 用于公众号作者字段漂移（如「中金点睛」文章常标「中金研究/中金公司」）。
    """
    reg: dict = {}
    try:
        with open(_subs_path(), encoding="utf-8") as f:
            subs = json.load(f)
    except Exception:
        subs = {}
    for w in subs.get("wechat", []) or []:
        n = (w.get("name") or "").strip()
        if n:
            reg[n] = {"platform": "wechat", "category": w.get("category", "") or "",
                      "aliases": w.get("aliases", []) or [], "monitored": True}
    for b in subs.get("bilibili", []) or []:
        n = (b.get("name") or "").strip()
        if n:
            reg[n] = {"platform": "bilibili", "category": b.get("category", "") or "",
                      "aliases": b.get("aliases", []) or [], "monitored": True}
    # scys：作者固定为「生财有术」，平台维度单列（非公众号、非 B站）
    if subs.get("scys"):
        reg[_SCYS_AUTHOR] = {"platform": "scys", "category": "副业增长",
                             "aliases": [], "monitored": True}
    return reg


def load_series_patterns() -> dict:
    """从 subscriptions.json 派生 账号名 → series_patterns 列表。

    series_patterns: [{pattern: str（标题子串，命中即归入该系列）,
                       series: str（系列容器名）}, ...]
    仅 wechat / bilibili 段支持。用户 2026-08-25 决策：手动在 subscriptions.json
    给某账号加 series_patterns 即「自动把命中标题的内容归到该系列课」，
    未配置的账号一律走【日更】。
    """
    out: dict = {}
    try:
        with open(_subs_path(), encoding="utf-8") as f:
            subs = json.load(f)
    except Exception:
        return out
    for sec in ("wechat", "bilibili"):
        for w in subs.get(sec, []) or []:
            n = (w.get("name") or "").strip()
            pats = w.get("series_patterns") or []
            if n and pats:
                out[n] = pats
    return out


def load_series_exclude() -> dict:
    """从 subscriptions.json 派生 账号名 → series_exclude 列表。

    series_exclude: [str, ...] —— B站 ugc_season 系列名黑名单：监控总结管线
    （videos.main.summarize_series_episode）命中即整体跳过，不总结、不入队、
    不落盘。用于用户点名去掉的系列课（2026-09-19：价投小猪仔的小猪仔与生活 /
    动画片：小猪仔学投资）。配置名与 B站季名互为子串即命中（B站季名可能带
    「合集·」前缀等装饰）。
    """
    out: dict = {}
    try:
        with open(_subs_path(), encoding="utf-8") as f:
            subs = json.load(f)
    except Exception:
        return out
    for sec in ("wechat", "bilibili"):
        for w in subs.get(sec, []) or []:
            n = (w.get("name") or "").strip()
            exc = w.get("series_exclude") or []
            if n and exc:
                out[n] = exc
    return out


def series_title_excluded(season_title: str, exclude: list) -> bool:
    """判断 B站季名是否命中排除名单（互为子串即命中，空白项忽略）。"""
    if not season_title or not exclude:
        return False
    return any(x and (x in season_title or season_title in x) for x in exclude)


def match_series(account: str, title: str, body: str = "") -> str:
    """按账号的 series_patterns 匹配标题/正文，返回系列名或 ''。

    account 可为展示名 / 别名 / 规范名（内部先经 _match_account 归一化）；
    title 为内容标题，body 为正文（可选，用于标题未标注系列但正文可识别的情形，
    如 哥飞 SEO 文章标题泛化、正文讲 SEO/外链）。命中第一个 pattern 即返回其 series。
    确定性、零花费、可续跑。默认只看 title（用户指定「标题模式」）；传入 body 时追加
    正文匹配，用于存量内容补归档（见 scripts/promote_existing.py --body）。
    """
    if not account:
        return ""
    reg = load_account_registry()
    acct = _match_account(reg, account) or account
    pats = load_series_patterns().get(acct) or load_series_patterns().get(account) or []
    hay = f"{title or ''}\n{body or ''}"
    for p in pats:
        pat = (p.get("pattern") or "").strip()
        if pat and pat in hay:
            return (p.get("series") or "").strip()
    return ""


def _norm_name(s: str) -> str:
    """账号名归一化：去空格/下划线 + 小写，用于跨「展示名 vs 规范名」的模糊对齐。

    例：bilibili 展示名「Mark Huang」(带空格) vs 订阅规范名「Mark__Huang」(带下划线)
    归一后都为「markhuang」，避免活路径上系列匹配/路由落错节点。
    """
    return re.sub(r"[\s_]+", "", (s or "")).lower()


def _match_account(reg: dict, author: str):
    """账号命中（含别名 / 包含匹配 / 空格下划线归一化）。返回**规范账号名**或 None。

    关键：调用方必须用返回的规范名拼路径，不能用原始 author——否则别名命中后
    会落成「中金研究」而非规范「中金点睛」（2026-08-23 干跑发现的根因）。
    """
    if not author:
        return None
    if author in reg:
        return author
    na = _norm_name(author)
    if na:
        for name, info in reg.items():
            if _norm_name(name) == na:
                return name
            if author in (info.get("aliases") or []):
                return name
    # 宽松包含：作者字段可能是「中金点睛：XXX」这类带前缀
    for name, info in reg.items():
        if name and name in (author or ""):
            return name
    return None


def _infer_platform(item: dict) -> str:
    url = item.get("url", "") or ""
    route = item.get("route", "") or ""
    source = item.get("source", "") or ""
    if "scys.com" in url or source == "monitor_scys" or item.get("scys_domain"):
        return "scys"
    if "mp.weixin" in url or route in ("article", "cv") or source == "monitor_wechat":
        return "wechat"
    if "bilibili" in url or route in ("video", "dynamic") or "bilibili" in source:
        return "bilibili"
    return ""


def load_node_registry(state: dict) -> dict:
    return (state or {}).get("node_registry", {}) or {}


def remember_node(state: dict, author: str, path: str) -> None:
    """持久化 作者→节点路径（防「先手贴后订阅」分裂）。state 为 monitors/state.json 字典。"""
    if not state or not author:
        return
    nr = load_node_registry(state)
    if nr.get(author) != path:
        nr[author] = path
        state["node_registry"] = nr
        try:
            with open(_state_path(), "w", encoding="utf-8") as f:
                json.dump(state, f, ensure_ascii=False, indent=2)
        except Exception:
            pass


def resolve_folder(item: dict, state: dict = None) -> str:
    """返回归档路径（纯计算，零 IO/落盘）。

    输入 item 字段：author/mp_name/sub_name、url、source、route、category、series、
    scys_domain/project/domain。
    """
    author = (item.get("author") or item.get("mp_name") or item.get("sub_name") or "").strip()

    # 0) 主题根覆盖（2026-11-30）：显式登记的作者一律收进主题根（如 销售/），
    #    跨平台（B站 / 播客 / 手贴）也不再分裂到【监控】/【我的总结】。
    override = _match_archive_override(author)
    if override:
        name, root = override
        series = item.get("series") or match_series(author, item.get("title", ""))
        return f"{root}/{name}/{series}" if series else f"{root}/{name}"

    # 1) scys 特例：作者固定生财有术，按领域分子节点
    if item.get("scys_domain") or "scys.com" in (item.get("url", "") or ""):
        domain = item.get("scys_domain") or item.get("project") or item.get("domain") or "未分类"
        return f"{MONITOR_ROOT}/生财有术/{domain}"

    # 2) 系列课：标题命中账号 series_patterns 或显式传 series 都走这里。
    #    - 归属监控账号 → 【监控】/<平台>/<账号>/<系列>
    #    - 归属非监控作者（订阅名单外的作者字段）→ 【我的总结】/作者/<作者>/<系列>
    #    - 无作者归属的独立系列 → 【我的总结】/系列课/<系列>（手贴独立系列，归我的总结；飞书内该节点由用户自行迁移整理）
    #    系列排序：自带「第N集」序号的按序号排（见 shared/feishu_overview），
    #    无序号（如直播回放/SEO教程）按发布时间排。
    series = item.get("series") or match_series(author, item.get("title", ""))
    if series:
        acct_name = _match_account(load_account_registry(), author)
        if acct_name:
            acct = load_account_registry().get(acct_name, {})
            if acct.get("monitored"):
                pf = _PLATFORM_FOLDER.get(acct["platform"], acct["platform"])
                return f"{MONITOR_ROOT}/{pf}/{acct_name}/{series}"
            return f"{MYNOTES_ROOT}/作者/{acct_name}/{series}"
        if author:
            return f"{MYNOTES_ROOT}/作者/{author}/{series}"
        return f"{MYNOTES_ROOT}/系列课/{series}"

    # 3) 节点注册表复用（优先：已存在节点一律复用，防分裂）
    nr = load_node_registry(state)
    if author and author in nr:
        return nr[author]

    # 4) 监控账号命中（含别名）→ 【监控】/<平台>/<规范账号名>/【日更】
    #    非系列课（单视频/动态/公众号文章）统一落【日更】，由该节点下的总览文档排序。
    acct_name = _match_account(load_account_registry(), author)
    if acct_name:
        acct = load_account_registry().get(acct_name, {})
        pf = _PLATFORM_FOLDER.get(acct.get("platform", ""), acct.get("platform", ""))
        return f"{MONITOR_ROOT}/{pf}/{acct_name}/{DAILY}"

    # 5) 手贴：识别出非监控作者 → 【我的笔记】/作者/<名>
    if author and author not in ("未知", "", "匿名"):
        return f"{MYNOTES_ROOT}/作者/{author}"

    # 6) 手贴散文（有分类）→ 【我的总结】/<分类>
    cat = (item.get("category") or "").strip()
    if cat:
        return f"{MYNOTES_ROOT}/{cat}"

    # 7) 兜底收件箱
    return INBOX


def extract_author(url: str) -> str:
    """从 URL 尽力提取作者（手贴路径 L7 修复）。失败返回 ''（不阻断，落兜底）。

    - B站视频：view API 取 owner.name（游客态通常可用）
    - 其他：抓首页正则 <meta name=author> / 作者：XXX
    """
    if not url:
        return ""
    try:
        if "bilibili" in url:
            m = re.search(r"BV\w+", url)
            if m:
                import urllib.request
                api = "https://api.bilibili.com/x/web-interface/view?bvid=" + m.group(0)
                req = urllib.request.Request(api, headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=10) as r:
                    d = json.loads(r.read().decode())
                return (d.get("data", {}) or {}).get("owner", {}).get("name", "") or ""
        from articles.fetch import fetch_web_content
        txt = fetch_web_content(url)
        if isinstance(txt, tuple):
            txt = txt[1]
        if txt:
            m = re.search(r'<meta\s+name=["\']author["\']\s+content=["\']([^"\']+)', txt, re.I)
            if m:
                return m.group(1).strip()
            m = re.search(r'作者[：:]\s*([^\n]{1,30})', txt)
            if m:
                return m.group(1).strip()
    except Exception:
        return ""
    return ""
