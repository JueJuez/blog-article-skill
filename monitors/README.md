# 订阅监控（monitors/）

持续订阅 **B站UP主**、**公众号** 与 **scys（生财有术）项目标签**，发现新内容 → AI 总结 → 默认落本地 Obsidian（2026-09-04 起，见 `RULES.md` §3.0；恢复飞书双写改 `.env` 的 `DISABLE_FEISHU_SYNC=0`）。
本文件是监控模块的操作文档 + 注意事项；决策背景见 `../_archive/decisions/DECISION-20260720-sub-monitor.md`（已取代，仅供历史追溯）。

## 架构

| 文件 | 职责 |
|------|------|
| `state.py` | 每源去重状态（`state.json`），per-source 裁剪防膨胀 |
| `wechat.py` | 公众号源（旧 wewe-rss 代理，**永久停用** `WECHAT_SOURCE_ENABLED=0`，代理平台 2026-07-20 下线；保留不动） |
| `wechat_client.py` | **公众号微信客户端源（2026-12-11，人在场前台）**：`run.py --mode wechat-client` 启用；preflight→常驻搜一搜窗口→公众号主页→**首跑默认跨页抓最近 20 篇（存量 URL 跳过）**/增量逐页扫到已见边界→当前页新文一次 `open --batch` 复制 mp 链接，交 `apply_summaries` 文章管线。依赖 Windows 前台微信 + `wechat-content` 技能；不进入 auto/parallel。2026-12-11 全量端到端已验证（2 号约 27.5s，冷启动 27.6s）；新增号标准入口 `--add-wechat`；`--client-baseline-only` 只建基线。运行前把 ZCode/编辑器/Chrome 等前台窗口最小化。机制/边界见 `references/wechat-client-monitor.md` |
| `weread.py` | **weread 直连公众号源（现役接替方案，PLAN-20260919）**：代码默认 `WEREAD_SOURCE_ENABLED=0`，需 `.env` 显式设 `1` 启用；微信读书登录态页内 fetch `/web/mp/articles` 发现新文（时间窗语义，断跑补齐封顶 30 天），正文走 mp 原文直链；登录失效自动弹码扫码续期、验证码停手转过码、双层配额熔断（日 `WEREAD_DAILY_QUOTA=25` / 小时 `WEREAD_HOURLY_QUOTA=6`）、**连环码高危熔断**（滑动窗口内第 2 次验证码提交，默认 30min → 停 12 小时）；历史补全 `run.py --weread-backfill`；bookId 映射在 `BOOK_ID_FALLBACK` + `.mp_cache.json` + `.mp_bookid_cache.json`，新增号用 `scripts/wechat_skill.py resolve --name` 在线解析；实测真源 `references/weread-direct-source.md` |
| `bilibili.py` | B站UP主源（官方 API + WBI 签名，带登录 Cookie） |
| `ad_filter.py` | 广告过滤：整篇纯广告 skip / 干货夹广告净化保留 |
| `run.py` | CLI + 调度入口（`--apply` 直接调总结管线）；`--apply` 时按 `subscriptions.json` 的 `scys` 列表逐领域子进程跑 `scripts/scys_batch_fetch.py` 增量抓新帖（见下方「scys 新帖监控」） |
| `_auth.py` | 公众号扫码登录 / 轮询换 JWT（落盘 `.wechat_auth.json`，日志 `.poll_daemon.YYYYMMDD.log`，按天滚动） |

## 抓取规则（当前版本 · 暂定）

- **时间窗口替代纯数量**（关键改动）：
  - 首跑（`--mode first`）：最近 `BILI_FIRST_WINDOW_DAYS`=**30 天**
  - 每日增量（`--mode auto`）：基础窗口 `BILI_DAILY_WINDOW_DAYS`=**1 天**，**自动补齐**（见下）——断跑数日再跑会按 gap 拉长窗口抓回漏掉的内容，平时按时跑则维持 1 天不变
  - 单页拉满 `BILI_PAGE_SIZE`=**50** 覆盖整个窗口；每类型另有安全上限 `BILI_SAFETY_CAP`=**50**（防极端 UP 单窗口刷爆笔记）。正常情况下窗口 + 单页上限已约束条数。
