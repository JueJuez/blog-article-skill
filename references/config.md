# 配置说明

## 一、配置文件

配置文件 `.env` 需要放在技能根目录下：

```env
# AI Provider 配置
# 默认 FORCE_AGENT_MODE=1：总结由当前执行模型（主/子 Agent）完成，不再调用外部 Provider。
# 外部 Provider 仅在 FORCE_AGENT_MODE=0 或代码显式调用外部接口时生效。
FORCE_AGENT_MODE=1

# AI_PROVIDER=openai
# OPENAI_API_KEY=sk-xxxx

# 输出目标配置
OBSIDIAN_VAULT_PATH=D:\你的Obsidian库路径
FEISHU_WIKI_SPACE=你的知识库空间ID
FEISHU_WIKI_PARENT_NODE=父节点Token

# 视频字幕抓取代理（可选）：仅本机裸跑且需代理时设置，脚本自动映射到 HTTP(S)_PROXY
# YT_PROXY=http://127.0.0.1:7890
```

## 二、AI Provider 配置

### 支持的 Provider

| Provider | 说明 | 配置要求 | 获取地址 |
|----------|------|----------|----------|
| `trae` | Trae SDK（子会话模式） | 需安装 trae Python 包 | - |
| `openai` | OpenAI API | `OPENAI_API_KEY` | https://platform.openai.com/api-keys |
| `anthropic` | Anthropic Claude API | `ANTHROPIC_API_KEY` | https://console.anthropic.com/settings/keys |
| `google` | Google Gemini API | `GOOGLE_API_KEY` | https://aistudio.google.com/app/apikey |
| `local` | 本地模型（Ollama） | `LOCAL_API_BASE` | https://ollama.com |
| `mock` | 模拟 Provider | `AI_PROVIDER=mock` | 仅测试用 |

### 自动检测逻辑

1. 若 `FORCE_AGENT_MODE=1`（默认）：总结由当前执行模型完成，**不检测也不调用外部 Provider**。
2. 若 `FORCE_AGENT_MODE=0`：优先使用 `AI_PROVIDER` 指定的外部 Provider（openai/anthropic/google/local）；未指定则按 `openai` > `anthropic` > `google` > `local` 自动检测。
3. Trae SDK 不参与自动检测，需显式设置 `AI_PROVIDER=trae` 才会启用；无外部 Provider 时触发降级流程，由外层对话接手。
4. 使用第一个可用的 Provider。

### 配置示例

**OpenAI**
```env
AI_PROVIDER=openai
OPENAI_API_KEY=sk-xxxx
```

**Anthropic Claude**
```env
AI_PROVIDER=anthropic
ANTHROPIC_API_KEY=sk-ant-xxxx
```

**Google Gemini**
```env
AI_PROVIDER=google
GOOGLE_API_KEY=xxxx
```

**本地 Ollama**
```env
AI_PROVIDER=local
LOCAL_API_BASE=http://localhost:11434/v1
```

### 验证 Provider 配置

```python
from articles import list_available_providers, get_ai_provider

# 查看所有可用的 Provider
print("可用 Provider:", list_available_providers())

# 获取当前 Provider
provider = get_ai_provider()
print("当前使用:", provider.name if provider else "无")
```

## 三、Obsidian 配置

### 前提条件

- 已安装 Obsidian 客户端
- 已创建 Obsidian 知识库（Vault）

### 配置步骤

1. 打开 Obsidian，创建或打开一个知识库
2. 获取知识库路径：
   - 在 Obsidian 中打开设置（Settings）
   - 点击 "Vault" -> "Open folder"
   - 复制文件夹路径

3. 在 `.env` 文件中添加：
   ```env
   OBSIDIAN_VAULT_PATH=D:\Your\Obsidian\Vault\Path
   ```

### 效果

配置成功后，文档将自动同步到你的 Obsidian 知识库中。

## 四、飞书配置

### 前提条件

1. **安装飞书CLI**：
   ```bash
   npx @larksuite/cli@latest install
   ```

2. **完成应用配置**：
   ```bash
   lark-cli config init
   ```

### 配置步骤

1. 获取飞书知识库空间 ID：
   - 打开飞书知识库
   - 进入目标空间
   - 从 URL 中提取空间 ID

2. 在 `.env` 文件中添加：
   ```env
   FEISHU_WIKI_SPACE=7636965310725115074
   ```

### 效果

配置成功后，文档将自动同步到你的飞书知识库中。

## 五、输出规则

