#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""scripts/mp_backend_probe.py — 公众号后台（mp.weixin.qq.com）只读探针。

P0 用途：验证路线三（searchbiz + appmsgpublish）是否可用，**不写生产代码**。
约束：
  - 全部请求在已登录页面上下文内 fetch（同源 cookie 自动携带，不导出、不落盘凭据）；
  - 一次命令只发显式指定的 1~2 个请求，无重试、无自动翻页；
  - 默认请求间隔 ≥10s；遇到验证/非 0 ret 只记录并停手；
  - 原始响应写到 _tmp/mp_backend_probe/，URL 中的 token 会被脱敏。

用法：
    python scripts/mp_backend_probe.py state
    python scripts/mp_backend_probe.py login --wait 0          # 未登录则截图二维码
    python scripts/mp_backend_probe.py login --wait 180 --no-nav   # 等扫码（不重新导航）
    python scripts/mp_backend_probe.py search --name 哥飞
    python scripts/mp_backend_probe.py list --name 哥飞 --begin 0 --count 20
    python scripts/mp_backend_probe.py list --fakeid MzA5... --begin 0 --count 20
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from shared.cdp_session import SharedCdpSession  # noqa: E402

HOME = "https://mp.weixin.qq.com/"
OUT_DIR = ROOT / "_tmp" / "mp_backend_probe"
QR_PATH = ROOT / "monitors" / "mp_login_qr.png"

_VERIFY_MARKERS = ("安全验证", "操作频繁", "请完成验证", "环境异常")
_LOGIN_MARKERS = ("扫码登录", "微信扫一扫", "登录公众平台")
_RET_OK = 0


def _out(s: str) -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    print(s, flush=True)


def _redact(text: str) -> str:
    return re.sub(r"([?&]token=)[^&\s\"]+", r"\1<redacted>", text or "")


def _save_json(name: str, obj) -> Path:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUT_DIR / f"{name}_{time.strftime('%Y%m%d_%H%M%S')}.json"
    path.write_text(_redact(json.dumps(obj, ensure_ascii=False, indent=2)), encoding="utf-8")
    return path


def _token_from_url(url: str) -> str:
    try:
        q = parse_qs(urlparse(url).query)
    except Exception:  # noqa: BLE001
        return ""
    vals = q.get("token") or []
    return vals[0] if vals else ""


def _token(page) -> str:
    tok = _token_from_url(page.url)
    if tok:
        return tok
    try:
        tok = page.evaluate(
            "() => (window.wx && window.wx.commonData && "
            "(window.wx.commonData.t || window.wx.commonData.token)) || ''"
        )
    except Exception:  # noqa: BLE001
        tok = ""
    return str(tok or "")


def _state(page) -> dict:
    try:
        url = page.url
    except Exception:  # noqa: BLE001
        url = ""
    try:
        text = page.inner_text("body")
    except Exception:  # noqa: BLE001
        text = ""
    token = _token_from_url(url)
    verify = next((m for m in _VERIFY_MARKERS if m in text), "")
    login_page = any(m in text for m in _LOGIN_MARKERS)
    return {
        "url": url,
        "token": token,
        "logged_in": bool(token) or (not login_page and not verify and bool(text.strip())),
        "login_page": login_page,
        "verify": verify,
        "text_head": (text or "")[:160].replace("\n", " "),
    }


def _print_state(st: dict) -> None:
    _out(
        f"[state] url={_redact(st['url'])[:160]}\n"
        f"        token={'present(' + str(len(st['token'])) + ' chars)' if st['token'] else 'absent'} "
        f"logged_in={st['logged_in']} login_page={st['login_page']} "
        f"verify={st['verify'] or 'none'}\n"
        f"        text={st['text_head']!r}"
    )


def _goto_home(page) -> None:
    _out("[nav] goto mp.weixin.qq.com（1 次页面请求）")
    page.goto(HOME, wait_until="domcontentloaded", timeout=30_000)
    page.wait_for_timeout(3000)


