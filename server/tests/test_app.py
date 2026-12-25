import io
import json
import re
import time
import zipfile

import pytest
from fastapi.testclient import TestClient

from app import BACKUPS_KEPT, GUESS_WINDOW, GUESSES, Guesses, create_app, daily_backup
from fetcher import PageMeta, Unreachable
from store import Store

TOKEN = "t" * 32
AUTH = {"Authorization": f"Bearer {TOKEN}"}
IMG = "https://example.com/og.jpg"
THUMB = "0b6c1c1e-4f1a-4b1e-9a0e-3f0f2d7c9a11.jpg"
JPEG = b"\xff\xd8\xff\xe0 fake"


def fake_fetch(url):
    if "down" in url:
        raise Unreachable
    return PageMeta(None if "plain" in url else IMG, "標題")


@pytest.fixture
def anonymous(tmp_path):
    # 這些測試會故意帶很多次錯的 token；擋猜 token 的另外測
    with TestClient(create_app(str(tmp_path), TOKEN, fake_fetch, Guesses(limit=10**6))) as client:
        yield client


@pytest.fixture
def client(anonymous):
    anonymous.headers.update(AUTH)
    return anonymous


def upload_change(**fields):
    return {
        "url": "https://photo.example/", "thumbnail_file": THUMB,
        "created_at": "2026-12-20T10:00:00+08:00", "updated_at": 1,
    } | fields  # fmt: skip


def test_short_token_does_not_start(tmp_path, monkeypatch):
    monkeypatch.delenv("THUMBLINKS_TOKEN", raising=False)
    for token in ("", "short"):
        with pytest.raises(SystemExit):
            create_app(str(tmp_path), token)


def test_every_api_needs_a_token(anonymous):
    paths = {(m, r.path) for r in anonymous.app.routes if getattr(r, "methods", None) for m in r.methods if r.path.startswith("/api/")}
    assert len(paths) >= 10
    for method, path in paths:
        path = path.replace("{name}", THUMB)
        assert anonymous.request(method, path).status_code == 401, (method, path)
        assert anonymous.request(method, path, headers={"Authorization": "Bearer wrong"}).status_code == 401
    page = anonymous.get("/")
    assert page.status_code == 200 and 'content="noindex, nofollow"' in page.text  # 登入頁本身看得到，但不給搜尋引擎收錄


def test_login_cookie_works_and_is_not_the_token(anonymous):
    response = anonymous.post("/api/login", headers=AUTH)
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie and TOKEN not in cookie
    assert anonymous.get("/api/links").status_code == 200
    anonymous.post("/api/logout")
    assert anonymous.get("/api/links").status_code == 401


WRONG = {"Authorization": "Bearer " + "x" * 32}


@pytest.fixture
def guarded(tmp_path, monkeypatch):
    """跟正式的一樣會擋猜 token 的 server，時間用 [now] 調。前面有 nginx：來源看 X-Real-IP。"""
    monkeypatch.setenv("THUMBLINKS_IP_HEADER", "X-Real-IP")
    now = [1000.0]
    app = create_app(str(tmp_path), TOKEN, fake_fetch, Guesses(clock=lambda: now[0]))
    with TestClient(app) as client:
        client.now = now
        yield client


def test_too_many_wrong_tokens_are_blocked_for_a_while(guarded):
    for path in (["/api/login", "/api/sync"] * GUESSES)[:GUESSES]:
        assert guarded.post(path, headers=WRONG).status_code == 401
    blocked = guarded.post("/api/login", headers=AUTH)  # 對的也不收：不然擋了等於沒擋
    assert blocked.status_code == 429 and "10 分鐘" in blocked.json()["detail"]
    assert blocked.headers["retry-after"] == str(GUESS_WINDOW)
    assert "set-cookie" not in blocked.headers
    assert guarded.get("/api/links", headers=WRONG).status_code == 429

    guarded.now[0] += GUESS_WINDOW - 1
    assert guarded.get("/api/links", headers=AUTH).status_code == 429
    guarded.now[0] += 1
    assert guarded.get("/api/links", headers=AUTH).status_code == 200
    assert guarded.get("/api/links", headers=WRONG).status_code == 401  # 時間到了重新算，不是一錯就再擋