| 配置情况 | 默认输出（`OBSIDIAN_WRITE` 未设 / 为 0） | Obsidian 成默认（`OBSIDIAN_WRITE=1`） |
|----------|----------|----------|
| 无任何配置 | 保存到 `notes/` 目录（本地兜底） | 同上（无 Obsidian 可写则回退 `notes/`） |
| 仅配置 Obsidian | 保存到 `notes/`（未请求 Obsidian，且无飞书） | 输出到 Obsidian 知识库 |
| 仅配置飞书 | 输出到飞书知识库 | 同上（无 Obsidian 可写则仍写飞书） |
| 两者都配置 | 默认只输出**飞书**（2026-08-08–2026-09-03 规则） | 同时输出到 Obsidian + 飞书（双写） |

> **本项目当前默认（2026-09-04 起）：只写本地 Obsidian，不写飞书。** `.env` 已设 `OBSIDIAN_WRITE=1`（Obsidian 成默认目标）+ `DISABLE_FEISHU_SYNC=1`（关飞书写入），故 `OutputManager()` 默认只解析到 Obsidian。这是 2026-08-08「默认飞书、Obsidian 按需」规则的翻转——用户改用本地库为主、放弃飞书同步。详见 `RULES.md` §3.0 与 `docs/decisions/DECISION-20260904-obsidian-default.md`。

## 六、验证配置

运行以下代码验证配置是否正确：

```python
from articles import OutputManager

manager = OutputManager()
available = manager.get_available_outputs()
print(f"可用输出模块: {[o.name for o in available]}")
```

## 七、视频字幕抓取代理（可选）

YouTube / Bilibili 字幕抓取在 WorkBuddy 沙箱内可直接运行，无需代理。

- **本机且仅有「浏览器扩展代理」（无本地端口）**：无需任何配置。`fetch_transcript` 会先试直连 API（超时约 25s），失败后**自动用 CDP 驱动本机带代理插件的 Chrome 抓取字幕**（见 `references/youtube-cdp-workflow.md`）。这是本机 YouTube 字幕的终极解法。
- **本机且开了 Clash 等系统代理（有可复用端口）**：可设 `YT_PROXY` 让底层请求走代理。

```env
YT_PROXY=http://127.0.0.1:7890   # 本地代理端口（如 Clash 系统代理开启后）
```

设置后脚本自动映射到 `HTTP_PROXY` / `HTTPS_PROXY` 供底层请求使用。

## 七之二、ASR 转写配置（长音频静音切段 + 并发，2026-10-06）

核心变量（`ASR_BACKEND` / `ASR_MODEL` / `ASR_DEVICE` 等）见 `videos/asr.py` 模块 docstring；
下面是**静音切段 + 并发转写**（2026-10-06 新增，仅 whisper 分支；FunASR 自带 fsmn-vad 不需要）：

| 变量 | 默认 | 说明 |
|---|---|---|
| `ASR_SILENCE_SPLIT` | `1` | >30min 的 whisper 转写用 ffmpeg `silencedetect` 在理想切点 ±60s 内的静音中点切片（不切断半句话）；置 `0` 回退旧「固定 600s 硬切 + 串行」 |
| `ASR_SPLIT_CONCURRENCY` | cuda=`2` / cpu=`1` | 分片转写并发线程数；任一片失败整段放弃（与串行路径语义一致） |
| `ASR_MODEL_NUM_WORKERS` | cuda=`2` / cpu=`1` | faster-whisper `WhisperModel(num_workers=N)`，>1 才能真并发（权重共享不翻倍显存）；参与模型缓存键 |

```env
# ASR_SILENCE_SPLIT=0          # 关闭静音切段，回退固定时长硬切
# ASR_SPLIT_CONCURRENCY=2      # 显式指定分片并发数
# ASR_MODEL_NUM_WORKERS=2      # 显式指定模型并发 worker 数
```

## 八、常见问题

### Q: 飞书CLI 安装失败？

**A:** 确保 Node.js 版本 >= 14.0.0，然后重新安装：
```bash
npm install -g @larksuite/cli
```

### Q: Obsidian 路径配置后无法输出？

**A:** 检查路径是否正确，确保路径存在且有写入权限。

### Q: 飞书文档创建失败？

**A:** 检查飞书CLI 是否已正确配置：
```bash
lark-cli auth login --status
```

### Q: AI Provider 无法使用？

**A:** 检查对应的 API Key 是否配置正确，或尝试设置 `AI_PROVIDER` 指定具体的 Provider：
```env
AI_PROVIDER=openai
OPENAI_API_KEY=sk-xxxx
```

## 九、质量闸门（可选开关）

质量闸门对完整源和候选正文做双向审核，核对覆盖、原意、人物/时序、数字口径/假设、首屏强度和访问范围。默认关闭，不增加普通稿外部调用。完整协议见[全文审核说明](fulltext-review.md)。

