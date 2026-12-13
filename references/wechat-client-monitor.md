# 微信公众号客户端监控（wechat-client）

> 入口是 `python monitors/run.py --mode wechat-client --apply`。需要已登录且可操作的 Windows 微信主窗口、
> `wechat-content` 技能和独占前台。运行期间暂停使用鼠标键盘。该入口独立于 `auto`、并行模式和自动调度。
>
> 2026-12-12 改造已通过离线验证与本机技能对账。新版默认 `collect`，真机结果待验收。
> 当前用法见 §0.2 和 §2，2026-12-11 的真机样本按旧流程记录。

## 0. 2026-12-11 实测记录与验收状态

已实测通过：

- `search --query 中金点睛 --via client --rounds 1`：搜一搜结果页正常打开（账号 tab，`articles=0` 属预期）。
- `open --account 中金点睛`：点账号卡进入主页；**注意**结果页顶部也有同名搜索建议，
  必须选“下方 120px 内有‘篇原创内容’”的那一行，不能点第一条。
- 主页首屏：大图推荐卡可能只露出 1 篇；`open --list` 返回 1 篇。
- `open --scroll-page 1`：返回 4 条，其中 3 条是后续文章（中金：美联储… / 输入性涨价… / 物价数据点评）。
- `open --title "<首篇>" --copy-url --close`：复制到真实 mp 链接
  `https://mp.weixin.qq.com/s/7mCT4Woh5jycsuejzGLHoQ`，`closed=true`、`homepage=true`。
- `verified=false`：标题是 OCR 文本（带空格/错字），用标题前缀校验文章页会假阴性；
  监控只硬校验 **合法 mp URL + closed + homepage**，`verified/opened` 仅作诊断。

未通过 / 待验收：

- 用 `discover_wechat_client` 自动跑时，遗留的公众号主页 AppEx 会和新搜一搜窗口抢前台，
  导致 `search` 的 `Read-SearchText` 报“微信窗口已失去焦点”。
  已加：`ClientRunner.prepare()` 开跑前关闭旧 AppEx；`Get-WechatWindow` 前台窗口优先。
- `monitors/run.py --mode wechat-client --apply` 尚未完整跑过一次“首跑基线 + 增量取 URL + 抓正文入队”。
- **2026-12-11 复测（搜一搜读文已修）**：落地页/结果页的搜索框在提交后仍持焦点时，
  `Ctrl+A/Ctrl+C` 只复制到输入词（`中金点睛`=4 字，低于 20 字阈值），`Read-SearchText`
  三轮后误报“失去焦点”。技能已改为短文本时先 `Tab` 移焦再复制整页，并把
  `Wait-SearchPage` 轮询上限 4.5s→7s；**brain 源 `skills/content/wechat-content` 与
  `~/.zcode/skills/wechat-content` 已同步**。
- **2026-12-11 收口（open --account 选卡已修）**：OCR 会漏掉搜索结果里绿色高亮的账号标题
  （实测「哥飞」只认出顶部搜索框），旧逻辑因此点到搜索框/下拉项（曾点「哥飞」进「哈哈哥飞」）。
  现在：候选只在筛选条下方取，优先精确等名；标题 OCR 缺失时用**首卡描述行**做锚点
  （整卡是链接，描述行最长最稳，并要求上方 180px 内有「篇原创内容」）；点击前
  `Ensure-Foreground` + `Tab` 收起下拉；第二下点击前先确认页面仍停在搜一搜，避免点到主页文章。
- **2026-12-11 快路径（--no-text）**：搜索/ensure-search 可用 UIA 顶层 `Document` 的
  `Name`（结果页「查询词 - 账号 - 搜一搜」）校验页面，跳过 `Ctrl+A/C` 读全文；监控默认走该路径。
  每号结束（成功/失败）在 `finally` 调 `open --restore-search`，最多关 3 个非搜一搜标签
  （文章/主页），只留搜一搜页给下一个号复用；`open --close-tab` 仍可手动关单个主页标签。
- **实测（2026-12-11 10:52–10:56）**：全量 2 号 **27.5–27.7s**（冷启动关掉搜一搜窗口后同样 27.6s），
  单号约 10s；该数据是 `close-tab` 版本实测，现每号收尾改为 `restore-search`（多一次 UIA/关闭判断，
  预计 +0.3–1.5s/号，待下次全量复测）。中金点睛首跑基线 4 篇、哥飞首跑基线 1 篇
  （首屏大图置顶块只识别到 1 篇），两号增量均 0 新文。哥飞基线已写入 `wxclient:` 条目。

