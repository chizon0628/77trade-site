import pytest

from xttdl.linkparse import extract_urls, is_short, parse
from xttdl.models import Platform, UnsupportedLink
from xttdl.paths import author_folder_name, file_name, safe_name


@pytest.mark.parametrize("url,platform,kind,handle,pid", [
    ("https://x.com/SpaceX/status/2053173499984818195", Platform.X, "post", "SpaceX", "2053173499984818195"),
    ("https://twitter.com/SpaceX/status/2053173499984818195?s=20&t=abc", Platform.X, "post", "SpaceX", "2053173499984818195"),
    ("https://mobile.twitter.com/a_b/status/123/photo/1", Platform.X, "post", "a_b", "123"),
    ("https://x.com/i/status/123456", Platform.X, "post", None, "123456"),
    ("https://x.com/i/web/status/123456", Platform.X, "post", None, "123456"),
    ("x.com/NASA", Platform.X, "profile", "NASA", None),
    ("https://x.com/NASA/media", Platform.X, "profile", "NASA", None),
    ("https://twitter.com/NASA/", Platform.X, "profile", "NASA", None),
    ("https://www.tiktok.com/@hankgreen1/video/7047596209028074758?lang=en", Platform.TIKTOK, "post", "hankgreen1", "7047596209028074758"),
    ("https://www.tiktok.com/@tiktok/photo/7704774145829063967", Platform.TIKTOK, "post", "tiktok", "7704774145829063967"),
    ("https://www.tiktok.com/@/video/7502829297573432594?_r=1&u_code=x", Platform.TIKTOK, "post", None, "7502829297573432594"),
    ("https://m.tiktok.com/v/7047596209028074758.html", Platform.TIKTOK, "post", None, "7047596209028074758"),
    ("https://www.tiktok.com/@nasa", Platform.TIKTOK, "profile", "nasa", None),
    ("https://tiktok.com/@some.user_1/", Platform.TIKTOK, "profile", "some.user_1", None),
])
def test_parse(url, platform, kind, handle, pid):
    t = parse(url)
    assert (t.platform, t.kind, t.handle, t.post_id) == (platform, kind, handle, pid)


@pytest.mark.parametrize("url", ["https://x.com/home", "https://x.com/explore", "https://youtube.com/watch?v=1",
                                 "https://www.tiktok.com/foryou", "https://x.com/search?q=a"])
def test_reject(url):
    with pytest.raises(UnsupportedLink):
        parse(url)


def test_short_detection():
    assert is_short("https://vm.tiktok.com/ZMabc/")
    assert is_short("https://vt.tiktok.com/ZSabc/")
    assert is_short("https://www.tiktok.com/t/ZTabc/")
    assert is_short("https://t.co/abc")
    assert not is_short("https://x.com/a/status/1")


def test_extract_multiple():
    text = ("看这个 https://x.com/a/status/1，还有\nhttps://www.tiktok.com/@b/video/2?x=1\n"
            "重复 https://x.com/a/status/1 以及 tiktok.com/@c")
    urls = extract_urls(text)
    assert urls == ["https://x.com/a/status/1", "https://www.tiktok.com/@b/video/2?x=1",
                    "https://tiktok.com/@c"]


def test_safe_names():
    assert safe_name('a<b>c:"d/e\\f|g?h*') == "a_b_c__d_e_f_g_h_"
    assert safe_name("CON") == "CON_"
    assert safe_name("name. . ") == "name"
    assert len(safe_name("x" * 300)) == 60
    assert author_folder_name("Hank Green", "hankgreen1") == "Hank Green (@hankgreen1)"
    assert author_folder_name("NASA", "NASA") == "NASA"
    assert author_folder_name("", "") == "unknown"
    assert author_folder_name("😀 名字/斜杠", "h") == "😀 名字_斜杠 (@h)"
    n = file_name(0, "123", 2, "JPEG")
    assert n.endswith("_123_02.jpeg")


def test_error_mapping():
    from xttdl.adapters.base import map_error
    from xttdl.models import AuthRequired, NotFound, RateLimited, NetworkError
    assert isinstance(map_error(Exception("'Could not authenticate you'")), AuthRequired)
    assert isinstance(map_error(Exception("AuthRequired: authenticated cookies needed")), AuthRequired)
    assert isinstance(map_error(Exception("HTTP Error 429: Too Many Requests")), RateLimited)
    assert isinstance(map_error(Exception("HTTP Error 404: Not Found")), NotFound)
    assert isinstance(map_error(Exception("HTTP Error 502: Bad Gateway")), NetworkError)


def test_tiktok_unexpected_page_is_rate_limit():
    from xttdl.adapters.base import map_error
    from xttdl.models import RateLimited
    e = map_error(Exception("ERROR: [TikTok] 7047596209028074758: Unexpected response from webpage request"))
    assert isinstance(e, RateLimited) and e.retryable