| 变量 | 默认 | 含义 |
|---|---|---|
| `NOTE_QUALITY_GATE` | `0` | `1`启用独立审核及保存准入；长源完整分块并汇总，调用量随文本增加 |
| `NOTE_GATE_THRESHOLD` | `85` | 最低分数；明确失败或P1不能被高分抵消 |
| `NOTE_ASYNC_REVIEW` | `1` | 落盘后异步复审入队：`1`触发式（review_flags 非空或抽样）/ `all` 全量 / `0` 关闭；只写队列，不调 AI |
| `NOTE_ASYNC_REVIEW_RATE` | `0.15` | 触发式的抽样比例；消费端 `scripts/run_async_review.py` 才花钱 |
| `NOTE_SHORT_GRANULARITY` | `0` | `1` 时短源块再加「禁止并列铺开」条款。**仅对照轮实验用，已否决**（`PLAN-20261019` §4.7：0-2k 能压到 1.49，但会挤掉必留的条件/原则）；生产保持 `0` |
| `NOTE_THIN_CHECKLIST` | `0` | `1` 时给 2k–10k 源注入 799 字薄清单（S2 实验臂）。**已证伪：不推广，保持 0**（5 篇配对：保留率 96.6% vs 98.3%、失真 4 vs 2、字数 −13.9%），见 `notes/_meta/eval/20261026-thin-checklist/REPORT.md` |
| `NOTE_DISTILL_DISPATCH` | `1` | 合格源默认提炼＋写作后直接走既有机械/内容门禁与保存入口，显式 `0` 关闭自动装配。已有有效包则复用；缺包/失效包报告待提炼，先经 `scripts/distill_prepare.py --emit → 提炼 → --ingest --prepare`，不静默当单轮就绪。沿用长度成本边界（≥10000 字）与**内容类型**判据（`shared/source_types.py`：教程/系列课/未识别走两阶段，观点/研报/宏观/复盘/公司基本面分析/框架方法论走单轮；旧数字闸已于 2026-10-29 删除）；监控/UP/scys/系列课/公众号历史经 `filter_pending.py` 自动交接，单篇/单视频入口自动登记一次性队列（`notes/_meta/distill_dispatch/entries/`）。不逐篇模型核对或自动补稿。现行操作见 PIPELINES；决定与证据边界见[四步主流程决策](../docs/decisions/DECISION-20261029-distill-write-default.md)与[门禁审计决策](../docs/decisions/DECISION-20261029-gate-audit.md)，完整开发计划已归档 |
| `NOTE_DISTILL_DISPATCH_LOG` | 空 | S9 装配留痕 JSONL 路径；空则写 `notes/_meta/distill_dispatch/dispatch_<日期>.jsonl`（测试应显式指向临时目录） |
| `NUMERIC_FIDELITY_GATE` | `shadow` | 数值保真门禁模式：`shadow` 只记日志不拦盘（**2026-10-29 起的两周观测期**）/ `block` 并入落盘拦截 / `off` 关闭；未知值回落 `shadow`。判据二值、无阈值（见 RULES §4.2） |
| `NUMERIC_FIDELITY_LOG` | 空 | 数值保真 shadow 日志路径；空则写 `notes/_meta/numeric_fidelity.jsonl`（测试/脚本应显式指向临时目录） |

- 开启后内容失败最多修订两次，每次重审；缺源、partial、无模型、超时或解析失败停止写入并保留候选/待办，force不豁免。
- 关闭时`verify_note()`返回None，记录未审；`QUALITY_GATE_SELFCHECK`作者自检和现有抽检继续，但不认证独立全文通过。
- 明确提交的会话独立审核报告须绑定源/稿/派单及审核prompt版本，未通过或失配同样停止写入，无需开启外部调用开关。
- 机械门禁与批次3证据检查不受此开关控制，其通过不等于语义通过。
- 审核开关与阈值在模块加载时读取；改配置后需新进程。源/稿每10000字符分主块并带600字符邻文，每候选至多64次调用（含汇总）；超预算保留未完成，不截源。

## 十、订阅监控（B站 / 公众号）配置

监控模块见 `monitors/`，运营细节与已知坑见 `monitors/README.md`。订阅源本身写在 `monitors/subscriptions.json`（非 `.env`），结构参考 `monitors/subscriptions.example.json`：

```json
{
  "wechat":   [{"mp_id": "MP_XXX", "name": "公众号名（可选）"}],
  "bilibili": [{"uid": "22675713"}]
}
```

### B站监控相关 `.env` 变量

