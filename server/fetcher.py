"""從網頁讀縮圖與標題。規則跟 App 的 WebUrls、PageMeta、MetaFetcher 一樣，改了要兩邊一起改。"""

import codecs
import ipaddress
import re
import socket
import time
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import urlsplit

import httpx

MAX_BYTES = 1024 * 1024
TIMEOUT = 15.0
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/141.0.0.0 Mobile Safari/537.36",
    "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8",
    "Accept": "text/html,application/xhtml+xml,image/*;q=0.9,*/*;q=0.8",
}

# 有些網站（維基百科）擋假裝成瀏覽器的程式，老實說自己是誰反而放行
PLAIN_USER_AGENT = "LinkPreview/1.0"

IMAGE_KEYS = ("og:image:secure_url", "og:image", "og:image:url", "twitter:image", "twitter:image:src")
TITLE_KEYS = ("og:title", "twitter:title")


class Unreachable(Exception):
    """連不上、逾時、HTTP 4xx/5xx、內網位址。"""


class _Refused(Unreachable):
    """HTTP 403、429：網站不讓我們看。"""


@dataclass(frozen=True)
class PageMeta:
    image_url: str | None
    title: str | None


# ---- 網址 ----

# 網址停在空白、引號、角括號，以及中文的標點
_CANDIDATE = re.compile(r"""https?://[^\s<>"'`「」『』（）【】《》〈〉，。、！？；：…　]+""", re.IGNORECASE)


def is_web_url(text: str | None) -> bool:
    try:
        parts = urlsplit(text or "")
        parts.port  # 超過 65535 會丟 ValueError
        httpx.URL(text or "")
    except (ValueError, httpx.InvalidURL):
        return False
    return parts.scheme in ("http", "https") and bool(parts.hostname)


def extract_url(text: str) -> str | None:
    """取出第一個 http(s) 網址，原樣回傳（不正規化，清單裡照字串比對）。"""
    return next((url for m in _CANDIDATE.finditer(text) if is_web_url(url := _trim_trailing(m.group()))), None)


def _trim_trailing(url: str) -> str:
    while url:
        if url[-1] in ".,;:!?" or (url[-1] == ")" and url.count(")") > url.count("(")):
            url = url[:-1]
        else:
            break
    return url


# ---- 解析 ----


class _HeadParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.metas: list[tuple[str, str]] = []
        self.image_src: list[str] = []
        self.base: str | None = None
        self.title: str | None = None
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        a = {name: value or "" for name, value in reversed(attrs)}  # 重複的屬性算第一個
        if tag == "meta" and "content" in a:
            for key in {a.get("property", "").lower(), a.get("name", "").lower()}:
                self.metas.append((key, a["content"]))
        elif tag == "link" and "href" in a and a.get("rel", "").lower() == "image_src":
            self.image_src.append(a["href"])
        elif tag == "base" and "href" in a and self.base is None:
            self.base = a["href"].strip()
        elif tag == "title" and self.title is None:
            self.title = ""
            self._in_title = True

    handle_startendtag = handle_starttag

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_title:
            self.title += data

    def contents(self, keys) -> list[str]:
        return [content for key in keys for name, content in self.metas if name == key]


_HEADER_CHARSET = re.compile(r"""charset\s*=\s*["']?([^"';\s]+)""", re.IGNORECASE)
_META_CHARSET = re.compile(rb"""<meta[^>]+charset\s*=\s*["']?\s*([\w-]+)""", re.IGNORECASE)
# 網頁寫的編碼名稱，瀏覽器實際用的是範圍比較大的那個
_WIDER = {"big5": "big5hkscs", "gb2312": "gb18030", "gbk": "gb18030", "iso8859-1": "cp1252"}


def _codec(name: str | None) -> str | None:
    try:
        found = codecs.lookup(name or "").name
    except LookupError:
        return None
    return _WIDER.get(found, found)


def _decode(body: bytes, content_type: str) -> str:
    """Content-Type 的 charset 先，再看 BOM、<meta charset>，都沒有當 UTF-8。解不開的字用 � 代替，不整頁放棄。"""
    header = _HEADER_CHARSET.search(content_type)
    meta = _META_CHARSET.search(body)
    encoding = (
        _codec(header.group(1) if header else None)
        or ("utf-8-sig" if body.startswith(codecs.BOM_UTF8) else None)
        or _codec(meta.group(1).decode("ascii", "ignore") if meta else None)
        or "utf-8"
    )
    try:
        return body.decode(encoding, errors="replace")
    except LookupError:  # base64、hex 這類不是文字編碼
        return body.decode("utf-8", errors="replace")


