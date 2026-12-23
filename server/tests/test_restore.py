"""還原備份之後，手機與 server 要對得起來。server 一直開著，還原是另一個 process。"""

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import create_app

TOKEN = "t" * 32
IMG = "https://example.com/og.jpg"
ROOT = Path(__file__).parent.parent
A, B, C = "https://a.example/", "https://b.example/", "https://c.example/"


class Phone:
    """照 App 的 SyncClient 與 LinkStore 同步的手機（只留跟還原有關的規則）。"""

    def __init__(self, client):
        self.client, self.links, self.dirty, self.rev, self.server_id = client, {}, set(), 0, None

    def edit(self, url, title):
        old = self.links.get(url, {"created_at": "2026-12-20T10:00:00+08:00", "thumbnail_url": IMG, "updated_at": 0})
        self.links[url] = old | {"url": url, "title": title, "updated_at": max(now_ms(), old["updated_at"] + 1)}
        self.dirty.add(url)

    def sync(self):
        reply = self._exchange(self.rev)
        if self.server_id and (reply["server_id"] != self.server_id or reply["rev"] < self.rev):
            self.dirty = set(self.links)
            reply = self._exchange(0)
        for row in reply["changes"]:
            if row["deleted"]:
                self.links.pop(row["url"], None)
            else:
                self.links[row["url"]] = {k: v for k, v in row.items() if k not in ("rev", "deleted")}
        self.dirty, self.rev, self.server_id = set(), reply["rev"], reply["server_id"]

    def _exchange(self, since):
        body = {"since": since, "changes": [self.links[url] for url in sorted(self.dirty)]}
        return self.client.post("/api/sync", json=body).json()

    def titles(self):
        return {url: link["title"] for url, link in self.links.items()}


def now_ms():
    return time.time_ns() // 1_000_000


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(str(tmp_path), TOKEN), headers={"Authorization": f"Bearer {TOKEN}"}) as c:
        yield c


@pytest.fixture
def phone(client):
    return Phone(client)


def add(client, url, title):
    assert client.post("/api/links", json={"url": url, "title": title, "thumbnail_url": IMG}).status_code == 201


def rename(client, url, title):
    assert client.patch("/api/links", params={"url": url}, json={"title": title}).status_code == 200


def delete(client, url):
    assert client.delete("/api/links", params={"url": url}).is_success


def titles(client):
    return {link["url"]: link["title"] for link in client.get("/api/links").json()["links"]}


def run(data, *args):
    return subprocess.run(
        [sys.executable, "restore.py", *args], cwd=ROOT, env=os.environ | {"THUMBLINKS_DATA": str(data)}, capture_output=True, text=True
    )


def take_backup(data, name="thumblinks-2026-01-01.db"):
    from store import Store

    (data / "backups").mkdir(exist_ok=True)
    store = Store(data / "thumblinks.db")
    store.backup(data / "backups" / name)
    store.close()
    time.sleep(0.005)  # 之後改的一定比備份新
    return name


def restore(data, name):
    result = run(data, name)
    assert result.returncode == 0, result.stderr
    time.sleep(0.005)


def test_phone_notices_even_if_the_web_moved_on(tmp_path, client, phone):
    add(client, A, "一")
    name = take_backup(tmp_path)
    add(client, B, "備份之後才加的")
    rename(client, A, "備份之後改的")
    phone.sync()
    restore(tmp_path, name)
    for i in range(5):  # rev 追過手機記的
        rename(client, A, f"還原之後改的 {i}")
    phone.sync()
    assert titles(client) == phone.titles() == {A: "還原之後改的 4", B: "備份之後才加的"}


def test_restored_content_beats_the_mistake_on_the_phone(tmp_path, client, phone):
    add(client, A, "對的")
    add(client, B, "後來誤刪的")
    name = take_backup(tmp_path)
    phone.sync()
    phone.edit(A, "改錯了")
    phone.sync()
    delete(client, B)
    phone.sync()
    assert titles(client) == phone.titles() == {A: "改錯了"}
    restore(tmp_path, name)
    phone.sync()
    assert titles(client) == phone.titles() == {A: "對的", B: "後來誤刪的"}
    # 還原之後還是能正常改
    phone.edit(A, "手機再改")
    phone.sync()
    assert titles(client)[A] == "手機再改"


def test_link_added_back_after_the_backup_is_kept(tmp_path, client, phone):
    add(client, A, "一")
    add(client, C, "一直都刪掉的")
    delete(client, A)
    delete(client, C)
    name = take_backup(tmp_path)
    phone.edit(A, "又加回來")
    phone.sync()
    restore(tmp_path, name)
    assert titles(client) == {}
    phone.sync()
    assert titles(client) == phone.titles() == {A: "又加回來"}


def test_a_wrong_restore_can_be_undone(tmp_path, client):
    name = take_backup(tmp_path)
    add(client, A, "一")
    restore(tmp_path, name)
    assert titles(client) == {}
    [saved] = (tmp_path / "backups").glob("before-restore-*.db")
    restore(tmp_path, saved.name)
    assert titles(client) == {A: "一"}


def test_lists_backups(tmp_path, client):
    add(client, A, "一")
    assert f"{take_backup(tmp_path)}  1 筆" in run(tmp_path).stdout


@pytest.mark.parametrize("name", ["none.db", "broken.db", "../thumblinks.db"])
def test_a_bad_backup_changes_nothing(tmp_path, client, name):
    add(client, A, "一")
    before = client.post("/api/sync", json={}).json()
    (tmp_path / "backups").mkdir(exist_ok=True)
    (tmp_path / "backups" / "broken.db").write_bytes(b"not a database" * 100)
    result = run(tmp_path, name)
    assert result.returncode == 1 and "沒有還原" in result.stderr
    assert client.post("/api/sync", json={}).json() == before