| 变量 | 默认值 | 作用 |
|------|--------|------|
| `BILI_COOKIE` | 空 | B站登录态 Cookie（**动态接口硬性要求**；缺失降级游客态并告警）。浏览器 F12→Application→Cookie 复制整段 |
| `BILI_GAP` | 30 | 跨源退避秒数（`run.py` 额外加 ±5s 随机抖动，避免被识别成脚本） |
| `BILI_INTRA_GAP` | 2 | 同源「视频→动态」之间退避秒数 |
| `BILI_BACKOFF` | 5 | 重试退避基数（动态接口偶发 `-352`/`4101129` 列入退避重试） |
| `BILI_MAX_REQ_PER_HOUR` | 170 | **请求级滑动 1h 预算**（挂在 `_bili_urlopen` HTTP 单一咽喉，所有 B站管线共用；命中 412 自动 ×0.7 降档，下限 30；0=不限）。170 为**爬坡起始档**，校准上限 **300**，协议见下方「预算爬坡协议」 |
| `BILI_FIRST_WINDOW_DAYS` | 30 | 首跑时间窗口（天）：只处理 N 天内发布的视频/动态（默认值见 `monitors/bilibili.py` 的 `_BILI_FIRST_WINDOW_DAYS`） |
| `BILI_DAILY_WINDOW_DAYS` | 1 | 每日增量**基础**时间窗口（天）；`auto` 非首次运行时按「距上次成功运行天数 + 1」自动拉长补齐 |
| `BILI_MAX_WINDOW_DAYS` | 30 | 每日增量窗口**封顶**（天）；断跑超过此天数只补到此处（更长历史用 `--mode first`） |
| `BILI_MIN_DURATION_SECS` | 60 | 监控抓取侧**短视频跳过阈值**（秒）：列表接口时长低于此值直接跳过不抓（计 `video_short_skip`），无 CC 也不再耗 ASR（2026-10-30 定策，20s 碎片视频写不出 ≥MIN_WORDS 的有据笔记）；时长缺失/解析失败不拦。0=关闭跳过 |
| `WECHAT_WINDOW_DAYS` | 2 | 公众号每日增量基础窗口（天）；同样支持自动补齐，封顶 `WECHAT_MAX_WINDOW_DAYS` |
| `WECHAT_MAX_WINDOW_DAYS` | 30 | 公众号每日增量窗口封顶（天） |
| `WECHAT_SOURCE_ENABLED` | 0 | 旧代理公众号源总开关：原 wewe-rss 代理已死（2026-07-20 平台下线），**永久停用**；接替方案见下方 `WEREAD_SOURCE_ENABLED`（`monitors/wechat.py` 保留不动） |
| `WEREAD_SOURCE_ENABLED` | 0 | **weread 直连公众号源总开关**（代理接替方案；代码默认 `0`，需在 `.env` 显式设 `1` 才参与）：每日增量经微信读书登录态页内 fetch `/web/mp/articles` 发现新文（时间窗语义），正文走 mp 原文直链不经 weread；订阅名单复用 `subscriptions.json` 的 wechat 列表（当前：中金点睛、哥飞），bookId 映射在 `monitors/weread.py`（`BOOK_ID_FALLBACK` + `.mp_cache.json` + `.mp_bookid_cache.json`），新增号用 `scripts/wechat_skill.py resolve --name` 在线解析（见 `references/mp-backend-cdp.md`）；cookie 失效自动弹码等扫码、验证码由会话内模型过码、双层配额熔断（日 25/小时 6）。机制/防封纪律见 `references/weread-direct-source.md` |
| `WEREAD_WINDOW_DAYS` | 2 | weread 增量**基础时间窗**（天）：只抓窗口内发布的文章（按 createTime 过滤，与更新频率无关）；0=关闭时间过滤。断跑自动补齐见下方封顶 |
| `WEREAD_MAX_WINDOW_DAYS` | 30 | weread 增量窗口**封顶**（天）：断跑 N 天按 gap 拉长窗口补回，最多补 30 天 |
| `WEREAD_MAX_PAGES` | 15 | weread 单号单轮翻页安全上限（每页 20 条；正常 30 天窗口 ≤2 页） |
| `WEREAD_AUTO_RELOGIN` | 1 | 登录态失效（-2041 且无验证码）自动续期：打开微信读书登录页截二维码等扫码（落 `monitors/weread_login_qr.png`），扫码成功 cookie 浏览器内自动生效、继续抓取；0=退回纯上报 |
| `WEREAD_RELOGIN_WAIT` | 180 | 等待扫码时长（秒），超时本轮跳过该源 |
| `WEREAD_DAILY_QUOTA` | 25 | **weread 单日请求配额（熔断线·日层）**：列表请求按天持久化计数（`monitors/.weread_quota.json`，跨天自动清零），到线即熔断——日常监控跳过公众号源（B站/scys 照跑）、补全任务停止并提示「已达上限，明天再跑即续批」 |
| `WEREAD_HOURLY_QUOTA` | 6 | **weread 小时级请求上限（熔断线·小时层）**：按自然小时计数、整点自动恢复；防短时密集触发连环验证码（2026-09-19 事故教训）。任一层到线都熔断，健康度行报对应层 |
| `WEREAD_CAPTCHA_SERIAL_LIMIT` | 2 | **连环码熔断阈值（高危风控信号）**：正常只出 1 次人机验证；按滑动窗口判定，最近 `WEREAD_CAPTCHA_SERIAL_WINDOW_MIN` 分钟内出现第 2 次「确定」提交 = 解码后立刻又来，行为像人机/请求过多，自动熔断 weread 全部请求（不再按自然日计数——旧逻辑跨午夜会被 quota_record 改写的 date 污染而误熔断，见 2026-09-27 修复） |
| `WEREAD_CAPTCHA_SERIAL_WINDOW_MIN` | 30 | **连环码判定窗口（分钟）**：两次「确定」提交间隔 ≤ 此值才视为连环；间隔更长（如隔数小时/跨午夜的两次正常验证）不触发 |
| `WEREAD_RISK_COOLDOWN_HOURS` | 12 | 连环码触发后的冷却时长（小时），到期自动恢复 |
| `WEREAD_LIST_GAP` | 2 | weread 每号列表请求间隔下限（秒，+0~1s 抖动）；防封纪律：单日十几请求封顶，勿调小 |
| `WEREAD_DAILY_PAGES` | 1 | （已由时间窗语义取代，保留兼容）每号每次运行拉的基础页数 |
| `WECHAT_CLIENT_FLOW` | `collect` | 客户端先读清单再取链接。`legacy` 回退旧流程，旧版技能也会触发回退 |
| `WECHAT_CLIENT_FIRST_RUN_LIMIT` | 20 | 首跑跨屏取链的候选上限。加 `--client-baseline-only` 时仅写首屏基线 |
| `WECHAT_CLIENT_COLLECT_SCREENS` | 12 | 首跑或增量一次采集清单的屏数上限 |
| `WECHAT_CLIENT_BACKFILL_SCREENS` | 200 | 按日期补齐一次采集清单的屏数上限 |
| `WECHAT_CLIENT_COLLECT_MAX_ITEMS` | 10000 | 原始清单条数上限，包含相邻屏重叠条目 |
| `WECHAT_CLIENT_BATCH_CHUNK` | 40 | 单次批量取链的标题数上限 |
| `WECHAT_CLIENT_MAX_SCROLL_DOWN` | 12 | 批量中每篇标题向下查找的次数上限 |
| `WECHAT_CLIENT_BACKFILL_DAYS` | 30 | `--client-backfill` 省略 `--since` 时的天数 |
| `WECHAT_CLIENT_BACKFILL_STATE` | `monitors/.wxclient_backfill.json` | 补齐断点文件，可用独立路径进行验收 |
| `WECHAT_CLIENT_UIA_PROBE` | 0 | 设为 `1` 输出主页 UIA 探针到技能日志目录 |
| `WECHAT_IDENTITY_GATE` | 1 | 抓到正文后，核对可识别的页面号名与订阅名、别名是否一致 |
| `WECHAT_CLIENT_MAX_PAGES` | 20 | `legacy` 单号单次增量扫描页数上限 |
| `WECHAT_CLIENT_PAGE_ITEMS` | 20 | `legacy` 每次 `--list/--scroll-page` 返回候选上限 |
| `WECHAT_CLIENT_MIN_TITLE_LEN` | 8 | 客户端主页候选最短标题长度（过短的多为时间/元数据，直接过滤） |
| `WECHAT_CLIENT_ACCOUNT_GAP` | 3 | 客户端源号间停顿秒数 |
| `WECHAT_CLIENT_ARTICLE_GAP` | 2 | 逐篇兼容路径的篇间停顿秒数 |
| `WECHAT_CLIENT_MAX_ARTICLE_FAILS` | 4 | 项目侧连续取链失败阈值。批量中尚未执行的条目不计失败 |
| `WECHAT_CLIENT_TOPMOST` | 1 | 运行期把微信窗口置顶（脚本结束恢复）；显式 `0` 关闭 |
| `WECHAT_CLIENT_FOCUS_RETRIES` | 2 | 失焦/遮挡类失败的有界重试次数（重试前 ensure-search） |
| `WECHAT_CLIENT_CTRL_CLICK` | 0 | 实验：点账号卡时按 Ctrl，尝试新标签/新窗口；默认关 |
| `BILI_PAGE_SIZE` | 50 | 单页拉取条数（覆盖整个时间窗口） |
| `BILI_SHORT_DYNAMIC_MAX` | 80 | 短动态轻量化阈值（字）：净化后正文 ≤ 此值走「速览」，不走重总结模板 |
| `FIRST_RUN_LIMIT` | 50 | 首跑每类型安全上限（实际受 `BILI_SAFETY_CAP`=50 夹取，防极端 UP 刷爆） |
| `STATE_KEEP` | 1000 | 每源 `seen` 保留的最大 ID 数（`mark_seen` 按源裁剪，防 `state.json` 膨胀） |
| `LOG_KEEP_DAYS` | 7 | 滚动日志/旧分片保留天数：`shared/rolling_log.py` 按天切文件（`foo.YYYYMMDD.log`）写入时惰性清理过期文件，`run_status/` 旧 run 分片同策略按 mtime 清理；适用于系列进度 / 扫码轮询 / CDP 启动 / 看护心跳 / 门禁拦截台账等全部滚动日志 |

