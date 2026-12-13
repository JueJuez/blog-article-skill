# 公众号客户端监控优化（2026-12-12，离线验证完成 · 待真机）

> **状态：项目和技能已完成离线验证，技能已同步本机安装副本。** 新会话先读末尾「续做结果」，再执行 §7 真机验收。§5、§6、§9 保留上一轮停工时的状态和步骤。
> 范围：`--mode wechat-client` 的正确性、一次跑成率、速度，以及按日期补齐。管线入口仍是 [PIPELINES §4](../PIPELINES.md)，机制说明见 [wechat-client-monitor](../../references/wechat-client-monitor.md)。

## 1. 目标与判据

| 目标 | 现状（实测） | 判据 |
|---|---|---|
| 进错账号 / 进视频号不再静默通过 | 进了别的号也算成功，`mp_name` 写的是请求名 | 进错号必被拦下并报「进了 X，期望 Y」；错号文章不落库 |
| 一次跑成率 | 12-11 的 26 次运行 21 次带异常，账号级 11 成功 / 22 失败 | 同批账号连跑 10 次，≥9 次整轮无异常 |
| 首跑 20 篇耗时 | 2–3 分钟 | ≤60 秒（估算值，以真机分段计时为准；**未验证前不得报「已优化到 X」**） |
| 补齐过去一段时间的文章 | 只有「首跑 20」；历史只有 `--weread-backfill`（依赖 weread 登录） | `--client-backfill --since … [--until …]`：先纯计数、带 `--apply` 才取链接、可断点续跑 |

## 2. 诊断（只读取证，2026-12-11/12）

- **进错号是静默错误**：`Test-HomePageLines` 只认「全部+文章+(关注|贴图|视频号)」，不核对账号名；旧版 `open --account` 的「首卡描述行」兜底不看名字直接点第一张卡（搜「哥飞」进「哈哈哥飞」的路径）。26 次运行日志里 0 次报「进错号」。
- **失败分布**：进不了主页/主页没识别 7、关文章回不到主页 4、菜单取不到链接 3、失焦 3、搜索停在落地页 2、其余各 1。最常见的单篇失败是「主页未找到标题」——关上一篇后视口位置变了，下一篇不在当前视口。
- **耗时结构**：OCR 不是瓶颈（320px 条带 67–139ms、整窗约 280ms，降采样无收益）；瓶颈是写死的等待（每篇按参数加总约 3.9s）与进程启动（一次技能调用固定约 0.9s，首跑 20 篇一轮约 18 次）。干净样本单篇 4.3s；真实运行 9 篇取链接 101s。
- **列表日期不可靠**：顶部最新的几条常读不到日期（哥飞实测前 4 条为空，第 5 条起才是「12月3日」）。
- **mp 页身份字段已核实**（两个真实页面）：`var nickname = htmlDecode("中金点睛");`、`var biz = "MzI3MDMzMjg0MA==" || "";`。`og:article:author` 是作者署名（「中金研究」/「我是哥飞」），**不能**用来判身份。
- **未验证**：WeChatAppEx（XWEB）的网页内容是否通过 UIA 暴露子节点；公众号主页标签标题（UIA `Document.Name`）是否恒等于账号名（只有一张截图佐证）。

## 3. 设计

1. **先数后取（collect 流程，项目侧默认）**：搜索 → 一次进主页并逐屏向下滚，只读不点，拿到有序清单 → 项目侧合并逐屏清单、日期接龙、定计划 → 再按块批量取链接。计划行就是预览：不带 `--apply` 只列计划，不打开文章。
2. **三层身份校验**：①选卡——按置信度排候选，逐个点、逐个验，错了后退换下一张；②落地——主页特征 + 身份（标签标题==账号名，或页头 OCR 读到账号名），确认进错即整号作废、不改 state；③数据层——抓到正文后取页面号名，与订阅名（含别名）不符则拦截不总结。
3. **批量取链接**：标题不在视口时只向下滚着找，不再抛「主页未找到标题」；单篇失败不连坐整号；结果按 `index` 回配，批量中途停止后剩下的算「未执行」。
4. **固定等待改条件等待**：菜单项出现、剪贴板序列号变化、标签标题变化即走；点击稳定等待 530ms → 约 230ms。
5. **错误标记**：技能失败文本带稳定的 ASCII 标记，项目侧按标记分类（进错号 / 托盘 / 失焦 / 窗口状态未知 …），托盘状态整轮立即停手。
6. **补齐**：列表日期粗筛 + 断点文件；抓到正文后用页面真实发布时间做精确终筛。

