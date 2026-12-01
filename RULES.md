# RULES.md — blog-article-skill 项目规则与地图索引（规则级文档）

> **角色声明**：这是项目的「规则级」文档（地图索引），是**规则的唯一来源（source of truth）**。
> AI 在本项目**任何会话开始**时，必须先读本文件并严格遵守；本文件随项目演进**持续更新**。
> **本文件只放「规则 + 地图/指针」，不堆长篇实现细节**——细节在 `references/` 与各模块源码。

---

## 0. 同步约定（本文件 ↔ 平台规则）

本文件是版本管理中的规则真源，跨平台入口为 [AGENTS.md](AGENTS.md)。平台是否自动读取、是否注入记忆须以实际设置与会话验证为准。

1. 更新规则时同步相关文档指针；WorkBuddy 本地触发层存在时保持指向本文件，不要求依赖未入库文件才能开工。
2. 本地规则摘要只作缓存，不能建立第二份真源；未经用户明确要求，不写平台记忆。
3. §6 grill_rules 是项目开发约定，满足触发条件时执行；纯文档整理直接进行。本文的 `alwaysApply` 元数据不代表所有平台已自动加载。

---

## 1. 文档职责划分（每个文件该干什么）

| 文件 | 角色 | 是否放细节 |
|------|------|-----------|
| **RULES.md（本文件）** | 规则 + 地图索引（规则唯一来源） | ❌ 只放条目与指针 |
| `SKILL.md` | 技能触发条件 + 调用入口 + 对话输出规范（面向「怎么用」）。**实际位置** `.workbuddy/skills/blog-article-skill/SKILL.md`（该目录已 gitignore，不进仓库） | 少量用法，规则指向 RULES.md |
| `AGENTS.md` | **平台无关真源入口**（跨 WorkBuddy / Cursor / Claude / Codex / Copilot / 裸 API 通用） | 读取顺序 + 任务路由 + 必守约束，详细入口指向 PIPELINES |
| `references/` | 专项详细文档。专项文档包括：`config.md`（全部环境变量）/ `login-required-cdp-workflow.md`（需登录态抓取唯一路径 + 故障表）/ `scys-fetch-sop.md`（scys 抓取 SOP）/ `youtube-cdp-workflow.md`（YouTube CDP 抓取）/ `feishu-cli.md`（飞书 CLI 4 坑）/ `glossary.md`（术语表，新 Agent 先读）/ `testing_rules.md`（TDD 流程）/ `weread-direct-source.md`（**微信读书直连源·本项目实测真源**）/ `wechat-mp-sources.md`（**公众号抓取外部资料索引**：博客/开源项目/六条路线） | ✅ 放深入细节 |
| `references/PRD.md`、`references/scys-cdp-lessons-learned.md` | **已归档桩文件**：原处仅留「已归档 + 指向 `_archive/`」的 5 行指针，正文在 `_archive/PRD.md` / `_archive/scys-cdp-lessons-learned.md`。**勿照做**（PRD 是 pre-监控时期；lessons 已 SUPERSEDED） | — |
| `monitors/README.md` | 订阅监控的运营文档 + 已知坑（三源机制 / 双队列 / 系列课 / 公众号回溯） | ✅ 放运营细节 |
| `monitors/PROXY_NOTES.md` | 旧 weread 代理的历史坑（乱序分片 / 空窗 / publishTime 伪造）+ **代理死亡诊断** + 直连接替方案指针（§11）——历史证据，不作为现役操作入口 | ✅ 放细节 |
| `tools/project_import/SKILL.md` | **开源项目归档的真源**：激活条件 + 完整流程 + 子代理工作流 | ✅ 放细节 |
| `docs/decisions/` | grill_rules 的「产出 A：决策清单」存放地（`DECISION-YYYYMMDD-{slug}.md`，≤15 行） | ✅ 极轻量 |
| `docs/plans/`、`docs/*.md` | 计划、交接与过程记录，当前适用状态见 `docs/README.md` | ✅ 放细节 |
| `_archive/` | 已归档的过期文档与废弃脚本。**只进不出**——新文档不要在现役目录重复它们的内容 | — |
| `articles/` `videos/` `prompts/` `shared/` `monitors/` `scripts/` `tools/` | 实现细节的唯一真相 | ✅ 代码即文档 |
| `.workbuddy/memory/MEMORY.md` | 长期要点 + 「规则摘要」（会话开始注入） | ❌ 只摘要点 |
| `.workbuddy/memory/YYYY-MM-DD.md` | 每日工作日志（做了什么、踩了什么坑） | 过程记录 |
| `notes/` | 产出与原始内容（gitignore，不进仓库） | — |

---

## 2. 项目定位与适用场景

- **一句话定位**：把「文章/视频链接、原文、字幕」自动转成结构化/要点笔记，并归档到本地 Obsidian（默认 · 2026-09-04 起）/ 飞书（可选副本，明确双写或整库镜像 `audit_sync.py` 时启用）。
- **触发场景（同时满足）**：① 用户说「总结/提炼/整理/归档/保存笔记」类词；② 给了素材（文章链接、原文粘贴、视频/字幕）。
- **不触发**：只聊概念没给素材、或纯答疑。
- **默认行为**：不在对话框输出完整笔记正文，只给 1~3 句核心结论 + 成品路径。

---

## 3. 业务路线与输出约定（怎么跑）

> 文章、视频与订阅笔记复用 `prompts/`（笔记模板）与 `articles` 的保存能力（`OutputManager`）；开源项目抽取独立运行。**入口函数即真相**，勿手写抓取/总结。详细运行流程与已知坑见 **`monitors/README.md`**（监控运营）与各模块 `run.py --help`。

### 3.0 默认只写本地 Obsidian、不写飞书（强制 · 2026-09-04 翻转）

> **用户规则（2026-09-04，取代 2026-08-08）**：默认**只写本地 Obsidian**（`OBSIDIAN_VAULT_PATH`），**不写飞书**。
> - 代码门禁已在 `.env` 落地：`OBSIDIAN_WRITE=1`（让 Obsidian 成为默认落盘目标，等价于所有入口都带 `--obsidian`）+ `DISABLE_FEISHU_SYNC=1`（关掉飞书写入）。`OutputManager()` 默认即只解析到 Obsidian，不靠 AI 记性。
> - 恢复飞书：把 `DISABLE_FEISHU_SYNC` 改为 `0`；要双写则同时保留 `OBSIDIAN_WRITE=1`。两者皆关（`OBSIDIAN_WRITE=0` 且 `DISABLE_FEISHU_SYNC=1`）时 `OutputManager` 无可用外部目标，回退本地 `notes/`，避免丢数据。
> - 历史背景：2026-08-08 曾是「默认只写飞书、Obsidian 按需」，用户认为写两遍浪费；2026-09-04 反向调整为「默认只写 Obsidian」，因用户改用本地库为主、放弃飞书同步。

### 3.1 【待归类】收件箱约定（强制）