当前验收步骤见[改造交接](../docs/plans/PLAN-20261212-wechat-client-optimization.md) §7。

### 0.1 2026-12-11 晚间：财联社/九边实机与列表读取规则

**验证结果**：哥飞「截止 2026-11-20」纯计数 **18/18** 与人工口径一致；九边「前 20 篇」**20/20**；
财联社「前 20 张卡」可稳定读出。首跑 20 的自动链路仍需一次干净前台验收（见 §8 末尾）。

本轮修掉的技能层缺陷（brain 源与 `~/.zcode/skills/wechat-content` 已同步）：

- **批量标题拼接**：PS 5.1 的 `ConvertFrom-Json` 不枚举顶层数组，`@()` 后 `[string]` 强转会把
  多篇标题按空格拼成一条（“两篇变一条”）。已改为变量接收后逐项收集。
- **视频号同名卡**：搜一搜结果页里公众号卡（“财联社 媒体 / 13303篇原创内容”）下面就是同名
  视频号卡（“财联社 / 9986条视频”）。旧逻辑精确等名只命中视频号卡 → 点进视频号页。
  现在按**卡片上下文**分类：含「视频号/N条视频」跳过，含「公众号/篇原创内容」才点；分区头
  （“- 账号/百科/问一问”）排除。财联社实测已能进文章列表主页。
- **主页判定**：财联社主页没有「关注」tab（实为 全部/贴图/文章/视频号），`Test-HomePageLines`
  改为 全部+文章+（关注|贴图|视频号 任一）。
- **关闭文章回主页**：列表滚到下方时「全部/文章」行会滚出视口，改为回顶部复判后再确认。
- **最大化窗口**：内嵌页在最大化时按 2x 渲染、OCR/点击整体偏移；新增 `Normalize-Window`
  在操作前把窗口收回到屏幕 70%×85%。
- **搜一搜落地页点击**：输入框位置随窗口/DPI 变化，固定“窗口中心”会点空；改为 OCR 找最左侧
  「搜索」占位文字定位，并保留一次重试。
- **账号 tab 切换**：结果页默认停「全部」，先切「账号」tab 再点卡；tab 行未渲染时轮询等待。

**主页列表读取规则（2026-12-11 新增）**：

- **多行标题合并**：同列、纵向相邻（≤55px）的 OCR 行合并成一张卡片，避免长标题被拆成碎片
  （哥飞实测漏抓 1 篇的根因）。
- **贴图跳过**：同一行左右两列（2 列网格）的卡片标记 `image_post=true` 并跳过——用户口径
  “贴图不算长文”。
- **付费跳过**：卡片 meta 行（标题下方 100px 内）出现「付费N」（如「付费 13 赞 10」）→
  `paid=true`，调用方直接跳过不打开；标题里正常出现「付费」二字（如哥飞 2026-12-12 篇）
  不算。监控健康度会打印「付费跳过 N」。
- **日期归属**：日期是列表里的**分组头**（今天/昨天/前天/星期X/N天前/N月N日），不是卡片自带。
  取卡片**上方最近**的日期头（≤800px）；头部滚出视口时日期为空（计数按卡片顺序，不受影响）。
- **增量滚动**：`open --scroll-next` 原地向下滚一屏、不回顶部（`--scroll-steps` 默认 4），
  避免翻页时“上移下移”和发帖位移导致的错位；`open --scroll-page N` 保留“回顶部再定位”语义。

## 0.2 2026-12-12 改造（2026-12-13 真机验收）

项目和技能已完成联调并真机验收（哥飞：12 屏/20 条，`gap_risk` 为空；客户端补抓 11-20～12-09 共 17 篇链接全部取到）。`collect` 先核对主页身份、滚屏采集清单、合并跨屏条目，再按计划批量取链接。日常计划遇到已见边界停止选文，首跑最多选 20 篇。历史状态机和排障记录可在 §3、§4 查阅。新流程的接口、离线证据和真机清单见[改造交接](../docs/plans/PLAN-20261212-wechat-client-optimization.md)。