## 4. 接口契约（技能 ↔ 项目，字段名不得擅改）

### 4.1 错误标记（放在异常/错误文本里，后面跟原中文说明）

| 标记 | 含义 | 项目侧处理 |
|---|---|---|
| `WX_IDENTITY_MISMATCH` | 进了别的账号主页 | 该号跳过、不改 state、本轮结果丢弃 |
| `WX_NO_SEARCH_WINDOW` | 点了「搜索网络结果」但窗口没出现（微信在托盘/未真实激活） | 整轮立即停手并提示 |
| `WX_ACCOUNT_CARD_NOT_FOUND` | 结果页没有可点的公众号卡 | 该号跳过 |
| `WX_VIDEO_CHANNEL` | 进的是同名视频号页 | 该号跳过 |
| `WX_FOCUS_LOST` | 微信窗口失焦/不在前台 | 有界重试 |
| `WX_WINDOW_STATE` | 关文章后回不到主页、窗口状态未知 | 停该号 |
| `WX_SEARCH_NOT_SUBMITTED` | 搜索词没提交成功，仍停在落地页 | 报错 |

项目侧按「行内出现」识别标记（`shared/wechat_skills._error_text`、`monitors/wechat_client.classify_skill_error`）——真实输出里标记不在行首（`[error] WX_…`、`<脚本路径> : WX_…`）。

### 4.2 `open --account "<名>"`（扩展返回）

`{ok, opened, mode, title(=请求名，保留), profile_name, identity: "ok"|"unverified", profile_hwnd, items, timings}`。身份确认不符时不返回 JSON、exit≠0，stderr 含 `WX_IDENTITY_MISMATCH`。

### 4.3 `open --collect --account "<名>" --collect-plan <plan.json> --collect-out <out.json> [--topmost]`（新增）

- plan.json：`{"max_screens":6,"max_items":120,"stop_date_tokens":["11月19日",…],"scroll_steps":4,"min_title_len":8,"uia_probe_out":""}`
- 语义：进主页（含身份校验）→ 从顶部逐屏向下滚（每屏 `scroll_steps` 次滚轮，原地不回顶）→ 每屏 OCR 一次 → 达到任一条件即停：屏数到 `max_screens` / 累计条数到 `max_items` / 某条 `date` ∈ `stop_date_tokens` / 连续 2 屏内容不变 / 解析为空。**不点任何文章。**
- 返回（stdout 单个 JSON，与 out 文件同内容，每屏重写一次 out 文件）：
  `{ok:true, mode:"collect", account, profile_name, identity, stopped_because:"max_screens"|"max_items"|"stop_date"|"no_progress"|"empty", screens:[{index, items:[{text,y,date,pinned,paid}], image_posts}], item_total, elapsed_ms, timings:{enter_ms,scroll_ms,wait_ms,ocr_ms,parse_ms,probe_ms}}`
- 技能只逐屏返回原始条目（相邻屏有重叠）；跨屏合并/去重/日期接龙在项目侧。
- `uia_probe_out` 非空：进主页后对窗口 UIA 树做一次只读转储写到该文件（给「能否不打开文章直接读链接」的决策用），失败不影响主流程。

### 4.4 `open --batch <titles.json>`（扩展）

- 新增参数：`--profile-title <str>`、`--allow-scroll-down`、`--no-top`（从当前视口继续，不回顶部）、`--max-scroll-down N`。
- 每条 result 新增：`index`（0 起 = 输入下标）、`locate_ms`、`open_ms`、`copy_ms`、`close_ms`。批量级新增 `stopped_because`、`timings:{top_scroll_ms,locate_ms,open_ms,copy_ms,close_ms,gap_ms}`。
- 标题不在视口 → 只向下滚着找，仍找不到记该篇失败、继续下一篇。批量中途 fatal 时剩余篇**不补造** result 条目。

## 5. 现状（截至 2026-12-12 停工；以现场文件为准）