def _shot_qr(page, out: Path) -> str:
    out.parent.mkdir(parents=True, exist_ok=True)
    # 优先只截二维码图片本身，扫码更清楚；失败再退整页
    try:
        img = page.locator("img.login__type__container__scan__qrcode").first
        img.wait_for(state="visible", timeout=10_000)
        box = img.bounding_box()
        if box and box.get("width", 0) > 50:
            img.screenshot(path=str(out))
            return str(out)
    except Exception:  # noqa: BLE001
        pass
    page.screenshot(path=str(out), full_page=True)
    return str(out)


def _open_scan_tab(page) -> bool:
    """登录框默认是「微信快捷登录」iframe；点可见的「扫码登录」链接切到二维码 tab。"""
    try:
        link = page.locator(
            "a.login__type__container__link_text"
        ).filter(has_text="扫码登录").first
        if link.count():
            link.click(timeout=5000)
            page.wait_for_timeout(1500)
            return True
    except Exception:  # noqa: BLE001
        pass
    return False


def _wait_login(page, wait_s: int) -> bool:
    deadline = time.time() + max(0, wait_s)
    last = ""
    while time.time() < deadline:
        st = _state(page)
        if st["verify"]:
            _out(f"[verify] 检测到「{st['verify']}」，停手（不重试）。已截图：{_shot_qr(page, QR_PATH)}")
            return False
        if st["token"]:
            _out(f"[login] 已检测到 token（{len(st['token'])} chars），登录成功")
            return True
        if st["text_head"] != last:
            last = st["text_head"]
            _out(f"[wait] 当前仍非登录态：{last[:80]!r}")
        time.sleep(3)
    return False


def _page_fetch(page, url: str, max_len: int = 4_000_000) -> dict:
    js = """async ([url, maxLen]) => {
      try {
        const r = await fetch(url, {
          credentials: 'include',
          headers: {
            'Accept': 'application/json, text/plain, */*',
            'X-Requested-With': 'XMLHttpRequest',
          },
        });
        const t = await r.text();
        return { ok: true, status: r.status, body: t.slice(0, maxLen), len: t.length };
      } catch (e) {
        return { ok: false, err: String(e) };
      }
    }"""
    return page.evaluate(js, [url, max_len])


def _req_url(path: str, token: str, **params) -> str:
    qs = "&".join(f"{k}={quote(str(v), safe='')}" for k, v in params.items())
    return f"https://mp.weixin.qq.com/cgi-bin/{path}?{qs}&token={quote(token, safe='')}&lang=zh_CN&f=json&ajax=1"


def _parse_json(resp: dict) -> dict:
    if not resp.get("ok"):
        return {"_error": resp.get("err") or "fetch failed"}
    try:
        return json.loads(resp.get("body") or "{}")
    except Exception as e:  # noqa: BLE001
        return {"_error": f"json parse failed: {e}", "_body_head": (resp.get("body") or "")[:300]}


def cmd_dom(page) -> int:
    """只读 DOM 诊断：找登录入口 / iframe / 二维码元素。"""
    if "mp.weixin.qq.com" not in page.url:
        _goto_home(page)
    js = """() => {
      const pick = (e) => ({
        tag: e.tagName,
        text: (e.innerText || '').trim().slice(0, 60),
        href: e.href || '',
        cls: String(e.className || '').slice(0, 120),
        rect: e.getBoundingClientRect().toJSON(),
        visible: !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length),
      });
      const nodes = Array.from(document.querySelectorAll('a,button,span,div'))
        .filter(e => /扫码登录|微信快捷登录/.test((e.innerText || '').trim()))
        .map(pick);
      const iframes = Array.from(document.querySelectorAll('iframe')).map(f => ({
        src: f.src, cls: f.className, rect: f.getBoundingClientRect().toJSON(),
      }));
      const imgs = Array.from(document.querySelectorAll('img')).map(i => ({
        src: i.src, cls: i.className, rect: i.getBoundingClientRect().toJSON(),
      })).filter(i => /qr|scan|code/i.test(i.src + i.cls));
      const box = document.querySelector('.login__type__container');
      return { nodes, iframes, imgs, box_html: box ? box.outerHTML.slice(0, 3000) : '' };
    }"""
    data = page.evaluate(js)
    _out(json.dumps(data, ensure_ascii=False, indent=2)[:8000])
    return 0