> **L8（2026-09-03）**：`save_summary_only` folder 为空时自动走统一路由器（`resolve_folder`）——author/url 可识别的直接落作者节点/监控节点，**只有无法识别归属的才落【待归类】**（见 `docs/decisions/DECISION-20260903-save-folder-autoroute.md`）。
>
> **L8 补强（2026-09-06）**：全入口审计收口 9 处缺口——分类提取单一真源 `shared/routing.py:category_from_tags`（tags 不直接参与路由，调用方须先折算成 category）；系列路径单点 `videos/main.py:series_folder`；只读运维一律逐层 `list_children` 查容器，禁用带建副作用的接口（见 `docs/decisions/DECISION-20260906-routing-gaps-b1-b9.md`）。

无法识别作者与分类的新总结进「【待归类】」，用户后续手动拖到分类（启用 Obsidian 时与之对称，默认只写本地 Obsidian）。系列课自带 `系列名/` 子目录，不进【待归类】。飞书分类节点与 Obsidian 分类文件夹一一对应（逻辑在 `articles/feishu.py` / `articles/obsidian.py`）。

### 3.2 监控账号归档：日更 + 系列自动归类 + 总览排序（2026-08-25）

- 非系列内容落 `日更` 节点（`【监控】/<平台>/<账号>/日更/`，纯名无【】）；系列课按 `subscriptions.json` 的 `series_patterns` 归入对应系列容器。

### 3.3 开源项目抽取归档（tools/project_import）

- 第三类路线：把 GitHub/Gitee 项目存入**本地 Obsidian 项目库**（每个项目一个 `.md` + YAML frontmatter，目录默认 `PROJECT_LIBRARY_DIR`，回退 `OBSIDIAN_VAULT_PATH/开源项目`）。选本地而非飞书，是因为别的项目的 agent 能零鉴权直接检索；飞书多维表格仅 `PROJECT_STORAGE=feishu` 时回退（变量 `FEISHU_BASE_TOKEN`，与笔记 `FEISHU_WIKI_SPACE` 不冲突）。
- 入口即真相：`tools/project_import/assets/main.py`（支持 `--from-article` / `--from-video` / 直接文本）。视频场景**描述优先于字幕**找仓库链接（用户 2026-09-02 确认）。
- 细节与触发规则以 `tools/project_import/SKILL.md` 为准；本路线**不**走 `OutputManager`（不写 wiki 笔记、不碰 Obsidian 笔记）。
- scys 新帖监控窗口以 `scripts/scys_projects.json` 的 `defaults.since_days` / `subscriptions.json` 的 scys 条目覆盖为准（不写死）。

公众号登录恢复与配额统计以 `references/weread-direct-source.md` §5 第4项 和 `monitors/weread.py` 为准：本地cookie变化检测不耗列表额度，恢复后只验证当前账号一次并直接消费结果，不额外探活；未发送与发送状态未知分开报告。

### 3.4 Obsidian 库结构（与飞书镜像 · 2026-09-04 调整）

> 默认只写本地 Obsidian 后，库结构**直接镜像 `shared/routing.resolve_folder` 的飞书结构**（落盘代码把路由路径拼进 filename，Obsidian 原样保留）。三层根与飞书一一对应：

```
AI 总结笔记/                         (OBSIDIAN_VAULT_PATH)
├── 【监控】/                        ← 跑一下（日更增量）
│   ├── B站/<账号>/日更/  ·  /<系列>/
│   ├── 公众号/<账号>/日更/  ·  /<系列>/
│   └── 生财有术/<领域>/             ← 补齐 scys 也走这（回溯窗口更大，填同一树）
├── 【我的总结】/                    ← 散文 / 手贴
│   ├── 作者/<名>/
│   ├── 系列课/<系列>/               ← 独立系列（无归属账号）
│   └── <分类>/                       ← 散文（有分类）
└── 【待归类】/                       ← 收件箱（作者未知且无分类；与飞书名对齐，旧【00_待归类】已弃用）
```

- **主题降级为标签**：独立开发 / 投资 / 流量… 等主题不再建文件夹，改存为笔记内 `#标签`（跟飞书一致：文件夹只按「来源/账号/系列」，主题靠标签面板检索）。
- **三场景映射**：跑一下 → `【监控】`；补齐 → 同一 `【监控】` 树（历史回溯只是窗口更大）；散文 → `【我的总结】/`（`作者/` 认得作者、`系列课/` 独立系列、`<分类>/` 有主题）。
- **主题根覆盖（2026-11-30）**：`monitors/archive_overrides.json` 的 `themes`（主题根 → 账号清单）可把指定作者收进 vault 顶层主题目录，命中后落 `<主题根>/<账号>[/<系列>]`，不再按 `【监控】/<平台>/<账号>` 或 `【我的总结】/作者/<名>` 分裂。可登记多个主题（与现有 `销售/` 同级）；登记入口 `python scripts/archive_themes.py --add <主题> <账号>`（`--list` / `--remove` / `--check`）。当前登记：广智的销售宇宙、李越保险侠、王德福 → `销售/`。系统根【监控】/【我的总结】/【待归类】不可作主题根；配置缺省即退回原路由；模板 `monitors/archive_overrides.example.json`。
- **存量迁移**：旧方案遗留文件夹（`01_独立开发`…`副业增长/生财有术`/`千刀千法`/`哲学思辨`/`【00_待归类】` 等）已由 `scripts/migrate_obsidian_vault.py` 按 `resolve_folder` 重路由 + 主题标签注入（先 `--dry-run` 预览；迁移日志 `scripts/migration_obsidian_log.json` 可回退）。`.bak` 备份整体暂存 `备份_遗留bak/`，未删，待用户确认后清理。
- **落盘文件名日期前缀强制（2026-09-07）**：`articles/main.generate_filename` 产出 `YYYYMMDD_【分类】标题[:50].md` / `YYYYMMDD_标题[:50].md`（日期=内容发布时间，缺失时用处理时间）——日期在最前，按文件名排序即按时间排序，取代旧「标题-日期」后缀格式；空/短标题兜底 `未命名笔记-时间戳.md` 不变。测试 `tests/test_patch_trio.py`。
- **迁移质量门禁 v3（2026-09-08）**：迁移存量异常（来源块重复/残留行/缺fm链接/多链接/集数串位/同链接不同总结）一律走 `scripts/migrate_gate.py` 扫描出清单→重抓替换，**不做正文级手工修复**（H1 改名机制已删）；重抓成功落盘并校验后才许删旧文，不可达条目停留清单持续重试。命令与铁律见 `docs/PIPELINES.md` §8；首扫数据见 `docs/decisions/DECISION-20260908-regen-gate-v3.md`。

### 路线入口速查

- **文章总结**：`articles/run.py --url/--content/--batch` 或 `skill_main({...})`；无外部 AI 时入 `pending_summaries.json` 交子 Agent（见 `monitors/README.md`「降级闭环」）。
- **视频总结**：`videos/run.py --url/--file/--content` 或 `summarize_video({...})`；YouTube 本机无出口走 CDP（见 `references/youtube-cdp-workflow.md`）。模板种类与分类优先级见 `prompts/templates.py` / `prompts/classify.py`。
- **订阅监控**：`monitors/run.py --mode auto --apply`（B站 + scys）；公众号单独 `--mode weread --apply`，首跑和选源见 `docs/PIPELINES.md` §4；关注某账号走机械命令 `--subscribe`（详见 `monitors/README.md`）。
- **分享版 HTML（2026-10-06）**：存量笔记 `python scripts/export_note_html.py "<md路径>"`；新笔记用户说「分享 / 出分享版 / HTML 版」→ 落盘带 `share_html:1`，没说只落盘。`chart` 数据块两个消费者（Obsidian Charts 插件 + HTML 导出器）共用同一份格式真源，见 `docs/PIPELINES.md` §2.1。

