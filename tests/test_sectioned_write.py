# -*- coding: utf-8 -*-
"""分节写作（B 路径）回归测试（DECISION-20261105）。

覆盖：机械归组不丢条目、deferred 分流、段包不变量、任务落盘与 manifest 幂等闸、
prepare_entry 的分节分支（多块 pack）、单块 pack 不受影响。
"""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from prompts import distill as DT
from shared import distill_dispatch as DD
from shared import distill_pack as DP
from shared import sectioned_write as SW
from conftest import v6ize

_TALK = ("这一段口语论述用来占位本身不含数字只是把前因后果和背景交代清楚便于理解上下文"
         "不会进入任何统计口径")


def _lines_of(chars: int, end: str = "。") -> list:
    out, n = [], 0
    while n < chars:
        out.append(f"{_TALK}{end}")
        n += len("".join(out[-1].split()))
    return out


def _source(chars: int = 90000) -> str:
    return "\n".join(_lines_of(chars))


def _pack(items_per_node: int = 8, nodes: int = 6) -> dict:
    """合成契约 v6 pack：每节点 items_per_node 条，行号按源序递增。"""
    children, items, line = [], [], 1
    for k in range(1, nodes + 1):
        node_items = []
        for i in range(1, items_per_node + 1):
            span = [line, line]
            node_items.append({
                "id": f"c1_n{k}_i{i}", "type": "argument", "stance": "paraphrase",
                "content": f"节点{k}的第{i}条素材内容", "source_lines": span,
                "source_spans": [span], "label": f"条目{k}-{i}",
                "node_id": f"n{k}", "tier": "trunk", "notes": "",
            })
            line += 1
        items.extend(node_items)
        children.append({"id": f"n{k}", "label": f"话题{k}", "intent": f"意图{k}",
                         "source_spans": [[node_items[0]["source_lines"][0],
                                           node_items[-1]["source_lines"][1]]],
                         "children": []})
    return {"schema_version": 4, "contract_version": 6, "kind": "distill_pack",
            "url": "eval://sectioned/pack", "url_key": "eval_sectioned_pack",
            "title": "T", "source_sha256": "s", "distill_prompt_sha256": "p",
            "hierarchy": {"intent": "", "children": children},
            "items": items, "relations": [], "deferred": [],
            "coverage": {"source_lines_total": line, "processed_ranges": [[1, line - 1]],
                         "complete": True, "item_count": len(items), "chunk_count": 3}}


class TestGrouping:
    def test_sections_partition_all_items_once(self):
        pack = _pack(nodes=12, items_per_node=8)         # 96 条 → 首次达 45 在 48 → 2 段
        secs = SW.group_sections(pack, target_items=45)
        assert len(secs) == 2
        ids = [it["id"] for s in secs for it in s["items"]]
        assert len(ids) == len(pack["items"]) == 96
        assert len(set(ids)) == 96                       # 不重不漏

    def test_ranges_contiguous_in_source_order(self):
        secs = SW.group_sections(_pack(nodes=9, items_per_node=8), target_items=24)
        assert len(secs) == 3
        for a, b in zip(secs, secs[1:]):
            assert b["start"] == a["end"] + 1
        assert secs[0]["start"] <= secs[-1]["end"]

    def test_orphan_items_fall_into_a_section(self):
        pack = _pack(nodes=3, items_per_node=4)
        pack["items"][-1]["node_id"] = "not_in_tree"
        secs = SW.group_sections(pack, target_items=100)
        assert sum(len(s["items"]) for s in secs) == len(pack["items"])


class TestDeferredRouting:
    def test_line_anchored_deferred_goes_to_its_section(self):
        pack = _pack(nodes=12, items_per_node=8)
        secs = SW.group_sections(pack, target_items=45)
        anchored_line = secs[1]["start"] + 5
        routed, syn = SW.route_deferred([f"第{anchored_line}行处需要跨块合并"], secs)
        assert routed[1] == [f"第{anchored_line}行处需要跨块合并"] and not syn

    def test_unanchored_deferred_goes_to_synthesis(self):
        secs = SW.group_sections(_pack(), target_items=45)
        routed, syn = SW.route_deferred(["多处ASR数字串含混，统稿引用时回源核对"], secs)
        assert len(syn) == 1 and not any(routed.values())


class TestSectionPack:
    def test_section_pack_has_no_deferred_and_narrow_coverage(self):
        pack = _pack()
        sec = SW.group_sections(pack, target_items=45)[0]
        sub = SW.build_section_pack(pack, sec)
        assert sub["deferred"] == []
        assert sub["coverage"]["chunk_count"] == 1
        assert sub["coverage"]["processed_ranges"] == [[sec["start"], sec["end"]]]
        assert sub["items"] == sec["items"]
        assert {n["id"] for n in sub["hierarchy"]["children"]} == {n["id"] for n in sec["nodes"]}