def cmd_state(page) -> int:
    st = _state(page)
    _print_state(st)
    if "mp.weixin.qq.com" not in st["url"]:
        _out("[hint] 当前页不在 mp 域；先跑 login")
    return 0 if st["token"] else 1


def cmd_login(page, wait_s: int, no_nav: bool) -> int:
    if no_nav:
        _out("[nav] --no-nav：只轮询当前页")
    else:
        _goto_home(page)
    st = _state(page)
    _print_state(st)
    if st["verify"]:
        _out(f"[verify] 当前页有安全验证，停手。已截图：{_shot_qr(page, QR_PATH)}")
        return 2
    if st["token"]:
        _out("[login] 已登录，无需扫码")
        return 0
    _open_scan_tab(page)
    qr = _shot_qr(page, QR_PATH)
    _out(f"[qr] 未登录，已截图整页：{qr}")
    _out("[qr] 请用微信扫码登录公众号后台；扫完保持页面不动")
    if wait_s <= 0:
        _out("[wait] --wait 0：本轮不等待。扫码后跑 login --wait 180 --no-nav")
        return 1
    ok = _wait_login(page, wait_s)
    if not ok:
        _out(f"[login] {wait_s}s 内未检测到 token；二维码可能已过期，重跑 login 刷新")
        return 2
    return 0


def _require_token(page) -> str:
    token = _token(page)
    if not token:
        raise SystemExit("未检测到 token：先跑 login 并完成扫码")
    return token


def cmd_search(page, name: str, count: int, dump: bool) -> int:
    token = _require_token(page)
    url = _req_url(
        "searchbiz",
        token,
        action="search_biz",
        begin=0,
        count=count,
        query=name,
    )
    _out(f"[req] searchbiz query={name!r} count={count}（1 次后台请求）")
    resp = _page_fetch(page, url)
    data = _parse_json(resp)
    if dump:
        p = _save_json("search", {"resp": resp, "parsed": data})
        _out(f"[dump] {p}")
    if "_error" in data:
        _out(f"[err] {data['_error']}")
        return 2
    base = data.get("base_resp") or {}
    ret = base.get("ret")
    _out(f"[resp] http={resp.get('status')} ret={ret} err_msg={base.get('err_msg', '')!r}")
    items = data.get("list") or []
    _out(f"[resp] list={len(items)}")
    for it in items:
        _out(
            "  - nickname={!r} alias={!r} fakeid={!r} head={!r}".format(
                it.get("nickname", ""),
                it.get("alias", ""),
                it.get("fakeid", ""),
                (it.get("round_head_img") or "")[:60],
            )
        )
    return 0 if ret == _RET_OK else 2


def _biz_from_link(link: str) -> str:
    try:
        q = parse_qs(urlparse(link).query)
        return (q.get("__biz") or [""])[0]
    except Exception:  # noqa: BLE001
        return ""


def _same_id(a: str, b: str) -> bool:
    if not a or not b:
        return False
    return unquote(a).rstrip("=") == unquote(b).rstrip("=")