### 公众号认证（非 `.env`）

公众号经 `weread.111965.xyz` 转发发现新文，认证 token 落在 `monitors/.wechat_auth.json`（已 gitignore），是转发服务器自签 JWT，**数小时即失效**。`run.py` 检测到失效会弹二维码（`RELOGIN_QR:`）并阻塞等待扫码：交互式（Windows 本机）会话**扫到即刷新 token、本次自动继续抓取公众号源**（无需手动重跑）；若 `WECHAT_RELOGIN_WAIT`（默认 180s）内未扫码，则**本次跳过公众号源、保 B站照跑、下次运行恢复**；headless/自动化（`WECHAT_RELOGIN_WAIT=0`）下无人看码等价于跳过。无「稳 + 免费 + 免维护」方案，详见 `monitors/README.md` 注意事项。

续期排查：扫码后仍未恢复公众号，先看当日滚动日志 `monitors/.poll_daemon.YYYYMMDD.log`（按天切文件，旧文件按 `LOG_KEEP_DAYS` 清理）是否出现 `[poll-success]`（说明 daemon 抓到 token）；若只有 `[poll-error#n]` 或一直 `status=pending`，说明 weread proxy 当前不稳定（超时/5xx）或二维码 UUID 已过期（被微信扫码后服务端会很快销毁旧 UUID），重新触发一次 `run.py` 生成新二维码再扫即可。