---

## 4. 项目规则（强制）

### 4.1 性能与实现规范
- **同步 → 异步**：网络抓取、AI 调用、磁盘 I/O 等阻塞调用，优先异步化（`asyncio` / `run_in_executor`），勿阻塞主流程。
- **循环 → 一次性查询后筛选**：循环内逐条查询/抓取/请求，优先改为「一次批量查询/抓取，再在内存里筛选」，**避免 N 次往返**。
- **串行 → 并行**：多个独立任务（多视频 / 多文件 / 多链接）评估并行（`asyncio.gather` / 线程池），注意限流与去重，避免无意义串行等待。
- **复用入口，不重复造轮子**：统一走 `fetch_transcript` / `skill_main` / `summarize_video` / `OutputManager` 等既有入口，禁止在多处复制抓取/保存逻辑。
- **已总结内容机械拦截（三层前置 · 2026-08-25；跨来源去重 · 2026-09-03）**：AI 只交总结，「要不要总结 / 写不写」由代码决定——①入队：`run.py` 查 dedup 索引，已总结 URL 不入队；②派单前：`python scripts/filter_pending.py` 清洗 monitors + scys 两队列（已总结条目出队，不浪费总结 token）；③落盘：`save_summary_only` / `_save_summary.py` 查索引，命中返回 `skipped` 并按成功出队（`force` / `--force` 强制重写）。多 Agent 接力（前一个积分耗尽/中断）不重复总结、不重复落盘。决策见 `docs/decisions/DECISION-20260825-dedup-frontload-and-lock-release.md`。**④跨来源（2026-09-03）**：生财有术双渠道订阅（公众号 + scys 站内），同一篇帖子两边 URL 不同，URL 去重挡不住——公众号抓取侧在总结前与 `notes/_scraped/scys/` 归档做标题（规范化相似≥0.85 / 截断前缀）/正文前 300 字相似比对，命中直接跳过（`articles/dedup.py: find_cross_duplicate`，健康度行计 `scys重复`）。**⑤视频入口闸门（2026-09-07）**：`videos.main._handle_single_video` 开头查 `is_summarized(url=url)`，已总结视频直接返回 `skipped`（`force=True` 绕过）——重复喂链接不再产生重复文件（系列集数一致性拦截 `find_page_conflict`/`mark_done` 已随系列课去流程化退役，PLAN-20260908；系列集防重由登记表 URL 键承担）。
- **长内容必走两段式分块**：超过单模型上下文的内容，先经 `shared.chunking` 分块再总结，禁止整篇直接喂模型。

- **批量派单三禁令（2026-09-15 新增 · 血泪教训，务必写进每个派单 prompt）**：
  1. **禁止子 Agent 自写脚本直调生产落盘函数**。监控 / scys 队列统一走 `scripts/save_pending.py`（见 PIPELINES §4）；存量重做走 `scripts/resum_save_batch.py`（§3），不要混用。
  2. 已登记条目先核验产物，普通重复视为跳过成功；明确修订才用对应入口的 `--force`。队列修订按登记旧路径覆盖；存量重做指定 `note_path`。成功保存后由编排方统一跑 `filter_pending.py` 出队，子 Agent 不并发改队列。
  3. **笔记末尾必须独占一行写 `【核心主题词】词1 | 词2 | 词3`**（3~5 个，不加 `#`）。该行缺失会被落盘门禁直接拒绝（`MISSING_TOPIC_LINE`），这是硬要求不是建议。
  > 另注：**`Agent` 工具报错 ≠ 子 Agent 没干活**——2026-09-15 曾出现工具报错但目标目录已实际落盘 4 篇的情况。派单「失败」后**先核验目标产物**再决定是否重派。
- **大批量 → 子 Agent 隔离主线程（防上下文胀爆）**：当待处理内容达到批量阈值（如 >3 条笔记/视频，或单批原文大到会撑爆主会话上下文）时，**必须**用 Agent 工具派发子 Agent 并行处理，勿把全部原文/中间稿堆在主线程。注意：① 子 Agent 上下文是空白的，派发 prompt 必须**自包含**（嵌入输出契约：落盘闸门＝默认本地 Obsidian（2026-09-04 起）、飞书仅 `DISABLE_FEISHU_SYNC=0` 时追加；入口函数 `videos/run.py --url` 或 `skill_main`、`note_type`、YouTube/无字幕规则按需）；② **飞书并发重复坑**：多子 Agent 同时 `save_series` 写飞书会因集级无查重建重复节点（见 §4.7）；**安全模式**＝子 Agent 只**返回成品 Markdown 文本＋元数据**（标题/作者/url/tags/note_type），由编排方**串行**调保存入口（`_save_series_note` / `save_all`）落盘，绝不让多子 Agent 并发各自调 `save_series`。

- **原文素材与两阶段生产**：当前合格源默认「提炼 → 写作 → 既有机械/内容门禁 → 原入口落盘」，`NOTE_DISTILL_DISPATCH` 默认 `1`，显式 `0` 关闭自动装配。模型只选取、定位、归组，素材正文由程序从同版源提取；未选区间仍补入写作输入。无有效 pack 的合格源应先提炼，不能静默当作单轮已就绪；不适用源按原路由单轮。
多块源（>40k，`chunk_count>1` 且 ≥2 段）写作端自动分节：逐段写作（并发 ≤2）→ 统稿（段稿逐字保留、只做接缝与速览）→ 落盘，禁止把段 prompt 拼成一次调用（[分节写作决策](docs/decisions/DECISION-20261105-large-source-sectioned-write.md)）。取消逐篇独立模型核对、自动补稿与修补后复审；同次写作内自检及机械/内容硬门禁保留，覆盖疑点只报告，不冒充已核实遗漏或语义通过。显式诊断/修正、只插不改核验与既有异步入口的代码、命令和测试全部保留，后续可按用户要求接回；当前不作为每篇前置环节。用户接受未核对的语义残留以减少耗时；历史 D1 整章遗漏、F3R 未通过等证据不回改。决定与边界见[四步主流程决策](docs/decisions/DECISION-20261029-distill-write-default.md)，实施历史见[已归档计划](_archive/plans/PLAN-20261030-intent-tree-summary.md) §10/§11，现行入口见 PIPELINES §2/§4。

### 4.2 工程纪律
- **个人信息保护**：`.env`（含 `OBSIDIAN_VAULT_PATH`、`FEISHU_WIKI_SPACE` 等）与 `notes/` 已被 gitignore，**禁止**手动 `git add` 提交。
- **文件写入用 Python 原生 IO**（UTF-8），**禁止**用 shell 命令写文件（飞书 CLI 上传是唯一例外）。
- **新增笔记类型**：只在 `prompts/templates.py` 的 `NOTE_TEMPLATES` 加一项，无需改其他代码。
- **默认不在对话框输出完整笔记正文**；只给结论 + 成品路径。
- **不手搓 timedtext URL**：YouTube 字幕必须走 `fetch_transcript`（API 或 CDP），旧格式手搓 URL 已 404，新格式需 PoToken 由库/播放器处理。
- **不改动 `.env` / `notes/` 结构** 以外的隐私数据。

