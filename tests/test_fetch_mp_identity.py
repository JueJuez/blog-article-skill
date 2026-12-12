"""mp 文章页账号身份提取 + 进程内缓存（articles/fetch.py，2026-12-12）。

保护的需求：
- 号名真源只有 `var nickname = htmlDecode("…")` / `var nickname = "…"` / 页头 `id="js_name"`
  三处，按此优先级取；`og:article:author` 是作者署名（≠ 号名），广告位 / 小程序 / cgiData
  的 nick_name(nickname) 都是噪音，一律不取。
- 身份记录是观测零件：任何异常、任何输入都不许影响原有抓取结果与返回形状。
- 缓存按 URL 键、最多保留 2000 条、超出丢最旧；未知 URL 返回两个空串。

夹具是从两个真实 mp 页面（中金点睛 / 哥飞，各约 4MB）按行号截取的原文片段，
非相邻行之间用「…」行代替省略部分，便于回源核对。
"""
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from articles import fetch as af

MP_URL_CICC = "https://mp.weixin.qq.com/s/HfdpJ-nMrBYRgWQJcXis8A"
MP_URL_GEFEI = "https://mp.weixin.qq.com/s/pvHsJMEvjWY9VGEhlhcVwA"

# 中金点睛页（HfdpJ-nMrBYRgWQJcXis8A.html）第 548 / 1654–1656 / 47369 / 6443–6444 行。
# og:article:author 是作者署名「中金研究」，不等于号名「中金点睛」。
CICC_HTML = (
    '  <meta property="og:article:author" content="中金研究" />\n'
    '…\n'
    '<script type="text/javascript" nonce="623854191" reportloaderror>\n'
    '  var biz = "MzI3MDMzMjg0MA==" || "";\n'
    '  var bizuin = "MzI3MDMzMjg0MA==" || "";\n'
    '…\n'
    'var nickname = htmlDecode("中金点睛");\n'
    '…\n'
    '              <a role="button" tabindex="0" class="wx_tap_link js_wx_tap_highlight weui-wa-hotarea" id="js_name">\n'
    '                中金点睛              </a>\n'
)

# 哥飞页（pvHsJMEvjWY9VGEhlhcVwA.html）第 548 / 1654–1655 / 45406–45407 / 4478–4479 行。
GEFEI_HTML = (
    '  <meta property="og:article:author" content="我是哥飞" />\n'
    '…\n'
    '<script type="text/javascript" nonce="274988514" reportloaderror>\n'
    '  var biz = "MjM5OTIzMzYyMA==" || "";\n'
    '…\n'
    'var is_follow = "";\n'
    'var nickname = htmlDecode("哥飞");\n'
    '…\n'
    '               <a role="button" tabindex="0" class="wx_tap_link js_wx_tap_highlight weui-wa-hotarea" id="js_name">\n'
    '                哥飞              </a>\n'
)

# 中金点睛页第 23953–23954 行：biz 的第二种写法（值在 || 右侧）。
BIZ_SECOND_FORM_HTML = (
    '      var mid = "" || "" || "2247850159";\n'
    '      var biz = "" || "MzI3MDMzMjg0MA==";\n'
)

