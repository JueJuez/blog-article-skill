"""shared/cdp_session.py — 项目侧薄子类（实例机制单一真源在 cdp-automation-profile 技能内核）。

历史演进（会话语义，2026-08-26 → 2026-09-11）：
  2026-08-26 公众号与 scys 共用一套 CDP 逻辑，「只开关一次浏览器」。
  2026-09-02 塌缩为唯一路径：关 Chrome → 全量复制真实 profile 到非默认目录
    （CdpAutomationProfile\\Chrome，CDP_PROFILE_DIR 可覆盖）→ 非默认 dir 开调试端口
    启动系统 Chrome（Chrome 151+ 仅非默认 dir 放行）→ connect_over_cdp 接管。
    删除路径1（接管活 Chrome：Chrome 151+ 默认 profile 写端口不监听）与
    路径3（headless 克隆无登录兜底：静默撞登录墙）。
  2026-09-04 禁增量同步（破坏 Secure Preferences，丢扩展/登录态），改全量复制。
  2026-09-10 健康复用：先探测克隆调试 Chrome，健康直接接管（close 只断开不杀）；
    stale 端口文件自愈；不健康按旧端口 + 克隆目录双重清僵尸后重建。
  2026-09-11（PLAN-20260911 S2）瘦身：连接编排 / 进程清理 / 文件锁 / D6 持有者
    注册表等实例机制整体上移技能内核 cdp-automation-profile（跨项目单一真源，
    Python import 与 CLI 同源）。本文件只剩：
      1. 技能内核定位与加载（_resolve_skill_dir / _import_skill_module）；
      2. SharedCdpSession 薄子类：只保留本项目业务方法（微信/scys 抓取），
         实例机制全部继承内核 CdpSession；
      3. re-export 内核公开名（CdpSession/EnsureResult/ensure_endpoint/probe_endpoint），
         消费方继续 `from shared.cdp_session import SharedCdpSession`，零改动。

技能目录解析优先级（2026-09-12 架构修正：项目 .env 不再参与，技能自包含）：
  $CDP_SKILL_DIR → dirname($CDP_SKILL_PY，平台安装技能时注入) → 常见平台 skills 目录约定。
  技能自身的运行参数由内核在导入时从其「自身目录内的 .env」加载，项目完全不感知技能位置与参数。

用法：
  A. 单次取标题（公众号）：
        with SharedCdpSession() as s:
            t = s.get_title("https://mp.weixin.qq.com/s/xxx")
  B. 批量 / 复杂交互（scys）：
        with SharedCdpSession() as s:
            page = s.new_page()
            page.goto(url); ...  # scys 自己的 collect_list / fetch_article 逻辑
            html = s.get_html(url)
"""
from __future__ import annotations

import importlib.util
import os
import random
import sys
from pathlib import Path

# wechat_batch 懒导入 scripts/ 下的 login_cdp_fetch / profile_clone_fetch，需保留路径注入。
_SCRIPTS_DIR = str(Path(__file__).resolve().parent.parent / "scripts")
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

_KERNEL_MODULE_NAME = "cdp_automation_profile_kernel"


# 注：项目 .env 不再参与技能路径解析（2026-09-12 架构修正 · 彻底解耦）。
# 技能路径仅由 ①平台注入 CDP_SKILL_PY 或 ②内核自登记文件定位；消费项目不扫描
# 任何平台目录（.workbuddy/.trae-cn 等）。技能运行参数由内核从自身目录 .env 加载。


def _resolve_skill_dir() -> str:
    """定位技能内核目录（cdp_session.py / ensure_cdp_profile.py 所在目录）。

    解析优先级（技能自包含，消费项目不扫描任何平台目录）：
      1) 环境变量 CDP_SKILL_DIR
      2) dirname(环境变量 CDP_SKILL_PY)   ← 平台安装技能时注入（brain 跨平台契约，首选）
      3) 内核自登记文件 %LOCALAPPDATA%\\.cdp_automation_profile\\skill_dir.txt
         （各平台副本在运行 ensure_cdp_profile.py 时写入自身目录，平台未注入时兜底）
    技能自身的运行参数由内核在导入时从其「自身目录内的 .env」加载，与消费项目无关。
    """
    candidates = [
        os.environ.get("CDP_SKILL_DIR"),
        os.path.dirname(os.environ["CDP_SKILL_PY"]) if os.environ.get("CDP_SKILL_PY") else None,
    ]
    # 内核自登记位置（平台无关，由 ensure_cdp_profile.py 在运行时写入；
    # 消费项目不扫描任何平台目录，彻底解耦）。
    reg = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))) \
        / ".cdp_automation_profile" / "skill_dir.txt"
    if reg.is_file():
        candidates.append(reg.read_text(encoding="utf-8").strip())
    for cand in candidates:
        if cand and os.path.isfile(os.path.join(cand, "cdp_session.py")):
            return cand
    raise RuntimeError(
        "找不到 cdp-automation-profile 技能内核（目录下需有 cdp_session.py）。\n"
        "彻底解耦模式：消费项目不再扫描平台目录。请二选一：\n"
        "  1) 平台在加载技能时注入 CDP_SKILL_PY（指向本平台技能副本的 cdp_session.py）；或\n"
        "  2) 先运行一次该技能内核的 ensure_cdp_profile.py（任意子命令），完成自登记。\n"
        "三份副本位于 .workbuddy / .trae-cn / brain 的 skills/cdp-automation-profile 下。"
    )