### 4.3 文档职责（与本文件一致）
- **规则/索引只放 RULES.md**；长篇实现放 `references/` 或代码注释；RULES.md 不堆细节。
- **改了代码行为 → 同步更新 RULES.md 相关条目与 `references/` 对应文档**，保持地图与实现一致。

### 4.4 视频字幕抓取 · 终端行为与「无 CC 字幕」约定（强制）

> 这条约定是**终端行为**，不是可选项：视频在 YouTube 上没字幕时，AI 必须**原样回下面这句话并停止**，不得补救、不得开发。

- **统一入口（勿另写脚本）**：YouTube/Bilibili 字幕只用 `videos.fetch.fetch_transcript(url)`（或 `videos/run.py --url`）。它已内置 API→CDP 全自动回退，**禁止**为「只收集字幕」自写自定义抓取脚本。
- **「无 CC 字幕」→ 自动走 ASR 兜底，失败才终态**（用户规则 2026-08-06 授权）：当 `fetch_transcript` 返回 `None`（视频本身无 CC / 自动字幕轨道），**不再直接停**，而是由 `videos.main._handle_single_video` 自动调用 `videos.asr.transcribe_video`（下载音频 + 本地 faster-whisper 转写）。
  - ASR 成功 → 继续正常总结并落盘（默认本地 Obsidian，带飞书时双写需 `DISABLE_FEISHU_SYNC=0`）。
  - ASR 也失败（音频下载或本地转写未成功，可能需 B站登录态 / 网络受限 / YouTube 无出口）→ 才回下面这句并停止：
  > **【此视频暂无可用字幕（CC 与 ASR 兜底均失败），无法总结内容。】**
  - **不要**在 `videos/asr.py` 已提供的兜底之外「自作主张开发新兜底」。环境坑（HF 镜像 / xet / CUDA dll / 沙箱安全删除）已由 `asr.py` 的 `_apply_env_defaults()` + `_ensure_cuda_dlls()` 自动处理，**无需手敲 export、不要 diagnose**。
  - **B站/远程视频 ASR 沙箱专属坑**（B站 CDN 域名轮换致 ffmpeg 直下 `-138` 崩溃、长音频整段塞 GPU 的 CUDA 原生段错误、nvidia dll 路径缺失）已固化进 `videos/asr.py`：urllib 下载抗 host 轮换、>30min 自动 600s 分片转写（`transcribe_audio_chunked`）、`_ensure_cuda_dlls()` 注入 dll。根因、修复与验证见 `references/asr-bilibili-sandbox.md`，**勿在调用层重写兜底**。2026-10-06 起 whisper 分支分片升级为**静音中点切段 + 并发转写**（`ASR_SILENCE_SPLIT`/`ASR_SPLIT_CONCURRENCY`/`ASR_MODEL_NUM_WORKERS`，见 `references/config.md` §七之二；FunASR 分支不动——fsmn-vad 自带静音切分）。
  - **⚠️ ASR 依赖有版本红线（2026-09-20 定版，换机/出错先看这里）**：`ctranslate2==4.5.0`（4.8.2 在本机构造模型即原生 access violation，**CPU 与 CUDA 都崩**）、`onnxruntime==1.19.2`（1.29.0 导入即 DLL 初始化失败，VAD 依赖）、`nvidia-cublas-cu12` + `nvidia-cudnn-cu12`(cuDNN **9**，GPU 必需，约 700MB)、`KMP_DUPLICATE_LIB_OK=TRUE`（已由 `_apply_env_defaults()` 自动设）。**表在 `references/asr-bilibili-sandbox.md`「本机运行环境版本要求」**，`_ensure_cuda_dlls()` 的 docstring 里也指向了它。
  - **ASR 三个失败类别必须先分清，别一律当「环境坏了」**（2026-09-20 实踩）：① **环境崩型**（上面那批版本问题，可修）；② **源没人声型**（录屏+音乐短片，转写返回空或只吐 Whisper 幻觉 → 任何 ASR 都无解，应剔除）；③ **充电专属型**（B站付费内容，`is_upower_exclusive && is_upower_preview`）。⚠️ **③ 不等于「拿不到内容」**——它限制的是**媒体流**，**字幕流可能完整**（实证：音频只给 1/41 分钟、字幕却给了全片，笔记完全合法）。故 ③ 的正确处置是「**有字幕就用字幕过；没字幕才走 ASR，由覆盖率校验裁决**」，**不要一刀切拒收**。**不要反复重跑刷失败账本**。
  - **抓取层已内置的源质量护栏（2026-09-20，含当日策略微调）**：`videos/fetch.py::bili_is_charging_exclusive()`（**只作判据/打印原因，不作拦截依据**）；**唯一硬闸门**在 `videos/asr.py::transcribe_video`——本地音频时长 < 视频时长 **×90%** 即拒绝转写（充电专属试看、下载截断、CDN 只给一段，全由它拦）。⚠️ 字幕侧**故意不做**密度校验（没遇到过字幕不完整，不为没见过的场景加机制——用户 2026-09-20 定）。回归测试 `tests/test_charging_exclusive_guard.py`。
- **区分「真无字幕」vs「抓取机制故障」（避免误判导致乱调试）**：
  - 真无字幕：`capture_transcript` 已连上 CDP 实例、页面正常加载（能拿到标题）、但 `captionTracks` 为空 → **直接回上面那句话**，不要调试。
  - 抓取机制故障：CDP 端点连不上 / 页面空白 / 代理失效（YouTube 打不开）→ 这是**基础设施问题**，不是视频没字幕；按 `references/youtube-cdp-workflow.md` §6 排查（`ensure_endpoint` 三段式自愈/冷启动自动处理；手动诊断跑技能 CLI `ensure_endpoint.py --probe-only`），**不要**把它当成「无字幕」回给用户。
- **最短路径（新会话拿到链接即走这条，勿自创）**：`fetch_transcript(url)` → 内部自动完成：
  ① **确保 CDP 端点就绪**（`ensure_endpoint` 三段式：探测复用 → 端口自愈 → 锁内冷启动；共享克隆目录 `CdpAutomationProfile\Chrome`，代理扩展随全量克隆自带）→
  ② **用 CDP 打开视频路径**（PUT 开标签 + ws `suppress_origin=True`）→
  ③ **访问字幕接口**（让播放器自发 `/api/timedtext`，Network 拦截响应体转纯文本）。
  AI 无需关心中间步骤，调**一个函数**即可；不要自己写脚本、手搓 URL、或调试这三步。

---

### 4.5 作者信息提取约定（强制）

> 目标：笔记作者栏**永远显示真实作者/UP主**，不再出现【作者未知】。