- **清单读取默认 UIA**（技能返回 `read_mode=uia`）：卡片是 UIA Button，标题完整、`阅读/付费 N 赞 M` 在 Name 里；日期取独立 Text 节点，按树顺序接龙；一次能读到已加载但滚出视口的卡片。逐屏只返回「上屏尾 2 条 + 新增」，`y` 是屏内顺序号，调用方按标题重叠合并。UIA 首次读不到卡片时自动回退 OCR。
- **批量取链接**：先 UIA 定位（`Find-UiaArticleCard`，未加载就向下滚 4 格再读，最多 30 轮），命中后把卡滚进视口、点标题区；UIA 找不到才回退 OCR。文章与主页同窗口时，关闭走文章页作者的公众号名链接回主页（不 Ctrl+W，避免关掉整个窗口）。回顶以「首卡标题+Y 不再变化」为准，滚轮前确保窗口在前台。
- **调用顺序**：项目入口在 collect/open 前已经搜索，向技能传 `--assume-search`；直接调技能 CLI 时 `open --account` / `open --collect` 会先自动搜索目标号，不再依赖上一个搜索页。PS 守卫在结果页查询词与目标号不符时拒绝点卡。
- 健康度自报 `flow=`（实际走的流程）；技能副本过旧时带警告 `skill_unsupported`，并自动走旧流程。
- 抓到正文后的错号拦截默认开（`WECHAT_IDENTITY_GATE=0` 关）：页面号名与订阅名/别名不一致的文章不总结，留痕 `monitors/.wxclient_identity_mismatch.json`。
- `--client-backfill --names <号> --since <日期> [--until <日期>]` 按日期预览。带 `--apply` 后取链接并交接正文，断点保存已取链接与待交接任务。预览和真机操作均需微信前台。
- **补齐模式（2026-12-13）**：
  - 默认：不传 `--since` → 最近 30 天（`WECHAT_CLIENT_BACKFILL_DAYS`，环境变量可改）。
  - 时间轴：`--since 1m/2m/3m/6m/1y`（日历月/年，`1q`=3 个月；也支持 `N/Nd` 天、`N月`、`N季度`、`半年`、`一年`）。
  - 补到上次记录：`--since last` = 该号**最新一篇已落盘笔记**的发布日期（不是上次运行日期；需 `--names`）。多号时取各号最新笔记里最早的那个；`--until` 默认今天。
  - 补齐全部：客户端受 `WECHAT_CLIENT_BACKFILL_SCREENS`（默认 200 屏）封顶，只适合最近一段；全量走 `--weread-backfill` 或后台通道，不要拿客户端 `--since` 写很久以前当“全量保证”。
  - 缺口审计：`last` / 默认 30 天开跑前比较笔记日期，若边界前有空档，只打印建议的 `--since/--until`，不自动扩范围；显式 `--since` 视为用户指定起点，不告警。
  - `last` 解析后会打印具体日期；重跑/续跑请直接用该日期，否则期间落了新笔记会让范围漂移、断点重置。

## 1. 前置条件

1. Windows 10+，微信桌面客户端已登录，主窗口可见（不能只在托盘）。
2. 已安装 `wechat-content` 技能（`~/.zcode/skills/wechat-content`），含 2026-12-13 的
   UIA collect / 批量取链接定位能力（`read_mode` 字段可自检）。
3. 运行前把微信主窗口留在前台；运行期间不要移动/遮挡/调整窗口，不要操作鼠标键盘。
4. 订阅名单仍是 `monitors/subscriptions.json` 的 `wechat` 列表；账号名用于搜一搜定位，
   必须是微信里能搜到的显示名。

## 2. 命令

```powershell
# 预检（不点击）：技能安装位置 + 微信窗口
python scripts/wechat_skill.py check
python "$env:USERPROFILE/.zcode/skills/wechat-content/scripts/wechat_content.py" check --json

# 首跑：跨屏收集最近 20 篇候选并抓链接和正文
python monitors/run.py --mode wechat-client --apply

# 首跑仅建首屏基线
python monitors/run.py --mode wechat-client --apply --client-baseline-only

# 只跑某个号（调试/单号验收）
python monitors/run.py --mode wechat-client --apply --names 中金点睛

# 预览（不抓正文/不落 state）
python monitors/run.py --mode wechat-client

# 按日期补齐预览。对数后用同一日期范围加 --apply
python monitors/run.py --client-backfill --names '<号>' --since '<起始日期>' --until '<结束日期>'

# 补到上次记录（=该号最新笔记日期；开跑前会做缺口审计，只告警）
python monitors/run.py --client-backfill --names '<号>' --since last

# 时间轴：最近 3 个日历月 / 半年 / 一年
python monitors/run.py --client-backfill --names '<号>' --since 3m
```

