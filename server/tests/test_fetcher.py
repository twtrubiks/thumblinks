"""規則跟 App 的 WebUrlsTest、PageMetaTest、MetaFetcherTest 對齊。"""

import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import fetcher
from fetcher import PageMeta, Unreachable, extract_url, is_web_url, parse_page


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("https://example.com/article?id=1#top", "https://example.com/article?id=1#top"),
        ("  http://example.com\n", "http://example.com"),
        ("週末去爬山\nhttps://example.com/a", "https://example.com/a"),
        ("「週末去爬山」https://example.com/a，推薦給你", "https://example.com/a"),
        ("看這篇：https://example.com/a。", "https://example.com/a"),
        ("壞的 https://bad.example:99999/ 好的 https://example.com/a", "https://example.com/a"),
        ("https://a.example/ 和 https://b.example/", "https://a.example/"),
        ("see https://example.com/a.", "https://example.com/a"),
        ("(see https://example.com/a)", "https://example.com/a"),
        ("https://en.wikipedia.org/wiki/Java_(language)", "https://en.wikipedia.org/wiki/Java_(language)"),
        ("HTTPS://Example.com/A", "HTTPS://Example.com/A"),
        ("", None),
        ("example.com/a", None),
        ("ftp://example.com/a", None),
        ("https://", None),
        ("https:///path", None),
    ],
)
def test_extract_url(text, expected):
    assert extract_url(text) == expected


def test_is_web_url_rejects_scripts():
    assert not is_web_url("javascript:alert(1)")
    assert not is_web_url("data:image/png;base64,AAAA")
    assert not is_web_url(None)


def parse(head, url="https://example.com/blog/post.html", content_type="text/html; charset=utf-8"):
    return parse_page(f"<html><head>{head}</head><body><p>內文</p></body></html>".encode(), content_type, url)


def test_image_keys_in_order():
    tags = [
        ("link", '<link rel="image_src" href="/link.jpg">'),
        ("twitter-src", '<meta name="twitter:image:src" content="/twitter-src.jpg">'),
        ("twitter", '<meta name="twitter:image" content="/twitter.jpg">'),
        ("og-url", '<meta property="og:image:url" content="/og-url.jpg">'),
        ("og", '<meta property="og:image" content="/og.jpg">'),
        ("og-secure", '<meta property="og:image:secure_url" content="/og-secure.jpg">'),
    ]
    for i, (name, _) in enumerate(tags):
        head = "\n".join(tag for _, tag in tags[: i + 1])
        assert parse(head).image_url == f"https://example.com/{name}.jpg"


def test_property_and_name_both_count():
    assert parse('<meta name="og:image" content="https://example.com/a.jpg">').image_url == "https://example.com/a.jpg"
    assert parse('<meta name="og:title" content="標題">').title == "標題"


@pytest.mark.parametrize(
    ("head", "expected"),
    [
        ('<meta property="og:image" content="og.jpg">', "https://example.com/blog/og.jpg"),
        ('<meta property="og:image" content="//cdn.example.net/og.jpg">', "https://cdn.example.net/og.jpg"),
        ('<base href="https://s.example.com/x/"><meta property="og:image" content="og.jpg">', "https://s.example.com/x/og.jpg"),
        ('<base href="/static/"><meta property="og:image" content="og.jpg">', "https://example.com/static/og.jpg"),
        # 空白的、不是 http(s) 的往下找
        ('<meta property="og:image" content="  "><meta name="twitter:image" content="/t.jpg">', "https://example.com/t.jpg"),
        ('<meta property="og:image" content="data:image/png;base64,AA"><meta name="twitter:image" content="/t.jpg">', "https://example.com/t.jpg"),
        ('<meta property="og:image" content="javascript:alert(1)">', None),
    ],
)
def test_image_urls(head, expected):
    assert parse(head).image_url == expected


@pytest.mark.parametrize(
    ("head", "expected"),
    [
        ('<meta name="twitter:title" content="推特標題"><title>網頁標題</title>', "推特標題"),
        ("<title>\n   網頁\n\t  標題  </title>", "網頁 標題"),
        ('<meta property="og:title" content="  og&nbsp;&nbsp;標題 "><title>x</title>', "og 標題"),
        ('<meta property="og:title" content=" "><title>網頁標題</title>', "網頁標題"),
        ("<title>A &amp; B</title>", "A & B"),
        ("<title> </title>", None),
        ("", None),
    ],
)
def test_titles(head, expected):
    assert parse(head).title == expected


@pytest.mark.parametrize(
    ("head", "content_type"),
    [
        ('<meta charset="big5">', "text/html"),
        ("", "text/html; charset=Big5"),
        ('<meta charset="utf-8">', "text/html; charset=Big5"),  # 兩個不一樣照 Content-Type
        ('<meta http-equiv="Content-Type" content="text/html; charset=big5">', "text/html; charset=no-such-charset"),
    ],
)
def test_big5(head, content_type):
    body = f"<html><head>{head}<title>中文標題</title></head></html>".encode("big5")
    assert parse_page(body, content_type, "https://example.com.tw/").title == "中文標題"


def test_utf8_cut_in_the_middle_of_a_character():
    body = "<title>中文標題</title><body>內文".encode()[:-1]
    assert parse_page(body, "text/html", "https://example.com/").title == "中文標題"


# ---- 真的連線 ----