- **作者必须自动从源元数据提取**，禁止无端输出【作者未知】。`KEY_POINTS_PROMPT` 已写明「作者必须提取真实名字，除非源确实无任何作者信息，否则禁止输出【作者未知】」。
- **视频（B站）链路**：`videos.fetch._bili_get_video_info` 取 `owner.name`；系列课五步管线 `summarize_series_episode` 经 1 次 view API 拿系列名/作者兜底——**调用方无需手传 author**。
- **文章链路**：`articles` 抓取/总结时同理取作者字段，调用方无需手传。
- **唯一例外**：源元数据确实为空（真无作者信息）时，才允许标【作者未知】。

### 4.6 质量保障三件套（提质 · 默认行为说明）

> 目标：让笔记「质量高、上下文清晰、不破去水分红线」。三件套均在 `prompts/templates.py` 落地，由入口函数自动套用，**AI 无需手动触发**。

- **A. 质量闸门（second-pass verifier）**：总结后再调一次 AI 按 7 评分维度打 0–100 分（含「内容完整」·权重最高），明确内容失败带具体反馈修订最多两次，每次重新全文审核；技术失败停止写入。**默认关闭**（省一轮 AI 调用）；开关见下方「去哪里开关」。无外部 AI 的降级路径走 `QUALITY_GATE_SELFCHECK` 五项自检：忠实与分析属性、条件结构、双向覆盖与访问范围、遗漏重复与首屏强度、推广与证据表达。作者自检不等于独立语义审核。**语义层质检（通顺/完整/忠实）的实际落地**：机械门禁读不懂语义，故由**父 Agent 按 `prompts/review_rubric.py` 的五维 rubric（合成度/完整性/通顺度/忠实度/合规度）抽检产出**，命中问题就地修（fix_inline）或打回重做（resummarize）；无父 LLM 在环时降级为入 `notes/_review_queue.jsonl` 等人工/外接AI审。批次4全文送审与保存准入见[全文审核说明](references/fulltext-review.md)：源/稿/prompt和实际范围绑定，缺源、partial、超时/解析失败不能独立通过；显式开启审核或提交独立会话报告后，未通过阻止写入且force不能豁免。默认关闭不新增外部调用。
- **A2. 机械落盘门禁（零 AI 依赖 · 2026-09-05 → **content-first · 2026-09-15**）**：`prompts/verifier.py` 的 `verify_note_mechanical` 在 `save_summary_only` 落盘前机械校验。
  **硬拦（issues，不落盘）**：① 正文 0 个一级标题（去 H1：标题由文件名承担，扫描前剥离代码围栏）；② 正文不写来源链接行、不出现原文 URL（防 formatter 权威追加后出现两个链接）；③ 字数 `< MIN_WORDS(300)`（内容缺失兜底）；④ 字数 `> max(8000, 源长×3)`（**失控保护**，纯防程序跑飞）。
  **内容硬拦 + 软抽检（2026-09-18 后，结构契约2026-10-14更新）**：来自 `prompts/content_signals.py` 四类**内容判据**——① 硬锚点召回 < 60%（数字/术语/公司名/股票代码；源锚点 < 4 时该判据不适用）② 破碎形态 A 超长句 / C 逗号密度 / D 相邻段高相似 ③ 结构缺失（`prompts/templates.py:SECTION_CONTRACTS` 显式声明的硬必备模块没写，不再解析prompt自然语言）④ 照搬重合（与源 20 字片段重合超 20%）。其中锚点、结构、照搬由 `classify_content_flags` 归入 `content_blockers`，落盘入口拦截并返回重试反馈；形态信号只软抽检。源依赖模块允许无依据时省略，有依据时的重要内容覆盖须语义核对；缺少模块不会自动证明源不支持它。阈值和适用条件以代码为准。
  **❗禁止复活的三条（均被数据证伪，详见 `docs/decisions/DECISION-20260915-content-first-gate.md`）**：a) 任何形式的**字数上限压制**（只要存在「不能比 X 长」的线，子 Agent 就会去贴它 → 为过门禁而砍内容；⚠️ **对照轮的验收尺不在此列**——它事后量、不喂生成端、不做门禁，`PLAN-20261019` §4.9 的「0-2k ≤2,800 字」即此类；一旦把它写进 prompt 或门禁，就等同于复活本条）；b) 「字数比例带」`源长×0.25~0.45`（与源质量无稳定因果：同一批语音识别稿里长源报「偏短」、短源报「超参考值」，跨度近 10 倍）；c) **括号类形态信号**（模板本身要求「专业名词首现必须附大白话解释」，括号是规定动作）。
  接入顺序：dedup 闸门之后（已总结出队优先）、folder 自动路由之前；**机械缺陷不允许重试后自动放行**。队列返回 `VERIFIER_FAILED` 或 `VERIFIER_CONTENT_FAILED` 后按 issues 重写再交（最多两次）；仍失败保留待办并报告。`force` 可绕过内容拦截并用于明确修订，但不绕过机械门禁，不作为新条目默认参数。`review_flags` 非空时 `save_summary_only` 自动写 `notes/_review_queue.jsonl`（无人值守降级）。
  **稿件不丢（T7 · 2026-10-18）**：`save_summary_only` / `videos._summarize_and_save` / `videos._save_series_note` / `resum_save_batch` 四处在拦截时都调 `shared.draft_stage.stage_blocked`，把候选稿连同 `note_sha256` / `source_sha256` / `prompt_sha256` 落 `notes/_meta/staged_drafts/<日期>/`。**「拦下不落盘」不等于「稿丢了」**：重做场景旧稿还在库里，新稿一蒸发就永远无法比较。暂存失败只告警，不改变失败返回码。
  **落盘后异步复审（T7 ② · 2026-10-18；2026-10-29 标为不在主流程）**：语义审核不再只能卡在落盘前。`save_summarized_article` 落盘成功后按 `NOTE_ASYNC_REVIEW`（默认 `1` 触发式：`review_flags` 非空或 15% 抽样；`all` 全量；`0` 关）入 `notes/_meta/async_review_queue.jsonl`，消费走 `scripts/run_async_review.py --emit/--ingest`（Agent 模式）或 `--run`（有 provider 时）。**回收时重算笔记 hash，变了标 `stale` 丢弃结论**。**入队是零模型的记账，消费必须显式跑**：这属于「有人/有空再审」，不是主流程第 5 步，也不阻塞任何落盘。主流程见本文 §4.1 与 [PIPELINES 开头](docs/PIPELINES.md)。两节细节见 [PIPELINES §3.1 / §3.2](docs/PIPELINES.md)。
  **批次3证据检查（2026-10-15）**：共同实现为`prompts/evidence.py`，范围见[证据契约](references/note-evidence-contract.md)。明确原话无定位、已知资源串线、错误新增复算、作者字段冲突等确定缺陷进入issues，force不能豁免；时序、数字口径/假设、ASR修正、译释、未读附件和未知入口保留具体证据转复核。普通同值同单位仅记录observed；字符定位、常量算对及机械门禁通过都不代表全文语义passed。证据保留实际输入hash与原始行号，随现有登记/复核链路留痕。**金句 callout 延续行（2026-11-02）**：`[!quote]` 块内的空 `>` 分隔行与「——」归属说明行不作为原话候选，块内有引号内容仍抽、真实缺源仍拦；模板金句条款要求「callout 内只放原话行、归属写块外」。见[决策](docs/decisions/DECISION-20261102-quote-callout-scope.md)。
  **数值保真（2026-10-29；默认 shadow）**：`prompts/numeric_fidelity.py` 在落盘机械门禁之后执行，覆盖 `save_summary_only`（文章/队列）与 `videos._summarize_and_save`、`videos._save_series_note`（实时视频/系列课）三条落盘路径，合并逻辑共用 `apply_to_gate`——带单位读数必须在源里逐字存在（千分位/空格/全角百分号归一），取整或换算出的数字同一行必须保留源原串，无源可接地时不检查。**判据是二值的，不含可调阈值**。`NUMERIC_FIDELITY_GATE` 默认 `shadow`：只写 `notes/_meta/numeric_fidelity.jsonl`，**绝不拦盘**；用户于 2026-10-29 拍板记录两周后切 `block` 才并入拦截，`off` 关闭，未知取值回落 `shadow`（配置写错也不许悄悄拦盘）。
  **重做受控替换（T8 · 2026-10-18）**：`resum_save_batch` 不再「过门禁即覆盖」——候选稿先暂存，再与旧稿按 T13 同一套确定性缺陷（锚点召回/照搬/结构缺失 + 证据确定性缺陷）A/B 比较，**明确更少缺陷才替换**，平手/更差保留旧稿；`--force` 跳过比较无条件替换（兼作内容门禁豁免，机械门禁不豁免）。决策落 `notes/_meta/replace_decisions.jsonl` 台账。判据零新增（零件 `shared.controlled_replace`）。见 [PIPELINES §3.1](docs/PIPELINES.md) 与 [受控替换决策](docs/decisions/DECISION-20261018-controlled-replace.md)。
  **抽检的定位**：不是人工兜底，而是**归因飞轮**——抽检必须填 `root_cause`（`prompts/review_rubric.py`，落 `notes/_root_cause_ledger.jsonl`），同一根因累计 ≥3 次即提示去改 prompt/模板；**长期高频命中是红灯**（说明流程有系统缺陷未修），目标状态是每批只随机抽 1~3 篇当哨兵。
