# -*- coding: utf-8 -*-
"""分节写作（B 路径）机械装配：>40k 多块源的写作端派工（DECISION-20261105）。

源 >40k（即多块提炼源）写作端按 hierarchy node 话题分节：每段一次写作调用 +
一次统稿调用，替代单发全量 prompt（A/B 实测：单发 prompt/源=3.22×，135k 规模
丢整段级 P1 2-3 处；分节 P1 0 但成本 1.77×/2.95×）。话题边界只有读完才存在，
所以上游切块保持机械（40k 容量），分节只发生在写作端。

线性步骤（每步纯机械，不调模型；试点真源 notes/_meta/eval/20261105-42k-ab/）：
  group_sections             顶层节点按源序累计素材条数达目标即切段
  route_deferred             deferred 按行号锚点归段；无锚点/跨段 → 统稿
  build_section_pack         段子包（本段条目/子树/关系，无 deferred，coverage=段区间）
  assemble_section_prompt    同一 base 契约 + 段包块 + 责任分区段 + 段内未覆盖附录
  emit_section_write_tasks   落盘段任务 + 统稿 brief + manifest（同版幂等覆盖）
"""
import json
import os
import re

from shared import distill_pack as DP
from shared.distill_dispatch import (
    CHUNK_MAX_CHARS,
    render_pack_block,
)
from shared.distill_dispatch import _text_hash  # 单一 hash 口径（utf8 文本）

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WRITE_DISPATCH_DIR = os.path.join(ROOT, "notes", "_meta", "write_dispatch")

# 段装配算法版本：改分节/派工几何（目标条数、brief 文案结构、附录口径）时 +1，
# 旧 manifest 判失配重装（与提炼契约 hash 同一套版本闸思路）。
WRITE_ASSEMBLY_VERSION = 1

SECTION_TARGET_ITEMS = 45          # 首例 136 条 → 3 段（47/45/44），实测均衡
SECTION_BRIEF_BEGIN = "<<<SECTION_BRIEF>>>"
SECTION_BRIEF_END = "<<<END_SECTION_BRIEF>>>"
SYNTH_BRIEF_BEGIN = "<<<SYNTH_BRIEF>>>"
SYNTH_BRIEF_END = "<<<END_SYNTHESIS_BRIEF>>>"


def group_sections(pack: dict, target_items: int = SECTION_TARGET_ITEMS) -> list:
    """机械归组：顶层节点按源序累计 subtree 素材条数，达 target 即切段。

    切点永远落在顶层话题边界；跨块截断话题（同一话题的条目散在两个块的树里）
    由 deferred 锚点归段兜底（route_deferred）。返回段列表，每段含 nodes/items/
    start/end/labels，条目并集=全部素材（无丢失、无重复）。
    """
    tops = (pack.get("hierarchy") or {}).get("children") or []
    items = pack.get("items") or []
    if not tops:
        return [{"nodes": [], "items": list(items), "start": 1, "end": 1,
                 "labels": []}]
    by_node = {}
    for it in items:
        by_node.setdefault(it.get("node_id"), []).append(it)

    def subtree_ids(node, acc):
        acc.append(node["id"])
        for c in node.get("children") or []:
            subtree_ids(c, acc)
        return acc

    raw, cur = [], {"nodes": [], "ids": []}
    for n in tops:
        ids = subtree_ids(n, [])
        cur["nodes"].append(n)
        cur["ids"].extend(ids)
        if sum(len(by_node.get(nid, [])) for nid in cur["ids"]) >= target_items:
            raw.append(cur)
            cur = {"nodes": [], "ids": []}
    if cur["nodes"]:
        raw.append(cur)

    out = []
    for sec in raw:
        ids = set(sec["ids"])
        its = [it for it in items if it.get("node_id") in ids]
        spans = [sp for n in sec["nodes"] for sp in (n.get("source_spans") or [])]
        out.append({
            "nodes": sec["nodes"],
            "items": its,
            "start": min(sp[0] for sp in spans) if spans else 1,
            "end": max(sp[1] for sp in spans) if spans else 1,
            "labels": [n.get("label") or "" for n in sec["nodes"]],
        })
    # 孤儿条目（node_id 不在树里，契约外形态）：按首行落段，不丢条目也不炸队列
    seen = {it["id"] for sec in out for it in sec["items"]}
    for it in items:
        if it.get("id") in seen:
            continue
        lines_ = it.get("source_lines") or it.get("source_spans") or [[1, 1]]
        first = lines_[0][0] if isinstance(lines_[0], (list, tuple)) else lines_[0]
        home = next((s for s in out if s["start"] <= first <= s["end"]), out[-1] if out else None)
        if home is not None:
            home["items"].append(it)
    # 段区间按源序重排后收紧：条目行跨度可能与节点树跨度有出入，以条目实际并集为准
    out = [s for s in out if s["items"]]
    out.sort(key=lambda s: s["start"])
    for a, b in zip(out, out[1:]):
        if b["start"] <= a["end"]:
            b["start"] = a["end"] + 1     # 段间不重叠（条目归属仍按 node_id，不动）
    return out