### 公众号历史回溯（backfill）`.env` 变量

补回某公众号**最近稳定窗口内**漏抓的文章，复用 `monitors/run.py --backfill` 子命令（详见 `monitors/README.md`「公众号历史回溯（续批）」）。

> ⚠️ **不追求抓全**：由于代理 `publishTime` 元数据伪造，无法可靠判定「已抓到起点」，故队列 job **跑一次即标记 done**，不追求 exhaustive 抓全。想补更多就多跑几轮续批。

以下为底层 env（通常由 `--backfill` 自动设置，一般无需手填）：

| 变量 | 默认值 | 作用 |
|------|--------|------|
| `WECHAT_BACKFILL` | 0 | 置 `1` 启用回溯模式：翻历史页 + 范围限定到 `WECHAT_BACKFILL_NAMES`。⚠️ **无自动完成判定**——`reached_since` / `proxy_depth` 判定已移除（代理 `publishTime` 伪造会导致假完成），队列 job 跑一次即标记 done |
| `WECHAT_BACKFILL_NAMES` | 空 | 回溯目标公众号名（逗号分隔，须存在于 `subscriptions.json`），**必填**；缺则 `discover` 直接 `raise` 拒绝，防污染其他源 `seen` |
| `WECHAT_BACKFILL_SINCE` | 0 | 回溯起点（Unix 时间戳，由 `--since` 自动换算，缺省=今天-`WECHAT_BACKFILL_DAYS`）；仅用于过滤返回文章，**不用于判定是否抓完** |
| `WECHAT_BACKFILL_PAGES` | 20 | 回溯最多翻页数（防御代理返回超深历史导致请求风暴）真源 `monitors/wechat.py:316` |
| `WECHAT_BACKFILL_DAYS` | 35 | `--backfill` 未显式给 `--since` 时的默认窗口天数（= 今天 - 35 天）真源 `monitors/backfill.py:32` |
| `WECHAT_RELOGIN_WAIT` | 180 | 微信 token 失效时等待扫码秒数；设 `0` 则无人值守直接跳过（自动化续批用此值防阻塞） |
| `FIRST_RUN_LIMIT` | 50 | 回溯每批上限（= `--batch`）；抓全历史页后只 `mark` 本批 `new` 为 seen，保留跨运行续批能力 |

> ⚠️ 代理按「条数」而非「时间」截断历史：发文稀疏的号（如哥飞）同样约 100 条上限即可铺到 2025 年中；发文极密的号（如生财有术）同样上限只够到 2026-06，更早文章在代理侧不可达，代码无解。

### UP 视频批量字幕抓取（scripts/fetch_up_range.py）

对「UP 主全量视频」批量抓字幕并**入待总结队列**（与 `scys_batch_fetch.py` 同构：抓取 → 入 `monitors/pending_summaries.json`，prompt/folder 预计算，子 Agent 消费，不再依赖会话手搓）。三步：