- **B. 字幕清洗层**：`shared/subtitle_clean.py` 纯函数（`preprocess_segments`/`preprocess_text`），已在 `videos/fetch.py` 三路径（B站原生 / YouTube API+CDP / yt-dlp 兜底）自动接入；只清洗口误填充词（删独立语气词 嗯/啊/呃）、合并相邻近重、≥8 字长句去重——**不激进折叠**（保留"然后/那个"等自然语流）。
- **C. 源忠实与输出边界（2026-10-14；2026-10-27 S5 更新）**：9种模板共用 `SOURCE_FIDELITY_RULES`，优先级为源忠实、核心内容与条件、结构、文风与篇幅（原「可选分析」层已关闭）。自述/预测/举例/推广保留属性，速览、表格、图表与收束不能强化正文；数据口径、时序和说话者保持。**额外延伸关闭**（PLAN-20261026 §9.7）：模型自建的洞察、反方、类比、迁移建议、行动项、开放提问与个人留白不写，不设「笔记者分析」独立小节；**源内已有的分析、反驳、类比、方法、练习和迁移内容是源信息，照常保留并归属作者**，不得按栏目关键词整段删除。就地归纳标（笔记者推断），补充外部事实须有已核实来源并标【补充】；原话可定位，转述不伪装原句，未经核验的外部事实不能靠标签放行。篇幅由有效内容决定，不注入源长比例目标。「固定结构（顺序不可颠倒）」已改为「模块与组织（按源准入；顺序可受约束重组）」——正文表达顺序可重组，条件、对应关系与独有信息不丢。
- **D. 元数据归一（去 H1 更新 2026-09-07）**：**标签行由系统权威追加**（LLM 禁止输出任何形式的标签行，`tags` 代码侧权威：`summarize_and_save`→`suggest_default_tags`、`save_summary_only`→`input_data.tags`；旧 `monitors/drain_pending.py`→TAGMAP 链路已随 2026-09-11 文档清理归档至 `_archive/code/`，现行落盘一律走 `save_summary_only`）；`normalize_note_metadata()` 仍把旧格式 `**标签**：xxx` 机械归一，`format_note_with_prompt` 自动应用并剥离 LLM 残留标签行（围栏感知，代码块内 `#` 注释不误剥）。
- **D2. 命名空间语义标签（2026-09-13 方案A·多次修订定稿）**：落盘时 `save_summarized_article` 在 `format_note_with_prompt` 之前调用 `shared/note_classify.infer_semantic_tags(content, folder, author, note_type, …)` 自动算出新标签并入 `tags`，**4 维度**：`#父/子领域`（命名空间，仅此维度含 `/`）、`#topic/实体`（主题词，**裸标签**，唯一交由总结 LLM 顺手生成，强相关 3–5 可少于3 不可多于5）、`#用途/…`（**裸标签**）、`#类型/…`（**裸标签**，如 `#结构化复盘`）。**命名空间标签不含 `#` 前缀，由 formatter 统一加**。已移除 `#来源/`（文件夹路径 + Obsidian `path:` 搜索已覆盖作者聚合）与 `#更早` 等时效标签（无检索价值）；`#文章总结`/`#转载` 早停生成。**路由安全**：`category_from_tags` 与 `save_summarized_article` 分类推算均跳过含 `/` 标签 + `CATEGORY_SKIP_TAGS`（含全部裸笔记类型值），裸标签永不抢「分类」、不污染文件夹路由。详 `shared/note_classify.py` 与 `docs/decisions/DECISION-20260913-namespace-semantic-tags.md`。**存量 1087 篇不回填**（决策 C），检索由 `index` 表覆盖。
- **E. 读书范围与争议**：`reading` 区分原著、书评与单集解说，全文不足不写全书地图，出品方不冒充书作者。「材料内争议与缺口」按源支持出现（2026-10-27 S5 起关闭外部书评与学界/大众声音）；材料内矛盾可指出，未知学界共识不补造。
- **F. 质量纪律（2026-10-06，全模板内置；2026-10-14文风更新）**：`prompts/templates.py: QUALITY_DISCIPLINE_RULES` 单一真源，拼接进 `UNIVERSAL_RULES`（7 轻模板）与 `CONTENT_SUMMARY_PROMPT`（structured），四节——①商业推广识别（推广段就近标注【推广】，不得当作者观点/事实进结论，「只删链接保留推销论证」算违规）；②文风禁令（减少空泛转述，保留自述/推测/说话者属性，禁「不是…而是…」句式，观点不升格为事实）；③来源绑定（核心结论须有原文依据，与锚点门禁对齐）；④chart 数据块（原文 ≥3 组可对比数字时产图，schema 与 Obsidian Charts 插件原生一致 `labels + series[{title,data}]`，数字原样取自原文；图数按内容动态——基准 1~2 张、≥4 组独立对比硬上限 4 张、禁同数据重复画图；密集多维数据落表格，图是补充不是替代）。每模板另拼 1-3 行 Profile 提示（`_PROFILE_HINTS`）。配套：`filter_pending.py` 仅刷新来源已知且全文可读的auto/manual派单；auto重算type，manual保留，legacy只报告差异、不改原派单。来源与版本契约见 PIPELINES §4、`prompts/provenance.py`。