# 以下噪音均照录自中金点睛页（行号见各常量），同页真实存在。
AUTHOR_META_HTML = '  <meta property="og:article:author" content="中金研究" />\n'
AD_NOISE_HTML = (            # 45912–45918：广告位
    "    biz_info: {\n"
    "      user_name: 'gh_1e80bb81a1d2',\n"
    "      nick_name: '微信广告',\n"
    "      head_img: 'https://wxa.wxs.qq.com/res/images/bizsdk/preview/wxlogo.png',\n"
    "    },\n"
)
MINIPROGRAM_NOISE_HTML = (   # 38646–38649：小程序卡片的属性名映射表
    '      s$2 = {\n'
    '        path: "data-miniprogram-path",\n'
    '        nickname: "data-miniprogram-nickname",\n'
    '        avatar: "data-miniprogram-avatar",\n'
)
# 10202 / 23965 / 1711–1712：与目标写法形近但不是契约来源的页面 JS
NEAR_MISS_NICKNAME_HTML = (
    "      brandName: !!supportNewTopBar && window.nickname === '' ? '未命名账号' : window.title,\n"
    "        var hit_nickname = ret.hit_nickname;\n"
    "                          user_name: 'gh_2474c33c9534',\n"
    "                          nick_name: '中金点睛',\n"
)
# 1656 / 8736 / 13907 / 17556：biz 的形近行，一个都不能命中
NEAR_MISS_BIZ_HTML = (
    '  var bizuin = "MzI3MDMzMjg0MA==" || "";\n'
    "    var bizMap = getBizMap();\n"
    "    var biz = opt.biz || window.biz;\n"
    "    var bizAccountStatus = arguments.length > 3 ? arguments[3] : undefined;\n"
)

EMPTY_IDENTITY = {"nickname": "", "biz": ""}
CICC_IDENTITY = {"nickname": "中金点睛", "biz": "MzI3MDMzMjg0MA=="}


@pytest.fixture(autouse=True)
def _isolate_mp_identity_cache(monkeypatch):
    """每个用例独享一份空缓存：既不串案，也不污染同进程里的其它测试。"""
    monkeypatch.setattr(af, "_MP_IDENTITY", {})


# ---------------------------------------------------------------------------
# extract_mp_identity：真实片段
# ---------------------------------------------------------------------------

def test_real_fragment_cicc():
    """中金点睛：号名取 htmlDecode，不取作者署名「中金研究」；biz 取「值在左」的写法。"""
    assert af.extract_mp_identity(CICC_HTML) == CICC_IDENTITY


def test_real_fragment_gefei():
    """哥飞：同上；biz 取「MjM5OTIzMzYyMA==」。"""
    assert af.extract_mp_identity(GEFEI_HTML) == {"nickname": "哥飞", "biz": "MjM5OTIzMzYyMA=="}


def test_biz_second_form():
    """biz 写法二（var biz = "" || "<值>"）取 || 右侧的值；没有号名来源则 nickname 为空。"""
    assert af.extract_mp_identity(BIZ_SECOND_FORM_HTML) == {"nickname": "", "biz": "MzI3MDMzMjg0MA=="}


# ---------------------------------------------------------------------------
# extract_mp_identity：噪音不得误取
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("noise", [
    AUTHOR_META_HTML, AD_NOISE_HTML, MINIPROGRAM_NOISE_HTML,
    AUTHOR_META_HTML + AD_NOISE_HTML + MINIPROGRAM_NOISE_HTML,
], ids=["author_meta", "ad_nick_name", "miniprogram_nickname", "all_three"])
def test_noise_alone_yields_empty_nickname(noise):
    """只有作者署名 / 广告位 / 小程序卡片时，nickname 必须为空串。"""
    assert af.extract_mp_identity(noise) == EMPTY_IDENTITY


def test_author_meta_is_never_mistaken_for_account_name():
    """og:article:author 是署名：同页有号名时取号名，只有署名时取空，两种情况都不取署名。"""
    assert af.extract_mp_identity(CICC_HTML)["nickname"] == "中金点睛"
    assert af.extract_mp_identity(AUTHOR_META_HTML + GEFEI_HTML.replace("我是哥飞", ""))["nickname"] == "哥飞"


def test_page_js_near_misses_are_ignored():
    """window.nickname / var hit_nickname / cgiData 的 nick_name 都不是契约来源。"""
    assert af.extract_mp_identity(NEAR_MISS_NICKNAME_HTML) == EMPTY_IDENTITY


@pytest.mark.parametrize("html", [NEAR_MISS_BIZ_HTML], ids=["biz_near_misses"])
def test_biz_near_misses_are_ignored(html):
    """var bizuin / var bizMap / var biz = opt.biz || window.biz / var bizAccountStatus 都不命中。"""
    assert af.extract_mp_identity(html)["biz"] == ""


