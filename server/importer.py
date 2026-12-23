"""把匯出的 JSON、zip 讀回來。規則跟 App 的 Import 一樣（Markdown 只有 App 能匯入）。"""

import json
import re
import uuid
import zipfile
from pathlib import Path
from typing import BinaryIO

from fetcher import is_web_url
from store import Duplicate, Store

MAX_TEXT_BYTES = 20 * 1024 * 1024
MAX_IMAGE_BYTES = 5 * 1024 * 1024


class ImportFailed(Exception):
    """整個檔案都不能用，訊息直接給使用者看。"""


def is_jpeg(data: bytes | bytearray) -> bool:
    return data.startswith(b"\xff\xd8")


def write_whole(path: Path, data: bytes) -> None:
    """先寫到旁邊再改名，寫到一半不會留下半張圖。"""
    partial = path.with_suffix(".part")
    partial.write_bytes(data)
    partial.replace(path)


def run(file: BinaryIO, store: Store, thumbs: Path) -> dict:
    """回 {added, duplicates, broken}。網址已經在清單裡、同一個檔案裡重複的都跳過，只算第一筆。"""
    file.seek(0)
    archive = None
    try:
        if file.read(2) == b"PK":
            archive = zipfile.ZipFile(file)
            text = _read(archive, "links.json", MAX_TEXT_BYTES)
            if text is None:
                raise ImportFailed("zip 裡沒有 links.json（Markdown 只有手機 App 能匯入）")
        else:
            file.seek(0)
            text = file.read(MAX_TEXT_BYTES + 1)
            if len(text) > MAX_TEXT_BYTES:
                raise ImportFailed("檔案太大了，不像是 ThumbLinks 匯出的")
        links = _links(text)
        return _add(links, archive, store, thumbs)
    except (zipfile.BadZipFile, NotImplementedError) as e:
        raise ImportFailed("這個 zip 打不開") from e
    finally:
        if archive:
            archive.close()


def _links(text: bytes) -> list:
    try:
        data = json.loads(re.sub(rb"^\xef\xbb\xbf", b"", text))
    except (ValueError, RecursionError) as e:
        raise ImportFailed(f"不是 JSON，或格式有錯：{e}" if isinstance(e, json.JSONDecodeError) else "不是 JSON") from e
    links = data.get("links") if isinstance(data, dict) else None
    if not isinstance(links, list):
        raise ImportFailed("找不到連結：要是 ThumbLinks 匯出的 JSON")
    return links


def _add(links: list, archive: zipfile.ZipFile | None, store: Store, thumbs: Path) -> dict:
    result = {"added": 0, "duplicates": 0, "broken": 0}
    seen, wanted = set(), []
    for link in links:
        if not isinstance(link, dict) or not isinstance(link.get("url"), str) or not is_web_url(link["url"]):
            result["broken"] += 1
        elif link["url"] in seen or store.find(link["url"]):
            result["duplicates"] += 1
        else:
            seen.add(link["url"])
            wanted.append(link)
    # 匯出時新的在上：從下面開始加，時間一樣的順序才會跟原本一樣
    with store.batch():
        for link in reversed(wanted):
            thumbnail = link.get("thumbnail")
            url = file = None
            if not isinstance(thumbnail, str):
                result["broken"] += 1
                continue
            if is_web_url(thumbnail):
                url = thumbnail
            else:
                image = _read(archive, thumbnail, MAX_IMAGE_BYTES) if archive else None
                if image is None or not is_jpeg(image):
                    result["broken"] += 1
                    continue
                file = f"{uuid.uuid4()}.jpg"
                write_whole(thumbs / file, image)
            title, created_at = link.get("title"), link.get("created_at")
            try:
                store.add(
                    link["url"],
                    title if isinstance(title, str) else None,
                    url,
                    file,
                    created_at if isinstance(created_at, str) else None,
                    link.get("favorite") is True,
                )
                result["added"] += 1
            except Duplicate:
                result["duplicates"] += 1
    return result


def _read(archive: zipfile.ZipFile, name: str, limit: int) -> bytes | None:
    """zip 裡寫的大小不一定可信，最多讀 [limit]，超過當作沒有。"""
    try:
        with archive.open(name) as f:
            data = f.read(limit + 1)
    except (KeyError, RuntimeError, zipfile.BadZipFile):  # 沒有這個檔、有密碼、內容壞掉
        return None
    return data if len(data) <= limit else None