**去哪里开关（质量闸门 A）**：

在技能根目录 `.env` 设置环境变量（与 `AI_PROVIDER` 等同文件）：

```env
NOTE_QUALITY_GATE=1        # 默认 0（关）；置 1 开启第二遍 AI 把关
NOTE_GATE_THRESHOLD=85     # 评分阈值，默认 85；低于此分触发重试
```

详见 `references/config.md` §九 与 `.env.example`。

---

### 4.7 运维关键坑（必记，否则重踩）

> 以下是从实战踩坑提炼的「反直觉」点，文档其它处不展开，集中放这里。**新会话 / 新前端模型只要读项目，必须过这一节**，否则会在飞书 CLI 与系列课重生成上重踩。完整命令见 `references/feishu-cli.md`。

- **飞书 wiki CLI 4 坑**（详见 `references/feishu-cli.md`）：
  1. `wiki +node-list` 返回结构是 `data.nodes`（**不是** `data.items`）——遍历用 `.get("data",{}).get("nodes",[])`。
  2. **删节点用 `--obj-type wiki`**（不是 `docx`）——`wiki +node-delete --obj-type wiki --node-token <tok>`。
  3. **容器节点用 `--obj-type docx` 充当**（飞书 wiki 无独立 folder 类型）——建系列 / 收件箱容器时传 `--obj-type docx`、`--node-type origin`。
  4. **测完务必清理测试节点**：`wiki +node-delete --obj-type wiki --yes`（带 `--yes` 免确认），别留垃圾节点。
- **系列课并发 / 重生成 3 坑**：
  1. **集级无查重 → 并发写同集会建重复节点**：多子 Agent 同时 `save_series` 写飞书会因集级没查重建重复节点；安全模式＝子 Agent 只返文本＋元数据，编排方**串行**调保存入口落盘（详见 §4.1）。
  2. **重生成总览先删旧节点**：飞书 `save_series` 是「新建」非「更新」，若不先删旧 `00_系列总览` 节点，重生成会再建第 2 个总览。
  3. **全集写完后务必调一次 `_generate_series_overview` 刷新**：否则总览停留旧状态、各集「（待总结）」标记过期。
- **文档归档 2 坑（2026-09-03 实踩）**：
  1. **归档 ≠ 把桩文件复制到 `_archive/`**：正确顺序是「先把**完整正文**写入 `_archive/xxx.md`」→「再把 `references/xxx.md` 改成指向 `_archive/` 的指针桩」。反了会导致两处都变成桩、正文彻底丢失（只能从 git 历史 `git show <rev>:<path>` 抢救）。**归档后必须 `wc -c` 校验 `_archive/` 里的文件不是几百字节的桩。**
  2. **归档前先 grep 被引用点**：删/改任何文档前 `grep -rn "<文件名>" --include="*.md" .`，把指向它的引用一并改掉，否则留下坏链（2026-08-27 已踩过一次）。
- **跨模块引私有名 = 定时炸弹（2026-09-10 实踩）**：`videos/asr.py` 调 `fetch._bili_auto_extract_cookies()`，2026-09-03 cookie 重构把该函数删除改名（唯一方法 = `_bili_extract_cookies_cdp`）后**调用点未同步**，`AttributeError` 被 `except` 吞掉 → **ASR cookie 刷新兜底链长期静默死亡**（无 CC 视频的 ASR 兜底全失败却无人察觉）。**守则**：跨模块尽量不引私有函数；确需引用时必须有机械守卫——`tests/test_asr_fetch_refs.py` 断言「asr.py 引用的每个 `fetch._bili_*` 都真实存在」，重构改名即红。
- **长进程「归属」坑 = 长任务被回收（2026-09-12 实踩）**：agent 用 Bash 工具 `run_in_background` 跑长任务**只是工具层后台**（让调用立即返回、不撞 120s 超时），进程仍在**会话进程树**里 → **轮次结束被环境回收**。要「子进程脱离会话、抗轮次回收」必须 **OS 级分离**：Windows `creationflags=DETACHED_PROCESS`。**项目约定 = 薄 launcher `scripts/launch_*.py`**。**关键架构（2026-09-12 修正）**：launcher **自身非 DETACHED**（保留 spawn 能力），只对每个域 spawn 一个**独立 DETACHED 子进程**并串行 wait——因为「DETACHED 父进程 + 多子」实测会失能（跑完第 1 域后父失去 spawn 能力，第 2 域起 rc=1），而「非 DETACHED 父 + 每域独立 DETACHED 子」既抗回收又避失能（参考 `launch_scys_backfill.py`；watchdog 类 `launch_watchdog.py`/`launch_audit_watchdog.py` 已去 DETACHED，改由用户在自带终端跑）。守则：① 数小时级任务**不要**用 `run_in_background`，走 launcher（每域 DETACHED 子抗回收）或让用户自带终端跑；② 多域任务用「调度器非 DETACHED + 每域独立 DETACHED 子」模式（避免 DETACHED 父链式失能），或一次一个域单独跑；③ 各入口的断点续传（`state.json` / `staged_urls` / `pending_refetch` / 登记表去重）保证被回收只是「暂停」而非丢进度，重跑自动续。

---

## 5. AI 执行约定（防遗忘清单）

- [ ] 会话开始：先读 **RULES.md（本文件）** + `docs/PIPELINES.md`，确认所选管线与降级逻辑。
- [ ] 收到「总结/整理」+ 素材 → 调 `skill_main` / `summarize_video`，**不要手写抓取或手写总结**。
- [ ] 触发降级（`need_continue_summary`）→ **派子 Agent** 用返回的 `prompt` + `raw_file` 做总结，再调 `save_summary_only` 存档（主会话只做编排，不直写总结，保上下文干净）。
- [ ] **存档后自检落盘**：确认 Obsidian vault（`OBSIDIAN_VAULT_PATH`）出现对应文件（2026-09-04 起默认落盘端，见 §3.0）；飞书仅在双写/镜像模式（`DISABLE_FEISHU_SYNC=0` 或 `audit_sync.py`）时检查——届时飞书 user 身份须 `lark-cli auth status` ready，否则只告警不落飞书；本地 `notes/` **预期为空**（有外部目标即不落本地），**不要因本地为空而误判失败**。
- [ ] 本文件（RULES.md）变更 → 更新相关文档指针；平台记忆仅在用户明确要求时写入。
- [ ] 遇到网络/代理问题 → 先查 `references/youtube-cdp-workflow.md`，不要绕去挖代理配置。
- [ ] YouTube 字幕抓取返回 None 且页面已加载、`captionTracks` 为空 → `videos/main` 自动走 ASR 兜底；ASR 也失败才回终态文案「【此视频暂无可用字幕（CC 与 ASR 兜底均失败），无法总结内容。】」并停止（§4.4）。
- [ ] 笔记作者栏**必须显示真实作者/UP主**；视频链路 `series.get("author","") or input_data.get("author","")` 已兜底，调用方无需手传，禁止无端输出【作者未知】（§4.5）。
- [ ] **质量闸门（可选 · 默认关）**：要更严质检时在 `.env` 设 `NOTE_QUALITY_GATE=1`（阈值 `NOTE_GATE_THRESHOLD` 默认 85）；无外部 AI 时使用模板内五项自检，不把自检称为独立审核。详见 `references/config.md` §九 与 §4.6。
- [ ] **落盘门禁与重试**：执行 §4.6 的机械硬拦、内容硬拦与形态软抽检；按 issues 修稿后重交，仍失败保留条目并报告，不把抽检或 force 当作质量验收。
- [ ] **涉及架构级改动 / 新功能链路 / 跨多模块改动** → 先按 §6 grill_rules 拷问拉齐认知，再动手。
- [ ] **长任务（补齐 / 迁移 / 监控多轮，或数小时级）→ 用 launcher `scripts/launch_*.py`（每域独立 DETACHED 子抗回收）或用户自带终端，不要用 `run_in_background` 跑数小时任务**（进程在会话进程树里，轮次结束被回收；见 §4.7）。⚠️ launcher 自身须**非 DETACHED**，只让每域子进程 DETACHED（DETACHED 父 + 多子会失能）。