@pytest.mark.parametrize("value", [
    "MzI3==",                       # 6 位，短于 8
    "A" * 41,                       # 41 位，长于 40
    "MzI3MDMzMjg0MA==x_y",          # 含 base64 字符集之外的字符
    "中金点睛中金点睛中金点睛",       # 非 base64 字符集
], ids=["too_short", "too_long", "bad_charset", "cjk"])
def test_biz_rejects_values_outside_contract(value):
    """biz 只认字符集 A-Za-z0-9+/= 且长度 8–40 的值，其余给空串。"""
    html = f'  var biz = "{value}" || "";\n'
    assert af.extract_mp_identity(html) == EMPTY_IDENTITY


@pytest.mark.parametrize("value", ["ABCDEFGH", "A" * 40], ids=["len_8", "len_40"])
def test_biz_accepts_length_boundaries(value):
    html = f'  var biz = "{value}" || "";\n'
    assert af.extract_mp_identity(html)["biz"] == value


def test_biz_skips_empty_and_takes_first_valid():
    """两种写法各给一个候选：空串跳过，认文档顺序里第一个合法值。"""
    html = '  var biz = "" || "";\n' + BIZ_SECOND_FORM_HTML
    assert af.extract_mp_identity(html)["biz"] == "MzI3MDMzMjg0MA=="
    assert af.extract_mp_identity('  var biz = "" || "";\n') == EMPTY_IDENTITY


# ---------------------------------------------------------------------------
# extract_mp_identity：字面量写法、实体与转义、js_name 兜底、优先级
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("stmt, expected", [
    ('var nickname = "哥飞";', "哥飞"),
    ("var nickname = '哥飞';", "哥飞"),
    (r'var nickname = "A\"B\\C";', 'A"B\\C'),            # 转义引号、转义反斜杠
    ('var nickname = "" || "哥飞";', "哥飞"),             # 同页 biz 的脚手架写法
    ('var nickname = "" || htmlDecode("哥飞");', "哥飞"),
    ('var nickname = "  哥飞\t";', "哥飞"),               # 首尾空白去掉
], ids=["dq", "sq", "escapes", "scaffold_literal", "scaffold_htmldecode", "strip"])
def test_nickname_statement_variants(stmt, expected):
    assert af.extract_mp_identity(stmt)["nickname"] == expected


def test_nickname_takes_first_non_empty_of_same_form():
    html = 'var nickname = htmlDecode("");\n…\nvar nickname = htmlDecode("哥飞");\n'
    assert af.extract_mp_identity(html)["nickname"] == "哥飞"


def test_nickname_html_entities_and_unicode_escapes():
    """HTML 实体要解码、\\uXXXX 要还原；先还原 JS 转义再解实体，与页面「JS 解析 → htmlDecode」的先后一致。"""
    assert af.extract_mp_identity('var nickname = htmlDecode("A&amp;B &#20013;&#37329;");')["nickname"] == "A&B 中金"
    assert af.extract_mp_identity(r'var nickname = htmlDecode("\u4e2d\u91d1\u70b9\u775b");')["nickname"] == "中金点睛"
    assert af.extract_mp_identity(r'var nickname = "\x54\x54\u53f7";')["nickname"] == "TT号"
    assert af.extract_mp_identity(r'var nickname = htmlDecode("\ud83d\ude00\u53f7");')["nickname"] == chr(0x1F600) + "号"
    assert af.extract_mp_identity(r'var nickname = htmlDecode("\u0026amp;");')["nickname"] == "&"