### 5.1 已完成并通过单测（项目仓库 `D:/Code/Skills/blog-article-skill`，未提交）

| 文件 | 内容 |
|---|---|
| `monitors/wechat_client.py` | collect 新流程主干 `_discover_collect` → `_collect_account` → `_step_search/_step_collect/_step_fetch`；`merge_screens`、`carry_forward_dates`、`build_plan`、`parse_list_date`、`stop_date_tokens`、`parse_since/parse_until`；`classify_skill_error`；断点读写；按 index 回配 `_apply_chunk_results`；旧流程原样保留 |
| `shared/wechat_skills.py` | `client_collect`；`client_open_articles` 新参数；`_error_text`（标记行内查找）；`_json_stdout` 改走 `_error_text` |
| `monitors/run.py` | `--client-backfill`、`--until`、`--since N/Nd`；预览打印计划 `_print_client_plans`；`apply_summaries` 的身份拦截与范围终筛 |
| `articles/fetch.py` | `extract_mp_identity` / `get_mp_identity` / `_record_mp_identity`；直连与无 session 的 CDP 批量路径写缓存 |
| `shared/cdp_session.py` | `SharedCdpSession.fetch_wechat` 成功时补记身份（监控主路径撞墙后走的就是这条） |
| 测试 | `tests/test_wechat_client_monitor.py`、`test_wechat_client_backfill.py`、`test_wechat_client_flow_dispatch.py`、`test_wechat_skills.py`、`test_fetch_mp_identity.py`、`test_cdp_session_mp_identity.py` |

开关与常量：`WECHAT_CLIENT_FLOW`（`collect` 默认 / `legacy`）、`WECHAT_CLIENT_BATCH_CHUNK`(40)、`WECHAT_CLIENT_COLLECT_SCREENS`(12)、`WECHAT_CLIENT_BACKFILL_SCREENS`(200)、`WECHAT_CLIENT_BACKFILL_STATE`、`WECHAT_CLIENT_UIA_PROBE`、`WECHAT_CLIENT_MAX_ARTICLE_FAILS`(2→4)、`WECHAT_IDENTITY_GATE`(1)、`WECHAT_CLIENT_BACKFILL_DAYS`(30)、`IDENTITY_MISMATCH_PATH`。

停工前已做的两处设计修正：
- **补齐的日期规则**：顶部没有日期的条目按最新纳入（置顶旧文除外；第一条有日期的已晚于 `until` 时不开）；整份清单都没有日期时只取顶部 `first_run_limit` 条并告警 `list_date`。
- **过渡期保护**：已安装技能不认识 `open --collect` 时（`_skill_supports_collect` 只读技能 CLI 源码），开跑前自动退回旧流程并告警 `skill_unsupported`；补齐则直接拒绝并说明原因。

### 5.2 技能侧（brain 仓库 `D:/Code/project/envi/brain/skills/content/wechat-content`，未提交、未同步）

| 文件 | 现场状态 | 说明 |
|---|---|---|
| `scripts/client/wechat_open_article.ps1` | **写了大部分，中途停止，未交报告** | 1512 → 2569 行（+1345/−235），停工时语法解析 0 错误。已出现的函数：`Get-ProfileIdentity`、`Get-AccountCardCandidates`、`Invoke-OpenAccountFlow`、`Invoke-SafeBackToSearch`、`Invoke-Collect`、`Read-CollectPlan`、`Write-CollectOutput`、`Find-TitleByScrolling`、`Wait-MenuCopyItem`、`Wait-ClipboardUrl`、`Write-UiaProbe` 等；7 个错误标记、`-Collect`/`-ProfileTitle`/`-AllowScrollDown`/`-NoTop`、`open_ms/copy_ms/close_ms` 均已在文件里。**是否全部写完、与 §4 是否逐项一致，没人核过。** |
| `scripts/wechat_content.py` | 改了一部分 | +83 行，已加 `--collect` 等新参数；未交报告，需跑 `py_compile` 与 `open --help` 确认 |
| `scripts/client/wechat_search_client.ps1` | **未改** | 错误标记、`--no-text` 不回落读全文、落地页有界重试、`Test-SearchPage` 词元匹配、`Open-SearchFromMain` 轮询 5000→4000ms 都没做 |
| `SKILL.md`、`references/client-channel.md` | **未改** | 新参数、错误标记表、§8 新章节都没写 |