- **自动补齐窗口（2026-07-28 新增 · 解决断跑丢内容）**：`auto` 非首次运行时，窗口不再死用每日值，而是 `max(BILI_DAILY_WINDOW_DAYS, 距上次成功运行天数 + 1)`，封顶 `BILI_MAX_WINDOW_DAYS`=**30** / `WECHAT_MAX_WINDOW_DAYS`=**30**。由 `state.json` 的 per-source `last_check` 驱动，`seen` 去重保证多跑/漏跑都不会重复总结。即：**你多久没跑，它就自动补多久（封顶 30 天）**，无需改命令、无需手动 `--mode first`。
- 视频与动态各自独立计入窗口、互不抢占；`DYNAMIC_TYPE_AV`（视频转发）在动态侧跳过，由视频路由覆盖，不会双写总结。
- **无干货动态屏蔽**：去掉链接后正文 <15 字，或命中系统通知模板（充电专属问答 /「我回复了@」/「快来围观吧」/「为我充电」）→ 直接丢弃，不进总结管线（但仍记入 `seen`，避免下次重复拉取）。
- **短动态轻量化**：动态正文净化后 ≤ `BILI_SHORT_DYNAMIC_MAX`=**80 字** → 存「短动态速览」（原文 + 元信息），不走重 LLM 总结模板，省 token、防短评灌水。
- **新鲜度标签**：笔记自动带 `#🔥当日` / `#本周` / `#更早`（按内容**原始发布时间**判定，中国时区），正文元信息同步写入「**发布时间**：YYYY-MM-DD HH:MM」行（publish_time>0 时），不再只用"我们处理它的时间"。
- **充电专属视频**：标记 `is_charging`，apply 阶段跳过正文抓取（付费内容无 transcript），仅监控"发过"。**补齐/补源路径的处置（2026-09-20 微调后）**：`videos/fetch.py::bili_is_charging_exclusive()`（按 view API 的 `is_upower_exclusive && is_upower_preview` 判定；`backfill_series` / 系列课走 `ugc_season` 列表、拿不到投稿列表的 `is_charging_arc`）**只用来打日志原因，不再一刀切拦截**——实证「充电」限制的是媒体流、**字幕流可能完整**（有一集音频只给 1/41 分钟，字幕却给了全片，笔记合法）。现行策略：**有字幕就用字幕过；没字幕才走 ASR，由 `videos/asr.py::transcribe_video` 的「音频覆盖率 ≥90%」硬闸门裁决**。

## 频率与风控

- 跨源退避 `BILI_GAP` 默认 **30s**，`run.py` 额外加 **±5s 随机抖动**（避免固定周期被识别成脚本）。
- 同源视频→动态之间退避 `BILI_INTRA_GAP`=**2s**。
- 重试退避 `BILI_BACKOFF`=**5s**（动态接口偶发 `-352`/`4101129`/`4101133` 列入退避重试）。
- **B站 cookie 失效检测（2026-09-09 接入）**：监控轮次开始（`discover_all`，有 B站订阅时）主动 nav 探测一次——B站监控的失效表现是 **-101/空数据**而非 412，补齐管线那套「412 后被动轮换」钩子在监控场景不会触发。失效自动走 CDP 从本机 Chrome 轮换新 cookie（轮换会短暂关闭 Chrome；**未配置 `BILI_COOKIE` 的游客态跳过检测**，不被惊动），并刷新进程内 cookie/环境变量/会话缓存。结果并入末尾健康度行：`cookie已轮换`（♻️ 已自动修复）/ `cookie检测失败`（⚠️ 需登录本机 Chrome 后重跑，或手动 `python scripts/bili_cookie_refresh.py`），正常态静默。
- **抓取条数多少不影响风控，频率（请求次数）才影响**——已放慢到 30±5s/UP，风控无忧。
- **触发方式（2026-07-24 更新 · 已移除自动调度）**：不再挂每日 10:00/17:00 自动化。改为**用户主动触发**——用户说「跑一次 / 跑一下」等关键词即运行 `python monitors/run.py --mode auto --apply`（**仅抓 B站UP + scys** 并总结，无 captcha、可无人值守；默认写本地 Obsidian，见 `RULES.md` §3.0）。**公众号（weread 直连）撞人机验证无法无人值守，已抽出独立 `--mode weread --apply`**；**公众号（微信客户端）已抽出独立 `--mode wechat-client --apply`**，需要 Windows 前台微信、运行期间不能同时用电脑（用户说「跑公众号」时优先客户端模式；weread 只作备用）。

