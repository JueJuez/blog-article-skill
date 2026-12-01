#!/usr/bin/env python
"""archive_themes.py — 主题归档根登记（与「销售/」同级的主题 + 账号清单）。

背景：`shared/routing.resolve_folder` 支持主题根覆盖——登记过的作者一律落
`<主题根>/<作者>[/<系列>]`，不再按【监控】/【我的总结】默认树分裂。
本脚本是该配置（`monitors/archive_overrides.json`）的唯一登记入口。

用法：
  python scripts/archive_themes.py --list                 # 看现有主题与账号
  python scripts/archive_themes.py --add 销售 新销售账号   # 登记（新账号/新主题都走这条）
  python scripts/archive_themes.py --add 投资 某账号 --move  # 已在别的主题时显式改归属
  python scripts/archive_themes.py --remove 某账号
  python scripts/archive_themes.py --check                # 逐账号核对路由结果

注意：主题根是 vault 顶层目录名（与「销售」同级）；系统根【监控】/【我的总结】/【待归类】不可占用。
"""
import argparse
import os
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from shared.routing import (  # noqa: E402
    ArchiveThemeError,
    _overrides_path,
    list_archive_themes,
    load_archive_overrides,
    register_archive_author,
    resolve_folder,
    unregister_archive_author,
)


def cmd_list() -> int:
    themes = list_archive_themes()
    print(f"配置：{_overrides_path()}")
    if not themes:
        print("（未登记任何主题）")
        return 0
    for theme, authors in sorted(themes.items()):
        print(f"\n[{theme}]  {len(authors)} 个账号")
        for a in authors:
            print(f"  - {a}")
    return 0


def cmd_add(theme: str, author: str, move: bool) -> int:
    try:
        action = register_archive_author(author, theme, move=move)
    except ArchiveThemeError as e:
        print(f"❌ {e}")
        return 2
    label = {"added": "已登记", "already": "已在登记表中", "moved": "已改归属"}[action]
    print(f"✅ {label}：{theme}/{author}")
    print(f"   路由预览：{resolve_folder({'author': author, 'url': ''})}")
    return 0


def cmd_remove(author: str) -> int:
    if unregister_archive_author(author):
        print(f"✅ 已移除：{author}")
        return 0
    print(f"（未登记，无需移除）：{author}")
    return 0


def cmd_check() -> int:
    overrides = load_archive_overrides()
    if not overrides:
        print("（未登记任何主题）")
        return 0
    bad = 0
    for author, theme in sorted(overrides.items(), key=lambda kv: (kv[1], kv[0])):
        got = resolve_folder({"author": author, "url": ""})
        expect = f"{theme}/{author}"
        ok = got == expect
        bad += 0 if ok else 1
        print(f"{'OK ' if ok else 'FAIL'}  {author} -> {got}（期望 {expect}）")
    return 1 if bad else 0


def main() -> int:
    ap = argparse.ArgumentParser(description="主题归档根登记（销售/ 等同级主题）")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--list", action="store_true", help="列出主题与账号（默认）")
    g.add_argument("--check", action="store_true", help="核对每个账号的路由结果")
    g.add_argument("--remove", metavar="AUTHOR", help="移除作者登记")
    g.add_argument("--add", nargs=2, metavar=("THEME", "AUTHOR"), help="登记作者到主题根")
    ap.add_argument("--move", action="store_true", help="配合 --add：作者已属其他主题时强制改归属")
    args = ap.parse_args()

    if args.add:
        return cmd_add(args.add[0], args.add[1], args.move)
    if args.remove:
        return cmd_remove(args.remove)
    if args.check:
        return cmd_check()
    return cmd_list()


if __name__ == "__main__":
    sys.exit(main())
