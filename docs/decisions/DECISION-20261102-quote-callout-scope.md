# DECISION-20261102-quote-callout-scope

状态：生效（2026-11-02 用户拍板：门禁主修 + 模板同步一句话）。

## 背景

2026-11-02 监控批次 11 篇，2 篇被 `VERIFIER_FAILED: quote_not_found` 拦截（稿件已暂存
`notes/_meta/staged_drafts/20261102/`）。排查为**门禁误报**，不是内容问题：

| 稿件写法 | `_quotes` 的抽取结果 | 判定 |
|---|---|---|
| `> [!quote] 原话` 后的 `> ——归属说明` | 整行被当原话候选（`——谈周一…`） | 源里找不到 → block |
| 金句标题下多条引用之间的空 `>` 分隔行 | 抽成**空 quote** | 必然找不到 → block |

模板金句条款（`prompts/templates.py`）只要求「用 `[!quote]` callout 逐句保留原话」，
从未禁止这两种写法；模型写的是标准 Markdown 习惯。真实缺源的两篇稿内容本身可定位。

## 决定

1. **门禁 `prompts/evidence.py:_quotes`（主修）**：`[!quote]` callout 的延续行
   （空 `>` 分隔行、「——」归属行）不再整行抽成原话候选；块内**有引号的内容仍照常抽取**，
   真实缺源仍 `quote_not_found` block。
2. **模板 `prompts/templates.py`**：三处金句 callout 条款 + 一处公共引用条款写明
   「callout 内只放原话行，『——』归属说明写在块外正文行；多条引用分块存放、块间空行，
   不写空 `>` 分隔行」。
3. **口径真源同步**：`references/note-evidence-contract.md` §原话 补延续行边界；
   `docs/PIPELINES.md` 证据检查段加日期注记。

## 为什么不是只改模板

- 模板只能降低概率，防不住标准 Markdown 的格式变体（空 `>` 分隔、归属行位置）；
- 修门禁**不改变 prompt hash**，队列与历史审核报告不受影响；改模板会刷新写作 prompt
  （本次队列为空，无刷新负担）；
- 只改派工提示是会话级补丁，换会话即失效。

## 边界

- 豁免仅限「callout 延续行」；金句标题下的裸引用行（`> 原话`，非 callout）仍整行抽取——
  既有 `## 金句原话\n> Success is always guaranteed.` 仍会 block（回归测试保留）。
- 不放松匹配口径：规范化、连续匹配、删节号规则不变；真实缺源不因本次改动放行。
- 语义层仍需人/独立审核：机械「找到」不等于归属、说话者与语义正确。

## 证据

- 回归：`tests/test_note_evidence.py` 新增 2 条（归属行/空分隔行不误报；块内多行原话仍抽、
  真实缺源仍 block），全量 `pytest tests/` 1912 passed。
- 端到端：两篇原始被拦稿在最严门禁下 0 block、0 quote_not_found。