## 新会话快速执行（跑一次 / 跑一下）

> 目标：换会话 / 新前端模型也能**照着跑通**，不踩已知坑。完整坑见下方「注意事项」。

1. **运行**：
   - 日常「跑一下」：`python monitors/run.py --mode auto --apply`（**仅 B站 + scys**，无 captcha；仅看发现列表去掉 `--apply`）。
   - 公众号（**优先，微信客户端，需人在前台**）：日常 `python monitors/run.py --mode wechat-client --apply`（首跑默认跨页抓最近 20 篇、存量 URL 跳过；`--client-baseline-only` 只建首屏基线；`--names <号>` 单号调试）。**新增号**：`python monitors/run.py --add-wechat "<显示名>" --category "<分类>" --apply`（写订阅 + 首跑抓 20 篇；已在名单则直接跑）。**运行前把 ZCode/编辑器等前台窗口最小化**，只留微信；2026-12-11 全量端到端已验证（2 号约 27.5s）。
   - 公众号（备用，weread 直连）：`python monitors/run.py --mode weread --apply`（**只跑 weread 直连源**，撞人机验证由 agent 自动截图识图过码；`--with-weread` 可在 auto 里强制带上公众号）。
2. **发现阶段（discover_all）**：
   - 公众号（**仅 `--mode weread` / `--with-weread` 时**；weread 直连源，2026-09-19 起现役）：旧 wewe-rss 代理已死（`WECHAT_SOURCE_ENABLED=0` 永久停用）；接替方案 `monitors/weread.py`，`WEREAD_SOURCE_ENABLED=1` 启用。监控名单 = `subscriptions.json` wechat 列表（当前：中金点睛、哥飞；生财有术走 scys 渠道，DeepVan 已退订）。**时间窗增量**（基础 2 天、断跑自动补齐封顶 30 天，按 createTime 过滤与更新频率无关；首跑只建基线）；正文走 mp 原文直链（与普通公众号同管线）。异常自动处置：cookie 失效 → 自动截登录页面（可能是二维码或微信快捷登录），本地检测 cookie 变化后续抓；验证码 → 会话内模型过码（`scripts/weread_captcha.py`）；**双层配额熔断**（日 25/小时 6，到线跳过/停止续批）；**连环码高危熔断**（滑动窗口内连续 2 次验证码提交 → 停 12 小时）。机制/翻页规则/防封纪律见 `references/weread-direct-source.md`。
   - B站：官方 API 一步拿视频 + 动态，号间 30±5s 退避；某号异常只跳过该号、其他号照跑。
3. **抓取 + 总结（apply_summaries）**：
   - 公众号文章（weread 模式产出）：`fetch_web_content` **直连微信**抽正文（`WECHAT_GAP=6s`+抖动防限流），异常/空页进 `pending_refetch` 下次重抓；直连撞墙的批次自动合并走一次 CDP 批量会话抓正文。
   - **跨来源去重（2026-09-03）**：生财有术公众号文章送总结前与 `notes/_scraped/scys/` 归档做标题/正文前缀相似比对（`articles/dedup.py: find_cross_duplicate`），同一篇双渠道帖子只总结一次；命中日志 `[cross-dedup]`、健康度计 `scys重复`。URL 去重挡不住跨渠道同帖（两边 URL 天然不同），此比对补上该盲区。
   - B站视频/动态：视频 `summarize_video`；动态 API 正文内联，短动态存「速览」、完整动态走重模板。B站无字幕自动进 ASR 兜底（需本机装 `yt_dlp faster_whisper ctranslate2 imageio_ffmpeg`，2026-09-03 已装）。
   - FORCE_AGENT_MODE=1：**不自动总结**，全部进 `pending_summaries.json` 队列。