@pytest.mark.parametrize("raw, expected", [
    # 相邻转义逐个还原：早先的实现会把紧跟的下一个 \uXXXX 当代理对吞掉（中金点睛 → 中点）
    (r"\u4e2d\u91d1\u70b9\u775b", "中金点睛"),
    (r"\ud83d\ude00\u53f7", chr(0x1F600) + "号"),      # 代理对 + 普通字符
    (r"\ud800\udc00", chr(0x10000)),                  # 代理区两端边界
    (r"\udbff\udfff", chr(0x10FFFF)),
    (r"\ud83d\ud83d", r"\ud83d\ud83d"),               # 两个高位：不成对，原样保留
    (r"\ude00\ud83d", r"\ude00\ud83d"),               # 低位在前：不成对，原样保留
    (r"\ud83d\u4e2d", r"\ud83d" + "中"),              # 高位后跟普通字符：各算各的
    (r"a\\ud83d\\ude00b", r"a\ud83d\ude00b"),         # 转义反斜杠后是字面文本，不是转义
    (r"A\"B\\C\/", 'A"B\\C/'),                         # \" → "，\\ → \，\/ → /
    (r"\x54\x54", "TT"),
], ids=["consecutive", "pair_then_char", "pair_min", "pair_max", "two_high", "low_first",
        "high_then_bmp", "escaped_backslash", "single_char_escapes", "hex"])
def test_js_unescape_edge_cases(raw, expected):
    got = af._mp_js_unescape(raw)
    assert got == expected
    got.encode("utf-8")   # 任何输入都不产出无法编码的字符串（无孤立代理项）


@pytest.mark.parametrize("html, expected", [
    ('              <a role="button" tabindex="0" class="wx_tap_link js_wx_tap_highlight weui-wa-hotarea" id="js_name">\n'
     '                中金点睛              </a>\n', "中金点睛"),
    ("<a class='x' id='js_name'>哥飞</a>", "哥飞"),
    ('<a id="js_name">A&amp;B</a>', "A&B"),
    ('<a id="js_name"><span>哥飞</span></a>', "哥飞"),
], ids=["real", "single_quote_attr", "entity", "inner_tag"])
def test_js_name_fallback(html, expected):
    """前两种 var 写法都没有时，取页头 id="js_name" 元素文本（只解实体，不做 JS 转义）。"""
    assert af.extract_mp_identity(html)["nickname"] == expected


def test_js_name_requires_exact_id():
    assert af.extract_mp_identity('<a id="js_name_inner">不是号名</a>') == EMPTY_IDENTITY


def test_nickname_priority_htmldecode_then_literal_then_js_name():
    base = '<a id="js_name">页头号名</a>\nvar nickname = "字面量号名";\n'
    assert af.extract_mp_identity(base + 'var nickname = htmlDecode("权威号名");\n')["nickname"] == "权威号名"
    assert af.extract_mp_identity(base)["nickname"] == "字面量号名"
    assert af.extract_mp_identity('<a id="js_name">页头号名</a>')["nickname"] == "页头号名"


@pytest.mark.parametrize("bad", ["", None, 123, b'<a id="js_name">x</a>', object()])
def test_extract_handles_empty_or_non_string(bad):
    assert af.extract_mp_identity(bad) == EMPTY_IDENTITY


# ---------------------------------------------------------------------------
# 缓存：get_mp_identity / _record_mp_identity
# ---------------------------------------------------------------------------

def test_get_unknown_url_returns_empty_fields():
    assert af.get_mp_identity("https://mp.weixin.qq.com/s/never-fetched") == EMPTY_IDENTITY
    assert af.get_mp_identity("") == EMPTY_IDENTITY
    assert af.get_mp_identity(["not-hashable"]) == EMPTY_IDENTITY


def test_record_then_get():
    af._record_mp_identity(MP_URL_CICC, CICC_HTML)
    assert af.get_mp_identity(MP_URL_CICC) == CICC_IDENTITY
    # 键是 URL 原串：差一个字符就是另一篇
    assert af.get_mp_identity(MP_URL_CICC + "x") == EMPTY_IDENTITY


def test_get_returns_a_copy():
    af._record_mp_identity(MP_URL_CICC, CICC_HTML)
    got = af.get_mp_identity(MP_URL_CICC)
    got["nickname"] = "被调用方改了"
    assert af.get_mp_identity(MP_URL_CICC) == CICC_IDENTITY


