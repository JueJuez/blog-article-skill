"""《不太保险》播客全量工作清单构建（RSS 全量单集 ↔ 声湃托管站音频直链对账）。

数据源（两个，互相补盲）：
1. Apple Podcasts RSS：https://proxy.wavpub.com/noninsurance.xml
   —— 131 期全量元数据（标题/发布日/时长/尺寸），但 2024-06~2026-10 期间的
   enclosure 直链（tk.wavpub.com WPDL_*）已 404，只有末段 WPTK_* 可下载。
2. 声湃托管站（hosting.wavpub.cn/noninsurance，WordPress）sitemap
   —— EP01-EP116 + SP 番外的节目页，每页 wp-content 音频直链（cdn2.wavpub.com）。

匹配用**标题锚定**，不用 slug 编号——托管站 slug 编号有漂移
（SP07 的 slug 是 ep09-一周年，会与真 EP09 键碰撞，2026-11-28 实踩）。

用法:
  python scripts/build_podcast_worklist.py            # 重建 notes/_scraped/xyz_podcast/worklist.json
输出: notes/_scraped/xyz_podcast/worklist.json（131 项：title/pubDate/duration/
      download_url/note_url/source）
"""
import json, os, re, sys, time, urllib.request
import xml.etree.ElementTree as ET
import difflib
import html as H

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_DIR = os.path.join(ROOT, "notes", "_scraped", "xyz_podcast")
OUT = os.path.join(OUT_DIR, "worklist.json")
RSS_URL = "https://proxy.wavpub.com/noninsurance.xml"
PODCAST_PAGE = "https://www.xiaoyuzhoufm.com/podcast/6674b283b6a84127293aa989"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
DELAY = 1.2  # 托管站翻页调速


def fetch(url):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", "ignore")


def parse_rss():
    """RSS → 全量单集元数据（最旧在前）。"""
    xml_text = fetch(RSS_URL)
    root = ET.fromstring(xml_text.encode("utf-8"))
    ch = root.find("channel")
    IT = "{http://www.itunes.com/dtds/podcast-1.0.dtd}"
    import email.utils as eu
    eps = []
    for it in ch.findall("item"):
        encl = it.find("enclosure")
        pub = eu.parsedate_to_datetime(it.findtext("pubDate")).strftime("%Y-%m-%d")
        dur_raw = it.findtext(IT + "duration") or "0"
        if ":" in dur_raw:
            parts = [int(x) for x in dur_raw.split(":")]
            dur = sum(v * 60 ** k for k, v in enumerate(reversed(parts)))
        else:
            dur = int(dur_raw or 0)
        eps.append({"title": H.unescape(it.findtext("title") or ""), "pubDate": pub,
                    "duration_sec": dur, "audio_url": encl.get("url"),
                    "size": int(encl.get("length") or 0)})
    eps.reverse()
    for n, e in enumerate(eps, 1):
        e["no"] = n
    return eps


def host_pages_from_sitemap():
    """托管站 sitemap → 全部节目页（EP 页 + SP/番外页），逐页提取音频直链。"""
    locs = []
    for sm in ("wp-sitemap-posts-post-1.xml",):
        xml_text = fetch(f"https://hosting.wavpub.cn/noninsurance/{sm}")
        ns = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
        root = ET.fromstring(xml_text.encode("utf-8"))
        locs += [e.findtext("s:loc", None, ns) for e in root.findall("s:url", ns)]
    pages = []
    for i, loc in enumerate(locs):
        m = re.search(r"/noninsurance/(\d{4})/(\d{2})/(\d{2})/", loc)
        if not m:
            continue
        slug = urllib.parse.unquote(loc.rstrip("/").split("/")[-1])
        # 节目页判定：ep 数字开头或 sp 数字开头（slug 编号有漂移，标题为准）
        if not re.match(r"^(ep|sp)\d", slug, re.I):
            continue
        try:
            html = fetch(loc)
        except Exception as ex:
            pages.append({"page_url": loc, "date": f"{m.group(1)}-{m.group(2)}-{m.group(3)}",
                          "title": "", "audio_candidates": [], "error": str(ex)})
            continue
        t = re.findall(r"<title>(.*?)</title>", html)
        title = H.unescape(t[0]).split(" | ")[0] if t else ""
        auds = sorted({a.split("?")[0] for a in re.findall(
            r"https?://[^\"'\s>]+/wp-content/uploads/[^\"'\s>]+\.(?:m4a|mp3|aac)", html)})
        pages.append({"page_url": loc, "date": f"{m.group(1)}-{m.group(2)}-{m.group(3)}",
                      "title": title, "audio_candidates": auds})
        if i % 10 == 0:
            print(f"[{i+1}/{len(locs)}] {title[:40]}", flush=True)
        time.sleep(DELAY)
    return pages


def epnum(title):
    m = re.match(r"(EP|SP)(\d+)", title or "", re.I)
    return (m.group(1).upper(), int(m.group(2))) if m else (None, None)


def norm(t):
    return re.sub(r"[\s：:，,！!？?（）()「」《》·]", "", t or "")


def build():
    os.makedirs(OUT_DIR, exist_ok=True)
    rss = parse_rss()
    print(f"RSS items: {len(rss)}")
    pages = host_pages_from_sitemap()
    print(f"hosting pages: {len(pages)} (含 SP 番外)")
    with_audio = [p for p in pages if p.get("audio_candidates")]

    work = []
    for e in rss:
        rec = dict(e)
        rec["ep"] = epnum(e["title"])[1]
        rec["download_url"] = None
        rec["note_url"] = None
        rec["source"] = None
        ek = epnum(e["title"])
        best, score = None, 0.0
        for p in with_audio:
            pk = epnum(p["title"])
            if ek[0] and pk[0] == ek[0] and pk[1] == ek[1]:
                s = 1.0
            else:
                s = difflib.SequenceMatcher(None, norm(e["title"]), norm(p["title"])).ratio()
                if s < 0.62:
                    continue
            if s > score:
                score, best = s, p
        if best:
            auds = best["audio_candidates"]
            pick = None
            if ek[0] == "EP":
                for a in auds:
                    if re.search(r"ep0*%d[^0-9]" % ek[1], a.split("/")[-1], re.I):
                        pick = a
                        break
            rec["download_url"] = pick or auds[0]
            rec["note_url"] = best["page_url"]
            rec["source"] = "hosting"
            rec["match_score"] = round(score, 2)
        elif "WPTK" in (e.get("audio_url") or ""):
            rec["download_url"] = e["audio_url"]
            rec["note_url"] = e["audio_url"]
            rec["source"] = "rss_wptk"
        work.append(rec)
    json.dump(work, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    missing = [(e["no"], e["title"][:40]) for e in work if not e.get("download_url")]
    print(f"\ntotal={len(work)} matched={len(work)-len(missing)} missing={len(missing)}")
    for no, t in missing:
        print("  MISSING", no, t)
    print(f"saved: {OUT}")


if __name__ == "__main__":
    build()
