"""《不太保险》播客全量补齐 Phase A：下载音频 → 本地 ASR → 逐行源 raw → 自动入队。

链路（2026-11-28 建立，走 videos.summarize_video 转写文本直喂 → FORCE_AGENT_MODE
降级 → raw 落盘 + 一次性队列登记，与单视频入口同一装配）：
  worklist（build_podcast_worklist.py 产物）→ 每集：
    下载音频 → videos.asr 静音切段并发转写（>30min 自动分片）→
    transcript JSON（notes/_scraped/xyz_podcast/<no:03d>.json）→
    ingest（逐段一行 join 源文本 + 真实 URL）→ 一次性队列条目（needs_distill）。

单行源禁令：ASR 段落必须逐行 join——单行源会让 distill 行号 span 退化成整篇，
材料包装配把每条素材放大成全篇（实测 74 条目 × 23k = 174 万字符 prompt）。

- 断点续跑：transcript JSON 存在即跳过；音频文件按大小校验复用。
- 失败账本：_tmp/xyz_meta/phase_a_progress.jsonl 追加，不阻塞后续集；ASR 失败重试一次
  （GPU 瞬时崩溃重启即过的经验）；主 URL 404 回退 RSS 直链。
- 音频转写成功后删除（transcript JSON + raw 文件为持久产物）。
- 长任务：经 scripts/launch_podcast_backfill_detached.py 启动（DETACHED 抗会话回收）。

用法:
  python scripts/fetch_podcast_episodes.py [--limit N] [--keep-audio] [--only NO[,NO...]]
"""
import sys, os, json, time, urllib.request, datetime, tempfile, argparse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from shared.env import load_env

load_env()

AUDIO_DIR = os.path.join(ROOT, "_tmp", "xyz_audio")
TR_DIR = os.path.join(ROOT, "notes", "_scraped", "xyz_podcast")
PROGRESS = os.path.join(ROOT, "_tmp", "xyz_meta", "phase_a_progress.jsonl")
WORKLIST = os.path.join(TR_DIR, "worklist.json")
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
DOWNLOAD_DELAY = 2.5
WALL_TIMEOUT = 3600


def log(rec):
    with open(PROGRESS, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def download(url, dest):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=120) as r, open(dest, "wb") as f:
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            f.write(chunk)
    return os.path.getsize(dest)


def safe_name(e):
    t = e["title"].replace(":", "：").replace("?", "？").replace("/", " ")[:40]
    return f"{e['no']:03d}_{t}"