@pytest.fixture
def site():
    """假網站：routes[路徑] = (狀態碼, headers, body 或會自己寫的函式)，或看請求的 headers 決定的函式。"""
    routes, seen = {}, []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(dict(self.headers))
            route = routes[self.path]
            status, headers, body = route(self.headers) if callable(route) else route
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.end_headers()
            try:
                body(self.wfile) if callable(body) else self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    server.routes, server.seen, server.base = routes, seen, f"http://127.0.0.1:{server.server_port}"
    yield server
    server.shutdown()
    server.server_close()


HTML = {"Content-Type": "text/html; charset=utf-8"}


def get(url, **kwargs):
    return fetcher.fetch(url, allow_private=True, **kwargs)


def test_reads_image_and_title_with_browser_headers(site):
    site.routes["/a"] = (200, HTML, '<meta property="og:image" content="/og.jpg"><title>爬山</title>'.encode())
    assert get(f"{site.base}/a") == PageMeta(f"{site.base}/og.jpg", "爬山")
    assert site.seen[0]["User-Agent"] == fetcher.HEADERS["User-Agent"]
    assert site.seen[0]["Accept-Language"] == "zh-TW,zh;q=0.9,en;q=0.8"


def test_finds_image_after_a_long_head(site):
    head = "<script>" + "x" * 200_000 + '</script><meta property="og:image" content="/og.jpg">'
    site.routes["/a"] = (200, HTML, head.encode())
    assert get(f"{site.base}/a").image_url == f"{site.base}/og.jpg"


def test_redirects_resolve_against_the_final_url(site):
    site.routes["/s"] = (301, {"Location": "/blog/2026/post.html"}, b"")
    site.routes["/blog/2026/post.html"] = (200, HTML, b'<meta property="og:image" content="cover.jpg">')
    assert get(f"{site.base}/s").image_url == f"{site.base}/blog/2026/cover.jpg"


def test_an_image_is_its_own_thumbnail(site):
    site.routes["/photo"] = (200, {"Content-Type": "image/png"}, b"\x89PNG")
    assert get(f"{site.base}/photo") == PageMeta(f"{site.base}/photo", None)


@pytest.mark.parametrize("status", [404, 500, 503])
def test_http_errors(site, status):
    site.routes["/gone"] = (status, HTML, "<title>錯誤頁</title>".encode())
    with pytest.raises(Unreachable):
        get(f"{site.base}/gone")


def test_refused_as_a_browser_tries_again_with_its_own_name(site):
    """維基百科：假裝成瀏覽器回 429，老實報名字就給。"""

    def wiki(headers):
        honest = headers["User-Agent"] == fetcher.PLAIN_USER_AGENT
        return (200, HTML, "<title>玉山</title>".encode()) if honest else (429, HTML, b"")

    site.routes["/wiki"] = wiki
    assert get(f"{site.base}/wiki").title == "玉山"
    assert len(site.seen) == 2


def test_refused_twice_gives_up(site):
    site.routes["/gone"] = (403, HTML, b"")
    with pytest.raises(Unreachable, match="403"):
        get(f"{site.base}/gone")
    assert len(site.seen) == 2


def test_connection_refused():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    with pytest.raises(Unreachable):
        get(f"http://127.0.0.1:{port}/")


def test_slow_drip_stops_on_time(site):
    """一直有資料、但每次只給一點：單次讀取不會逾時，要靠整體的期限停下來。"""

    def drip(out):
        for _ in range(100):
            out.write(b"x" * 10)
            out.flush()
            time.sleep(0.05)

    site.routes["/slow"] = (200, HTML, drip)
    start = time.monotonic()
    with pytest.raises(Unreachable):
        get(f"{site.base}/slow", timeout=0.3)
    assert time.monotonic() - start < 2


def test_reads_at_most_one_megabyte(site):
    def huge(out):
        out.write(b'<meta property="og:image" content="/og.jpg">' + b"x" * fetcher.MAX_BYTES)
        out.flush()
        time.sleep(5)

    site.routes["/huge"] = (200, HTML, huge)
    start = time.monotonic()
    assert get(f"{site.base}/huge").image_url == f"{site.base}/og.jpg"
    assert time.monotonic() - start < 4


# ---- 不能拿來連內網 ----


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "10.0.0.5", "172.17.0.1", "192.168.1.1", "169.254.169.254", "100.64.0.1", "[::1]"])
def test_private_addresses_are_refused(host):
    with pytest.raises(Unreachable, match="不是公開的位址"):
        fetcher.fetch(f"http://{host}/", timeout=2)


def test_redirect_into_the_private_network_is_refused(site, monkeypatch):
    """公開的網站轉址到內網：第一跳放行，第二跳要擋下來。"""
    site.routes["/"] = (302, {"Location": f"http://localhost:{site.server_port}/secret"}, b"")
    site.routes["/secret"] = (200, HTML, b"<title>secret</title>")
    real = fetcher._public_ip
    monkeypatch.setattr(fetcher, "_public_ip", lambda host, port: "127.0.0.1" if host == "public.example" else real(host, port))
    with pytest.raises(Unreachable, match="不是公開的位址"):
        fetcher.fetch(f"http://public.example:{site.server_port}/", timeout=2)
    assert len(site.seen) == 1
    assert site.seen[0]["Host"] == f"public.example:{site.server_port}"  # 連 IP，但 Host 還是原本的網域