```bash
# 1) 拉 UP 全量视频列表 → notes/_scraped/bili_<uid>_videos.json
python scripts/list_up_videos.py --uid <数字UID>
# 2) 抓字幕 + 抓到即入队（结果日志落 notes/_scraped/<author>_fetch_results.json）
python scripts/fetch_up_range.py 1 242 --uid <UID> --author <UP名>
# 3) 清洗队列（dedup 已总结自动出队）后派子 Agent 消费（条目已带预计算 prompt/folder）
python scripts/filter_pending.py
```

- 入队条目：url/title/author/note_type（分类器）/tags/publish_time/folder（统一路由器预计算）/series（官方合集名，无则空）/raw_file/prompt（`get_note_prompt + QUALITY_GATE_SELFCHECK`）/queued_at；
- **合集识别（2026-10-06）**：入队时经 `scripts/up_seasons.py` 拉官方合集（ugc_season）→BV 映射
  （缓存 `notes/_scraped/bili_<uid>_seasons.json`，`--refresh-seasons` 重拉），命中合集的条目
  folder 归【监控】/<平台>/<账号>/<合集名>；合集名命中账号 `series_exclude` → 跳过不入队
  （返回 `series-excluded`）；映射拉取失败降级全部落【日更】（不阻塞抓取）；
- 已在队列或已总结过（dedup 闸门）→ 自动跳过；`--no-enqueue` 可退回纯抓取；
- 队列路径可被 `MON_PENDING_SUMMARY_PATH` 覆盖（与 monitors 并行模式约定一致）；
- **待抓过滤三合一（2026-09-06，V4）**：todo = 列表切片 − fetch_results 真完成条目 −
  dedup 索引批量命中（`batch_is_summarized`）− risk_skip。以前经监控/其它路径补过的
  视频在**抓取前**就被剔除，不再浪费字幕请求；
- **系列去重预扫（`--dedup-series` 默认开）**：预扫逐条 view 归并同系列（0.5~1.5s 抖动，
  412 即熔断 exit 87），归并后**逐集独立入队**（PLAN-20260908：不再喂 idx 最小代表触发
  整季抓取，该机制已退役）；被覆盖集写**结构化 JSON 凭证**（`{"covered_by":…}`）进
  fetch_results，`_is_really_done` 按 `covered_by` 字段识别（2026-09-06 修复 V1：旧凭证
  仅 54 字符，被「>100 字符」门槛误判为超时误记，导致被覆盖集每轮重进 todo → 回退单
  视频重抓 + 重复入队成单篇）；
- **环境异常熔断（2026-09-06，V6）**：连续 2 批子进程「无输出秒退且 0 请求」（rc=1）
  → 判运行环境异常熔断（exit 88），不再空转烧完批间延迟；
- **重置工具**：`scripts/reset_up_backfill.py --uid <uid> --author <名> [--apply]`——
  用户清空某 UP 的 Obsidian 内容后成套清 fetch_results/dedup/本地系列
  文件夹（迁移到备份目录，可回滚）；vault 记录对账与超期文件报告见
  `scripts/vault_lifecycle.py`；
- **GC 不可再生域白名单（2026-09-07，P2-5）**：`.env` `GC_NONREGEN_HOSTS`（逗号分隔，
  缺省 `mp.weixin.qq.com`）——`vault_lifecycle.py gc` 淘汰过期记录时，URL 命中不可再生
  域的条目**永久保留**（公众号正文代理侧已不可达，删了就永远抓不回来；其余域过期
  记录只清中间产物、可重抓再生）。

**限速与风控防护（2026-09-03，两轮迭代）**——教训：零间隔连续抓 2 小时+ 会触发 B站 412 风控，且失败重试 + yt-dlp/ASR 兜底会让每条失败视频反而发出更多请求，越抓越拦：