def asr_episode(audio_path, tr_path):
    from videos import asr
    ffmpeg = asr._ffmpeg_exe()
    tmpdir = tempfile.mkdtemp(prefix="xyz_asr_")
    wav = os.path.join(tmpdir, "audio.wav")
    try:
        if not asr.extract_audio(audio_path, wav, ffmpeg_exe=ffmpeg):
            return None, "extract_fail"
        segs = asr.transcribe_audio_chunked(wav, language="zh", wall_timeout=WALL_TIMEOUT)
        if not segs:
            return None, "transcribe_fail"
        payload = {"audio": os.path.basename(audio_path), "segments": segs,
                   "chars": sum(len(s.get("text", "")) for s in segs)}
        os.makedirs(os.path.dirname(tr_path), exist_ok=True)
        with open(tr_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
        return payload, None
    finally:
        try:
            for p in os.listdir(tmpdir):
                os.remove(os.path.join(tmpdir, p))
            os.rmdir(tmpdir)
        except OSError:
            pass


def ingest(e, tr_path):
    """转写文本直喂 videos 入口 → 降级 → raw + 一次性队列登记。"""
    from videos.main import summarize_video
    meta = json.load(open(tr_path, encoding="utf-8"))
    # 逐段一行（与既有字幕源格式一致），禁止单行 join（见文件头）
    text = "\n".join(s.get("text", "").strip() for s in meta.get("segments", [])
                     if s.get("text", "").strip())
    if not text.strip():
        return False, "empty_transcript"
    src = (f"【节目信息】《不太保险》播客第 {e['title']} ｜发布日期 {e['pubDate']}｜"
           "主播：德福（王德福，友邦保险代理人）、汤圆（汤圆圆，明亚保险经纪人）｜保险科普对谈节目\n\n"
           "【口播转写（本地 ASR，可能存在少量同音字误差）】\n\n" + text)
    try:
        pubts = int(datetime.datetime.fromisoformat(e["pubDate"]).timestamp())
    except Exception:
        pubts = 0
    r = summarize_video({
        "transcript": src,
        "url": e.get("note_url") or e["download_url"],
        "original_title": e["title"],
        "author": "王德福",
        "tags": ["保险"],
        "publish_time": pubts,
        "obsidian": True,
    })
    if r.get("need_continue_summary"):
        return True, {"distill": r.get("distill_status"), "raw": r.get("raw_file")}
    if r.get("success") and r.get("filename"):
        return True, {"saved": r.get("filename")}
    return False, r.get("message", "unknown_ingest_result")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--keep-audio", action="store_true")
    ap.add_argument("--only", type=str, default="")
    args = ap.parse_args()

    work = json.load(open(WORKLIST, encoding="utf-8"))
    only = {int(x) for x in args.only.split(",") if x.strip()}
    todo = [e for e in work if not only or e["no"] in only]
    if args.limit:
        todo = todo[:args.limit]
    print(f"Phase A start: {len(todo)} episodes", flush=True)

    for e in todo:
        no = e["no"]
        tr_path = os.path.join(TR_DIR, f"{no:03d}.json")
        if os.path.exists(tr_path):
            print(f"[{no}] transcript exists, skip", flush=True)
            continue
        t0 = time.time()
        audio_path = os.path.join(AUDIO_DIR, safe_name(e) + ".audio")
        try:
            need_dl = True
            if os.path.exists(audio_path):
                if abs(os.path.getsize(audio_path) - (e.get("size") or 0)) <= 1024 * 1024:
                    need_dl = False
                else:
                    os.remove(audio_path)
            if need_dl:
                try:
                    size = download(e["download_url"], audio_path)
                except Exception as dex:
                    rss = e.get("audio_url") or ""
                    if rss and rss != e["download_url"]:
                        log({"no": no, "stage": "download_fallback", "primary_err": str(dex)[:120]})
                        size = download(rss, audio_path)
                    else:
                        raise
                log({"no": no, "stage": "download", "size": size})
                time.sleep(DOWNLOAD_DELAY)
            payload, err = asr_episode(audio_path, tr_path)
            if err:
                log({"no": no, "stage": "asr_try1", "error": err})
                payload, err = asr_episode(audio_path, tr_path)
                if err:
                    log({"no": no, "stage": "asr_try2", "error": err, "verdict": "failed"})
                    print(f"[{no}] ASR FAILED x2: {err}", flush=True)
                    continue
            ok, info = ingest(e, tr_path)
            log({"no": no, "stage": "ingest", "ok": ok, "info": str(info)[:200],
                 "secs": round(time.time() - t0)})
            if not ok:
                print(f"[{no}] ingest failed: {info}", flush=True)
            else:
                print(f"[{no}] OK distill={info.get('distill')} chars={payload['chars']} "
                      f"({round(time.time()-t0)}s)", flush=True)
            if not args.keep_audio and os.path.exists(audio_path):
                os.remove(audio_path)
        except Exception as ex:
            log({"no": no, "stage": "exception", "error": f"{type(ex).__name__}: {ex}"[:300]})
            print(f"[{no}] EXCEPTION {type(ex).__name__}: {ex}", flush=True)
            time.sleep(5)
    print("Phase A done", flush=True)


if __name__ == "__main__":
    main()