已安装副本 `~/.zcode/skills/wechat-content` **仍是旧版**（与 brain 源有 2 个文件不同），线上行为未变。

### 5.3 测试数字

- 停工前最后一次：客户端相关 6 个测试文件 306 个中 305 通过，1 个失败已定位并修复（退回旧流程后 `health["flow"]` 仍报新流程），**修复后的结果见本文末尾「停工验证」**。
- 项目侧子 Agent 交付时跑的全量：2277 passed（在那之后又加了测试与两处改动）。

## 6. 上次停工时的续做计划（历史）

1. **技能主脚本核对**（`wechat_open_article.ps1`）：按 §4 逐项核——参数名、返回字段名与取值、`stopped_because` 的 5 个取值、每篇 result 的 `index` 从 0 起且等于输入下标、批量中途 fatal 不补造条目、`-NoTop` 语义、身份三态；再核 §7 的「条件等待默认值」是否都落了。保留昨天那处「取链接走 UIA」的未提交修复。
2. **技能侧剩余**（原任务书要点）：
   - `wechat_search_client.ps1`：7 类失败文本加标记（保留原中文）；`--no-text` 快路径不再回落 `Wait-SearchPage`；落地页输入改成有界循环（最多 3 次：OCR 定位输入框 → 点击 → Ctrl+A → 粘贴 → Enter → 等标签标题 ≤3000ms）；`Test-SearchPage` 改词元包含；`Open-SearchFromMain` 轮询 4000ms。
   - `wechat_content.py`：确认 `--collect` 分支按 §4.3 拼 PS 参数（`-Collect -Account -CollectPlan -CollectOut`）；失败时把含 `WX_` 的 stderr 行放到错误文本最前面；`cmd_search` 同样。
   - `SKILL.md` 与 `references/client-channel.md`：补 `open --collect`、`--batch` 新参数、错误标记表、§8（身份校验 / collect / 条件等待 / 待真机验收项）。文档写「怎么做」，未验证的写明。
   - 每改完一个文件：PS1 做语法解析（不执行），Python 跑 `py_compile` 与 `--help`。
3. **同步技能副本**：把 brain 源整目录复制到 `~/.zcode/skills/wechat-content`（排除 `.env`、`__pycache__`），`diff -rq` 对账到两侧一致。同步后 `_skill_supports_collect()` 应为 True，新流程才真正启用。
4. **集成复查**：全量 `python -m pytest tests/ -q`；用假数据走一遍 `client_collect` 的命令行拼装；清理测试副产物（根目录 `_tmpr12b29_prompts.txt`、`tests/_tmp_refetch_test.json` 先看内容再定去留）。
5. **真机验收**（§7，需要用户在场）。
6. **验收通过后**：删除 `monitors/wechat_client.py` 里的旧流程（`legacy` 分支与对应测试）、把本文的估算换成实测并归档；清理仓库根目录 80 多个 `_tmp_*`；再谈提交。

## 7. 真机验收清单（需要用户：微信从托盘真实点开、停在任意公众号主页、运行期间不动键鼠）

先跑只读探针，再跑带计时的首跑，最后做一次故障注入。

PowerShell 单号探针示例。查询账号需已在订阅名单内，运行完恢复当次会话的探针开关。

```powershell
python scripts/wechat_skill.py check
$previousWechatUiaProbe = $env:WECHAT_CLIENT_UIA_PROBE
$env:WECHAT_CLIENT_UIA_PROBE = '1'
try {
    python monitors/run.py --mode wechat-client --names '<已订阅的公众号显示名>'
} finally {
    $env:WECHAT_CLIENT_UIA_PROBE = $previousWechatUiaProbe
}
```