---

## 6. grill_rules（认知拉齐拷问规则）

> **规则元数据（供 AI 平台加载）**：`alwaysApply: true` ｜ `description: 认知拉齐拷问规则。涉及架构级改动或新功能链路时，必须先执行拷问流程拉齐认知，再动手编码。产出为决策清单+测试用例草稿，不写长篇设计文档。` ｜ `globs: []`
> 本规则约束「动手前先拉齐认知」。目的是防止前期认知偏差导致返工，以及防止 AI 饮鸩止渴式 hotfix 堆积技术债。**各 AI 平台须作为平台级规则加载并随本文件同步。**

### 6.1 触发条件（满足任一即触发）

| 场景 | 是否拷问 |
|------|---------|
| 架构调整 / 新增功能链路 / 引入新约定 | ✅ 必须拷问 |
| 跨多模块改动（影响 2 个以上模块） | ✅ 必须拷问 |
| 修 BUG（根因涉及多模块或需重新设计） | ✅ 必须拷问 |
| 单模块内功能开发 / 单点修 BUG | ⚠️ 看复杂度——简单直接干，复杂拷问 |
| 改文案 / 调样式 / 补测试 / 重构不改行为 | ❌ 直接干 |

**判断标准一句话**：改动会影响多个模块、引入新约定、或需要重新设计时，拷问；否则直接干。

### 6.2 红线约束（违反即错，不可绕过）

**拷问五原则**
1. **无情追问，逐个分支走**——沿着决策树的每个分支深入，一步一步解决依赖关系，直到双方对计划达成共识。
2. **每个问题给出推荐答案**——不要只问「你想怎么做」，要给出你认为的最佳方案，用户只需同意/否决/调整。
3. **每次只问一个问题**——问完等待用户反馈再继续。一次问多个会让人不知所措。
4. **能查代码就查代码**——如果某个问题可以通过探索代码库回答，直接去查，不要问用户。
5. **走完决策树才动手**——拷问没结束不准写功能代码。可以先写测试草稿（RED 状态）。

**产出物红线**——拷问结束后，必须产出以下两样东西，**不准写长篇设计文档**：

- **产出 A：决策清单（极轻量）**
  - 格式：纯 markdown，**不超过 15 行**；只记录「定了什么 + 为什么」，不展开论证。
  - 存放：`docs/decisions/DECISION-YYYYMMDD-{slug}.md`
  - 模板：
    ```markdown
    # DECISION-YYYYMMDD-{slug}
    ## 背景
    一句话说明为什么需要这个决策。
    ## 决策
    - 决策1：XXX（理由）
    - 决策2：XXX（理由）
    ## 不做什么
    - 明确排除的范围，防止 scope creep
    ```
- **产出 B：测试用例草稿**
  - 能转化为测试的约束，**必须写成 pytest 用例**（RED 状态，预期失败）。
  - 测试文件放 `tests/`，命名 `test_{feature}.py`。
  - 每个用例内加场景描述注释，说明这个测试在保护什么需求。
  - 拷问中确认的边界条件、异常场景，全部转成测试。
  - **测不了的约束**（如 Git 提交格式、文档结构约定、UI 模板选择规则）留在决策清单里，不单独写文档。

**禁止行为红线**
- ❌ **禁止拷问中途写功能代码**——认知没拉齐就动手是返工的根源。
- ❌ **禁止把拷问产出写成长文档**——超过 15 行的决策清单说明没想清楚，继续拷问。
- ❌ **禁止跳过拷问直接 hotfix**——临时 hotfix 堆多了，兼容/降级逻辑会彻底救不回来。
- ❌ **禁止拷问完不产出测试草稿就动手**——没有 RED 测试锁定的需求等于没拉齐。

### 6.3 执行流程

```
1. 识别任务类型 → 判断是否触发拷问
2. 触发 → 开始拷问（逐个问题，给推荐答案，能查代码就查）
3. 拷问完成 → 产出 A（决策清单 ≤15行）+ 产出 B（测试草稿 RED）
4. 用户确认产出 → 进入 TDD：RED → GREEN → REFACTOR
5. 测试转绿 → 功能交付
```

### 6.4 与其他规则的关系
- 本规则管「动手前」，`references/testing_rules.md` 管「动手时」的 TDD 流程。
- 本规则产出的测试草稿，遵循 `references/testing_rules.md` 的 fixture 与断言规范。
- 本规则产出的决策清单记录「为什么这么定」。⚠️ 配套的问题台账 `docs/bug_library.md` **尚未建立**（历史文档中曾提及但未创建）——需要记录「出了什么问题」时，直接在本目录新建 `ISSUE-YYYYMMDD-{slug}.md`，不要引用不存在的文件。

### 6.5 文档同步纪律（防漂移）

> 历史教训：模板数曾同时写 7/8/9，scys 窗口曾写 7/35/182/548，BILI 首跑窗口曾写 7/30——都是"易变事实在多处文档各自写死"导致的漂移。本小节是唯一硬纪律。

- **易变数字一律指向代码真源，不硬编码**：模板种类数、各抓取窗口天数、脚本名、环境变量默认值等"会随代码变"的事实，文档只写"以 `<文件>:<符号>` 为准（当前由代码动态决定）"，禁止在多处文档各自写死同一数字。
- **改代码后必须同步改文档**：
  - 新增笔记模板 → 同步改 `prompts/templates.py`(NOTE_TEMPLATES) + `prompts/classify.py`(分类优先级) + 本文档模板清单引用。
  - 改 CLI 参数/命令 → 同步改 AGENTS.md 用法段 + README 对应段落。
  - 改窗口/阈值常量 → 同步改 references/config.md 变量表 + AGENTS.md 调参行。
- **废弃方案/过期文档即时归档**：已否决的方案（如 Chrome junction 直连、自动定时调度）或过期文档（pre-监控时期的 PRD、已 SUPERSEDED 的 lessons）移入 `_archive/`，原处留一行指针，禁止在现役文档树里继续当"现行做法"描述。
