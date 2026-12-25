"""ThumbLinks 的 server：網頁、給手機同步的 API。

所有 /api/ 都要 token：手機帶 `Authorization: Bearer <token>`，網頁用同一個 token 登入後換成 cookie。
"""

import asyncio
import hashlib
import hmac
import io
import json
import logging
import math
import os
import re
import tempfile
import time
import uuid
import zipfile
from contextlib import asynccontextmanager
from datetime import date, datetime
from pathlib import Path
from collections.abc import Callable
from typing import Annotated

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import fetcher
import importer
from store import Duplicate, Store, local_now

COOKIE = "thumblinks"
COOKIE_DAYS = 90
MAX_THUMB_BYTES = importer.MAX_IMAGE_BYTES
MAX_IMPORT_BYTES = 200 * 1024 * 1024
BACKUPS_KEPT = 14
# 同一個 IP 在 GUESS_WINDOW 秒內 token 錯 GUESSES 次，就先不收它的 token
GUESSES = 3
GUESS_WINDOW = 600
GUESS_IPS = 10_000
# App 上傳的縮圖檔名固定是 <uuid>.jpg，其他的一律不收（也擋掉 ../）
THUMB_NAME = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}\.jpg")
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; img-src * data:; base-uri 'none'; form-action 'self'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


ThumbName = Annotated[str, Field(pattern=rf"^{THUMB_NAME.pattern}$")]


class PreviewIn(BaseModel):
    text: str


class LinkIn(BaseModel):
    url: str
    title: str | None = None
    thumbnail_url: str | None = None
    thumbnail_file: ThumbName | None = None


class LinkPatch(BaseModel):
    title: str | None = None
    thumbnail_url: str | None = None
    thumbnail_file: ThumbName | None = None
    favorite: bool | None = None


class Change(BaseModel):
    url: str
    title: str | None = None
    thumbnail_url: str | None = None
    thumbnail_file: ThumbName | None = None
    created_at: str = ""
    favorite: bool = False
    updated_at: int
    deleted: bool = False


class SyncIn(BaseModel):
    since: int = 0
    changes: list[Change] = []


class Guesses:
    """記每個 IP 最近猜錯 token 的時間。只放在記憶體：server 重開就歸零。"""

    def __init__(self, limit: int = GUESSES, window: float = GUESS_WINDOW, clock: Callable[[], float] = time.monotonic):
        self.limit, self.window, self.clock = limit, window, clock
        self._failed: dict[str, list[float]] = {}

    def wait(self, ip: str) -> int:
        """[ip] 還要等幾秒才能再試，0 是現在就可以。"""
        recent = self._recent(ip)
        return 0 if len(recent) < self.limit else math.ceil(recent[-self.limit] + self.window - self.clock())

    def failed(self, ip: str) -> bool:
        """記一次猜錯。回傳這一次是不是剛好用完次數。"""
        if ip not in self._failed and len(self._failed) >= GUESS_IPS:
            for known in list(self._failed):  # 清掉過期的；還是滿的就丟最舊的，記憶體不會被灌爆
                self._recent(known)
            if len(self._failed) >= GUESS_IPS:
                del self._failed[next(iter(self._failed))]
        recent = self._recent(ip)
        recent.append(self.clock())
        self._failed[ip] = recent
        return len(recent) == self.limit

    def _recent(self, ip: str) -> list[float]:
        recent = [at for at in self._failed.get(ip, ()) if at > self.clock() - self.window]
        if recent:
            self._failed[ip] = recent
        else:
            self._failed.pop(ip, None)
        return recent