| 步骤 | 命令 / 动作 | 通过判据 |
|---|---|---|
| 0 预检 | `python scripts/wechat_skill.py check`；`WECHAT_CLIENT_UIA_PROBE=1` 跑一次单号预览 | 日志 `flow=collect`；`%LOCALAPPDATA%\wechat-content\logs\uia_probe_<账号>.txt` 生成 |
| 1 身份 | 三个号各跑预览：`python monitors/run.py --mode wechat-client --names <号>` | 每号 `identity=ok`；计划清单条数与人工数的长文数一致（贴图、付费不计） |
| 2 进错号注入 | 临时把某个订阅名改成一个「第一张卡是别的号」的词再跑 | 报 `WX_IDENTITY_MISMATCH 进了「X」，期望「Y」`；不写 seen、不产条目 |
| 3 首跑计时 | 新号或隔离状态：`python monitors/run.py --mode wechat-client --names <号> --apply` | 取满 20 篇；健康度耗时段有数；与基线 2–3 分钟对照（**结果如实记录，不达标就调参重测**） |
| 4 成功率 | 同一批号连跑 10 次 | ≥9 次整轮无异常 |
| 5 补齐 | `python monitors/run.py --client-backfill --names <号> --since <日期> --until <日期>` 先预览、对数，再加 `--apply`；可用 `WECHAT_CLIENT_BACKFILL_STATE` 隔离验收断点 | 计数与人工一致；Ctrl+C 后以同一范围续跑，已写入断点的链接直接复用，未交接任务恢复；完整清单的 `done` 最终为 true |
| 6 错号终检 | 确认 `monitors/.wxclient_identity_mismatch.json` 在正常情况下不生成 | 正常号 0 拦截；日志无 `[identity-block]` |
| 7 UIA 探针结论 | 读 `uia_probe.txt` | 列表卡片是否直接带链接 / 网页内容是否进 UIA——决定要不要做「不打开文章取链接」 |

验收重点包括主页标签标题是否恒等于完整账号名、实际点击间隔 60/50/120ms（移光标/按住/抬起后）与菜单 1500ms、剪贴板 1000ms 轮询上限的稳定性，以及相邻屏是否至少重叠两条。跨屏对齐失败时检查 `gap_risk`。

## 8. 风险与未验证项

- **collect 契约完全没见过真实数据**：技能侧是照书面契约写的，项目侧也是。
- **身份拦截默认开，作用于所有微信来源条目**：订阅名与页面号名不一致又没配别名的号会被整号拦截（不总结、不进重试队列，留痕在 `monitors/.wxclient_identity_mismatch.json`）。先用现有两个订阅各跑一篇确认。
- **mp 页身份字段只在 2 个同代模板上验证过**；墙页、旧模板、已删除页是否带 `var nickname` 不确定。取不到身份时终检按「未知」放行。
- **列表的相对日期头（今天/昨天/星期几）在真实数据里读不到**：顶部条目靠「按最新纳入」兜底，精确范围靠抓到正文后的终筛。
- **跨屏合并与分块续取**（`--no-top`）依赖技能侧的视口语义，未实测。
- 「不打开文章直接取链接」的大提速**未验证**，取决于 §7 第 7 步的探针结论。

## 9. 上次停工时的运维状态（历史）

- 现在跑 `python monitors/run.py --mode wechat-client --apply`：技能副本是旧版 → 自动走旧流程，健康度带警告 `skill_unsupported`，行为与 12-11 相同。
- `--client-backfill` 在技能同步前会被拒绝并提示先更新技能。
- 强制走旧流程：`WECHAT_CLIENT_FLOW=legacy`。
- 没有任何提交/推送：项目仓库 9 个文件有未提交改动 + 5 个新测试文件；brain 仓库 2 个文件有未提交改动（其中 `wechat_open_article.ps1` 含昨天那处修复）。

## 停工验证（2026-12-12，主会话停工前）

| 检查 | 结果 |
|---|---|
| 全量 `python -m pytest tests/ -q`（后台跑，启动于下面这项修复之前） | 2285 passed，1 failed——失败的就是下面那条，属修复前状态 |
| 修复后重跑受影响的 6 个测试文件 | **306 passed**。`ClientRunner` 的子类只出现在 `test_wechat_client_flow_dispatch.py`，其余测试不受这两处改动影响 |
| 修复内容 | 退回旧流程后 `health["flow"]` 如实报 `legacy`；对应测试的断言从「恰好一次 legacy」改成「没走 collect、走的是 legacy」（旧流程拿到空的批量列表时会自己再读一次主页，行为本身是对的） |
| `wechat_open_article.ps1` | 语法解析 errors=0；LF + 单 BOM |
| `wechat_content.py` | `py_compile` 通过；`open --help` 已列出 `--collect`、`--collect-plan`、`--collect-out`、`--profile-title`、`--allow-scroll-down`、`--no-top`、`--max-scroll-down`；LF + 单 BOM |
| 已安装技能能力 | `_skill_supports_collect()` = False → 交接期默认流程会自动退回旧流程 |

