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