4. **scys 增量（`subscriptions.json` 配了 `scys` 列表才跑）**：逐领域子进程跑 `scripts/scys_batch_fetch.py`（默认近 7 天窗口、精华过滤按 `scys_projects.json` 默认、翻 2 页列表），抓到的原文进 `notes/_scraped/scys/pending_summaries.json` 队列（与批量补齐共用，`.lock` 互斥防并发写坏 state）。登录态走统一 `SharedCdpSession`（默认 `CdpAutomationProfile\Chrome` 目录，由 `ensure_cdp_profile.py` 每天首跑全量、当天复用），不影响公众号/B站。
5. **Agent 总结闭环**：本会话（执行模型）先跑 `python scripts/filter_pending.py`（刷新 prompt、清已总结、装配材料包；长源报 `needs_distill` 时先 `distill_prepare.py --emit → 提炼 → --ingest --prepare`）→ 派**子 Agent** 消费条目已预计算的 prompt（入队时已按分类器选定模板 + `QUALITY_GATE_SELFCHECK` 算好，2026-09-05 起三队列统一）→ `python scripts/save_pending.py --queue monitors|scys --key <url|topicId> --file <稿件.md>` 落盘（默认本地 Obsidian，2026-09-04 起，见 `RULES.md` §3.0）→ 编排方统一再跑 `filter_pending.py` 出队。**原子化**：成功才出队，中断可安全重跑。scys 队列同理（folder=生财有术/<领域>，语义见 `references/scys-fetch-sop.md` §9）。
6. **看健康度行**：末尾 `📊 本轮健康度：...` 一行，异常（错误/限流待重试高）一眼可见。

**异常恢复**：weread cookie 失效→自动截登录页面，等待用户完成登录 / 人机验证→会话内模型过码 / 配额到线→熔断跳过（小时配额下一小时恢复，日配额次日恢复）/ 正文限流→`pending_refetch`（`python run.py --refetch-only` 统一重抓）。（旧代理的 401×3/空轮退避随源停用而失效。）

**登录恢复与请求统计**：等待期间每 5 秒只读取浏览器内 cookie，不发送列表请求、不占配额。检测到登录 cookie 从无到有或值变化后，恢复当前公众号的一次业务请求并直接使用返回结果；仍异常则停止，不循环探活。配额只统计已发送请求，签名失败和配额拦截不计；发送状态未知时保守计入。末尾健康度区分尝试、已发送、未发送和状态未知次数。详细契约见 [微信读书直连源](../references/weread-direct-source.md) §5 第4项。

## scys（生财有术）新帖监控（2026-08-20 接入）

「跑一下」的第三源：`subscriptions.json` 的 `scys` 列表（当前订阅 **7 域**：AI产品开发 / 小程序 / 出海 / 自媒体 / AI自媒体 / 虚拟产品 / 垂直小号，领域名与 menuId 的映射在 `scripts/scys_projects.json`）。

- **机制**：`run.py --apply` 收尾阶段逐领域子进程调 `scripts/scys_batch_fetch.py --project <领域> --since-days <窗口> --pages 2`——复用补齐批量全链路（列表捕获 → 时间/精华过滤 → 限速抓正文含外链跟进 → 入 `notes/_scraped/scys/pending_summaries.json` 待总结队列），由执行模型按 §9 语义闭环总结（folder=生财有术/<领域>）。
- **去重**：与批量补齐共用 `notes/_scraped/scys/state.json` 的 done 列表；已在补齐里抓过的帖不会重复抓/总结。
- **窗口取值链（勿硬记数字，以代码为准）**：`subscriptions.json` 各 scys 条目的 `since_days` **优先** → 无则回退环境变量 `SCYS_DAILY_WINDOW_DAYS`（默认 7，`monitors/run.py:156`）/ 首跑用 `SCYS_FIRST_WINDOW_DAYS`（默认 7）。**当前 4 个领域条目均配 `since_days: 35`，故日常实际生效窗口 = 35 天。**
  - 为什么放大：新帖常在发布数日后才被标精华，窗口太窄会永久漏「晚精华」帖；窗口放大只多翻列表页（便宜），done 去重兜底不会重复抓正文。
  - 已知局限：发布超过当前窗口（35 天）才标精华的帖会漏，靠半年一次的「补齐scys」兜底。
  - ⚠️ 另有一个**不同路径**的默认值 182：`scripts/scys_projects.json` 的 `defaults.since_days`，那是「补齐scys」批量抓取用的，与日常增量无关，别混为一谈。