def route_deferred(deferred: list, sections: list) -> tuple:
    """deferred 分流：行号锚点全部落在某段区间 → 该段（接口对账提示）；
    无锚点或锚点跨段 → 统稿（全篇对账）。返回 (routed_by_index, synthesis)。"""
    routed = {i: [] for i in range(len(sections))}
    synthesis = []
    for d in deferred or []:
        text = d if isinstance(d, str) else json.dumps(d, ensure_ascii=False)
        nums = [int(x) for x in re.findall(r"(\d+)\s*[–\-—]\s*\d*\s*行", text)]
        nums += [int(x) for x in re.findall(r"第(\d+)行", text)]
        nums += [int(x) for x in re.findall(r"源约?(\d+)", text)]
        home = None
        for i, sec in enumerate(sections):
            if nums and all(sec["start"] <= n <= sec["end"] for n in nums):
                home = i
                break
        if home is None:
            synthesis.append(d)
        else:
            routed[home].append(d)
    return routed, synthesis


def build_section_pack(pack: dict, sec: dict, routed_deferred: "list | None" = None) -> dict:
    """段子包：与原包同 schema；deferred 置空（deferred 会触发包块注入全篇统稿段，
    段内接口对账走 SECTION_BRIEF，全部 deferred 由统稿销账）。"""
    item_ids = {it["id"] for it in sec["items"]}
    sub = dict(pack)
    sub["items"] = sec["items"]
    sub["hierarchy"] = {"intent": "", "children": sec["nodes"]}
    sub["relations"] = [r for r in (pack.get("relations") or [])
                        if any(i in json.dumps(r, ensure_ascii=False) for i in item_ids)]
    sub["deferred"] = []
    cov = pack.get("coverage") or {}
    sub["coverage"] = {"source_lines_total": cov.get("source_lines_total"),
                       "processed_ranges": [[sec["start"], sec["end"]]],
                       "complete": True, "item_count": len(sec["items"]),
                       "relation_count": len(sub["relations"]),
                       "chunk_count": 1}
    return sub


def section_appendix(section_pack: dict, source_text: str, start: int, end: int) -> str:
    """段内未覆盖区间附录：全源未覆盖 ∩ 段区间，逐字按源序（保「只吃包」不缺原文）。"""
    ranges = DP.uncovered_ranges(section_pack, source_text)
    lines = (source_text or "").split("\n")
    parts = []
    for a, b in ranges:
        a2, b2 = max(a, start), min(b, end)
        if a2 <= b2:
            parts.append(f"〔源第 {a2}–{b2} 行〕")
            parts.append("\n".join(lines[a2 - 1:b2]))
    if not parts:
        return "（无：本段素材已覆盖本段全部源行）"
    return "（本段内未被素材逐字覆盖的源行；按源顺序逐字补齐）\n" + "\n".join(parts)