def _import_skill_module():
    """以稳定 sys.modules 名加载技能内核 cdp_session.py（单例缓存，防双重加载破坏 patch）。"""
    mod = sys.modules.get(_KERNEL_MODULE_NAME)
    if mod is not None:
        return mod
    kernel_py = Path(_resolve_skill_dir()) / "cdp_session.py"
    spec = importlib.util.spec_from_file_location(_KERNEL_MODULE_NAME, kernel_py)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法为技能内核创建 import spec：{kernel_py}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[_KERNEL_MODULE_NAME] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop(_KERNEL_MODULE_NAME, None)
        raise
    return module


_skill = _import_skill_module()


def page_html(page) -> str:
    """取渲染后 DOM 快照（**只给图片台账用**，不落盘、不参与正文抽取）。

    CDP 通道此前只抽 `innerText` → 图片一律记 `unknown_no_html`（连「有没有图」都不知道，
    比「有图未读」更糟）。在同一次页面读取里补这一下即可数图；取不到返回空串 →
    台账仍记 `unknown_no_html`，**不冒充「无图」**。
    """
    try:
        return page.content() or ""
    except Exception:
        return ""


def extract_body(page) -> str:
    """从已渲染页面抽取正文（唯一实现，2026-09-18 收敛）。

    此前本项目有 3 份逐字相同的实现：`articles/fetch.py:_extract_body_scys`、
    `scripts/scys_batch_fetch.py:ScysBatchFetcher._extract_body`、本类的 `_extract_body`。
    抽取规则必须单一：只改一处却漏了另外两处，会导致同一页面在不同入口抽出的正文不一样。

    策略：按选择器优先级取最长的 inner_text；全落空则退回 `document.body.innerText`。
    """
    body = ""
    for sel in [".article-content", ".article-detail", "#articleContent",
                ".topic-content", ".post-content", ".markdown-body",
                "article", "main", "body"]:
        try:
            el = page.query_selector(sel)
            if el:
                t = el.inner_text().strip()
                if len(t) > len(body):
                    body = t
        except Exception:
            continue
    if not body:
        try:
            body = page.evaluate("() => document.body.innerText")
        except Exception:
            body = ""
    return body or ""


class SharedCdpSession(_skill.CdpSession):
    """项目业务层薄子类：实例机制（健康复用/自愈/锁/D6 关灯）继承内核，此处只放抓取方法。"""

    def keepalive(self) -> None:
        """daemon 模式下通知 daemon 刷新 last_access（保活，不杀 Chrome）；非 daemon 静默 no-op。

        背景：daemon reaper 按 CDP_IDLE_TIMEOUT（默认 300s）回收「没人用」的 Chrome，
        而 last_access 只在 ACQUIRE/RELEASE 刷新。长任务（scys 批量抓取）篇间 15~40s、
        批间 3~8 分钟的静默会被误判空闲杀掉 Chrome（2026-10-24 scys 四领域整段跳过根因）。
        复用内核 RELEASE 语义：只刷新 last_access，与 close() 的通知同一协议。
        """
        if getattr(self, "_use_daemon", False) and getattr(self, "_clone_dir", None):
            _skill._daemon_release(self._clone_dir)

    def get_title(self, url: str, wait_min: int = 6000, wait_max: int = 14000) -> str:
        """每篇等待 wait_min~wait_max 毫秒的随机区间（默认 6~14s），
        打破机械节拍，比固定 8s 更不易被识别为脚本，且仍属人的阅读节奏。"""
        from shared.fetch_title import _clean
        self._page.goto(url, wait_until="domcontentloaded", timeout=30_000)
        self._page.wait_for_timeout(random.uniform(wait_min, wait_max))
        return _clean(self._page.title())

    def get_html(self, url: str, wait: int = 8000) -> str:
        page = self.new_page()
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=30_000)
            page.wait_for_timeout(wait)
            return page.content()
        finally:
            page.close()

    _WECHAT_LOGIN_MARKERS = ["立即登录", "登录后查看", "请登录", "扫码登录",
                             "您还未登录", "成为会员", "开通会员", "订阅后"]

    def _extract_body(self, page) -> str:
        """从已渲染页面抽取正文。唯一实现在模块级 `extract_body()`（2026-09-18 收敛）。"""
        return extract_body(page)

    def fetch_wechat(self, url: str, wait_ms: int = 8000):
        """单篇微信正文 → (title, body, 0) 或 None（撞墙/过短/失败）。

        复用本会话已建立的 context（live 或 profile_clone），不另起浏览器。
        成功时顺手记录账号身份（2026-12-12，见 articles.fetch.get_mp_identity）：
        撞墙篇直连那次拿到的是墙页、取不到号名，错号终检全靠这里补记。
        """
        page = self.new_page()
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=30_000)
            page.wait_for_timeout(wait_ms)
            title = page.title()
            body = self._extract_body(page)
            if any(m in body for m in self._WECHAT_LOGIN_MARKERS):
                return None
            if len(body.strip()) < 100:
                return None
            # 页面还开着，只有这里拿得到 HTML；观测零件，失败一律吞掉，不影响抓取结果。
            try:
                from articles.fetch import _record_mp_identity
                _record_mp_identity(url, page_html(page))
            except Exception:
                pass
            return (title, body, 0)
        except Exception:
            return None
        finally:
            page.close()

    def wechat_batch(self, urls: list, wait_ms: int = 8000) -> dict:
        """一次会话批量抓多篇微信文：复用本会话 context，避免重开/重 kill 浏览器。

        scys / 公众号 / 重试 三类抓取共用同一个 SharedCdpSession 时，
        微信撞墙篇收集后统一调本方法，与 scys 同一次会话破墙，Chrome 最多杀一次。

        Returns:
            {url: (title, body, 0) 抓取成功 | None 撞墙/失败/过短}
        """
        from login_cdp_fetch import write_output
        from profile_clone_fetch import slugify
        out_base = Path(__file__).resolve().parent.parent / "notes" / "_scraped" / "wechat_cdp_batch"
        out_base.mkdir(parents=True, exist_ok=True)
        results: dict = {u: None for u in urls}
        print(f"[session] 复用同一 CDP 会话批量抓 {len(urls)} 篇微信文（不重开浏览器）")
        for url in urls:
            try:
                r = self.fetch_wechat(url, wait_ms=wait_ms)
            except Exception as e:
                print(f"[session] {url} 失败: {e}")
                r = None
            if r:
                out = out_base / f"{slugify(url)}.md"
                write_output(out, url, r[0], r[1])
                results[url] = r
            else:
                results[url] = None
        return results


