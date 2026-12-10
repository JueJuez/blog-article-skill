# 公众号后台（mp.weixin.qq.com）· 项目接入与实测记录

> 状态：**P0 只读实测（2026-12-02）保留**；**2026-12-10 起能力所有权迁移到 brain `ops/selfmedia-backend`**
>（原 `ops/wechat-cdp` 与 `content/wechat-search` 合并重构），安装到 ZCode 用户级
> `~/.zcode/skills/selfmedia-backend/`。项目统一入口为 `scripts/wechat_skill.py`，
> 旧 `scripts/mp_backend_probe.py` 已退役。
> 目的：验证路线三（公众号后台 `searchbiz` + `appmsgpublish`）能否作为 weread 列表源之外的独立发现/补全通道。
> 结论先行：**`searchbiz` 可用，且能反推 weread bookId；`appmsgpublish` 在当前新号上被 `200013 freq control` 硬频控，暂不可用。**
> 外部资料见 `references/wechat-mp-sources.md` §6；weread 实测见 `references/weread-direct-source.md`。

## 1. 登录与 CDP 会话

- 入口：`https://mp.weixin.qq.com/`，走「扫码登录」。
- 登录/接口由 `selfmedia-backend` 技能负责（复用 `cdp-automation-profile` 内核），**本项目不另起浏览器、不导出 cookie/token**。
- 扫码后手机端**必须选「公众号」**：
  - 选到小程序会落到 `https://mp.weixin.qq.com/wxamp/index/index`，token 只有 9 位；拿它访问 `cgi-bin/home` 返回 `系统错误(200002)`，`searchbiz` 也会 `200002 invalid args`。
  - 公众号后台正确落点是 `https://mp.weixin.qq.com/cgi-bin/home?t=home/index&lang=zh_CN&token=...`，token 10 位，左侧菜单含「内容管理 / 草稿箱 / 素材库 / 发表记录」。
- 登录态可跨命令复用；若脚本进程退出时 Chrome 被回收，重新登录一次即可。不要用小程序 token 硬撞。
- 2026-12-10 本项目复检：`scripts/wechat_skill.py state --json` 返回 `logged_in=False`（后台登录态已过期）；
  未重扫、未重测 `appmsgpublish`。需要解析新号时先 `scripts/wechat_skill.py login --wait 600`。

## 2. 项目入口（2026-12-10 起）

```bash
# 自检技能安装位置与解释器（不联网）
python scripts/wechat_skill.py check

# 公众号后台登录态（只读）；未登录先扫码
python scripts/wechat_skill.py state --json
python scripts/wechat_skill.py login --wait 600

# searchbiz：按名称解析 fakeid / weread bookId，成功写 monitors/.mp_bookid_cache.json
python scripts/wechat_skill.py resolve --name "哥飞" --json
python scripts/wechat_skill.py resolve --name "中金点睛" --refresh --json

# appmsgpublish：读一页历史文章（实验；新号 200013 即停手）
python scripts/wechat_skill.py list --fakeid "MjM5OTIzMzYyMA==" --count 20 --json
python scripts/wechat_skill.py list --name "哥飞" --count 20 --gap 10 --json
```

直接调用技能（排查/不经过项目缓存时）：

```bash
python ~/.zcode/skills/selfmedia-backend/scripts/backend.py run wechat resolve --name "哥飞" --json
```

约束：一次命令只发显式指定的 1~2 个请求；默认 10s 以上间隔；`ret != 0` 只记录停手；
原始响应由技能写到状态目录 `dumps/`，URL 中 `token` 已脱敏；项目侧不落盘 cookie/token。

> 注意：`wechat-content` 统一入口的 `fetch` / `quota` / `login` 子命令在 2026-12-10 实测存在
> `argparse.REMAINDER` 透传问题（首个参数是 `--xxx` 会报 unrecognized），所以项目适配器直接调用
> `scripts/wechat_search.py`；公众号后台侧走 `backend.py run`（首个参数是 `resolve` 等非选项，透传正常）。

## 3. `searchbiz` 实测（✅ 可用）

```
GET https://mp.weixin.qq.com/cgi-bin/searchbiz
  ?action=search_biz&begin=0&count=5&query=<名称>&token=<10位>&lang=zh_CN&f=json&ajax=1
```

页面内 `fetch`（`credentials: include` + `X-Requested-With: XMLHttpRequest`）返回 `http=200, ret=0, err_msg=ok`。2026-12-02 实测两条：