def test_signing_in_is_logged_with_the_real_address(guarded, caplog):
    caplog.set_level("INFO", logger="uvicorn.error")
    guarded.post("/api/login", headers=WRONG | {"X-Real-IP": "203.0.113.9"})
    guarded.post("/api/sync", headers=AUTH | {"X-Real-IP": "203.0.113.9"}, json={})
    assert "登入" not in caplog.text  # 沒登入成功的、手機同步的都不記
    guarded.post("/api/login", headers=AUTH | {"X-Real-IP": "198.51.100.7"})
    assert "198.51.100.7 從網頁登入了" in caplog.text and TOKEN not in caplog.text


def events(client):
    return [(e["kind"], e["source"], e["ip"]) for e in client.get("/api/auth-log", headers=AUTH).json()["events"]]


def test_auth_log_shows_logins_and_wrong_tokens_newest_first(guarded):
    phone, laptop = {"X-Real-IP": "203.0.113.9"}, {"X-Real-IP": "198.51.100.7", "User-Agent": "Firefox " + "y" * 500}
    guarded.post("/api/login", headers=laptop)  # 沒帶 token 的是亂掃的，不算登入
    guarded.post("/api/login", headers=WRONG | laptop)
    guarded.post("/api/sync", headers=WRONG | phone, json={})
    guarded.post("/api/login", headers=AUTH | laptop)
    assert events(guarded) == [
        ("login", "web", "198.51.100.7"), ("wrong", "api", "203.0.113.9"), ("wrong", "web", "198.51.100.7"),
    ]  # fmt: skip
    body = guarded.get("/api/auth-log").text  # 登入後用 cookie 就看得到
    assert TOKEN not in body and WRONG["Authorization"][7:] not in body  # 送來的 token 不記，打錯一個字的也不會留下來
    newest = guarded.get("/api/auth-log").json()["events"][0]
    assert newest["at"] > 1_700_000_000_000 and len(newest["agent"]) == 200


def test_auth_log_marks_the_start_of_a_block_once(guarded):
    for _ in range(GUESSES + 5):  # 被擋之後繼續試的不記，不然會洗版
        guarded.post("/api/login", headers=WRONG)
    guarded.post("/api/login", headers=AUTH)  # 被擋的時候對的也不收，不算登入成功
    guarded.now[0] += GUESS_WINDOW
    assert [kind for kind, _, _ in events(guarded)] == ["blocked"] + ["wrong"] * (GUESSES - 1)


def test_auth_log_keeps_only_the_last_sync_of_the_phone(guarded):
    assert guarded.get("/api/auth-log", headers=AUTH).json() == {"events": [], "last_sync": None}
    guarded.post("/api/sync", headers=AUTH | {"X-Real-IP": "203.0.113.9"}, json={})
    guarded.post("/api/sync", headers=AUTH | {"X-Real-IP": "198.51.100.7", "User-Agent": "okhttp/5"}, json={})
    log = guarded.get("/api/auth-log", headers=AUTH).json()
    assert log["events"] == []  # 一天同步幾十次，不能把登入紀錄蓋掉
    assert log["last_sync"]["ip"] == "198.51.100.7" and log["last_sync"]["agent"] == "okhttp/5"


def test_signing_in_still_works_when_the_log_cannot_be_written(guarded, monkeypatch, caplog):
    monkeypatch.setattr(Store, "note_auth", lambda *_: 1 / 0)
    assert guarded.post("/api/login", headers=WRONG).status_code == 401
    assert guarded.post("/api/login", headers=AUTH).status_code == 200
    assert guarded.get("/api/links").status_code == 200 and "登入紀錄寫不進去" in caplog.text


def test_a_few_wrong_tokens_are_forgiven(guarded):
    for _ in range(GUESSES - 1):
        assert guarded.post("/api/login", headers=WRONG).status_code == 401
    assert guarded.post("/api/login", headers=AUTH).status_code == 200
    guarded.cookies.clear()
    guarded.now[0] += GUESS_WINDOW  # 舊的過期了，不會累積到永遠
    for _ in range(GUESSES - 1):
        assert guarded.get("/api/links", headers=WRONG).status_code == 401
    assert guarded.get("/api/links", headers=AUTH).status_code == 200


