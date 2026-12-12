# -*- coding: utf-8 -*-
"""SharedCdpSession.fetch_wechat 成功时记录账号身份（2026-12-12）。

保护的需求：监控主路径里撞墙的文章走 `fetch_wechat_batch(urls, session=session)`
→ `session.wechat_batch` → `fetch_wechat`。直连那次拿到的是墙页、取不到号名，
这一类文章的错号终检只能靠这里补记；不记就等于对撞墙篇静默跳过终检。

全程假 page，不开 Chrome；身份缓存按 URL 原串键，每个用例用独立缓存与 URL。
"""
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from articles import fetch as af
from shared import cdp_session as cdp

# 中金点睛页原文片段（同 tests/test_fetch_mp_identity.py 的 CICC_HTML）。
CICC_HTML = (
    '<script type="text/javascript" nonce="623854191" reportloaderror>\n'
    '  var biz = "MzI3MDMzMjg0MA==" || "";\n'
    'var nickname = htmlDecode("中金点睛");\n'
    '</script>\n'
)
BODY_OK = "正文内容" * 60          # ≥100 字且不含登录墙标记
UNKNOWN = {"nickname": "", "biz": ""}


@pytest.fixture(autouse=True)
def _fresh_identity_cache(monkeypatch):
    monkeypatch.setattr(af, "_MP_IDENTITY", {})


def _fake_page(html: str, body: str = BODY_OK):
    """playwright Page 的最小替身：只带 fetch_wechat / extract_body 会碰到的方法。"""
    page = SimpleNamespace()
    page.goto = lambda *a, **k: None
    page.wait_for_timeout = lambda *a, **k: None
    page.title = lambda: "文章标题"
    page.query_selector = lambda sel: None          # extract_body 走到 evaluate 兜底
    page.evaluate = lambda expr: body
    page.content = lambda: html
    page.closed = False
    page.close = lambda: setattr(page, "closed", True)
    return page


def _session(page):
    s = object.__new__(cdp.SharedCdpSession)
    s.new_page = lambda: page
    return s


def test_success_records_identity_from_page_content():
    url = "https://mp.weixin.qq.com/s/session_ok_1"
    page = _fake_page(CICC_HTML)

    result = _session(page).fetch_wechat(url)

    assert result == ("文章标题", BODY_OK, 0)
    assert af.get_mp_identity(url) == {"nickname": "中金点睛", "biz": "MzI3MDMzMjg0MA=="}
    assert page.closed is True


def test_login_wall_returns_none_and_records_nothing():
    url = "https://mp.weixin.qq.com/s/session_wall_1"
    page = _fake_page(CICC_HTML, body="请登录后查看全文" + BODY_OK)

    assert _session(page).fetch_wechat(url) is None
    assert af.get_mp_identity(url) == UNKNOWN
    assert page.closed is True


def test_short_body_returns_none_and_records_nothing():
    url = "https://mp.weixin.qq.com/s/session_short_1"
    page = _fake_page(CICC_HTML, body="太短")

    assert _session(page).fetch_wechat(url) is None
    assert af.get_mp_identity(url) == UNKNOWN


def test_page_content_failure_never_breaks_fetch():
    url = "https://mp.weixin.qq.com/s/session_boom_1"
    page = _fake_page(CICC_HTML)

    def boom():
        raise RuntimeError("page.content() 失败")

    page.content = boom

    assert _session(page).fetch_wechat(url) == ("文章标题", BODY_OK, 0)
    assert af.get_mp_identity(url) == UNKNOWN


def test_record_failure_never_breaks_fetch(monkeypatch):
    url = "https://mp.weixin.qq.com/s/session_boom_2"
    page = _fake_page(CICC_HTML)

    def boom(_url, _html):
        raise RuntimeError("记录身份失败")

    monkeypatch.setattr(af, "_record_mp_identity", boom)

    assert _session(page).fetch_wechat(url) == ("文章标题", BODY_OK, 0)
    assert page.closed is True


def test_wechat_batch_records_each_success(monkeypatch):
    """wechat_batch 逐篇调 fetch_wechat：成功的记身份，失败的（None）不记。"""
    ok_url = "https://mp.weixin.qq.com/s/session_batch_ok"
    bad_url = "https://mp.weixin.qq.com/s/session_batch_bad"
    pages = {ok_url: _fake_page(CICC_HTML), bad_url: _fake_page("", body="太短")}
    current = {}
    s = object.__new__(cdp.SharedCdpSession)
    s.new_page = lambda: current["page"]
    real_fetch = cdp.SharedCdpSession.fetch_wechat

    def fetch(self, url, wait_ms=8000):
        current["page"] = pages[url]
        return real_fetch(self, url, wait_ms=wait_ms)

    monkeypatch.setattr(cdp.SharedCdpSession, "fetch_wechat", fetch)
    # 输出目录走假路径：不往 notes/_scraped 里落任何东西。
    monkeypatch.setattr(cdp, "Path", lambda *a, **k: MagicMock())
    import login_cdp_fetch as lcf
    import profile_clone_fetch as pcf
    monkeypatch.setattr(lcf, "write_output", lambda *a, **k: None)
    monkeypatch.setattr(pcf, "slugify", lambda u: "x")

    out = s.wechat_batch([ok_url, bad_url])

    assert out[ok_url] == ("文章标题", BODY_OK, 0)
    assert out[bad_url] is None
    assert af.get_mp_identity(ok_url)["nickname"] == "中金点睛"
    assert af.get_mp_identity(bad_url) == UNKNOWN
