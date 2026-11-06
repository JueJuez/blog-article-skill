"""分P课程单集时长解析（2026-11-06 缺陷回归）。

缺陷：ASR 源完整性校验拿 view API 顶层 duration（=全部分P之和）跟单集音频比，
高效表达 P24（无 CC，音频 1662s）被判「仅覆盖 3%」而跳过 ASR，三次尝试全失败。
修法：`_episode_expect_duration` 优先取 ?p=N 对应 `pages[].duration`。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from videos.asr import _episode_expect_duration

INFO = {
    "duration": 61975,
    "pages": [
        {"page": 1, "cid": 1, "part": "P1", "duration": 1800},
        {"page": 24, "cid": 2, "part": "P24", "duration": 1662},
        {"page": 38, "cid": 3, "part": "P38", "duration": 900},
    ],
}


def test_page_duration_used_for_multipart_course():
    url = "https://www.bilibili.com/video/BV1VsQtBhEx4?p=24"
    assert _episode_expect_duration(INFO, url) == 1662


def test_page_one_uses_its_own_duration_not_total():
    url = "https://www.bilibili.com/video/BV1VsQtBhEx4?p=1"
    assert _episode_expect_duration(INFO, url) == 1800


def test_no_page_param_falls_back_to_total():
    url = "https://www.bilibili.com/video/BV1VsQtBhEx4"
    assert _episode_expect_duration(INFO, url) == 61975


def test_unknown_page_falls_back_to_total():
    url = "https://www.bilibili.com/video/BV1VsQtBhEx4?p=99"
    assert _episode_expect_duration(INFO, url) == 61975


def test_missing_page_duration_falls_back_to_total():
    info = {"duration": 600, "pages": [{"page": 2, "cid": 1, "part": "P2"}]}
    url = "https://www.bilibili.com/video/BV1VsQtBhEx4?p=2"
    assert _episode_expect_duration(info, url) == 600


def test_old_info_without_pages_keeps_total():
    url = "https://www.bilibili.com/video/BV1VsQtBhEx4?p=24"
    assert _episode_expect_duration({"duration": 1234}, url) == 1234