def _resolve(base: str, value: str) -> str | None:
    value = value.strip()
    if not value:
        return None
    try:
        url = str(httpx.URL(base).join(value))
    except (httpx.InvalidURL, ValueError):
        return None
    return url if is_web_url(url) else None


def parse_page(body: bytes, content_type: str, final_url: str) -> PageMeta:
    """[final_url] 是轉址之後的網址，相對網址以它為準（有 <base href> 的話以 base 為準）。"""
    head = _HeadParser()
    head.feed(_decode(body, content_type))
    base = _resolve(final_url, head.base or "") or final_url
    images = head.contents(IMAGE_KEYS) + head.image_src
    titles = head.contents(TITLE_KEYS) + [head.title or ""]
    return PageMeta(
        image_url=next((url for value in images if (url := _resolve(base, value))), None),
        title=next((text for value in titles if (text := " ".join(value.split()))), None),
    )


# ---- 連線 ----


def _public_ip(host: str, port: int) -> str:
    """查 [host] 的 IP。有任何一個不是公開位址就拒絕，不然可以透過這支程式去連主機上的其他服務。"""
    try:
        found = [info[4][0] for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)]
    except (OSError, UnicodeError) as e:
        raise httpx.ConnectError(f"找不到 {host}") from e
    if not found or not all(ipaddress.ip_address(ip).is_global for ip in found):
        raise httpx.ConnectError(f"{host} 不是公開的位址")
    return next((ip for ip in found if ":" not in ip), found[0])


class _PublicOnly(httpx.HTTPTransport):
    """連到檢查過的那個 IP，不讓底下再查一次 DNS（第二次可能換成內網位址）。每次轉址也都會經過這裡。"""

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        host = request.url.raw_host.decode("ascii")
        port = request.url.port or (443 if request.url.scheme == "https" else 80)
        pinned = httpx.Request(
            request.method,
            request.url.copy_with(host=_public_ip(host, port)),
            headers=request.headers,  # 已經有原本的 Host
            stream=request.stream,
            extensions={**request.extensions, "sni_hostname": host},  # 憑證照原本的網域驗證
        )
        return super().handle_request(pinned)


def fetch(url: str, *, timeout: float = TIMEOUT, allow_private: bool = False) -> PageMeta:
    """抓一個網頁。[allow_private] 只給測試用（測試的假網站在 127.0.0.1）。"""
    try:
        return _fetch(url, HEADERS, timeout, allow_private)
    except _Refused:
        return _fetch(url, {**HEADERS, "User-Agent": PLAIN_USER_AGENT}, timeout, allow_private)


def _fetch(url: str, headers: dict, timeout: float, allow_private: bool) -> PageMeta:
    deadline = time.monotonic() + timeout
    # 不留連線：連線池認的是 IP，同一個 IP 上的不同網站不能共用
    limits = httpx.Limits(max_keepalive_connections=0)
    transport = httpx.HTTPTransport(limits=limits) if allow_private else _PublicOnly(limits=limits)
    try:
        with (
            httpx.Client(transport=transport, timeout=timeout, headers=headers, follow_redirects=True, max_redirects=10) as client,
            client.stream("GET", url) as response,
        ):
            if response.status_code in (403, 429):
                raise _Refused(f"HTTP {response.status_code}")
            if not response.is_success:
                raise Unreachable(f"HTTP {response.status_code}")
            content_type = response.headers.get("Content-Type", "")
            if content_type.strip().lower().startswith("image/"):
                return PageMeta(image_url=url, title=None)  # 網址本身就是一張圖
            body = bytearray()
            for chunk in response.iter_bytes():
                body += chunk
                if len(body) >= MAX_BYTES:
                    break
                if time.monotonic() > deadline:
                    raise Unreachable("逾時")
            return parse_page(bytes(body[:MAX_BYTES]), content_type, str(response.url))
    except (httpx.HTTPError, httpx.InvalidURL) as e:
        raise Unreachable(str(e)) from e
