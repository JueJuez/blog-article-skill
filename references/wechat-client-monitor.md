# 微信公众号客户端监控（wechat-client）

> 建立：2026-12-11。数据源是 **Windows 微信桌面客户端** + 跨项目技能 `content/wechat-content`
> 的 client 通道，不再依赖 weread 登录态/过码。入口：
> `python monitors/run.py --mode wechat-client --apply`。
> 这是**人在场、前台**模式：运行期间微信窗口被自动点击，不能同时使用鼠标键盘；不进入
> `--mode auto` / `--parallel` / 自动调度。
>
> **状态（2026-12-11）**：客户端单步链路已实机验证（搜一搜 → 公众号主页 → 列表/翻页 →
> 打开文章复制 mp 链接 → 关闭回主页）；`run.py --mode wechat-client --apply` 的**全自动
> 端到端尚未完成一次完整验收**。最后一次自动跑在 `search` 阶段被遗留 AppEx 窗口抢焦点失败，
> 已补“开跑前清理旧 AppEx + 搜索/主窗口前台优先”，待新会话验证。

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
  **这两处修复尚未复测。**
- `monitors/run.py --mode wechat-client --apply` 尚未完整跑过一次“首跑基线 + 增量取 URL + 抓正文入队”。

新会话验收建议：

1. 微信只留一个已登录主窗口；把 ZCode/编辑器等前台窗口最小化（Windows 前台锁会阻止
   `SetForegroundWindow`，ZCode 在最前时脚本切不过去）。
2. `python scripts/wechat_skill.py check` + `python ~/.zcode/skills/wechat-content/scripts/wechat_content.py check --json`。
3. 单号首跑：`python monitors/run.py --mode wechat-client --apply --names 中金点睛`（应只建基线，无笔记）。
4. 再跑一次同命令：有新增时应逐篇取 URL，日志出现 `[wechat-client] 新文 N`，正文进 `pending_summaries`。
5. 若 `search` 仍报失焦：先执行技能 `open --close-window` 清窗口，再跑；仍失败则停手上报，不连续重点。

## 1. 前置条件

1. Windows 10+，微信桌面客户端已登录，主窗口可见（不能只在托盘）。
2. 已安装 `wechat-content` 技能（`~/.zcode/skills/wechat-content`），含 2026-12-11 的
   `open --list / --scroll-page / --close` 原语。
3. 运行前把微信主窗口留在前台；运行期间不要移动/遮挡/调整窗口，不要操作鼠标键盘。
4. 订阅名单仍是 `monitors/subscriptions.json` 的 `wechat` 列表；账号名用于搜一搜定位，
   必须是微信里能搜到的显示名。

## 2. 命令

```bash
# 预检（不点击）：技能安装位置 + 微信窗口
python scripts/wechat_skill.py check
python ~/.zcode/skills/wechat-content/scripts/wechat_content.py check --json

# 首跑：只建最近 20 篇基线，不产笔记
python monitors/run.py --mode wechat-client --apply

# 首跑但把当前首屏也总结（一次性）
python monitors/run.py --mode wechat-client --apply --client-include-baseline

# 只跑某个号（调试/单号验收）
python monitors/run.py --mode wechat-client --apply --names 中金点睛

# 预览（不抓正文/不落 state）
python monitors/run.py --mode wechat-client
```

单号人工 spike（不进监控）：

```bash
python ~/.zcode/skills/wechat-content/scripts/wechat_content.py open --account "中金点睛" --json
python ~/.zcode/skills/wechat-content/scripts/wechat_content.py open --list --json
python ~/.zcode/skills/wechat-content/scripts/wechat_content.py open --title "<标题>" --copy-url --close --json
python ~/.zcode/skills/wechat-content/scripts/wechat_content.py open --scroll-page 1 --json
python ~/.zcode/skills/wechat-content/scripts/wechat_content.py open --close-window --json
```

## 3. 状态机

每个号独立 source key：`wxclient:<share_url 或 mp_id 或 name>`。

- **首跑**（`seen`/`baseline` 都为空）：`search` → `open --account` 取首屏，
  前 `WECHAT_CLIENT_FIRST_RUN_LIMIT=20` 条规范化标题写入 `seen` + `baseline`，不打开文章。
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