def test_blocking_one_address_leaves_the_others_alone(guarded):
    attacker = WRONG | {"X-Real-IP": "203.0.113.9"}
    for _ in range(GUESSES):
        guarded.post("/api/sync", headers=attacker, json={})
    assert guarded.post("/api/sync", headers=AUTH | {"X-Real-IP": "203.0.113.9"}, json={}).status_code == 429
    assert guarded.post("/api/sync", headers=AUTH | {"X-Real-IP": "198.51.100.7"}, json={}).status_code == 200
    assert guarded.post("/api/sync", headers=AUTH, json={}).status_code == 200  # 沒經過 nginx 的看連線的來源


def test_signed_in_page_keeps_working_while_blocked(guarded):
    assert guarded.post("/api/login", headers=AUTH).status_code == 200
    for _ in range(GUESSES + 5):
        guarded.get("/api/links", headers=WRONG)  # 例如同一個網路裡，手機上填的是舊的 token
    assert guarded.get("/api/links").status_code == 200
    guarded.cookies.clear()
    for _ in range(50):
        assert guarded.get("/api/links").status_code == 401  # 沒帶 token 的不算猜，登入過期的網頁不會把自己擋掉
    guarded.now[0] += GUESS_WINDOW
    assert guarded.post("/api/login", headers=AUTH).status_code == 200


def test_without_the_header_setting_the_header_is_ignored(tmp_path):
    with TestClient(create_app(str(tmp_path), TOKEN, fake_fetch)) as direct:
        for n in range(GUESSES):  # 沒有 nginx 時標頭是對方自己填的，換著填也沒用
            direct.get("/api/links", headers=WRONG | {"X-Real-IP": f"203.0.113.{n}"})
        assert direct.get("/api/links", headers=AUTH | {"X-Real-IP": "198.51.100.7"}).status_code == 429


def test_guesses_does_not_grow_forever(monkeypatch):
    monkeypatch.setattr("app.GUESS_IPS", 3)
    now = [0.0]
    guesses = Guesses(limit=2, clock=lambda: now[0])
    for ip in "abcd":
        guesses.failed(ip)
        now[0] += 1
    assert len(guesses._failed) == 3 and "a" not in guesses._failed
    assert guesses.failed("d") and guesses.wait("d") and not guesses.wait("b")


def test_preview(client):
    def preview(text):
        return client.post("/api/preview", json={"text": text})

    assert preview("看這篇 https://a.example/x").json() == {
        "url": "https://a.example/x", "title": "標題", "thumbnail_url": IMG, "problem": None,
    }  # fmt: skip
    assert preview("https://plain.example/").json()["problem"] == "no_image"
    assert preview("https://down.example/").json()["problem"] == "unreachable"
    assert preview("沒有網址").status_code == 422
    client.post("/api/links", json={"url": "https://a.example/x", "thumbnail_url": IMG})
    assert preview("https://a.example/x").json()["existing"]["url"] == "https://a.example/x"


def test_add_edit_delete(client):
    url = "https://a.example/?q=1&x=中文#top"
    assert client.post("/api/links", json={"url": url, "title": "一", "thumbnail_url": IMG}).status_code == 201
    assert client.post("/api/links", json={"url": url, "thumbnail_url": IMG}).status_code == 409
    edited = client.patch("/api/links", params={"url": url}, json={"title": "", "favorite": True}).json()
    assert (edited["title"], edited["favorite"], edited["thumbnail_url"]) == (None, True, IMG)
    assert client.delete("/api/links", params={"url": url}).status_code == 200
    assert client.get("/api/links").json() == {"links": []}
    assert client.patch("/api/links", params={"url": url}, json={"title": "x"}).status_code == 404


def test_bad_input_is_refused(client):
    def add(**body):
        return client.post("/api/links", json={"url": "https://a.example/", "thumbnail_url": IMG} | body).status_code

    assert add(url="javascript:alert(1)") == 422
    assert add(thumbnail_url="javascript:alert(1)") == 422
    assert add(thumbnail_url="") == 422
    assert add() == 201
    for body in ({"thumbnail_url": None}, {"thumbnail_url": "x"}, {"favorite": None}):
        assert client.patch("/api/links", params={"url": "https://a.example/"}, json=body).status_code == 422