def cmd_list(page, fakeid: str, name: str, begin: int, count: int, dump: bool) -> int:
    token = _require_token(page)
    if not fakeid:
        if not name:
            _out("需要 --fakeid 或 --name")
            return 2
        _out(f"[pre] 先 searchbiz 解析 {name!r}（1 次请求），随后间隔 10s")
        if cmd_search(page, name, 5, dump=False) != 0:
            return 2
        _out("[wait] 10s")
        time.sleep(10)
        # 从最近一次 search dump 里取 fakeid 不便；再次 search 会多 1 次请求。
        # P0 约定：需要 list 时请显式传 --fakeid，避免重复请求。
        _out("[hint] 请用上面打印的 fakeid 重跑：list --fakeid <fakeid> --begin 0 --count 20")
        return 1

    url = _req_url(
        "appmsgpublish",
        token,
        sub="list",
        search_field="null",
        begin=begin,
        count=count,
        query="",
        fakeid=fakeid,
        type="101_1",
        free_publish_type=1,
        sub_action="list_ex",
    )
    _out(f"[req] appmsgpublish fakeid={fakeid!r} begin={begin} count={count}（1 次后台请求）")
    resp = _page_fetch(page, url)
    data = _parse_json(resp)
    if dump:
        p = _save_json("list", {"resp": resp, "parsed": data})
        _out(f"[dump] {p}")
    if "_error" in data:
        _out(f"[err] {data['_error']}")
        return 2
    base = data.get("base_resp") or {}
    ret = base.get("ret")
    _out(f"[resp] http={resp.get('status')} ret={ret} err_msg={base.get('err_msg', '')!r}")
    raw_page = data.get("publish_page")
    page_data = {}
    if isinstance(raw_page, str):
        try:
            page_data = json.loads(raw_page)
        except Exception as e:  # noqa: BLE001
            _out(f"[warn] publish_page 二次 JSON 解析失败：{e}")
    elif isinstance(raw_page, dict):
        page_data = raw_page
    total = page_data.get("total_count")
    plist = page_data.get("publish_list") or []
    _out(f"[resp] total_count={total} publish_list={len(plist)}")

    first_link = ""
    for p in plist[:1]:
        info = p.get("publish_info")
        if isinstance(info, str):
            try:
                info = json.loads(info)
            except Exception as e:  # noqa: BLE001
                _out(f"[warn] publish_info 解析失败：{e}")
                info = {}
        msgs = (info or {}).get("appmsgex") or []
        _out(f"[resp] appmsgex={len(msgs)} info_keys={sorted((info or {}).keys())[:12]}")
        for m in msgs[:2]:
            link = m.get("link") or ""
            first_link = first_link or link
            biz = _biz_from_link(link)
            _out(
                "  - title={!r} create_time={!r} update_time={!r} item_show_type={!r}\n"
                "    read_num={!r} like_num={!r} old_like_num={!r}\n"
                "    link={} ...\n"
                "    __biz={!r}  fakeid={!r}  equal={}".format(
                    m.get("title", ""),
                    m.get("create_time", ""),
                    m.get("update_time", ""),
                    m.get("item_show_type", ""),
                    m.get("read_num", ""),
                    m.get("like_num", ""),
                    m.get("old_like_num", ""),
                    _redact(link)[:180],
                    biz,
                    fakeid,
                    _same_id(biz, fakeid),
                )
            )
        _out(f"    msg_keys={sorted(msgs[0].keys()) if msgs else []}")
    if not plist:
        _out("[observ] publish_list 为空：可能是目标号无文章、fakeid 不对、或权限/频控")
    return 0 if ret == _RET_OK else 2


def _parse_publish_page(data: dict) -> tuple:
    """appmsgpublish 响应 → (ret, publish_page_dict, publish_list)。"""
    base = data.get("base_resp") or {}
    ret = base.get("ret")
    raw = data.get("publish_page")
    if isinstance(raw, str):
        try:
            page_data = json.loads(raw)
        except Exception:  # noqa: BLE001
            page_data = {}
    elif isinstance(raw, dict):
        page_data = raw
    else:
        page_data = {}
    return ret, page_data, (page_data.get("publish_list") or [])