- **前提**：用户已在 Chrome 登录 scys.com。登录态抓取由 `scripts/scys_batch_fetch.py` 经 `SharedCdpSession` 自动完成（**健康复用优先（2026-09-10）**：克隆目录有活调试 Chrome 直接 `connect_over_cdp` 复用；仅 clone 陈旧/缺失（`clone_is_fresh()` 3 天 marker）才关 Chrome → 全量复制 profile 到非默认 `CdpAutomationProfile\Chrome` 目录 → 该目录调试端口启动 → `connect_over_cdp` 接管；登录态由复制的 cookie 继承），不影响公众号/B站。
- **互斥**：`notes/_scraped/scys/.lock` 进程锁——「跑一下」的 scys 增量与「补齐scys」批量不会并发写坏 state/pending；**2026-08-25 起残留自动释放**（锁内记录 PID：持有进程已死 → 自动接管；PID 读不出/无 psutil → 锁龄超 6 小时接管），无需再手动删锁。
- **临时停用**：把 `subscriptions.json` 的 `scys` 列表清空即可，其他源照跑。
- **死帖自动清理（2026-12-06，用户授权不逐条询问）**：帖子页打不开（标题停在「生财官网·会员主题贴」、正文只剩「暂时无法打开这篇内容」）的帖子，抓取端记 `done` 但**不入待总结队列**，并记台账 `notes/_scraped/scys/dead_sources.jsonl`；连续 2 篇打不开则本域本轮中止并告警，需人工核对。队列里已有的同类外壳由 `filter_pending.py` 自动出队（报告 `dead_dropped`）。判据与边界见 `references/scys-fetch-sop.md` §3。

## 配置（`.env`）

全部 B站监控变量见 `references/config.md` 的「订阅监控（B站 / 公众号）配置」段，要点：

| 变量 | 默认 | 含义 |
|------|------|------|
| `BILI_COOKIE` | 空 | B站登录态 Cookie（动态接口硬性要求；缺失降级游客态并告警） |
| `BILI_GAP` | 30 | 跨源退避秒数 |
| `BILI_INTRA_GAP` | 2 | 同源视频→动态退避秒数 |
| `BILI_BACKOFF` | 5 | 重试退避基数 |
| `BILI_FIRST_WINDOW_DAYS` | 30 | 首跑时间窗口（天） |
| `BILI_DAILY_WINDOW_DAYS` | 1 | 每日增量基础时间窗口（天）；断跑时自动拉长补齐 |
| `BILI_MAX_WINDOW_DAYS` | 30 | 每日增量窗口封顶（天）；断跑超过此天数只补到此处（更长历史需手动 `--mode first`） |
| `BILI_PAGE_SIZE` | 50 | 单页拉取条数 |
| `BILI_SHORT_DYNAMIC_MAX` | 80 | 短动态轻量化阈值（字） |
| `FIRST_RUN_LIMIT` | 50 | 首跑每类型安全上限（同时影响视频/动态，实际受 `BILI_SAFETY_CAP` 夹取） |
| `STATE_KEEP` | 1000 | 每源 `seen` 保留的最大 ID 数（防 `state.json` 膨胀） |
| `SCYS_DAILY_WINDOW_DAYS` | 7 | scys 日常增量窗口（天）**回退值**；`subscriptions.json` 条目有 `since_days` 时以其为准（当前 7 域均=35，故实际生效 35） |
| `SCYS_FIRST_WINDOW_DAYS` | 7 | scys 首跑（`--mode first`）窗口（天）**回退值**；同样可被条目 `since_days` 覆盖 |
| `subscriptions.json` scys 条目 `since_days` | 35 | **日常增量的实际生效值**（优先级最高），改这里即改窗口，无需动代码 |
| `SCYS_DAILY_LIST_PAGES` | 2 | scys 日常增量每次翻的列表页数（每页 30 条） |