## 4. 失败与恢复

| 现象 | 处理 |
|---|---|
| `client_available=false`（`weixin=0 appex=0`） | 本轮所有号跳过，不做任何点击；先打开/登录微信重跑 |
| `search` 找不到主窗口 | 同上；不要自动重试点击 |
| `search` 报“微信窗口已失去焦点” | 多半是遗留 AppEx/其他前台窗口抢焦点：先 `open --close-window` 清旧窗口，只留一个微信主窗口，并把 ZCode/编辑器最小化后重跑；连续失败停手上报 |
| `open --account` 停在搜一搜结果页 | 点到了顶部搜索建议而非账号卡；脚本已改为选“下方 120px 内有原创内容”的行。若仍复发，停手上报，不要连续点 |
| 首屏只返回 1 篇 | 大图推荐卡占满首屏，属正常；用 `--scroll-page 1` 继续看下一页 |
| `open --account` 找不到账号卡 | 该号记 `no_titles` 跳过；确认账号名与当前搜一搜结果页 |
| `open --title` 找不到标题 | 该篇失败；本轮跳过、不写 seen，下次重试；连续 2 篇中止该号 |
| 复制链接为空/不是 mp URL | 同上，不写 seen |
| `closed=false` / `homepage=false` | 立即中止该号（窗口状态未知），运行下一个号前先人工确认微信页面 |
| 主页列表变短/OCR 抖动 | 标题去重弱，可能重复打开；最终由落盘 URL 去重兜底 |
| 微信白屏/窗口尺寸变化 | 立即停手；按 `references/client-channel.md` 重新标定，勿继续跑 |

## 5. 环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `WECHAT_CLIENT_FIRST_RUN_LIMIT` | 20 | 首跑基线条数（只首屏，不翻页） |
| `WECHAT_CLIENT_MAX_PAGES` | 20 | 单号单次增量最多扫描页数（≈20 条/页） |
| `WECHAT_CLIENT_PAGE_ITEMS` | 20 | 每次 `--list/--scroll-page` 返回候选上限 |
| `WECHAT_CLIENT_MIN_TITLE_LEN` | 8 | 主页候选最短标题长度；短标题会被过滤 |
| `WECHAT_CLIENT_ACCOUNT_GAP` | 3 | 号间停顿秒数 |
| `WECHAT_CLIENT_ARTICLE_GAP` | 2 | 篇间停顿秒数 |
| `WECHAT_CLIENT_MAX_ARTICLE_FAILS` | 2 | 连续失败多少篇中止该号 |

## 6. 与 weread 源的关系

- `--mode weread` 保留：需要**无人值守/历史回溯**时仍可用（但需登录态与过码）。
- `--mode wechat-client` 是日常公众号增量的**主用模式**：不需要 weread 登录态/配额，
  但必须前台人工触发。
- 两者不要同时跑；客户端模式会抢焦点，且运行锁（`monitors/.run.lock`）会阻止并发监控。
- 客户端列表**没有精确发布时间/文章 ID**，标题是弱去重键；这是换取“不用 weread”的代价，
  落盘 URL 去重仍是最终兜底。

## 7. 已知限制

- Windows-only；微信版本/缩放变化会让 OCR 坐标失效，先跑技能 `open --calibrate` 重标。
- 主页首屏约 20 条；首屏可能是 1 张大图推荐卡 + 下文，增量靠逐页扫描，单次安全上限 20 页；更早历史不做回溯。
- `verified/opened` 不能作为硬门槛：OCR 标题带空格/错字，文章页校验会假阴性；以 URL + closed/homepage 为准。
- Windows 前台锁：ZCode/编辑器在最前时，脚本的 `SetForegroundWindow` 可能被系统拒绝。
  **运行前把 ZCode 等前台窗口最小化**，只留微信；否则会报“微信窗口已失去焦点”。
- 只读：不发布、不留言、不群发、不做账号池/批量爬取。
- 运行期间不能同时用电脑；建议在你说“跑公众号”时人工触发。