def render_skeleton(pack: dict) -> str:
    """全篇骨架（顶层话题 + 行区间），段与统稿 prompt 都带——责任分区与全局视野的底座。"""
    return "\n".join(
        f"- {n.get('label') or ''}：L{n['source_spans'][0][0]}–{n['source_spans'][-1][1]}"
        for n in (pack.get("hierarchy") or {}).get("children") or [])


def _deferred_lines(deferred: list) -> str:
    return "\n".join("- " + (d if isinstance(d, str) else json.dumps(d, ensure_ascii=False))
                     for d in deferred) or "（无）"


def render_section_brief(index: int, total: int, sec: dict, skeleton: str,
                         prev_label: str, next_label: str,
                         routed_deferred: list) -> str:
    """责任分区段：本段负责区间 + 全局骨架 + 邻接话题只作接续 + 交付形态（章节素材稿）。"""
    head = f"## 本段责任分区（分节写作 · 第 {index}/{total} 段）"
    tail = "（无：本段是最后一段）" if index == total else f"下一段（第{index + 1}段）首话题：{next_label}"
    prev = "（无：本段是第一段）" if index == 1 else f"上一段（第{index - 1}段）末话题：{prev_label}"
    return "\n".join([
        SECTION_BRIEF_BEGIN,
        head,
        f"- 全篇骨架（按源顺序）：\n{skeleton}",
        f"- **本段（第{index}段）负责：源第 {sec['start']}–{sec['end']} 行**，"
        f"话题：{'；'.join(sec['labels'])}",
        "- 其他段落的内容由统稿负责：本段**不写**它们，相邻话题只写一句过渡衔接，不展开。",
        f"- {prev}；{tail}（只用于接续感，禁止展开写）。",
        "- 本段交付 = **章节素材稿**（markdown，按素材条目所属话题组织章节），不是完整笔记："
        "速览/全篇收束不写——由统稿统一出。来源忠实契约、硬事实带走、篇幅是结果等规则照常生效。",
        "- 稿末追加一行 `<!--SECTION_DIGEST-->`，后跟 3–5 句本段要点小结（含关键数字与口径，供统稿写速览）。",
        "- 本段锚定的接口对账提示（deferred，逐条照办；销不了的如实标「待核实」）：\n"
        + _deferred_lines(routed_deferred),
        "- 本段未覆盖源行附录见材料包块之后；需要核对上下文时按 source_lines 回查源文件，默认不整篇重读。",
        SECTION_BRIEF_END,
    ])


def render_synthesis_brief(pack: dict, sections: list, routed: dict,
                           syn_deferred: list) -> str:
    """统稿 brief：段稿逐字保留优先 + 速览唯一全局位 + 接缝修正 + deferred 全量销账。"""
    skeleton = render_skeleton(pack)
    handled = []
    for i, sec in enumerate(sections, 1):
        for d in routed.get(i - 1) or []:
            handled.append(f"- [已由第{i}段处理·统稿核对落实] "
                           + (d if isinstance(d, str) else json.dumps(d, ensure_ascii=False)))
    coverage = "\n".join(
        f"- 第{i}段：源 L{s['start']}–{s['end']}，话题：{'；'.join(s['labels'])}"
        for i, s in enumerate(sections, 1))
    return "\n".join([
        SYNTH_BRIEF_BEGIN,
        f"## 全篇统稿（{len(sections)} 段分节写作已完成）",
        "- 下面是各段章节素材稿（各自按同一来源忠实契约写成）。**段稿内容优先逐字保留**，"
        "只做组装与接缝修正，不二次压缩、不改写段落内部语义、不新增段稿之外的内容。",
        "- ①按写作契约组装**最终完整笔记**；速览由你写（唯一需要全局视野的位置），"
        "依据 = 各段 `<!--SECTION_DIGEST-->` 小结与段稿首尾，证据强度不得超出段稿。",
        "- ②接缝：相邻段重复、悬空回指、过渡断裂——修正并保留原口径。",
        "- ③deferred 逐条销账（下两份清单），销不了的如实标注「待核实」，不编凑。",
        "- ④跨段话题（如跨块截断的论证）须并回同一条论证单元；段稿中的"
        " `<!--SECTION_DIGEST-->` 标记行不进最终笔记。",
        "- 全篇骨架：\n" + skeleton,
        "- 各段覆盖：\n" + coverage,
        "- 待统稿处理的 deferred：\n" + _deferred_lines(syn_deferred),
        "- 已由各段处理的接口对账项（统稿时核对段稿落实）：\n" + ("\n".join(handled) or "（无）"),
        SYNTH_BRIEF_END,
    ])