## 注意事项 / 已知坑

1. **断跑丢内容（已修复，2026-07-28）**：原每日窗口 = 1 天，断跑数日会丢中间内容。现改为**自动补齐窗口**——`auto` 模式按 `state.json` 的 per-source `last_check` 动态拉长窗口（`max(BILI_DAILY_WINDOW_DAYS, 距上次运行天数 + 1)`，封顶 `BILI_MAX_WINDOW_DAYS`=30 / `WECHAT_MAX_WINDOW_DAYS`=30），断跑多久自动补多久，`seen` 去重保证不重复总结。正常每日跑行为不变。想一次补回超过 30 天的极老内容，仍可手动 `python monitors/run.py --mode first --apply`。
2. **公众号 token 不稳定**：`weread.111965.xyz` 转发服务器共享 IP 被微信读书风控，JWT 数小时即失效，**无「稳 + 免费 + 免维护」方案**。`run.py` 检测到失效 → 自动弹二维码（`RELOGIN_QR:` 路径 + `_notify_user` 弹图片查看器+提示框），交互式（Windows 本机）会话用户扫码后续期，**本次运行即继续抓取**公众号（刷新 token 后重试整轮）；headless/自动化下无人看码，等价于本次跳过公众号、保 B站照跑。
   - **续期流程**：`run.py` 检测到 token 失效（或全源 discover 持续 401 兜底）→ `trigger_relogin()` 生成二维码（`login_qr.png`）+ 启动后台轮询 daemon（`python _auth.py poll`）；用微信扫该码即自动把 JWT 落盘 `.wechat_auth.json`，**本次运行立即续抓**（无需下次重跑）。
   - **2026-07-28 修复（过期不再静默丢源）**：`is_token_valid` 探针原打 `list_articles`（过期返回 200 空、失明）→ 过期 token 被误判有效、不弹码、公众号静默全挂。改用 `resolve_mp(force=True)`（过期稳定 401）；并新增「全源零结果 + 持续 401」兜底自动重登。回归测试 `tests/test_wechat_relogin_fallback.py`。
   - **可观测性**：轮询 daemon 输出写入 `monitors/.poll_daemon.YYYYMMDD.log`（按天滚动，`LOG_KEEP_DAYS` 默认 7 天自动清理；含 `[poll-start]` / `[polling] status=...` / `[poll-error#n]` / `[poll-success]`）；巡检当日日志可确认扫码是否被捕获、API 是否在超时。
   - **防重复弹窗**：`trigger_relogin()` 带跨进程互斥锁（Windows `msvcrt.locking`）+ 5 分钟幂等 TTL，多进程同时触发（如手动 + 定时重复跑）也只弹一个码、只起一个轮询 daemon（PID 锁定于 `.poll_daemon.pid`）。
   - **失败容忍**：`poll_login` API 偶发超时/5xx 时，`_auth.py` 指数退避重试（3s→6s→…→30s，连续 10 次失败退出），不会因一次抖动就放弃。
   - ⚠️ 同一二维码（UUID）被微信扫码后，weread 服务端会很快销毁旧 UUID（再 poll 返回 500）。若扫完仍 0 条，优先查当日滚动日志 `.poll_daemon.YYYYMMDD.log` 是否捕获到 `[poll-success]`；未捕获则重新触发一次让 `run.py` 生成新二维码再扫。
3. **自建 wewe-rss / 换镜像域名都救不了公众号**：其 `PLATFORM_URL` 指向的转发服务部署在
   **Deno Deploy Classic**（平台 2026-07-20 sunset），`111965` 与 `965111` 两个域名已同时死亡
   （502 / 404）。出路是**微信读书直连源**（自建、不经第三方），见 `references/weread-direct-source.md`。