> **注意**：客户端模式的“预览”仍会真实操作微信窗口（搜索、点账号卡、翻页），只是不写 state；
> 运行期间同样不能使用鼠标键盘。

单号人工 spike（不进监控）：

```powershell
$wechatContentCli = "$env:USERPROFILE/.zcode/skills/wechat-content/scripts/wechat_content.py"
python $wechatContentCli open --account '中金点睛' --json
python $wechatContentCli open --list --json
python $wechatContentCli open --title '<标题>' --copy-url --close --json
python $wechatContentCli open --scroll-page 1 --json
python $wechatContentCli open --close-window --json
```

## 3. 旧流程状态机（`legacy`）

每个号独立 source key：`wxclient:<share_url 或 mp_id 或 name>`。

- **首跑**（`seen`/`baseline` 都为空）：`search` → `open --account` 取主页，默认跨页抓最近
  `WECHAT_CLIENT_FIRST_RUN_LIMIT=20` 篇：逐篇取 mp 直链、交 `apply_summaries`；URL 已在总结
  登记表的只 mark_seen、不重复入队（存量排除）。`--client-baseline-only` 恢复旧行为：只把首屏
  标题写入 `seen`+`baseline`，不打开文章。
- **增量**：
  1. `search` 打开/复用搜一搜结果页，`open --account` 进主页；
  2. 当前页（第 0 页）找未见标题；遇到 `baseline`/`seen` 标题即为“上次边界”，
     边界后的旧文不再处理；
  3. 只对边界前的未见标题逐篇 `open --title --copy-url --close`；
  4. 每篇关闭后用 `--scroll-page N` 重新定位当前页（关闭可能重置滚动位置），再找下一条；
  5. 当前页无可处理候选且无边界 → `--scroll-page N+1`；达到 `WECHAT_CLIENT_MAX_PAGES`
     （默认 20 页≈400 条）停止并告警。
- **置顶**：标题附近有「置顶」的已见条目不会当作边界（`pinned` 启发式）；
  但首条已见且未标置顶仍按边界处理。
- **只有成功拿到合法 `https://mp.weixin.qq.com/s...` 且 `closed/homepage` 为真才写
  `seen`**；`verified/opened` 仅诊断（OCR 标题常与文章页标题不一致）。失败不写，下次重试。
  连续 2 篇失败中止该号，避免在异常页面上继续点。

item 形状与 weread 同形，直接进 `apply_summaries` 的 `route=article`：

```python
{"source": "wechat", "mp_name": "<账号>", "id": "<url>", "title": "<标题>",
 "publish_time": 0, "url": "https://mp.weixin.qq.com/s/...", "route": "article",
 "category": "<订阅 category>", "sub_name": "<账号>"}
```

正文由既有 `articles/fetch.py` 抓（直连 + 撞墙批量 CDP），入 `pending_summaries`；
落盘仍走 `filter_pending.py` → 子 Agent → `save_pending.py`，不新建落盘路径。

## 3.1 稳定性与吞吐（2026-12-11 P0/P1）

单号执行顺序：

1. **preflight**：`client_check` 校验微信主窗口可见、未最小化、面积 ≥ 450×400；失败直接跳过所有号并给原因。
2. **ensure-search**：枚举所有 AppEx 窗口找搜索结果页（`existing_search`）；同窗口被公众号主页替换时先 `Ctrl+1`、再浏览器后退 `Alt+Left`（`existing_tab` / `back_search`）恢复；都失败才清理遗留 AppEx，再走主窗口搜索框。常驻窗口是后续每个号复用的基础。`WECHAT_CLIENT_CTRL_CLICK=1` 是实验项（默认关）。
3. 每号：`search` → `open --account` → 当前页候选 **一次性批量** `open --batch`（单进程逐篇：点标题 → 轮询文章就绪 → 复制链接 → 关闭回主页 → 用同一次主页 OCR 找下一篇）。
4. 批量结果里的 `items` 直接作为刷新后的主页列表；为空才回退 `_refresh_page`。
5. 结束 `untop` 清除置顶（批量进程被强杀时的兜底）。

6. **UIA 快路径（2026-12-11）**：`search --no-text` / `ensure-search --no-text` 用顶层
   `Document` 的 `Name` 校验页面（结果页「查询词 - 账号 - 搜一搜」），跳过 `Ctrl+A/C`
   读全文；监控默认走该路径。每号收尾见第 7 条（restore-search）。单号搜索约 3–4s。