def test_rerecord_same_url_refreshes_to_latest():
    af._record_mp_identity(MP_URL_CICC, CICC_HTML)
    af._record_mp_identity(MP_URL_CICC, GEFEI_HTML)
    assert af.get_mp_identity(MP_URL_CICC) == {"nickname": "哥飞", "biz": "MjM5OTIzMzYyMA=="}


def test_unidentifiable_page_is_not_recorded_and_never_erases_a_real_record():
    """墙页/空页取不到身份：不写（等价于未知），也不拿空值冲掉同 URL 先前记到的真身份。"""
    af._record_mp_identity(MP_URL_CICC, CICC_HTML)
    af._record_mp_identity(MP_URL_CICC, "<html><body>环境异常</body></html>")
    assert af.get_mp_identity(MP_URL_CICC) == CICC_IDENTITY

    af._record_mp_identity(MP_URL_GEFEI, "")
    assert af.get_mp_identity(MP_URL_GEFEI) == EMPTY_IDENTITY


def test_cache_evicts_oldest_beyond_cap(monkeypatch):
    monkeypatch.setattr(af, "_MP_IDENTITY_MAX", 3)
    url = "https://mp.weixin.qq.com/s/u{}"
    for i in range(5):
        af._record_mp_identity(url.format(i), f'var nickname = "号{i}";')
    assert list(af._MP_IDENTITY) == [url.format(i) for i in (2, 3, 4)]
    assert af.get_mp_identity(url.format(0)) == EMPTY_IDENTITY
    assert af.get_mp_identity(url.format(4)) == {"nickname": "号4", "biz": ""}


def test_eviction_orders_by_latest_record(monkeypatch):
    """重复 URL 重新记录后算「最近」：淘汰的是最久没被记录的那条。"""
    monkeypatch.setattr(af, "_MP_IDENTITY_MAX", 3)
    url = "https://mp.weixin.qq.com/s/u{}"
    for i in range(3):
        af._record_mp_identity(url.format(i), f'var nickname = "号{i}";')
    af._record_mp_identity(url.format(0), 'var nickname = "号0-新";')
    af._record_mp_identity(url.format(3), 'var nickname = "号3";')
    assert list(af._MP_IDENTITY) == [url.format(i) for i in (2, 0, 3)]


@pytest.mark.parametrize("html", [None, 123, b'<a id="js_name">x</a>', object(), ["x"]])
def test_record_never_raises_on_bad_html(html):
    af._record_mp_identity(MP_URL_CICC, html)
    assert af.get_mp_identity(MP_URL_CICC) == EMPTY_IDENTITY


@pytest.mark.parametrize("url", [None, "", 123, ["not-hashable"]])
def test_record_ignores_invalid_url(url):
    af._record_mp_identity(url, CICC_HTML)
    assert af._MP_IDENTITY == {}


# ---------------------------------------------------------------------------
# 两条抓取路径的写入点：记到了就查得到，出事也不影响原有结果
# ---------------------------------------------------------------------------

def _mp_page(identity_html):
    """给身份片段套一层页面壳，让 bs4 兜底能抽出 ≥100 字正文（直连成功分支的前提）。

    正文 <p> 必须放在片段前面：真实片段里的 <script> 开标签在原页很靠后才闭合，
    放它后面会被解析器当成脚本原文吞掉。
    """
    return f"<html><body><p>{'正文内容' * 40}</p>{identity_html}</body></html>"


class _FakePage:
    """playwright Page 的最小替身：只带 fetch_wechat_batch 会碰到的方法。"""

    def __init__(self, html, content_error=False):
        self._html, self._content_error, self.closed = html, content_error, False

    def goto(self, url, **kwargs):
        pass

    def wait_for_timeout(self, ms):
        pass

    def title(self):
        return "标题"

    def query_selector(self, sel):
        return None

    def evaluate(self, expr):
        return "正文" * 60

    def content(self):
        if self._content_error:
            raise RuntimeError("Target page has been closed")
        return self._html

    def close(self):
        self.closed = True