4. **B站 `-352` 真因**：缺 `dm_img_*` WebGL 指纹 + 无登录态 + `web_location` 写错；已带 `BILI_COOKIE` + 指纹修复。付费 / 粉丝可见内容 `code=-404/-403` 直接跳过不重试。
5. **`state.json` 膨胀**：`mark_seen` 按源裁剪到 `STATE_KEEP`（默认 1000，首跑单源约 100 ID，留 10× 余量）。上限取决于"窗口内 ID 数"，与"运行次数"无关——每日跑两遍不会撑爆。
6. **健康度可观测**：`run.py --apply` 末尾打印统计行（视频/动态/速览/广告跳过/scys重复/限流待重试/错误），监控异常一眼可见。

## 降级闭环与子 Agent 委派

`FORCE_AGENT_MODE=1`（默认）时，`skill_main` / 监控管线均不自动总结：入队写点把原文 + 预计算模板 `prompt`（分类器选模板 + `QUALITY_GATE_SELFCHECK`，2026-09-05 起三队列统一）+ `raw_file` + `folder` 写入 **`pending_summaries.json`**（按 `url` 去重），`run.py` 末尾打印 `NEED_CONTINUE_SUMMARY` 提示。该队列**不会自动消化**，由外层模型接单：

- **派子 Agent 执行（强制，保持主会话干净）**：读条目的原文与预计算 prompt 写稿，统一运行 `python scripts/save_pending.py --queue monitors|scys --key <url|topicId> --file <稿件.md>`。成功保存不会改队列；所有子 Agent 完成后由编排方再次运行 `filter_pending.py` 统一出队，避免并发写覆盖。字段、force 修订与返回结果见 `docs/PIPELINES.md` §4。飞书双写仍须避免并发建同一系列节点。

- **派单前先跑 `python scripts/filter_pending.py`**（机械清洗两队列：URL 命中 dedup 索引的条目自动出队，scys 队列同时清 `summarized:true`——多 Agent 接力时已总结内容不再消耗 AI token、不再重复落盘；决策见 `docs/decisions/DECISION-20260825-dedup-frontload-and-lock-release.md`）。
- 严禁在主会话里直接总结——会污染上下文、降低总结质量。

**双队列模型（务必分清）**：

| 队列 | 含义 | 重试入口 |
|------|------|------|
| `pending_refetch.json` | **抓取失败**：正文被限流成空 / fetch 报错 | `python monitors/run.py --refetch-only` |
| `pending_summaries.json` | **有正文但无 AI**：等待外层派子 Agent 总结 | 外层派子 Agent 写稿 → `save_pending.py` → 编排方清队列 |

- 不变量：`pending_summaries` 里的条目**必须携带真实正文**；若某条 raw 缺失 / 过短（限流空壳），`--refetch-only` 会自动把它**提升回 `pending_refetch`** 重抓。故 `--refetch-only` 是唯一抓取重试入口，`scripts/refetch_recover.py` 已删除（其职责被该提升逻辑吸收）。
- **重试有上限（含 B站 ASR，2026-12-06）**：`pending_refetch` 条目带 `refetch_count`，跨轮累计到 `WECHAT_MAX_REFETCH`（默认 3）即移出队列并在轮次末尾上报原因。B站无字幕视频的 ASR 空结果同样走这套计数——此前不计次数，源无人声的动画/音乐短片会每轮重下重转、永远重试。轮末出现「已移出重试队列 / `[asr-drop]`」就是到上限了，属正常剔除（无人声短片任何 ASR 都无解），要救只能手动贴字幕。
- 频率保护：`--refetch-only` 逐篇 `WECHAT_GAP=6s` + 抖动，避免再被限流。

## 系列课（2026-09-08 起去流程化）

B站系列课（多集连续内容）不再走独立闭环：**单集与散文一样逐 URL 走通用五步管线**（`summarize_series_episode`，PLAN-20260908），防重靠登记表 URL 键，不主动回溯旧集。

