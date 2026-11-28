"""《不太保险》播客 Phase A 全量补齐 DETACHED 启动器。

launcher 自身不 DETACHED，只 spawn 一个 DETACHED 子进程（与 launch_fetch_up_detached
同结论：非 DETACHED 父 + 单 DETACHED 子最稳，抗会话轮次回收）。

用法:
  python scripts/launch_podcast_backfill_detached.py
日志: _tmp/xyz_meta/phase_a_run.log（追加）
"""
import subprocess, sys

DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_NO_WINDOW = 0x08000000

ROOT = r"D:\Code\Skills\blog-article-skill"
LOG = ROOT + r"\_tmp\xyz_meta\phase_a_run.log"

p = subprocess.Popen(
    [sys.executable, "-X", "utf8", ROOT + r"\scripts\fetch_podcast_episodes.py"],
    stdout=open(LOG, "a", encoding="utf-8", buffering=1),
    stderr=subprocess.STDOUT,
    creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW,
    cwd=ROOT,
    close_fds=True,
)
print(f"launched pid={p.pid} log={LOG}")