def _run_batch_without_chrome(monkeypatch, tmp_path, page):
    """用假 playwright 驱动 fetch_wechat_batch 的「live Chrome CDP」分支，不开真 Chrome。"""
    pwa = pytest.importorskip("playwright.sync_api")
    import login_cdp_fetch

    @contextmanager
    def _fake_playwright():
        browser = SimpleNamespace(contexts=[SimpleNamespace(new_page=lambda: page)])
        yield SimpleNamespace(chromium=SimpleNamespace(connect_over_cdp=lambda ws: browser))

    monkeypatch.setattr(login_cdp_fetch, "discover_chrome_devtools",
                        lambda: (9222, "/devtools/browser/fake"))
    monkeypatch.setattr(pwa, "sync_playwright", _fake_playwright)
    # out_dir 传绝对路径：产物落 tmp，不进仓库的 notes/_scraped
    return af.fetch_wechat_batch([MP_URL_CICC], out_dir=str(tmp_path / "wechat_batch"))


def test_direct_path_records_identity(monkeypatch):
    """直连路径：_download 拿到 HTML 的当下写缓存，fetch_web_content 仍返回三元组。"""
    monkeypatch.setattr(af, "_download", lambda u: (_mp_page(CICC_HTML), None))
    monkeypatch.setattr(af, "_record_images", lambda *a, **k: None)   # 图片台账不归本测试管

    res = af.fetch_web_content(MP_URL_CICC, cdp_on_fail=False)

    assert isinstance(res, tuple) and len(res) == 3
    assert len(res[1]) >= 100
    assert af.get_mp_identity(MP_URL_CICC) == CICC_IDENTITY


@pytest.mark.parametrize("downloaded", [
    (None, None),                         # _download 失败
    ("", None),                           # 频控空页
    ("<html><body>环境异常</body></html>", None),   # 没有号名字段的页面（替身，非真实墙页）
], ids=["download_failed", "empty_page", "no_identity_fields"])
def test_direct_path_without_identity_keeps_original_result(monkeypatch, downloaded):
    """墙页/空页：取不到身份不写、不抛异常，原有返回值（NEEDS_CDP）不变。"""
    monkeypatch.setattr(af, "_download", lambda u: downloaded)

    assert af.fetch_web_content(MP_URL_CICC, cdp_on_fail=False) is af.NEEDS_CDP
    assert af.get_mp_identity(MP_URL_CICC) == EMPTY_IDENTITY


def test_record_failure_never_breaks_direct_fetch(monkeypatch):
    """身份提取本身抛异常也不许影响抓取（观测零件铁律）。"""
    def _boom(html):
        raise RuntimeError("boom")
    monkeypatch.setattr(af, "extract_mp_identity", _boom)
    monkeypatch.setattr(af, "_download", lambda u: (_mp_page(CICC_HTML), None))
    monkeypatch.setattr(af, "_record_images", lambda *a, **k: None)

    res = af.fetch_web_content(MP_URL_CICC, cdp_on_fail=False)

    assert isinstance(res, tuple) and len(res) == 3


def test_cdp_batch_records_identity_from_page_content(monkeypatch, tmp_path):
    """不传 session 的 CDP 批量路径：页面还开着时取 page.content() 写缓存，返回形状不变。"""
    page = _FakePage(CICC_HTML)

    res = _run_batch_without_chrome(monkeypatch, tmp_path, page)

    assert res == {MP_URL_CICC: ("标题", "正文" * 60, 0)}
    assert page.closed
    assert af.get_mp_identity(MP_URL_CICC) == CICC_IDENTITY


def test_cdp_batch_survives_page_content_failure(monkeypatch, tmp_path):
    """page.content() 抛异常：正文结果照常，身份按未知处理。"""
    page = _FakePage(CICC_HTML, content_error=True)

    res = _run_batch_without_chrome(monkeypatch, tmp_path, page)

    assert res == {MP_URL_CICC: ("标题", "正文" * 60, 0)}
    assert af.get_mp_identity(MP_URL_CICC) == EMPTY_IDENTITY