**系列排除（2026-09-19）**：`subscriptions.json` 账号条目加 `"series_exclude": ["季名", ...]`，监控总结管线内 ugc_season 季名命中（互为子串）即整体跳过——不抓字幕、不总结、不入队、不落盘（`shared/routing.py: load_series_exclude` / `videos/main.py` 守卫；测试 `tests/test_series_exclude.py`）。用于用户点名去掉的系列课；手动单视频入口不传该参数不受影响。

**核心语义（用户决策 · D6/D8）**：
- **增量（每日 `auto`）**：UP 更新后，登记表按 URL 键过滤已总结的集，**只把未总结的新集**入队，避免重复总结。
- **点名才补**：不主动回溯旧集、不抓整季；点名补齐整季走 `python scripts/backfill_series.py --series <名>`（登记表自动滤已总结，同集失败 3 次转人工）。
- **落地与单篇同路**：子 Agent 消费 `pending_summaries.json` 预计算 prompt 写稿，经 `save_pending.py` 落盘（内部走 `save_summary_only` 的去重与机械/内容门禁，默认本地 Obsidian，2026-09-04 起，见 `RULES.md` §3.0），无独立系列队列。

**两队列 / 一登记表（务必分清）**：

| 文件 | 含义 | 去重/重试入口 |
|------|------|------|
| `pending_refetch.json` | **抓取失败**：正文被限流成空 / fetch 报错 | `python monitors/run.py --refetch-only` |
| `pending_summaries.json` | **单篇有正文但无 AI**：等外层派子 Agent 总结（系列课单集同队列） | 外层派子 Agent 写稿 → `save_pending.py` → 编排方清队列 |
| `notes/_meta/summary_registry.json` | **登记表（真源）**：vault 已总结内容登记，URL 键防重；落盘自动追加 | 初次 `python scripts/rebuild_registry.py --vault <路径> --apply`；日常落盘自动 |

**关键工程纪律**：
- 系列课与单篇一致：默认只落本地 Obsidian（2026-09-04 起，见 `RULES.md` §3.0）；用户明确要求写飞书时才写。
- 飞书侧落盘用「删旧节点 + 建新」而非 `docs +update --command overwrite`——后者会把文档标题改写成正文首行，破坏标题去重、产生重复节点（2026-08 踩坑修复）。
- 旧六件套（整季贪婪抓取 / `series_state.json` / `pending_series.json` / manifest 状态机 / fetched·done 索引 / 集数一致性校验）已退役（PLAN-20260908）；旧数据文件按缓存语义废弃，无需迁移。
- 维护工具：`scripts/series_maintenance.py`（`verify` 校验飞书节点一致性 / `regen-overview` 重生成总览 / `reland` 重落地），用于飞书侧系列运维（仅双写/镜像模式下需要）。

## 用法

```bash
# 仅发现新内容（输出 JSON，不总结）
python monitors/run.py                 # 等价 --mode auto
python monitors/run.py --mode first    # 首跑回填（30 天窗口）

# 发现并直接调总结管线落盘（默认本地 Obsidian，2026-09-04 起，见 RULES.md §3.0）
python monitors/run.py --apply
python monitors/run.py --mode first --apply
```

订阅配置：`monitors/subscriptions.json`（参考 `subscriptions.example.json`）。

## 公众号历史回溯（续批）

把目标公众号补到指定日期，现役入口为：

```powershell
python monitors/run.py --weread-backfill --names <公众号名> --since <YYYY-MM-DD> --apply
```

未翻到目标日期时再次运行续批，可通过 `--batch` 限制本批页数。正文走 mp 原文直链，seen 去重避免重复入队；列表请求受日 / 小时配额及风险冷却限制。运行后按上文消费待总结队列，不能把“已发现”当作“已总结”。

首次登录和验证码须有人 / 会话模型在场。登录恢复与实际发送统计见 [weread 手册](../references/weread-direct-source.md) §5，命令契约见 [PIPELINES](../docs/PIPELINES.md) §4。

旧代理 `--backfill` 已停用；原稳定窗口、乱序分片和假完成诊断仅作 [历史证据](PROXY_NOTES.md)，不用于直连源的完成判断。