7. **失败恢复 / 主窗口保护（2026-12-11）**：每号结束在 `finally` 调 `open --restore-search`——
   从活动标签开始最多关 3 个非“搜一搜”标签（文章/主页），遇到搜一搜即停；`Close-CurrentArticle`
   拒绝对微信主窗口（`Weixin`/标题「微信」）发 `Ctrl+W`，避免主窗口被收进托盘；搜索校验失败的
   错误会带**当前标签标题 + 页面首行**，便于定位是标签、主窗口还是输入焦点。

固定等待改条件轮询（文章就绪/菜单出现/关闭回主页）；监控路径 `--skip-text` 不读全文；滚轮间隔 250→60ms。健康度输出新增 `耗时 搜索/主页/取链接`，失败截图与错误文本落在 `%LOCALAPPDATA%\wechat-content\logs\`。

**不再每号关闭 AppEx**：公众号主页和搜一搜常驻同一窗口，关闭会把下一号要复用的搜索页一起关掉。

## 4. 旧流程排障记录（`legacy`）

| 现象 | 处理 |
|---|---|
| `client_available=false`（`weixin=0 appex=0`） | 本轮所有号跳过，不做任何点击；先打开/登录微信重跑 |
| preflight 报“主窗口已最小化/太小” | 恢复微信主窗口、关掉登录/账号浮层后重跑；不会盲点 |
| `search` 找不到主窗口 | 不自动重试点击；看 `%LOCALAPPDATA%\wechat-content\logs\` 的截图，确认微信主窗口 |
| `search` 报“微信窗口已失去焦点” | 已自动重试 2 次（重试前 `ensure-search` + 置顶）；仍失败看证据截图，确认没有其他应用正在前台使用（Chrome/编辑器/视频）——**人在用电脑时不要跑客户端模式**。另：落地页/结果页搜索框持焦时也会误报此句（实际是复制到输入词），技能已加 Tab 移焦重试；仍报则清窗口再跑。 |
| `open --account` 进入了别的号（例：点「哥飞」进「哈哈哥飞」） | 搜索框下拉/子串匹配导致；现已改为筛选条下方候选 + 精确等名 + 首卡描述行锚点。若仍复发，停手 `open --close-window` 清窗口，不要连点。 |
| 单号失败后遗留文章/主页标签，下一号搜一搜报“未确认/失去焦点” | 每号 `finally` 自动 `open --restore-search`（最多关 3 个非搜一搜标签）；错误信息带当前标签与页面首行。仍失败看日志 `UIA_TITLE_MISS`。 |
| 微信主窗口被收进托盘 | `Close-CurrentArticle` 已加保护：绝不对 `Weixin`/标题「微信」发 `Ctrl+W`；目标为主窗口且主页窗口完好时按“无文章可关”跳过该篇，不中止整号；如已隐藏，手动恢复主窗口再跑。 |
| `open --account` 停在搜一搜结果页 | 点到了顶部搜索建议而非账号卡；脚本已改为选“下方 120px 内有原创内容”的行。若仍复发，停手上报，不要连续点 |
| 首屏只返回 1 篇 | 大图推荐卡占满首屏，属正常；用 `--scroll-page 1` 继续看下一页 |
| `open --account` 找不到账号卡 | 该号记 `no_titles` 跳过；确认账号名与当前搜一搜结果页 |
| `open --title` 找不到标题 | 该篇失败；本轮跳过、不写 seen，下次重试；连续 2 篇中止该号 |
| 复制链接为空/不是 mp URL | 同上，不写 seen |
| `closed=false` / `homepage=false` | 立即中止该号（窗口状态未知），运行下一个号前先人工确认微信页面 |
| 主页列表变短/OCR 抖动 | 标题去重弱，可能重复打开；最终由落盘 URL 去重兜底 |
| 微信白屏/窗口尺寸变化 | 立即停手；按 `references/client-channel.md` 重新标定，勿继续跑 |

## 5. 环境变量

默认流程、扫描上限、断点文件、身份校验及旧流程参数统一见[配置说明](config.md)。

## 6. 与 weread 源的关系

- `--mode weread` 保留：需要**无人值守/历史回溯**时仍可用（但需登录态与过码）。
- `--mode wechat-client` 是日常公众号增量的**主用模式**：不需要 weread 登录态/配额，
  但必须前台人工触发。
- 两者不要同时跑；客户端模式会抢焦点，且运行锁（`monitors/.run.lock`）会阻止并发监控。
- 客户端列表**没有精确发布时间/文章 ID**，标题是弱去重键；这是换取“不用 weread”的代价，
  落盘 URL 去重仍是最终兜底。

## 7. 已知限制

- Windows-only；微信版本/缩放变化会让 OCR 坐标失效，先跑技能 `open --calibrate` 重标。
- 首屏可能被大图推荐卡占据。清单扫描上限按首跑/增量与按日期补齐分别配置，超过上限时检查健康度与断点状态。
- **日期不是卡片自带**：取列表分组头（今天/昨天/前天/星期X/N天前/N月N日）；卡片首次出现在屏幕
  顶部而分组头已滚出视口时，该条日期为空。纯计数按卡片顺序，不受影响；按日期截止的采集需要
  相邻屏重复出现补日期，深页仍可能有缺口。
- **贴图与付费**：贴图卡（2 列网格）标记 `image_post` 并跳过，不计长文；付费卡（VIP精选/九点特供等）
  标记 `paid` 后跳过、不打开（正文不可见）。健康度分别打印「付费跳过 N」。
- **同名视频号**：结果页公众号卡下方常有同名视频号卡；现已按上下文排除（视频号/N条视频），
  但若 OCR 同时漏掉两边标签，会进入有界报错而不是盲点。
- `verified/opened` 不能作为硬门槛：OCR 标题带空格/错字，文章页校验会假阴性；以 URL + closed/homepage 为准。
- **取链接走 UIA（2026-12-11 修复）**：窗口较宽时标题栏有两个「×」（标签页 × 与窗口关闭 ×），
  OCR 锚点会选错，导致「…」菜单打不开、整号取链接失败。现优先用 Chromium UIA 的
  `AppMenuButton`（更多）+ 菜单项「复制链接」按矩形点击，OCR 路径仅兜底。
- **托盘恢复的主窗口不接收合成输入**：微信已收进托盘时，程序 `ShowWindow` 恢复的窗口虽可见、
  UIA 正常，但点击/按键无效；需一次真实激活（点任务栏/托盘图标，或开通知中心再 Esc）。
  监控报 `已点击「搜索网络结果」，未找到搜一搜结果窗口` 且窗口是刚恢复的，先按此处理。
- Windows 前台锁：ZCode/编辑器在最前时，脚本的 `SetForegroundWindow` 可能被系统拒绝。
  **运行前把 ZCode 等前台窗口最小化**，只留微信；否则会报“微信窗口已失去焦点”。
- 只读：不发布、不留言、不群发、不做账号池/批量爬取。
- 运行期间不能同时用电脑；建议在你说“跑公众号”时人工触发。

## 8. 新增一个公众号（复用本流程）

标准入口（一条命令）：

```bash
python monitors/run.py --add-wechat "<显示名>" --category "<分类>" --apply
```

它会先查重并写入 `subscriptions.json` 的 `wechat` 列表（同名/别名已在名单则直接跑该号），
然后按 `--mode wechat-client` 跑首跑。分步说明：

1. **确认显示名**：在微信搜一搜按“账号”tab 找到目标公众号，取**账号卡上的显示名**（含空格/符号也算）。
   搜索结果有相近账号时，可从日志确认主页身份和错号拦截结果。
2. **登记 + 首跑**：上面的 `--add-wechat` 命令会写订阅并跑首跑；首跑默认**跨页抓最近 20 篇**
   （`WECHAT_CLIENT_FIRST_RUN_LIMIT`），逐篇取 mp 直链交 `apply_summaries`；URL 已在总结登记表的
   只 mark_seen、不重复入队（存量排除）。只想建基线不抓文章时加 `--client-baseline-only`。
   首跑成功后 `state.json` 会写该号 `wxclient:` 条目（seen/baseline），之后默认只抓新增。
3. **日常**：运行 `python monitors/run.py --mode wechat-client --apply`，查看各号搜索、清单采集与取链耗时。
4. **验收**：日志出现 `[wechat-client] <号>: Ns · 新文 M`、`首跑抓取 20`、`存量跳过 N` 等；
   异常时看 `📊` 健康度与 `%LOCALAPPDATA%\wechat-content\logs\` 证据图。

注意：显示名必须与搜一搜账号卡一致（`aliases` 不参与客户端搜索）；首屏只识别到 1–4 篇是布局
导致的，首跑 20 会跨页补齐；新增号后先单号跑一次，确认能进主页再并入全量。

新版首跑取链与正文交接的现场结果待验收。旧版计数样本可查 §0.1。