**全量测试在上述修复之后没有完整重跑**；续做时第 6 节第 4 步先跑一次。本次没有任何真机运行：微信全程在托盘，所有依赖真实窗口的行为都未验证。

## 续做结果（2026-12-12，离线验收）

- Windows PowerShell 5.1 通过两个客户端脚本的 AST 解析。用模拟窗口执行真实函数，覆盖近似账号名错号拦截、OCR 身份回退、搜索词完整匹配、`collect` 日期停止及逐屏文件、批量跳过空标题后保留下标、`--no-top` 和中途终止。
- 从项目 `client_collect` 调到已安装技能的 Python CLI，用模拟 PowerShell 核对中文计划、`-Collect -Account -CollectPlan -CollectOut -TopMost`、`WX_IDENTITY_MISMATCH` 透传及临时文件清理。Python 编译和 CLI 参数检查通过。
- 全量 `python -m pytest tests/ -q` 为 **2289 passed，15 warnings**。新增回归覆盖补齐待交接任务断点重放、截断扫描保持断点未完成，以及正文重试沿用原补齐范围。
- 本次验收对应的 `wechat-content` 技能源版本是 brain 提交 `02c6c2e1375c9044d2c0986d78f6502ca4fa2e0d`。源与 `~/.zcode/skills/wechat-content` 的 15 个受同步文件逐字节一致。同步保留上一轮 UIA 取链接修复，覆盖前已创建本机副本备份。`_skill_supports_collect()` 为 `True`，默认流程为 `collect`。
- `scripts/wechat_skill.py check` 确认识别两份技能。若 Codex 子进程遇到 `WinError 10106` 或 Windows PowerShell 报 `8009001d`，在当前 PowerShell 进程补入 `SystemRoot=C:\Windows`、`WINDIR=C:\Windows`、`ComSpec=C:\Windows\System32\cmd.exe` 后重试。本轮补齐后两类错误均消失，技能窗口探针返回 `weixin=[]`、`appex=[]`。
- `done` 表示当前范围的链接清单已取完。已取链接随断点保存正文待交接任务，正文处理交回后清理该任务；中断在一批内部时，该批尚未写入项目断点的链接可能重取。缺日期、`gap_risk`、页数或条数上限截断时继续保留未完成状态。
- 真机留给新会话。先做 §7 的窗口预检和三号只读预览，再核 20 篇首跑计时、十轮成功率、补齐中断恢复与 UIA 探针。旧流程可用 `WECHAT_CLIENT_FLOW=legacy` 回退。项目与技能的提交和远端版本以各自 Git 记录为准。

## 真机验收记录（2026-12-12，哥飞只读首轮）

命令：`WECHAT_CLIENT_UIA_PROBE=1 python monitors/run.py --mode wechat-client --names '哥飞'`（无 `--apply`，未改 state；微信主窗口真实前台）。

通过项：

- `wechat_skill.py check` 识别到 wechat-content 与 selfmedia-backend。
- `flow=collect`；`identity=ok`（UIA 探针里主页标题即「哥飞」）；技能调用 7 次。
- 时延：搜索 9s / 清单 20s / 恢复 1s，collect 26.7s、整轮 32.6s。首跑 20 篇取链接的 ≤60s 判据仍未测。
- UIA 探针落盘 `%LOCALAPPDATA%\wechat-content\logs\uia_probe_哥飞.txt`：列表卡是 Button，名字含标题与阅读/赞；日期头（今天/昨天/星期几）在 UIA 里可读；**没有逐条 URL/Hyperlink**，故「不打开文章直接取链接」不可行。

未通过项（§7 第 1 步：计划 12 篇 vs 人工 14 篇）：