class TestEmitTasks:
    def _entry(self):
        return {"url": "eval://sectioned/write", "title": "T", "raw_file": "",
                "generation_context": {}}

    def test_emit_writes_prompts_brief_and_manifest(self, tmp_path):
        pack = _pack(nodes=12, items_per_node=8)
        src = _source(300000)
        out = tmp_path / "tasks"
        man = SW.emit_section_write_tasks(self._entry(), pack, src, "BASE-PROMPT",
                                          str(out), queue_path="q.json")
        assert len(man["sections"]) == 2
        for s in man["sections"]:
            text = (out / s["prompt_file"]).read_text(encoding="utf-8")
            assert text.startswith("BASE-PROMPT")
            assert SW.SECTION_BRIEF_BEGIN in text and SW.SECTION_BRIEF_END in text
            assert s["prompt_sha256"] == DD._text_hash(text)
        brief = (out / "SYNTH_brief.txt").read_text(encoding="utf-8")
        assert SW.SYNTH_BRIEF_BEGIN in brief and "全篇统稿" in brief
        assert (out / "base_prompt.txt").read_text(encoding="utf-8") == "BASE-PROMPT"
        assert (out / "drafts").is_dir()
        assert man["save"]["command"].count("save_pending.py") == 1
        redo = SW.emit_section_write_tasks(self._entry(), pack, src, "BASE-PROMPT",
                                           str(out), queue_path="q.json")
        assert redo["sections"] == man["sections"]       # 同版幂等覆盖

    def test_manifest_current_gate(self, tmp_path):
        pack = _pack()
        man = SW.emit_section_write_tasks(self._entry(), pack, _source(2000), "B",
                                          str(tmp_path / "t"))
        assert SW.manifest_is_current(man, pack["source_sha256"], pack)
        assert not SW.manifest_is_current(man, "other-sha", pack)
        man2 = dict(man, write_assembly_version=SW.WRITE_ASSEMBLY_VERSION + 1)
        assert not SW.manifest_is_current(man2, pack["source_sha256"], pack)


def _multi_chunk_pack(tmp_path, parts_n: int = 3):
    """真多块 pack：真源 + 真切块 + merge（与 TestDownstreamUsesCore 同款构造）。"""
    src = _source(90000)
    chunks = DD.plan_chunks(src)
    assert len(chunks) == parts_n
    parts = []
    for c in chunks:
        cs, ce = c["core_start_line"], c["core_end_line"]
        items = []
        for k in range(30):
            ln = cs + (ce - cs) * k // 30
            items.append({"id": f"i{k + 1}", "type": "argument", "stance": "paraphrase",
                          "content": f"第{c['index']}块第{k + 1}条论证",
                          "source_lines": [ln, ln]})
        parts.append({"chunk": c, "parsed": v6ize({
            "mainline": {"question": "q", "progression": [], "conclusions": []},
            "items": items, "relations": []}), "prompt_sha256": "h"})
    pack = DP.merge_chunk_packs(title="T", url="eval://sectioned/multi", source_text=src,
                                distill_prompt_sha256=DT.prompt_hash("T", src), parts=parts)
    store = tmp_path / "packs"
    DP.save_pack(pack, str(store))
    return src, pack, store


class TestPrepareEntrySectioned:
    def _entry(self, tmp_path, src):
        sf = tmp_path / "src.md"
        sf.write_text(src, encoding="utf-8")
        return {"url": "eval://sectioned/multi", "title": "T", "prompt": "BASE\n",
                "raw_file": str(sf), "generation_context": {}}

    def test_multichunk_pack_emits_sectioned_dispatch(self, tmp_path, monkeypatch):
        src, pack, store = _multi_chunk_pack(tmp_path)
        assert int(pack["coverage"]["chunk_count"]) == 3
        monkeypatch.setattr(SW, "WRITE_DISPATCH_DIR", str(tmp_path / "write_dispatch"))
        entry = self._entry(tmp_path, src)
        rep = DD.prepare_entry(entry, store_dir=str(store), queue_path="q.json")
        assert rep["status"] == "prepared" and rep.get("write_mode") == "sectioned"
        gc = entry["generation_context"]
        assert gc["write_mode"] == "sectioned" and gc["sections_count"] >= 2
        tasks = gc["section_tasks_dir"]
        assert os.path.exists(os.path.join(tasks, "manifest.json"))
        assert "分节写作派工" in entry["prompt"]
        assert DD.MATERIAL_PACK_BEGIN not in entry["prompt"]   # 不再内联全量材料
        # 幂等：再跑一次不重装
        rep2 = DD.prepare_entry(entry, store_dir=str(store), queue_path="q.json")
        assert rep2["status"] == "already_prepared"

    def test_single_chunk_pack_keeps_pack_only(self, tmp_path, monkeypatch):
        src = _source(30000)        # 单块
        chunks = DD.plan_chunks(src)
        assert len(chunks) == 1
        parts = [{"chunk": chunks[0], "parsed": v6ize({
            "mainline": {"question": "q", "progression": [], "conclusions": []},
            "items": [{"id": "i1", "type": "argument", "stance": "paraphrase",
                       "content": "核心论证",
                       "source_lines": [chunks[0]["core_start_line"],
                                        chunks[0]["core_start_line"]]}],
            "relations": []}), "prompt_sha256": "h"}]
        pack = DP.merge_chunk_packs(title="T", url="eval://sectioned/single",
                                    source_text=src,
                                    distill_prompt_sha256=DT.prompt_hash("T", src),
                                    parts=parts)
        store = tmp_path / "packs"
        DP.save_pack(pack, str(store))
        monkeypatch.setattr(SW, "WRITE_DISPATCH_DIR", str(tmp_path / "write_dispatch"))
        entry = self._entry(tmp_path, src)
        entry["url"] = "eval://sectioned/single"
        rep = DD.prepare_entry(entry, store_dir=str(store), queue_path="q.json")
        assert rep["status"] == "prepared"
        assert entry["generation_context"].get("write_mode") != "sectioned"
        assert DD.MATERIAL_PACK_BEGIN in entry["prompt"]