| 名称 | fakeid | base64 解码 | weread bookId |
|---|---|---|---|
| 哥飞 | `MjM5OTIzMzYyMA==` | `2399233620` | `MP_WXS_2399233620` |
| 中金点睛 | `MzI3MDMzMjg0MA==` | `3270332840` | `MP_WXS_3270332840` |

→ **`bookId = "MP_WXS_" + base64.b64decode(fakeid)`，2/2 命中。**
这给 weread 新号入名单提供了一条在线解析路：每个新号 1 次 `searchbiz`，不需要手工抄 `MP_WXS_` id。
（只验证了 2 个号；实现解析器时仍应对结果做一次合理性校验，例如解码结果是否为纯数字。）

项目侧（2026-12-10 已落地）：

- `scripts/wechat_skill.py resolve --name <号>` 调用技能 → 校验 `MP_WXS_<纯数字>` → 写
  `monitors/.mp_bookid_cache.json`；同名多候选（`ambiguous`）不写缓存。
- `monitors/weread.py:resolve_book_ids` 读取顺序：`BOOK_ID_FALLBACK` → `.mp_cache.json`
  （旧代理 share_url 映射）→ `.mp_bookid_cache.json`（在线解析）。

## 4. `appmsgpublish` 实测（❌ 当前新号不可用）

```
GET https://mp.weixin.qq.com/cgi-bin/appmsgpublish
  ?sub=list&search_field=null&begin=0&count=20&query=&fakeid=<fakeid>
  &type=101_1&free_publish_type=1&sub_action=list_ex&token=<10位>&lang=zh_CN&f=json&ajax=1
```

2026-12-02 实测（新号：首页显示 0 原创、总用户数 1）：

| 尝试 | 间隔 | 结果 |
|---|---|---|
| 1 | searchbiz 后 10s | `ret=200013, err_msg="freq control"` |
| 2 | 再等 60s | 同上 |
| 3 | 再等 180s | 同上 |
| 4 | 再等 300s | 同上 |

参数与开源实现 `wechat-article/wechat-article-exporter` 的 `appmsgpublish` 一致；`200013` 是明确的频控，不是 `200002 invalid args`。判断：**新号在「查其他公众号文章列表」这个接口上信任度不足/有更严频控**，不是等几分钟能解的。当天已停手，不再连续撞。2026-12-10 未重测（后台登录态过期），结论沿用。

## 5. 待办 / 边界

1. **bookId 解析器（已完成）**：`searchbiz` → fakeid → `MP_WXS_<数字>` 由 `selfmedia-backend` 提供；
   项目侧用 `scripts/wechat_skill.py resolve` 并缓存，`resolve_book_ids` 已接入缓存 fallback。
   不要再在本项目重复实现登录/searchbiz。
2. **`appmsgpublish` 全量历史（暂挂）**：等这个号养一段时间（发过文章/有用户）后再试；或换一个用过一段时间的老公众号。重试时先用 `count=5`，单次、不自动翻页、不在无人值守里跑。
3. **安全边界**：个人单账号、低频、只读；不 `addToShelf`、不发布、不批量；遇到 `200013`/验证页立即停手，冷却数小时/隔天再试；不把公众号后台接进 `--mode auto`。
4. **未验证**：`__biz == fakeid`（没拿到 `appmsgpublish` 的 `link`，无法比对）；`appmsgpublish` 返回的 `link` 是否永久、是否带阅读数；`read_num/like_num` 对他人号是否可见。等接口放行后再补。

## 6. 与现有链路的关系

| 能力 | 现状 |
|---|---|
| 正文 | 仍走 `mp.weixin.qq.com/s/<token>` 直链 + 既有 CDP 破墙（`articles/fetch.py` / `wechat_batch`）；也可用 `wechat-content` 的 `fetch`（公开页面，实测可用） |
| 列表 | 仍走 `monitors/weread.py`（微信读书直连，日配额/扫码续期/过码） |
| 新号 bookId | **已新增**：`scripts/wechat_skill.py resolve`（`searchbiz` → fakeid → `MP_WXS_`），缓存 `monitors/.mp_bookid_cache.json` |
| 全量历史 | **暂不可用**：`appmsgpublish` 频控（当前新号） |
| 关键词发现 + 同业调研 | **已新增**：`scripts/wechat_skill.py search` / `fetch`（`wechat-content` web 通道），见 `references/weixin-search-broker.md` |
