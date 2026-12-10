# 微信搜一搜 · 浏览器 CDP + weread broker 实测

> 状态：**P0 实测（2026-12-02）**，已验证「搜索 + 文章列表 + 翻页」；2026-12-10 brain 把
> `content/wechat-search` 合并进 **`content/wechat-content`**（web 默认 / 客户端通道），
> 安装到 ZCode 用户级 `~/.zcode/skills/wechat-content/`；原 `wechat-search` 目录已不存在。
> 项目统一入口 `scripts/wechat_skill.py search|fetch`。
> 结论：微信搜一搜可以在普通 Chrome 里访问，底层走 **weread 的 `wx_search_broker_proxy`**；
> 只要 weread 登录态有效，就能拿到结构化文章列表（含永久 mp 直链），**不需要 GUI 自动化、不需要公众号后台**。
> 相关：`references/mp-backend-cdp.md`（公众号后台 CDP）、`references/weread-direct-source.md`（weread 登录/风控）。

## 1. 入口与依赖

- 页面：`https://search.weixin.qq.com/cgi-bin/newsearchweb/userclientjump?path=page/search/weread&query=<关键词>&platform=pc`
  - `path=page/search/weread` 可在普通浏览器渲染「搜一搜」页面；`path=page/search/christmas_jump` 会提示「请使用微信打开链接」，不可用。
- 依赖 **weread 登录态**（cookie `wr_skey`/`wr_vid`/`wr_rt`）。页面通过跨域请求
  `POST https://weread.qq.com/web/wx_search_broker_proxy` 代理搜索。
- 2026-12-02 实测：CDP profile 里 `wr_skey` 缺失（只有 `wr_rt`）→ 页面卡「加载中」，broker 返回
  `{"errCode":-2010,"errMsg":"用户不存在"}`。用 `monitors/weread.py:try_silent_renew()` 导航 weread 书架静默续期后
  `wr_skey` 出现，同一页面立即出结果。若 `wr_rt` 也被吊销，走既有 `trigger_weread_relogin()` 扫码。

## 2. 搜索接口（实测）

### 2.1 第一页

```http
POST https://weread.qq.com/web/wx_search_broker_proxy
Content-Type: application/json;charset=UTF-8
Referer: https://search.weixin.qq.com/   (浏览器自动带)

{"query":"保险","offset":0,"searchcookies":""}
```

响应 `200`，顶层 `ret=-1` 但 **`content.ret=0`**（以 `content.ret` 为准）：

```json
{
  "content": {
    "ret": 0,
    "query": "保险",
    "offset": 18,
    "continueFlag": 1,
    "searchID": "3619651280102392625",
    "cookies": "<opaque string，约 1.2KB>",
    "data": [
      {
        "type": 2, "real_type": 2, "resultType": 0, "subType": 0,
        "count": 1, "totalCount": 384,
        "items": [
          {
            "title": "医保和商业<em class=\"highlight\">保险</em>有什么区别？一文讲清",
            "desc": "……<em class=\"highlight\">保险</em>……",
            "docID": "2067231348976415978",
            "docType": 0,
            "doc_url": "http://mp.weixin.qq.com/s?__biz=...&mid=...&idx=1&sn=...&chksm=...#rd",
            "source": {"title": "肇庆医疗保障", "dateTime": "4天前", "tag": [{"title": "阅读 1万+", "type": 2}]},
            "timestamp": 1795786500,
            "thumbUrl": "https://mmbiz.qpic.cn/..."
          }
        ]
      }
    ]
  }
}
```

- 一页 15 个 box / 15 条文章；`content.offset` 是下一页 offset（实测 0→18→33→53）。
- 标题/摘要含 `<em class="highlight">`，需要去标签；`source.title` 是公众号名；`timestamp` 是发布时间。
- `doc_url` 是永久 `mp.weixin.qq.com/s?...` 链接（带 `__biz/mid/idx/sn`），可直接交给现有正文章节抓取管线。
- `source.tag` 里可能有「阅读 1万+」等热度标记。

### 2.2 翻页（实测）

```json
{"query":"保险","offset":18,"searchid":"3619651280102392625","searchcookies":"<上一页 content.cookies 原样字符串>"}
```

页码递推用 **`content.offset`**，不要自己按 15 加；`content.continueFlag=1` 表示还有下一页。
`searchcookies` 是字符串（内部是 JSON 文本），原样回传即可。

### 2.3 筛选（未实测，页面已有 UI）

响应 `content.advanceSearch.filters` 暴露了参数键：

| 维度 | 参数键 | 可选值 |
|---|---|---|
| 排序 | `HomePageAdvanceSortType` | 0 综合 / 1 最新 / 2 最热 |
| 类型 | `HomePageAdvanceSearchType` | 0 不限 / 1 文章 / 2 视频 |
| 时间 | `HomePageAdvancePublishTime` | 0 不限 / 1 最近一天 / 2 最近七天 / 3 最近半年 |
| 范围 | `HomePageAdvanceSearchScope` | 0 不限 / 1 已关注 / 2 最近看过 / 3 朋友赞过 |