def assemble_section_prompt(base_prompt: str, section_pack: dict, source_text: str,
                            source_ref: dict, brief: str, appendix: str) -> str:
    """段 prompt = 同一 base 契约（逐字节）+ 段包块 + 责任分区 + 段内附录。

    与生产 pack_only 同构（render_pack_block 同一渲染口），只是包为段子包、
    统稿段不进段 prompt（needs_synthesis=False，deferred 已置空）。
    """
    block = render_pack_block(section_pack, style="json", source_ref=source_ref)
    return (base_prompt.rstrip("\n") + "\n\n" + block + "\n\n" + brief
            + "\n\n" + appendix + "\n")


def tasks_dir_for(url: str, source_text: str) -> str:
    key = DP.url_key_of(url, source_text or "")
    return os.path.join(WRITE_DISPATCH_DIR, key)


def emit_section_write_tasks(entry: dict, pack: dict, source_text: str,
                             base_prompt: str, out_dir: str,
                             source_ref: "dict | None" = None,
                             queue_path: str = "", dry_run: bool = False) -> dict:
    """落盘分节写作任务（S{k}_prompt + SYNTH_brief + base + manifest，幂等覆盖）。

    返回 manifest（含段清单、文件 sha、统稿与落盘命令）。dry_run 只返回计划不写盘。
    """
    sections = group_sections(pack)
    routed, syn_deferred = route_deferred(pack.get("deferred") or [], sections)
    skeleton = render_skeleton(pack)
    ref = source_ref or {"path": str(entry.get("raw_file") or entry.get("output") or ""),
                         "lines": len((source_text or "").split("\n")),
                         "sha256": _text_hash(source_text or "")}
    manifest_sections = []
    for i, sec in enumerate(sections, 1):
        sub = build_section_pack(pack, sec)
        brief = render_section_brief(
            i, len(sections), sec, skeleton,
            sections[i - 2]["labels"][-1] if i > 1 else "",
            sections[i]["labels"][0] if i < len(sections) else "",
            routed.get(i - 1) or [])
        text = assemble_section_prompt(base_prompt, sub, source_text, ref, brief,
                                       section_appendix(sub, source_text,
                                                        sec["start"], sec["end"]))
        rec = {"index": i, "range": [sec["start"], sec["end"]],
               "items": len(sec["items"]), "deferred": len(routed.get(i - 1) or []),
               "prompt_file": f"S{i}_prompt.txt", "prompt_chars": len(text),
               "prompt_sha256": _text_hash(text),
               "draft_file": f"drafts/S{i}.md"}
        if not dry_run:
            os.makedirs(out_dir, exist_ok=True)
            with open(os.path.join(out_dir, f"S{i}_prompt.txt"), "w",
                      encoding="utf-8", newline="") as f:
                f.write(text)
        manifest_sections.append(rec)

    syn_brief = render_synthesis_brief(pack, sections, routed, syn_deferred)
    url = str(entry.get("url") or "")
    manifest = {
        "url": url,
        "url_key": DP.url_key_of(url, source_text or ""),
        "title": entry.get("title") or "",
        "write_assembly_version": WRITE_ASSEMBLY_VERSION,
        "chunk_capacity": CHUNK_MAX_CHARS,
        "source_path": ref["path"],
        "source_sha256": pack.get("source_sha256") or "",
        "source_lines": ref["lines"],
        "source_chars": len(source_text or ""),
        "distill_prompt_sha256": pack.get("distill_prompt_sha256") or "",
        "sections": manifest_sections,
        "synthesis_deferred": len(syn_deferred),
        "files": {"base_prompt": "base_prompt.txt", "synthesis_brief": "SYNTH_brief.txt",
                  "final_draft": "drafts/final.md"},
        "save": {"queue": queue_path, "key": url,
                 "command": (f'python scripts/save_pending.py --queue "{queue_path or "<队列JSON路径>"}" '
                             f'--key "{url}" --file "{os.path.join(out_dir, "drafts", "final.md")}"')},
    }
    if not dry_run:
        os.makedirs(out_dir, exist_ok=True)
        os.makedirs(os.path.join(out_dir, "drafts"), exist_ok=True)
        # 重装即源/契约已变：清掉旧段稿与旧统稿，防把别的源的稿落盘
        for name in os.listdir(os.path.join(out_dir, "drafts")):
            if name.endswith(".md"):
                os.remove(os.path.join(out_dir, "drafts", name))
        with open(os.path.join(out_dir, "base_prompt.txt"), "w",
                  encoding="utf-8", newline="") as f:
            f.write(base_prompt)
        with open(os.path.join(out_dir, "SYNTH_brief.txt"), "w",
                  encoding="utf-8", newline="") as f:
            f.write(syn_brief)
        tmp = os.path.join(out_dir, "manifest.json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(manifest, f, ensure_ascii=False, indent=1)
        os.replace(tmp, os.path.join(out_dir, "manifest.json"))
    return manifest


def load_section_manifest(tasks_dir: str) -> "dict | None":
    if not tasks_dir:
        return None
    path = os.path.join(tasks_dir, "manifest.json")
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def manifest_is_current(manifest: "dict | None", source_sha256: str,
                        pack: dict) -> bool:
    """幂等闸：装配版本 + 源 hash + 提炼契约 hash 全对上才算当前。"""
    if not manifest:
        return False
    return (manifest.get("write_assembly_version") == WRITE_ASSEMBLY_VERSION
            and manifest.get("source_sha256") == (source_sha256 or "")
            and manifest.get("distill_prompt_sha256") == (pack.get("distill_prompt_sha256") or ""))


def orchestrator_prompt(manifest: dict, tasks_dir: str) -> str:
    """写回队列条目的派工说明（替代单发全量 prompt；全量材料在任务目录里）。"""
    n = len(manifest.get("sections") or [])
    save = manifest.get("save") or {}
    lines = [
        "# 分节写作派工（>40k 多块源 · DECISION-20261105）",
        "",
        f"本条为多块提炼源（{n} 段），单发全量 prompt 已按裁决停用。写作走分节方案，"
        "全部材料已装配在任务目录，按下面步骤执行（子 Agent 并发 ≤2，按批派发）：",
        "",
        f"- 任务目录：`{tasks_dir}`（清单 `{tasks_dir}/manifest.json`：段区间、文件 sha、命令）",
        f"- 1) 逐段写作：第 k 段子 Agent 读 `{tasks_dir}/S<k>_prompt.txt`（必须分页读到末行），"
        "按其契约与 SECTION_BRIEF 写**本段章节素材稿**，写入对应 `drafts/S<k>.md`。",
        f"- 2) 全部段稿完成后，统稿子 Agent 依次读 `{tasks_dir}/base_prompt.txt`、"
        f"`{tasks_dir}/SYNTH_brief.txt`、各段稿，按统稿规则组装**最终完整笔记**，"
        f"写入 `{tasks_dir}/drafts/final.md`。",
        f"- 3) 落盘走原入口（门禁全量生效）：`{save.get('command') or 'save_pending.py（队列=本条所在队列，key=本条 URL，file=drafts/final.md）'}`",
        "",
        "纪律：不得跳过统稿直接落盘段稿；deferred 以统稿销账为准；段材料/附录自包含，"
        "除核对上下文外不整篇重读源文件。",
    ]
    return "\n".join(lines) + "\n"