# 内核公开名 re-export：消费方与测试统一走 shared.cdp_session 命名空间，不直接 import 技能。
CdpSession = _skill.CdpSession
EnsureResult = _skill.EnsureResult
ensure_endpoint = _skill.ensure_endpoint
probe_endpoint = _skill.probe_endpoint


_ENSURE_MODULE_NAME = "cdp_automation_profile_ensure"


def _import_ensure_module(skill_dir: str):
    """动态加载 ensure_cdp_profile.py（与 _import_skill_module 同源机制，单例缓存）。

    返回已加载模块或 None（找不到/加载失败）。不直接 import 技能、不污染 sys.path。
    """
    mod = sys.modules.get(_ENSURE_MODULE_NAME)
    if mod is not None:
        return mod
    ensure_py = Path(skill_dir) / "ensure_cdp_profile.py"
    if not ensure_py.is_file():
        print(f"   ℹ️ 强制重克隆：找不到 {ensure_py}")
        return None
    try:
        spec = importlib.util.spec_from_file_location(_ENSURE_MODULE_NAME, str(ensure_py))
        if spec is None or spec.loader is None:
            return None
        module = importlib.util.module_from_spec(spec)
        sys.modules[_ENSURE_MODULE_NAME] = module
        spec.loader.exec_module(module)
        return module
    except Exception as e:
        print(f"   ℹ️ 强制重克隆：加载 ensure_cdp_profile 失败：{type(e).__name__}: {e}")
        sys.modules.pop(_ENSURE_MODULE_NAME, None)
        return None


def force_refresh_clone() -> bool:
    """强制全量重克隆默认 profile（关 Chrome + robocopy 覆盖克隆目录）。

    用于 B站 cookie 轮换发现克隆会话已死（CDP 提取拿不到有效 cookie）时，
    立即从默认 profile 取活会话、救回 cookie 源。用户 2026-09-24 拍板：
    克隆死就立即触发，不加任何守卫（自动监控轮次亦然）。

    返回是否成功触发重克隆。失败（技能定位不到/重克隆异常）返回 False，
    让调用方按原 failed 路径处理，绝不抛异常阻断主流程。
    """
    try:
        skill_dir = _resolve_skill_dir()
    except Exception as e:
        print(f"   ℹ️ 强制重克隆：定位技能失败：{type(e).__name__}: {e}")
        return False
    ensure_mod = _import_ensure_module(skill_dir)
    if ensure_mod is None:
        return False
    try:
        clone_dir = Path(ensure_mod.DEFAULT_DIR)
        src = Path(ensure_mod.DEFAULT_SRC)
        ensure_mod.ensure_profile(clone_dir, src, force=True)
        return True
    except Exception as e:
        print(f"   ℹ️ 强制重克隆失败：{type(e).__name__}: {e}")
        return False