筛选参数的请求体形态待抓（点 UI 筛选后看 `POST` body）；P0 只验证了默认「综合/全部」。

## 3. 与其它路线对比

| 路线 | 实测/资料 | 优点 | 代价 |
|---|---|---|---|
| **CDP + weread broker（本文件）** | ✅ 2026-12-02 实测搜索+翻页 | 结构化 JSON、永久 mp 直链、复用现有 CDP/weread 登录、无需 GUI | 依赖 weread 账号；结果带个性化/地域偏置；broker 可能变 |
| 微信 PC 客户端 GUI 自动化 | 开源 `Dhaizei/wechat-article-rpa`（2026-08，48★）已跑通 | 搜一搜真实客户端、覆盖文章/账号/问一问等 | 必须解锁桌面、UIA/OCR/视觉、慢且脆；版本/分辨率敏感 |
| 搜狗微信 `weixin.sogou.com` | 公开 | 无需登录 | 收录不全/滞后、频繁验证码、临时链接 |
| 多引擎 `site:mp.weixin.qq.com`（Bing/Baidu/360） | `ChenyuHeee/scrape-hub` | 公开、无需登录、收录较新 | 依赖通用引擎；不是微信原生索引 |
| 微信 hook/商业 API | `WeChatAPIs/wechatAPI` 等 | 功能多 | 灰产风险、封号/合规风险，不采用 |

## 4. 生产化（已落地为跨项目技能）

1. **brain `content/wechat-content`**（2026-12-10 合并重构；前身 `content/wechat-search`，commit `83cd74e`）：
   - `search`：关键词 → broker 分页 → 结构化结果（标题/账号/时间/摘要/直链/热度），支持 `--since`、`--sort latest|hot`、`--pages`。
   - `fetch`：从搜索结果或显式 URL 抓 mp 正文到 `articles/*.md`（CDP 抽 `#js_content`），供拆解。
   - `brief`：语义拆解由 agent 按 `references/brief-template.md` 写（结构/观点/素材/跨篇综合），不自动生成。
   - 项目侧调用：`python scripts/wechat_skill.py search --query "..." --json` / `fetch --url "..." --json`
     （底层 `~/.zcode/skills/wechat-content/scripts/wechat_search.py`）。
   - ⚠️ 2026-12-10 实测：统一入口 `wechat_content.py` 的 `fetch` / `quota` / `login` 子命令因
     `argparse.REMAINDER` 遇首个 `--xxx` 会报 unrecognized，项目适配器因此直调 `wechat_search.py`；
     不要照抄 `wechat_content.py fetch --url ...` 的示例。
2. **登录**：技能内置 weread 登录态检查 / 静默续期 / 扫码；`wr_rt` 失效时 `login --wait 600`。
3. **风控**：日预算（broker 20 次 / 正文 10 篇）、页间 ≥10s、默认 1~2 页；遇 `-2010`/验证码停手，不自动重试。
4. **筛选**：当前客户端过滤（文章 + `--since` + `--sort`）；服务端筛选参数形态待抓。
5. **去重**：按 `docID` + `doc_url` 双层；结果缓存由调用方决定（技能只输出 JSON/正文文件）。

## 5. 2026-12-10 复测与通道边界

- **web 实测**（本机，消耗搜索 1/20、正文 1/10）：`search --query "增额寿" --pages 1 --sort latest`
  返回 15 条，含 `title/account/publish_time/url/doc_id`，URL 是永久 mp 直链；
  `fetch --url` 抓正文 `ok`，1322 字，落盘 markdown 4594 字节（frontmatter 含标题/公众号/发布时间）。
- **登录态**：`wr_skey=True wr_rt=True logged_in=True`，当日配额从 0/20 起测；正文不占 weread 搜索配额。
- **客户端通道**（`wechat-content` 新增，2026-12-10 实机记录）：
  - 搜一搜结果默认落在「账号」tab；关键词命中公众号时 `articles=0`，脚本里 `TabX/TabY` 定义了但未用于切「文章」tab。
  - 抓文章走「账号卡 → 公众号主页（同一 `WeChatAppEx` 窗口）→ 文章卡」：`open --account "<号>"` 返回首页约 20 条 OCR 标题（无链接），再 `open --title "<标题>" --copy-url`。
  - 正文/留言用 `copy`（必须滚到底、出现「已无更多数据」；窗口在前台）；链接用 `url`（标题栏 `⋯` → 复制链接）。
  - 限制：Windows-only、前台窗口、一次约 20 条、列表无链接；**不接无人值守监控**，只用于人工调研/补抓。
- **按号历史列表**：公众号后台 `appmsgpublish` 仍受 `200013` 频控（见 `references/mp-backend-cdp.md`），
  不能作为全量历史源；按号每日增量仍走 `monitors/weread.py`。