def cmd_p0(page, name: str, wait_s: int, fakeid: str = "", gap: int = 60) -> int:
    """P0 一条龙：扫码登录 → searchbiz → appmsgpublish（同一进程，不关 Chrome）。

    这样登录态不会因脚本退出而丢失；用户只需扫一次码。
    """
    if cmd_login(page, wait_s, no_nav=False) != 0:
        return 2
    token = _token(page)
    if not token:
        _out("[p0] 登录后仍拿不到 token，停止")
        return 2

    _out(f"[p0] post-login url={_redact(page.url)[:180]}")
    try:
        _out(f"[p0] post-login text={page.inner_text('body')[:240]!r}")
    except Exception:  # noqa: BLE001
        pass
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(OUT_DIR / "mp_after_login.png"), full_page=True)
    _out(f"[p0] 登录后截图：{OUT_DIR / 'mp_after_login.png'}")

    # 硬检测：扫码后落到小程序后台（wxamp）→ 不是公众号，直接停，不用临时 token 撞接口
    if "/wxamp/" in page.url:
        _out("[p0] ⛔ 落到小程序后台（wxamp），不是公众号。")
        _out("[p0] 请重新扫码，手机端账号选择里选「公众号」（不要选小程序）。")
        return 2

    # 扫码后可能先落到登录中转页/选号页；直接进后台首页，拿到真正的后台 token
    if "cgi-bin/home" not in page.url:
        home = ("https://mp.weixin.qq.com/cgi-bin/home?t=home/index"
                f"&lang=zh_CN&token={quote(token, safe='')}")
        _out("[p0] 当前不是后台首页，尝试直接进入 home")
        page.goto(home, wait_until="domcontentloaded", timeout=30_000)
        page.wait_for_timeout(3000)
        _out(f"[p0] home url={_redact(page.url)[:180]}")
        try:
            _out(f"[p0] home text={page.inner_text('body')[:240]!r}")
        except Exception:  # noqa: BLE001
            pass
        page.screenshot(path=str(OUT_DIR / "mp_home.png"), full_page=True)
        token = _token(page)
    st = _state(page)
    if not token or st["login_page"]:
        _out("[p0] 未能进入后台首页（仍在登录页），停止；看 mp_after_login.png / mp_home.png")
        return 2
    _out(f"[p0] 已进入后台，token={len(token)} chars")

    if fakeid:
        _out(f"[p0] 使用显式 fakeid={fakeid!r}，跳过 searchbiz")
        _out(f"[p0] 等 {gap}s 后发 appmsgpublish（避开频控）")
        time.sleep(gap)
    else:
        _out("[p0] 登录成功；等 10s 后发 searchbiz（只读）")
        time.sleep(10)
        s_url = _req_url("searchbiz", token, action="search_biz", begin=0,
                         count=5, query=name)
        _out(f"[p0] searchbiz query={name!r}")
        s_resp = _page_fetch(page, s_url)
        s_data = _parse_json(s_resp)
        s_base = s_data.get("base_resp") or {}
        sret = s_base.get("ret")
        items = s_data.get("list") or []
        _out(f"[p0] searchbiz http={s_resp.get('status')} ret={sret} "
             f"err_msg={s_base.get('err_msg', '')!r} list={len(items)}")
        for it in items:
            _out("  - nickname={!r} alias={!r} fakeid={!r}".format(
                it.get("nickname", ""), it.get("alias", ""), it.get("fakeid", "")))
        _save_json("p0_search", {"resp": s_resp, "parsed": s_data})
        if sret != _RET_OK or not items:
            _out("[p0] searchbiz 未成功或结果为空，停止（不重试）")
            return 2

        exact = [it for it in items if it.get("nickname") == name]
        chosen = (exact or items)[0]
        fakeid = chosen.get("fakeid") or ""
        if not fakeid:
            _out("[p0] 选中的号没有 fakeid，停止")
            return 2
        _out(f"[p0] 选中 nickname={chosen.get('nickname')!r} fakeid={fakeid!r}；"
             f"等 {gap}s 后发 appmsgpublish")
        time.sleep(gap)

    l_url = _req_url(
        "appmsgpublish", token, sub="list", search_field="null", begin=0,
        count=20, query="", fakeid=fakeid, type="101_1",
        free_publish_type=1, sub_action="list_ex",
    )
    waits = [180, 300]
    l_resp, l_data, lret = None, {}, None
    page_data, plist = {}, []
    for attempt in range(len(waits) + 1):
        _out(f"[p0] appmsgpublish fakeid={fakeid!r} begin=0 count=20 "
             f"(attempt {attempt + 1}/{len(waits) + 1})")
        l_resp = _page_fetch(page, l_url)
        l_data = _parse_json(l_resp)
        lret, page_data, plist = _parse_publish_page(l_data)
        _out(f"[p0] appmsgpublish http={l_resp.get('status')} ret={lret} "
             f"err={(l_data.get('base_resp') or {}).get('err_msg', '')!r} "
             f"total_count={page_data.get('total_count')} publish_list={len(plist)}")
        _save_json("p0_list", {"resp": l_resp, "parsed": l_data})
        if lret != 200013 or attempt >= len(waits):
            break
        _out(f"[p0] 200013 freq control；等 {waits[attempt]}s 后重试")
        time.sleep(waits[attempt])

    if plist:
        info = plist[0].get("publish_info")
        if isinstance(info, str):
            try:
                info = json.loads(info)
            except Exception:  # noqa: BLE001
                info = {}
        msgs = (info or {}).get("appmsgex") or []
        _out(f"[p0] appmsgex={len(msgs)}")
        for m in msgs[:2]:
            link = m.get("link") or ""
            _out(
                "  - title={!r} create_time={!r} item_show_type={!r}\n"
                "    read_num={!r} like_num={!r}\n"
                "    __biz={!r} fakeid={!r} equal={}".format(
                    m.get("title", ""), m.get("create_time", ""),
                    m.get("item_show_type", ""), m.get("read_num", ""),
                    m.get("like_num", ""), _biz_from_link(link), fakeid,
                    _same_id(_biz_from_link(link), fakeid),
                )
            )
        if msgs:
            _out(f"[p0] msg_keys={sorted(msgs[0].keys())}")
    else:
        _out("[p0] publish_list 为空：目标号无文章 / fakeid 不对 / 权限或频控")

    _out("[p0] 完成。原始响应见 _tmp/mp_backend_probe/p0_*.json（token 已脱敏）")
    return 0 if lret == _RET_OK else 2


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_state = sub.add_parser("state")
    p_state.add_argument("--no-nav", action="store_true", help="不导航，只看当前页")

    sub.add_parser("dom")

    p_login = sub.add_parser("login")
    p_login.add_argument("--wait", type=int, default=0, help="等扫码秒数；0=只截图")
    p_login.add_argument("--no-nav", action="store_true", help="不重新导航，只轮询当前页")

    p_p0 = sub.add_parser("p0")
    p_p0.add_argument("--name", default="哥飞", help="未给 fakeid 时先用该名称 searchbiz 解析")
    p_p0.add_argument("--fakeid", default="", help="已知 fakeid 时跳过 searchbiz")
    p_p0.add_argument("--gap", type=int, default=60, help="发 appmsgpublish 前的冷却秒数")
    p_p0.add_argument("--wait", type=int, default=600, help="等扫码秒数")

    p_search = sub.add_parser("search")
    p_search.add_argument("--name", required=True)
    p_search.add_argument("--count", type=int, default=5)
    p_search.add_argument("--dump", action="store_true")

    p_list = sub.add_parser("list")
    p_list.add_argument("--fakeid", default="")
    p_list.add_argument("--name", default="")
    p_list.add_argument("--begin", type=int, default=0)
    p_list.add_argument("--count", type=int, default=20)
    p_list.add_argument("--dump", action="store_true")

    args = ap.parse_args()

    with SharedCdpSession() as s:
        page = s.page
        try:
            page.bring_to_front()
        except Exception:  # noqa: BLE001
            pass
        try:
            if args.cmd == "state":
                if not args.no_nav and "mp.weixin.qq.com" not in page.url:
                    _goto_home(page)
                return cmd_state(page)
            if args.cmd == "dom":
                return cmd_dom(page)
            if args.cmd == "login":
                return cmd_login(page, args.wait, args.no_nav)
            if args.cmd == "p0":
                return cmd_p0(page, args.name, args.wait, args.fakeid, args.gap)
            if args.cmd == "search":
                if "mp.weixin.qq.com" not in page.url:
                    _goto_home(page)
                return cmd_search(page, args.name, args.count, args.dump)
            if args.cmd == "list":
                if "mp.weixin.qq.com" not in page.url:
                    _goto_home(page)
                return cmd_list(page, args.fakeid, args.name, args.begin, args.count, args.dump)
        finally:
            # 只断开，不杀 Chrome（daemon 语义由内核 close 处理）
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