- **请求级硬顶（2026-09-03 晚，Q2/Q3 落地）**：`BILI_MAX_REQ_PER_HOUR`（默认 **170** 请求/小时），滑动 1h 窗口，挂在 `videos/fetch.py:_bili_urlopen` 这个 HTTP 单一咽喉上——**单视频补齐 / 监控等所有 B站管线自动共用**（系列整季批量管线已退役，PLAN-20260908）。预算可算：每视频 ≈3 请求，170 请求/小时 ≈ 56 视频/小时（爬坡起始档；校准上限 **300**，协议见下方「预算爬坡协议」；用 `<作者>_backfill_*.json` 运行日志里的密度/412 出现点校准）。**动态调整**：命中 412 自动降预算 ×0.7（下限 30），本轮内生效。仅靠条间延迟 15~30s 只能压到 ≈440 请求/小时，压不进安全区，必须有请求级硬顶。
- 条间随机延迟 **15~30s**（`--delay-min/--delay-max`），消除机器脉冲节奏（批内由 `run.py --batch-file` 循环执行，批间由编排层执行）；
- **批量化进程模型**：每 `--batch-size`（默认 8）条共用 1 个子进程（129 集 ≈ 17 进程，消除每条一次 Python 冷启动）；
- 单条 412「跳过+记录」进 `<作者>_risk_skip.json`，仅【连续】达 `--risk-threshold`（默认 3）才熔断整批（exit 87）；`--no-stop-on-risk` = 永不熔断；冷却后 `--reset-risk-skip` 重新尝试；
- cookie 惰性轮换：运行开始/命中 412 后自动 nav 校验，失效则从本机 Chrome 提取（事件记入运行日志；手动 `python scripts/bili_cookie_refresh.py`）；**监控轮次同样接入（2026-09-09）**——B站监控的失效表现是 -101/空数据而非 412，被动钩子在监控场景不触发，故 `discover_all` 在有 B站订阅时**主动探测**：失效自动 CDP 轮换并刷新进程内 `_COOKIE`/环境变量/`_SESSION`，结果并入健康度行（`cookie已轮换` / `cookie检测失败`，正常态静默）；未配置 `BILI_COOKIE` 的游客态跳过检测（轮换会短暂关闭 Chrome，游客态用户不应被惊动）；
- **结构化运行日志**：`notes/_scraped/<作者>_backfill_<ts>.log` + `.json`（请求级追踪：密度 avg/min/max gap、req/min、412/413/429/timeout 计数、逐条 outcome、cookie 事件）；运行开始自动清理超 `--log-ttl-days`（默认 7）且**无异常**的旧日志，有异常的永久保留；
- 「真成功」判定 = rc==0 且 stdout 含字幕内容（旧版超时条目会误记上一条 rc，重跑即自动修复）；只跳过真成功条目，失败/缺失自动重抓；

**预算爬坡协议（2026-09-09 定档，校准上限 300）**——170/300 均为经验值（唯一真实 412 来自 cookie 失效，尚无密度型 412 数据点），按梯子校准：

- **预算覆盖范围**：只统计走 `videos/fetch.py:_bili_urlopen` 的管线（单视频总结 / UP 批量抓取：view + dm_view + subtitle_cdn ≈3 请求/视频，**CC 字幕两步都占预算**）；monitors B站接口（自有 `requests.Session`，靠 BILI_GAP 限速）、scys（CDP 真浏览器）、公众号（微信代理）、ASR 音频下载（yt-dlp→CDN）**不占预算**；预算按进程各自计数，UP 批量补齐与监控 B站轮次同时跑时密度叠加，避免重叠；
- **为什么封顶 300**：条间 15~30s + 批内小间隔 → 物理节奏上限 ≈400~440 请求/h，300 低于该值 → 预算始终是第一限流器，412 熔丝永不失效（封顶是「停止条件」而非「安全余量」，风险红线未知）；
- **爬坡规则**：起始 170 → 每完成一批 **0 风险标记**（412 / -352 / 连续空返回 / 验证码）的批次 → **+30**（170→200→230→260→290→300 封顶，约 5 个有效批次）；首次出现风险标记 → **退一档并停**，手动把新档位写进 `.env`；
- **有效校准批次**：一批的实际请求数 ≥ 当前档位（≈ 档位/3 个视频）才算数，小批量试跑不算；
- **前提与判定**：爬坡前提 = 新鲜 cookie（412 先看运行日志 `cookie_events` 排除 cookie 失效，再怪密度）；判定依据 = `notes/_scraped/<作者>_backfill_*.log/.json` 的 `video_outcomes` + `http_trace`（412 计数、请求密度）；
- **档位即状态**：当前爬到哪一档 = `.env` 的 `BILI_MAX_REQ_PER_HOUR` 当前值，无需额外状态文件；新会话读本节 + `.env` 即知进度与下一步动作；
- **收益参考**：170 档 ≈56 视频/h（500 视频 ≈8.8h）→ 300 档 ≈100 视频/h（500 视频 ≈5h）。

批量模式自动注入的子进程环境变量（日常单视频调用不受影响）：

| 变量 | 默认 | 作用 |
|------|------|------|
| `BILI_SUB_RETRIES` | 3 | 字幕列表接口（dm/view）重试次数；批量脚本自动设 1（失败不当场重试，留给下一轮） |
| `BILI_FAILFAST_412` | 空 | 置 `1` 后命中 HTTP 412 立即终止该视频请求链（跳过 yt-dlp/ASR 兜底）并输出 `RISK_CONTROL_412_STOP` 标记；批量脚本自动设 1 |

### 调度

**已移除自动调度（2026-07-24）**：不再由 WorkBuddy automation 每日 10:00/17:00 驱动。改为**用户主动触发**——用户说「跑一次 / 跑一下」等关键词即运行 `python monitors/run.py --mode auto --apply`（详见 `monitors/README.md`「新会话快速执行」）。