def test_uploaded_thumbnail_round_trip(client):
    result = client.post("/api/sync", json={"changes": [upload_change()]}).json()
    assert result["missing_thumbs"] == [THUMB]
    assert client.get(f"/api/thumbs/{THUMB}").status_code == 404
    assert client.put(f"/api/thumbs/{THUMB}", content=JPEG).status_code == 200
    assert client.get(f"/api/thumbs/{THUMB}").content == JPEG
    assert client.post("/api/sync", json={"since": result["rev"]}).json() == {
        "server_id": result["server_id"], "rev": result["rev"], "changes": [], "rejected": [], "missing_thumbs": [],
    }  # fmt: skip


def test_thumbnail_names_and_contents_are_checked(client):
    for name in ("..%2Fthumblinks.db", "x.jpg", THUMB.replace(".jpg", ".html"), THUMB + "%0A"):
        assert client.put(f"/api/thumbs/{name}", content=JPEG).status_code in (404, 405), name
        assert client.get(f"/api/thumbs/{name}").status_code == 404, name
    assert client.put(f"/api/thumbs/{THUMB}", content=b"<html>").status_code == 422
    assert client.put(f"/api/thumbs/{THUMB}", content=JPEG + b"x" * 5 * 1024 * 1024).status_code == 413
    assert client.post("/api/sync", json={"changes": [upload_change(thumbnail_file="../x.jpg")]}).status_code == 422


def test_export_matches_the_app_format(client):
    client.post("/api/sync", json={"changes": [upload_change(thumbnail_file=None, thumbnail_url=IMG, title="中文", favorite=True)]})
    response = client.get("/api/export")
    assert re.search(r'filename="thumblinks-\d{4}-\d\d-\d\d\.json"', response.headers["content-disposition"])
    assert "中文" in response.text
    exported = response.json()
    assert list(exported) == ["exported_at", "links"]
    assert exported["links"] == [
        {"url": "https://photo.example/", "title": "中文", "thumbnail": IMG, "created_at": "2026-12-20T10:00:00+08:00", "favorite": True}
    ]


def test_export_with_uploaded_images_is_a_zip(client):
    client.post("/api/sync", json={"changes": [upload_change()]})
    client.put(f"/api/thumbs/{THUMB}", content=JPEG)
    archive = zipfile.ZipFile(io.BytesIO(client.get("/api/export").content))
    path = json.loads(archive.read("links.json"))["links"][0]["thumbnail"]
    assert path == f"images/{THUMB}" and archive.read(path) == JPEG


def test_upload_from_the_web(client):
    name = client.post("/api/thumbs", content=JPEG).json()["name"]
    link = {"url": "https://a.example/", "thumbnail_file": name}
    assert client.post("/api/links", json=link | {"thumbnail_url": IMG}).status_code == 422  # 只能有一種
    assert client.post("/api/links", json=link | {"thumbnail_file": THUMB}).status_code == 422  # 沒傳過的圖
    assert client.post("/api/links", json=link).status_code == 201
    assert client.get(f"/api/thumbs/{name}").content == JPEG
    # 手機同步時拿得到這一筆與它的檔名
    assert client.post("/api/sync", json={}).json()["changes"][0]["thumbnail_file"] == name
    assert client.post("/api/thumbs", content=b"GIF89a").status_code == 422


def test_trash(client):
    client.post("/api/links", json={"url": "https://a.example/", "thumbnail_url": IMG})
    client.delete("/api/links", params={"url": "https://a.example/"})
    assert [link["url"] for link in client.get("/api/trash").json()["links"]] == ["https://a.example/"]
    assert client.post("/api/trash/restore", params={"url": "https://a.example/"}).status_code == 200
    assert len(client.get("/api/links").json()["links"]) == 1
    assert client.post("/api/trash/restore", params={"url": "https://a.example/"}).status_code == 404


# ---- 匯入 ----


