# DECISION-20261105-large-source-sectioned-write
状态：生效——40k 界线、两处机械修复、B 路径生产接线均已落地（2026-11-05）。

## 背景
首个真实多块源（41,911 字，BV1oC4P6CEs1）暴露：写作端单发 prompt 膨胀至源的 3.22×（134,878 字符），且贪心装填切出 87 字暂存头废块。A/B 盲比（notes/_meta/eval/20261105-42k-ab/，6 调用全登记）：

- 分节写作（3 段 + 1 统稿）**P1 遗漏 0 vs 单发 3（校准后 2，整段级丢失）**；失真打平（5 vs 4，各 1 中）。
- 成本：输入 1.77×、token 2.95×、调用 4:1、成稿 +27%。
- D13（≥40k 真实样本为 0）由本源补上：多块回收门、统稿、deferred 销账在真实样本上全部工作正常。

## 决定（2026-11-05 用户裁决）
- **40k 立为界线**：源 >40k（即多块提炼源）写作端走**分节写作**（按 hierarchy node 话题分节 + 跨块机械归组 + 统稿接缝对账）；≤40k 维持单发。
- **装填均衡化**：`_split_oversized` 散文分支改按「份数目标」均衡切分，不再「首块装满 + 碎渣尾块」。
- **暂存头不进提炼正文**：raw 暂存头（`> 原始文章内容（自动暂存）` 引用块 + `---`）不进核心提炼区间，只作第 1 块前缀上下文下发。
- 不加大源机械闸（挂起/拒收）；超阈值源照常走提炼，只在写作端分节。

## 已落地
- 机械两修复：`shared/distill_dispatch.py`（`_leading_header_end` + `plan_chunks` 双分支 + `_split_oversized` 均衡切）；测试 `TestRawHeaderAndBalancedSplit`（4 例），全量 1916 passed。
- 胜者稿（分节臂）已过门禁落盘：`【监控】/B站/小猪仔步履不停/小猪仔产业地图/20261102_第35集_….md`；队列条目已清。

## 生产接线（2026-11-05 已落地）
- `shared/sectioned_write.py`：机械归组（目标 45 条/段）→ deferred 分流 → 段子包 → 段 prompt（同一 base 契约逐字节 + SECTION_BRIEF + 段内附录）→ 任务落盘（`notes/_meta/write_dispatch/<url_key>/`：S{k}_prompt、SYNTH_brief、base、manifest）。
- `prepare_entry`：`coverage.chunk_count > 1` 且能切出 ≥2 段 → 分节装配，条目 `prompt` = 派工说明（段文件 + 统稿 + save_pending 命令），`write_mode=sectioned`；manifest 做幂等闸（装配版本 + 源 hash + 提炼契约 hash），重装清旧段稿。单块或不足 2 段 → 回单发（pack_only 自带统稿段）。
- `filter_pending`：`distill.sectioned` 计数 + `next_action=sectioned_write_then_save`；`queue_path` 穿透到 save 命令。
- 测试 `tests/test_sectioned_write.py`（10 例），全量 1926 passed。
- 成本收敛（可选）：统稿只吃骨架+段小结+接缝窗口；pack 序列化 compact/lines 形态（§8.5 候选）。

## 验证边界
- A/B 为单源单轮对照（n=1），40k 界线的质量结论不外推到其他内容类型；成本按子 Agent 真实 token 计。
- 机械修复只动切分几何：prompt hash 变化会令旧队列已装配条目判版本失配重装（版本闸正常行为），存量笔记不重做。