1. **付费误判**：12-12 文章《【哥飞SEO教程】付费提交AI导航站值不值？我用utm算了三家的账》被标 `paid`（`付费跳过 1`），未进计划。技能 `wechat_open_article.ps1` 的 paid 判定取卡片顶部 ±110px 内任意含「付费」的 OCR 行，标题自身命中；该号会每轮永久跳过这篇。修法需先确认真实付费卡 badge 的 OCR 位置（在标题组内还是 meta 行），再收紧判定。
2. **漏条**：12-10《年入1030万元的开源公司，没有销售团队》在 UIA 探针清单里，但 12 屏 collect 结果没有它（该文 12-11 已有笔记，本次未造成丢失）。同时 `gap_risk` 报 10/12 对相邻屏对齐存疑；12 屏只拿到 13 条、约 1 条/屏，`scroll_steps=4` 时屏间可能越过整张卡。
3. 另：哥飞 `wxclient` baseline 只有一条 9-28 旧标题，增量边界永远到不了，每次扫满 12 屏并报 `collect_cap`（符合设计告警，但基线需要重建）。

未跑：十轮成功率、`--apply` 取链接/首跑计时、`--client-backfill`、错号注入。

### 后续诊断与修复（同日）

- **付费误判已修**：按用户提供的财联社付费卡截图（标题行右侧「付费」小标签，meta 行为「付费 13 赞 10」），把技能 `wechat_open_article.ps1` 的 `paid` 判定从「卡片顶部 ±110px 内任意含『付费』」改成「卡片 meta 区（标题最后一行下方 100px 内）匹配 `付费\d+`」，并把 `付费` 纳入 `hasMeta`，避免只带付费计数的卡被丢。brain 源与本机副本已同步，SKILL.md 与 [wechat-client-monitor](../../references/wechat-client-monitor.md) 已改。重跑哥飞预览：`待取 12 → 13`，那篇《…付费提交AI导航站…》进入计划第 1 条，`付费跳过` 消失。真实付费卡尚未在真机重验，但 `付费13赞10`/`付 费 1 3 赞 1 0` 的正则验证通过，meta 行距标题约 48px，落在新窗口内。
- **漏条根因已定位（未修）**：用 `scroll_steps=4` 复跑哥飞 collect，逐屏数据为 `屏1=[今天, 昨天]` → `屏2=[昨天, 星期三]`，12-10《年入1030万元…》在两次 OCR 之间被整张跳过，**OCR 从未看到它**，不是解析过滤。另：该 UI 的可视区约 885px、一张卡高 584px，一屏最多容纳 1–2 条，`_find_overlap` 要求的「连续 2 条重叠」结构上做不到，所以 10/12 对相邻屏都报 `gap_risk`——这个告警在当前布局下是噪声，同时漏条也不会被它兜住。
- **下一步建议（待拍板）**：把 collect 的清单读取从 OCR 换成 UIA——真机探针显示 UIA 里有完整卡片标题、相对日期（今天/昨天/星期四）和阅读/赞，且包含视口外已加载的卡片；逐条 URL 仍取不到（无 Hyperlink）。UIA 读列表可同时解决 OCR 漏读、日期缺失和跨屏对齐，代价是要重写 `Invoke-Collect` 的读取层并补离线测试。低成本临时方案是 `scroll_steps=2` + 提高屏数，但仍无重叠保证、耗时翻倍，只能缓解。

## 2026-12-13 UIA 升级与哥飞补抓（已验收）

### 技能侧（brain `wechat-content`）

- **collect 默认 UIA 读清单**：新增 `Get-UiaRoot` / `ConvertFrom-UiaCardName` / `Get-UiaCollectScreen` / `Wait-HomeUiaChanged`。
  - 卡片 = ClassName 含 `article-item` 的 Button，Name = 完整标题 + `阅读/付费 N 赞 M`；标题取最后一个「空白+阅读|付费+数字」之前的部分，`付费N` 才判 paid。
  - 日期 = 独立 Text 节点，按 **UIA 树顺序**接龙；不按 Y 排序（新卡刚加载时 Y 是过渡值，曾把新卡插到旧卡之间）。
  - 每次返回**已加载的全部卡片**（含视口外、IsOffscreen=true），首次读不到卡片/贴图才回退 OCR（`read_mode=ocr`）。
  - 逐屏只输出「上一屏尾 2 条 + 新增」，`y` 改为屏内顺序号；`item_total` 为去重条数；timings 增加 `uia_ms`。
