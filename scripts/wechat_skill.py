#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""scripts/wechat_skill.py — 微信能力的项目统一入口（薄壳）。

底层是用户级跨项目技能，本项目只消费 CLI/JSON，不重复实现登录、searchbiz 或页面解析：
  - ``wechat-content``：搜一搜 web（weread broker）/ 客户端通道 / mp 正文
  - ``selfmedia-backend``：公众号后台登录态 / searchbiz / appmsgpublish / 数据

命令：
    python scripts/wechat_skill.py check                 # 自检技能安装位置，不联网
    python scripts/wechat_skill.py state                 # 公众号后台登录态（只读）
    python scripts/wechat_skill.py login --wait 600      # 公众号后台扫码登录（交互）
    python scripts/wechat_skill.py resolve --name 哥飞    # searchbiz → fakeid → MP_WXS_，写缓存
    python scripts/wechat_skill.py search --query 增额寿 --pages 1 --sort latest
    python scripts/wechat_skill.py fetch --url "https://mp.weixin.qq.com/s/..."
    python scripts/wechat_skill.py list --name 哥飞 --count 20   # 实验：新号可能 200013

边界：
  - ``search`` / ``fetch`` 走 wechat-content 的 web 通道，可无人值守；搜索 20 次/天、
    正文 10 篇/天是技能本地护栏，``--force`` 才显式超。正文是公开页面，不占 weread 配额。
  - ``resolve`` / ``list`` / ``state`` / ``login`` 走 selfmedia-backend，需要公众号后台登录态；
    ``list``（appmsgpublish）对新号仍可能 ``200013 freq control``，失败即停手，不自动重试。
  - 客户端通道（搜一搜/账号主页/留言/复制链接）必须 Windows 前台微信窗口，属于人工交互，
    不在本入口封装；按 ``wechat-content`` 技能命令直接使用。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from shared import wechat_skills as wx  # noqa: E402


def _out(text: str = "") -> None:
    print(text, flush=True)