def create_app(
    data_dir: str | None = None, token: str | None = None, fetch=fetcher.fetch, guesses: Guesses | None = None
) -> FastAPI:
    token = token or os.environ.get("THUMBLINKS_TOKEN", "")
    if len(token) < 24:
        raise SystemExit("THUMBLINKS_TOKEN 要設定，至少 24 個字（openssl rand -hex 24）")
    secure_cookie = os.environ.get("THUMBLINKS_SECURE_COOKIE") == "1"
    # 前面有 nginx 時，連線的另一頭都是 nginx，真正的來源要看它帶的標頭
    ip_header = os.environ.get("THUMBLINKS_IP_HEADER", "")
    guesses = guesses or Guesses()
    log = logging.getLogger("uvicorn.error")
    data = Path(data_dir or os.environ.get("THUMBLINKS_DATA", "data"))
    thumbs = data / "thumbs"
    thumbs.mkdir(parents=True, exist_ok=True)
    store = Store(data / "thumblinks.db")
    # cookie 不直接放 token；換了 token，舊的 cookie 就一起失效
    session = hmac.new(token.encode(), b"session", hashlib.sha256).hexdigest()

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        task = asyncio.create_task(keep_backing_up())
        yield
        task.cancel()

    async def keep_backing_up():
        while True:
            try:
                await asyncio.to_thread(daily_backup, store, data / "backups")
            except Exception:  # 磁碟滿了之類：記下來，下個小時再試，不能讓備份從此停掉
                log.exception("自動備份失敗")
            await asyncio.sleep(3600)

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)

    def client_ip(request: Request) -> str:
        return (ip_header and request.headers.get(ip_header)) or (request.client.host if request.client else "")

    def note(request: Request, kind: str | None = None) -> None:
        """記進網頁上看得到的登入紀錄；沒給 [kind] 是手機同步成功，只留最後一次。

        記不進去（磁碟滿了之類）只寫 log：不能因為這樣就登不進來。
        """
        ip, agent = client_ip(request)[:64], request.headers.get("User-Agent", "")[:200]
        try:
            if kind is None:
                store.note_sync(ip, agent)
            else:
                store.note_auth(kind, "web" if request.url.path == "/api/login" else "api", ip, agent)
        except Exception:
            log.exception("登入紀錄寫不進去")

    async def refuse(request: Request) -> JSONResponse | None:
        """沒登入的回 401；同一個 IP 的 token 錯太多次回 429，這段時間連對的 token 也不收，不然還是可以一直猜。"""
        cookie = request.cookies.get(COOKIE, "")
        if hmac.compare_digest(cookie.encode(), session.encode()):
            return None  # cookie 有 256 bit，猜不到，不用算次數；已經登入的網頁也不受別人猜錯的影響
        bearer = request.headers.get("Authorization", "").removeprefix("Bearer ")
        if not bearer:
            return JSONResponse({"detail": "要先登入"}, status_code=401)
        ip = client_ip(request)
        if wait := guesses.wait(ip):
            return JSONResponse(
                {"detail": f"token 錯太多次，{-(-wait // 60)} 分鐘後再試"}, status_code=429, headers={"Retry-After": str(wait)}
            )
        if hmac.compare_digest(bearer.encode(), token.encode()):
            return None
        blocked = guesses.failed(ip)
        if blocked:
            log.warning("%s 的 token 錯了 %d 次，先擋 %d 秒", ip, guesses.limit, guesses.window)
        # 被擋的那段時間（上面的 429）不記，不然一直重試就洗版了。資料庫可能正在忙（匯入），不要卡住其他請求
        await asyncio.to_thread(note, request, "blocked" if blocked else "wrong")
        return JSONResponse({"detail": "要先登入"}, status_code=401)

    # 放在 middleware：沒登入的連 body 都不讀
    @app.middleware("http")
    async def guard(request: Request, call_next):
        if request.url.path.startswith("/api/") and (refused := await refuse(request)):
            response = refused
        else:
            response = await call_next(request)
        response.headers.update(SECURITY_HEADERS)
        if request.url.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    @app.post("/api/login")
    def login(request: Request, response: Response):
        """token 放在 Authorization，guard 已經檢查過了。"""
        log.info("%s 從網頁登入了", client_ip(request))  # 手機同步不經過這裡，不會每次同步都記一行
        note(request, "login")
        response.set_cookie(
            COOKIE, session, max_age=COOKIE_DAYS * 86400, httponly=True, samesite="strict", secure=secure_cookie
        )
        return {"ok": True}

    @app.post("/api/logout")
    def logout(response: Response):
        response.delete_cookie(COOKIE)
        return {"ok": True}

    # ---- 網頁 ----

    @app.get("/api/links")
    def list_links():
        return {"links": store.all()}

    @app.post("/api/preview")
    def preview(body: PreviewIn):
        """從貼上的文字取出網址、抓縮圖與標題。problem：no_image（網頁沒提供）、unreachable（連不上）。"""
        url = fetcher.extract_url(body.text)
        if url is None:
            raise HTTPException(422, "找不到網址")
        if existing := store.find(url):
            return {"url": url, "existing": existing}
        try:
            meta = fetch(url)
        except fetcher.Unreachable:
            return {"url": url, "title": None, "thumbnail_url": None, "problem": "unreachable"}
        return {
            "url": url,
            "title": meta.title,
            "thumbnail_url": meta.image_url,
            "problem": None if meta.image_url else "no_image",
        }

    @app.post("/api/links", status_code=201)
    def add_link(body: LinkIn):
        if not fetcher.is_web_url(body.url):
            raise HTTPException(422, "網址要是 http(s)://")
        check_thumbnail(body.model_dump(include={"thumbnail_url", "thumbnail_file"}, exclude_none=True))
        try:
            return store.add(body.url, body.title, body.thumbnail_url, body.thumbnail_file)
        except Duplicate:
            raise HTTPException(409, "已經在清單裡了") from None

    @app.patch("/api/links")
    def edit_link(url: str, body: LinkPatch):
        changes = body.model_dump(exclude_unset=True)
        if thumbnail := {k: v for k, v in changes.items() if k.startswith("thumbnail_")}:
            check_thumbnail(thumbnail)
        if "favorite" in changes and changes["favorite"] is None:
            raise HTTPException(422, "favorite 要是 true 或 false")
        if (link := store.update(url, changes)) is None:
            raise HTTPException(404, "這一筆已經不在了")
        return link

    @app.delete("/api/links")
    def delete_link(url: str):
        if not store.delete(url):
            raise HTTPException(404, "這一筆已經不在了")
        return {"ok": True}

    def check_thumbnail(given: dict):
        if len(given) != 1:
            raise HTTPException(422, "縮圖要剛好一個")
        if "thumbnail_url" in given and not fetcher.is_web_url(given["thumbnail_url"]):
            raise HTTPException(422, "縮圖要是 http(s):// 的圖片網址")
        if "thumbnail_file" in given and not (given["thumbnail_file"] and (thumbs / given["thumbnail_file"]).exists()):
            raise HTTPException(422, "沒有這張圖")

    @app.get("/api/trash")
    def trash():
        return {"links": store.trash()}

    @app.post("/api/trash/restore")
    def restore(url: str):
        if (link := store.restore(url)) is None:
            raise HTTPException(404, "這一筆不在最近刪除裡")
        return link

    @app.get("/api/auth-log")
    def auth_log():
        """登入紀錄（新的在上）、手機最後一次同步。"""
        return {"events": store.auth_log(), "last_sync": store.last_sync()}

    @app.post("/api/import")
    async def import_file(request: Request):
        """body 就是檔案本身：匯出的 .json 或 .zip。已經在清單裡的跳過，不會改到清單上的。"""
        with tempfile.TemporaryFile() as file:
            size = 0
            async for chunk in request.stream():
                size += len(chunk)
                if size > MAX_IMPORT_BYTES:
                    raise HTTPException(413, "檔案太大了")
                file.write(chunk)
            try:
                return await asyncio.to_thread(importer.run, file, store, thumbs)
            except importer.ImportFailed as e:
                raise HTTPException(422, str(e)) from None

    @app.get("/api/export")
    def export():
        """跟 App 匯出的 JSON 同一個格式，App 可以直接匯入。有上傳的圖就打包成 zip。"""
        links = store.all()
        images = {f"images/{link['thumbnail_file']}": thumbs / link["thumbnail_file"] for link in links if link["thumbnail_file"]}
        text = export_json(links)
        name = f"thumblinks-{datetime.now():%Y-%m-%d}"
        if not images:
            return download(text.encode(), "application/json", f"{name}.json")
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("links.json", text)
            for path, file in images.items():
                if file.exists():  # 手機還沒傳上來的，App 匯入時算讀不出來
                    archive.write(file, path, zipfile.ZIP_STORED)
        return download(buffer.getvalue(), "application/zip", f"{name}.zip")

    # ---- 手機 ----

    @app.post("/api/sync")
    def sync(body: SyncIn, request: Request):
        result = store.sync(body.since, [change.model_dump() for change in body.changes])
        # 清單上有、server 沒有檔案的圖：手機看到就用 PUT /api/thumbs/<檔名> 傳上來
        wanted = {link["thumbnail_file"] for link in store.all() if link["thumbnail_file"]}
        result["missing_thumbs"] = sorted(name for name in wanted if not (thumbs / name).exists())
        note(request)
        return result

    def thumb_path(name: str) -> Path:
        if not THUMB_NAME.fullmatch(name):
            raise HTTPException(404, "沒有這張圖")
        return thumbs / name

    @app.get("/api/thumbs/{name}")
    def get_thumb(name: str):
        path = thumb_path(name)
        if not path.exists():
            raise HTTPException(404, "沒有這張圖")
        # 換圖就換檔名，同一個檔名的內容不會變
        return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=31536000, immutable"})

    @app.put("/api/thumbs/{name}")
    async def put_thumb(name: str, request: Request):
        await save_thumb(thumb_path(name), request)
        return {"ok": True}

    @app.post("/api/thumbs", status_code=201)
    async def new_thumb(request: Request):
        """網頁上傳的圖：瀏覽器已經縮好、轉成 JPEG 了，檔名由這裡取。"""
        name = f"{uuid.uuid4()}.jpg"
        await save_thumb(thumbs / name, request)
        return {"name": name}

    async def save_thumb(path: Path, request: Request):
        body = bytearray()
        async for chunk in request.stream():
            body += chunk
            if len(body) > MAX_THUMB_BYTES:
                raise HTTPException(413, "圖太大了")
        if not importer.is_jpeg(body):
            raise HTTPException(422, "不是 JPEG")
        importer.write_whole(path, bytes(body))

    app.mount("/", StaticFiles(directory=Path(__file__).parent / "static", html=True))
    return app


def daily_backup(store: Store, folder: Path) -> None:
    """一天備份一次資料庫，留最近 [BACKUPS_KEPT] 份。圖不用備份：檔案寫好就不會再改，也不會刪。"""
    folder.mkdir(exist_ok=True)
    path = folder / f"thumblinks-{date.today()}.db"
    if path.exists():
        return
    partial = path.with_suffix(".part")
    partial.unlink(missing_ok=True)
    store.backup(partial)
    partial.replace(path)
    for old in sorted(folder.glob("thumblinks-*.db"))[:-BACKUPS_KEPT]:
        old.unlink()


def export_json(links: list[dict]) -> str:
    return (
        json.dumps(
            {
                "exported_at": local_now(),
                "links": [
                    {
                        "url": link["url"],
                        "title": link["title"],
                        "thumbnail": link["thumbnail_url"] or f"images/{link['thumbnail_file']}",
                        "created_at": link["created_at"],
                        "favorite": link["favorite"],
                    }
                    for link in links
                ],
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n"
    )


def download(body: bytes, media_type: str, name: str) -> Response:
    return Response(body, media_type=media_type, headers={"Content-Disposition": f'attachment; filename="{name}"'})