- **批量取链接（真机暴露的 5 个问题一并修）**：
  1. 标题匹配：`Normalize-Title` 补 `〖〗`；UIA 完整标题 vs OCR 截断标题的相似度会低于 0.75，12 字前缀包含也会因括号失配。
  2. 回顶：`Scroll-HomeToPage` 分批上滚 40 格，直到「首卡标题+Y 不再变化」；头像/页签是吸顶的，不能当判据，首卡 Y 单独也不可靠（UIA 只见过已加载窗口）。
  3. 滚轮前 `Ensure-Foreground`：否则滚轮发给 ZCode，页面不动会被误判到顶/到底。
  4. UIA 定位：`Find-UiaArticleCard` 在已加载卡里按标题匹配；未加载就向下滚 4 格再读 UIA（最多 30 轮），命中后滚进视口、点标题区（0.7 卡高），OCR 定位保留为回退。
  5. 同窗口关文章：微信 4.x 把文章导航在同一标签页，Ctrl+W/× 会关掉整个窗口。`Close-CurrentArticle` 在文章窗口==主页窗口时，点文章页作者的公众号名链接（`wx_tap_link`/`wx_follow_nickname`）回主页；`微信公众平台`/`微信` 通用标题不参与点错篇判定；点一次没打开会再点一次。
- 项目侧只加了一个回归测试（UIA 尾 2+新增、顺序 y 的合并），全量 `pytest` **2290 passed**。
- **调用顺序依赖已去掉（2026-12-13 真机验证）**：`open --account` / `open --collect` 默认先自动搜索目标号，项目入口传 `--assume-search` 跳过重复搜索；PS 守卫在结果页查询词与目标号不符时拒绝点卡。真机：在「哥飞」结果页直接 `open --account 财联社`，自动重搜后 `identity=ok`。

### 真机结果

- **哥飞预览**：`identity=ok`，12 屏 20 条（含此前漏掉的 12-10），`gap_risk` 为空，collect 约 16s、整轮约 30s。
- **哥飞补抓**（`--client-backfill --since 2026-11-20 --until 2026-12-09 --apply`）：17/17 全部取到链接，断点 `剩 0`；连同增量已取的 2 篇，共 **19 篇**在 `monitors/pending_summaries.json` 等待总结。复制菜单偶发抖动（「⋯」里没拿到链接）靠重试通过，最后一篇重试 3 次。
- 仍未重验：真实付费卡在线上流程中的表现（规则与截图一致）、`--client-backfill` 中断续跑、十轮成功率、>40k 多块源。`collect_cap` 告警仍会出现——哥飞 baseline 只有一条 9-28 旧标题，属于预期告警。

## 补齐模式规范（2026-12-13）

- **默认**：不传 `--since` = 最近 30 天（`WECHAT_CLIENT_BACKFILL_DAYS`，环境变量可改）。
- **时间轴**：`--since 1m/2m/3m/6m/1y`（日历月/年，`1q`=3 个月；也支持 `N/Nd` 天、`N月`、`N季度`、`半年`、`一年`）。按“同一天”回退，目标月没有该日取月末。
- **last**：该号**最新一篇已落盘笔记**的发布日期（不是上次运行日期），需 `--names`；多号取各号最新笔记里最早的那个。`--until` 默认今天。
- **缺口审计**：`last` / 默认 30 天在开跑前比较笔记日期，取“边界前最后一篇笔记 → 边界”这段空档；≥7 天只打印建议的 `--since/--until`，不自动扩范围。显式 `--since` 视为用户指定起点，不告警。
- **续跑**：`last` 解析后打印具体日期；重跑请直接用该日期，否则期间落新笔记会让范围漂移、断点重置。
- **全量**：客户端受 200 屏封顶，全量走 `--weread-backfill` 或后台；客户端只承诺最近一段。
- **实现**：`shared/note_dates.py`（笔记日期/空档）、`parse_since` 扩展、`run.py` 解析与审计；测试 `test_note_dates.py`、`parse_since` 参数化、backfill 集成测试。
- **真机**：`--since last` → 2026-12-11，空档提示 2026-09-29～12-10（73 天）；默认 30 天 → 11-13 起，空档提示 9-29～11-12（45 天）。