def _err(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


def cmd_check(args) -> int:
    info = wx.check()
    if args.json:
        _out(json.dumps(info, ensure_ascii=False, indent=2))
    else:
        _out("微信技能自检")
        _out("-" * 56)
        for key, label in (("wechat_content", "wechat-content"),
                           ("selfmedia_backend", "selfmedia-backend")):
            block = info[key] or {}
            _out(f"{'OK  ' if block.get('ok') else 'MISS'}  {label}: {block.get('dir') or block.get('error')}")
        _out(f"解释器: {info['python']}")
        _out(f"bookId 缓存: {info['bookid_cache']}")
        _out("结论：" + ("依赖齐备" if info.get("ok") else "有缺失，见上"))
    return 0 if info.get("ok") else 3


def cmd_state(args) -> int:
    state = wx.backend_state()
    if args.json:
        _out(json.dumps(state, ensure_ascii=False, indent=2))
    else:
        _out(
            f"logged_in={state.get('logged_in')} token_len={state.get('token_len')} "
            f"is_wxamp={state.get('is_wxamp')} url={state.get('url')}"
        )
    return 0 if state.get("logged_in") else 1


def cmd_login(args) -> int:
    proc = wx.backend_login(args.wait)
    if proc.stdout:
        _out(proc.stdout.rstrip())
    if proc.stderr:
        _err(proc.stderr.rstrip())
    return proc.returncode


def cmd_resolve(args) -> int:
    record = wx.resolve_book_id(args.name, refresh=args.refresh)
    if args.json:
        _out(json.dumps(record, ensure_ascii=False, indent=2))
    else:
        _out(
            f"book_id={record['book_id']} fakeid={record['fakeid']} "
            f"nickname={record.get('nickname')!r} source={record['source']}"
        )
        _out(f"cache={wx.bookid_cache_path() if record['source'] == 'online' else 'hit'}")
        if record.get("ambiguous"):
            _err("[warn] 没有精确同名且命中多个候选；本次未写缓存，请核对 --json 的 matches")
    return 0


def cmd_search(args) -> int:
    payload = wx.search_articles(
        args.query, pages=args.pages, sort=args.sort, since=args.since, force=args.force
    )
    if args.json:
        _out(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        items = payload.get("items") or []
        _out(f"query={payload.get('query')!r} ret={payload.get('ret')} count={len(items)}")
        for index, item in enumerate(items[:10], 1):
            _out(
                f"{index:>2}. [{item.get('account')}] {item.get('title')} | "
                f"{item.get('publish_text') or item.get('publish_time')} | {item.get('url')}"
            )
        if len(items) > 10:
            _out(f"... 其余 {len(items) - 10} 条见 --json")
    return 0


def cmd_fetch(args) -> int:
    results = wx.fetch_articles(
        args.url, limit=args.limit, out_dir=args.out_dir, force=args.force
    )
    if args.json:
        _out(json.dumps(results, ensure_ascii=False, indent=2))
    else:
        for result in results:
            if result.get("ok"):
                _out(f"ok {result.get('chars', 0):>6} chars {result.get('path', '')}")
            else:
                _out(f"fail {result.get('url')} :: {result.get('error')}")
    return 0 if all(result.get("ok") for result in results) else 1


def cmd_list(args) -> int:
    payload = wx.backend_list(
        name=args.name, fakeid=args.fakeid, begin=args.begin,
        count=args.count, gap=args.gap,
    )
    if args.json:
        _out(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        items = payload.get("items") or []
        _out(
            f"ret={payload.get('ret')} err_msg={payload.get('err_msg')!r} "
            f"total_count={payload.get('total_count')} items={len(items)}"
        )
        for index, item in enumerate(items[:5], 1):
            _out(f"{index:>2}. {item.get('title')} | {item.get('link')}")
    if payload.get("freq_control"):
        _err("[list] 200013 freq control：账号侧频控，立即停手；隔天/换老号再试，不自动重试")
        return 2
    return 0 if str(payload.get("ret")) == "0" else 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="wechat_skill.py", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)

    p_check = sub.add_parser("check", help="自检技能安装位置与解释器，不联网")
    p_check.add_argument("--json", action="store_true")
    p_check.set_defaults(func=cmd_check)

    p_state = sub.add_parser("state", help="公众号后台登录态（只读）")
    p_state.add_argument("--json", action="store_true")
    p_state.set_defaults(func=cmd_state)

    p_login = sub.add_parser("login", help="公众号后台扫码登录（交互）")
    p_login.add_argument("--wait", type=int, default=600, help="等待扫码秒数")
    p_login.set_defaults(func=cmd_login)

    p_resolve = sub.add_parser("resolve", help="按名称解析公众号 fakeid / weread bookId")
    p_resolve.add_argument("--name", required=True)
    p_resolve.add_argument("--refresh", action="store_true", help="忽略缓存，强制在线解析")
    p_resolve.add_argument("--json", action="store_true")
    p_resolve.set_defaults(func=cmd_resolve)

    p_search = sub.add_parser("search", help="搜一搜 web：关键词 → 结构化文章列表")
    p_search.add_argument("--query", required=True)
    p_search.add_argument("--pages", type=int, default=1)
    p_search.add_argument("--sort", choices=["default", "latest", "hot"], default="default")
    p_search.add_argument("--since", default="", help="7d / 24h / 2026-11-01")
    p_search.add_argument("--force", action="store_true", help="显式超搜索日预算")
    p_search.add_argument("--json", action="store_true")
    p_search.set_defaults(func=cmd_search)

    p_fetch = sub.add_parser("fetch", help="抓 mp 正文（公开页面，不占 weread 搜索配额）")
    p_fetch.add_argument("--url", action="append", required=True, help="可重复")
    p_fetch.add_argument("--limit", type=int, default=5)
    p_fetch.add_argument("--out-dir", default="")
    p_fetch.add_argument("--force", action="store_true", help="显式超正文日预算")
    p_fetch.add_argument("--json", action="store_true")
    p_fetch.set_defaults(func=cmd_fetch)

    p_list = sub.add_parser("list", help="公众号历史列表一页（实验，200013 即停手）")
    p_list.add_argument("--name", default="")
    p_list.add_argument("--fakeid", default="")
    p_list.add_argument("--begin", type=int, default=0)
    p_list.add_argument("--count", type=int, default=20)
    p_list.add_argument("--gap", type=int, default=10, help="--name 时 search 后到 list 的间隔秒")
    p_list.add_argument("--json", action="store_true")
    p_list.set_defaults(func=cmd_list)
    return parser


def main(argv=None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except wx.WechatSkillMissing as exc:
        _err(f"[error] {exc}")
        return 3
    except (wx.WechatSkillError, ValueError) as exc:
        _err(f"[error] {exc}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