def imported(client, body):
    return client.post("/api/import", content=body if isinstance(body, bytes) else json.dumps(body).encode())


def make_zip(entries):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def test_export_can_be_imported_back(client, tmp_path):
    client.post("/api/sync", json={"changes": [
        upload_change(title="上傳的", favorite=True),
        upload_change(url="https://b.example/", thumbnail_file=None, thumbnail_url=IMG, created_at="2026-12-21T09:00:00+08:00"),
        upload_change(url="https://c.example/", thumbnail_file=None, thumbnail_url=IMG, created_at="2026-12-21T09:00:00+08:00"),
    ]})  # fmt: skip
    client.put(f"/api/thumbs/{THUMB}", content=JPEG)
    exported = client.get("/api/export").content
    fields = ("url", "title", "thumbnail_url", "created_at", "favorite")
    before = [{k: link[k] for k in fields} for link in client.get("/api/links").json()["links"]]

    with TestClient(create_app(str(tmp_path / "other"), TOKEN), headers=AUTH) as other:
        assert imported(other, exported).json() == {"added": 3, "duplicates": 0, "broken": 0}
        links = other.get("/api/links").json()["links"]
        assert [{k: link[k] for k in fields} for link in links] == before
        assert other.get(f"/api/thumbs/{links[-1]['thumbnail_file']}").content == JPEG
        assert imported(other, exported).json() == {"added": 0, "duplicates": 3, "broken": 0}


def test_import_does_not_touch_what_is_already_there(client):
    client.post("/api/links", json={"url": "https://a.example/", "title": "原本的", "thumbnail_url": IMG})
    imported(client, {"links": [{"url": "https://a.example/", "title": "檔案裡的", "thumbnail": IMG}]})
    assert client.get("/api/links").json()["links"][0]["title"] == "原本的"


def test_import_skips_only_the_broken_ones(client):
    good = {"url": "https://good.example/", "thumbnail": IMG}
    links = [
        good, good, "文字", {"url": 1}, {"url": "javascript:alert(1)", "thumbnail": IMG}, {"url": "https://x.example/"},
        {"url": "https://y.example/", "thumbnail": "images/none.jpg"}, {"url": "https://z.example/", "thumbnail": "images/html.jpg"},
        {"url": "https://w.example/", "thumbnail": "../../etc/passwd"},
        {"url": "https://odd.example/", "thumbnail": IMG, "title": 5, "created_at": "昨天", "favorite": "yes"},
    ]  # fmt: skip
    body = make_zip({"links.json": json.dumps({"links": links}), "images/html.jpg": b"<html>"})
    assert imported(client, body).json() == {"added": 2, "duplicates": 1, "broken": 7}
    odd = next(link for link in client.get("/api/links").json()["links"] if "odd" in link["url"])
    assert (odd["title"], odd["favorite"]) == (None, False)


@pytest.mark.parametrize("body", [b"", b"hello", b"[]", b"{}", b'{"links": 1}', b"PK\x03\x04broken", make_zip({"links.md": b"x"}), b"[" * 100_000])
def test_import_wrong_file(client, body):
    response = imported(client, body)
    assert response.status_code == 422 and isinstance(response.json()["detail"], str)


# ---- 備份 ----


def test_daily_backup(tmp_path):
    store, folder = Store(tmp_path / "links.db"), tmp_path / "backups"
    store.add("https://a.example/", "標題", IMG)
    folder.mkdir()
    for day in range(1, 21):
        (folder / f"thumblinks-2026-01-{day:02}.db").write_bytes(b"old")
    daily_backup(store, folder)
    files = sorted(folder.iterdir())
    assert len(files) == BACKUPS_KEPT and files[0].name == "thumblinks-2026-01-08.db"
    store.add("https://b.example/", None, IMG)
    daily_backup(store, folder)  # 同一天不會再備份一次
    assert [link["title"] for link in Store(files[-1]).all()] == ["標題"]


def test_backup_runs_by_itself(tmp_path):
    with TestClient(create_app(str(tmp_path), TOKEN)):
        for _ in range(100):
            if list((tmp_path / "backups").glob("*.db")):
                return
            time.sleep(0.02)
    pytest.fail("啟動後沒有備份")
