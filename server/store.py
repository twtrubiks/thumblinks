"""連結清單的資料表與同步規則。只用內建的 sqlite3。

同步的 key 是 url：App 裡 url 本來就不能改、不能重複，id 則是每次匯入都會重新產生。
每次寫入都拿一個遞增的 rev，手機記住上次的 rev，下次只拿之後的變更。
刪除只是標記（deleted），那一列留著：手機才知道要跟著刪，手誤也救得回來。
"""

import json
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime

from fetcher import is_web_url

SCHEMA = """
CREATE TABLE IF NOT EXISTS links (
    url TEXT PRIMARY KEY,
    title TEXT,
    thumbnail_url TEXT,
    thumbnail_file TEXT,
    created_at TEXT NOT NULL,              -- 當地時間＋時差，到秒（跟 App 一樣）
    favorite INTEGER NOT NULL DEFAULT 0,
    updated_at INTEGER NOT NULL,           -- UTC 毫秒，兩邊都改過時比這個
    deleted INTEGER NOT NULL DEFAULT 0,
    rev INTEGER NOT NULL UNIQUE,
    CHECK ((thumbnail_url IS NULL) <> (thumbnail_file IS NULL))
)
"""

# updated_at 以外的欄位（還原備份時 updated_at 要另外算）
COLUMNS = "url, title, thumbnail_url, thumbnail_file, created_at, favorite, deleted, rev"

# server_id：手機用它分辨「換了一台 server」或「server 還原過備份」，要整份重新同步
META_SCHEMA = "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"

# 登入紀錄：網頁登入成功、token 錯了。手機每次同步成功不記在這裡（一天幾十次），只在 meta 留最後一次
AUTH_SCHEMA = """
CREATE TABLE IF NOT EXISTS auth_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at INTEGER NOT NULL,                   -- UTC 毫秒
    kind TEXT NOT NULL,                    -- login：登入成功、wrong：token 錯了、blocked：錯到開始被擋
    source TEXT NOT NULL,                  -- web：網頁的登入頁、api：其他（手機同步、直接打 API）
    ip TEXT NOT NULL,
    agent TEXT NOT NULL                    -- User-Agent
)
"""
# 成功的、失敗的各留這麼多筆：誰都可以一直送錯的 token，不能讓它把成功的紀錄洗掉
AUTH_KEPT = 100


class Duplicate(Exception):
    """網址已經在清單裡了。"""


def clean_title(title: str | None) -> str | None:
    """去頭尾空白、連續空白（含換行、全形空白）壓成一個；空的就是沒有標題。"""
    return " ".join((title or "").split()) or None


def local_now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def parse_time(text: str | None) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(text or "")
    except ValueError:
        return None
    return parsed if parsed.tzinfo else None


class Store:
    def __init__(self, path, now_ms=lambda: time.time_ns() // 1_000_000):
        self._now_ms = now_ms
        self._lock = threading.RLock()
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute(SCHEMA)
        self._db.execute(META_SCHEMA)
        self._db.execute(AUTH_SCHEMA)
        self._db.execute("INSERT OR IGNORE INTO meta VALUES ('server_id', ?)", (str(uuid.uuid4()),))

    def close(self) -> None:
        self._db.close()

    # ---- 網頁用的 ----

    def all(self) -> list[dict]:
        """沒刪掉的，新的在上。照時間點比，不能比字串（時差可能不同）。"""
        links = self._select("WHERE deleted = 0 ORDER BY rev DESC")
        return sorted(links, key=lambda link: parse_time(link["created_at"]), reverse=True)

    def find(self, url: str) -> dict | None:
        link = self._get(url)
        return link if link and not link["deleted"] else None

    def trash(self, limit: int = 200) -> list[dict]:
        """刪掉的，最近刪的在上。"""
        return self._select("WHERE deleted = 1 ORDER BY updated_at DESC LIMIT ?", limit)

    def restore(self, url: str) -> dict | None:
        with self._transaction():
            old = self._get(url)
            if old is None or not old["deleted"]:
                return None
            return self._put({**old, "deleted": False, "updated_at": self._stamp(old)})

    def add(
        self,
        url: str,
        title: str | None,
        thumbnail_url: str | None = None,
        thumbnail_file: str | None = None,
        created_at: str | None = None,
        favorite: bool = False,
    ) -> dict:
        """[created_at]、[favorite] 是匯入時照檔案裡的；新增的用現在、沒有愛心。"""
        with self._transaction():
            old = self._get(url)
            if old and not old["deleted"]:
                raise Duplicate(url)
            return self._put(
                {
                    "url": url,
                    "title": clean_title(title),
                    "thumbnail_url": thumbnail_url,
                    "thumbnail_file": thumbnail_file,
                    "created_at": created_at if parse_time(created_at) else local_now(),
                    "favorite": favorite,
                    "updated_at": self._stamp(old),
                    "deleted": False,
                }
            )

    def update(self, url: str, changes: dict) -> dict | None:
        """只改 [changes] 裡有的欄位（title、thumbnail_url、thumbnail_file、favorite）。不在清單裡回 None。"""
        with self._transaction():
            old = self.find(url)
            if old is None:
                return None
            new = {**old, **changes, "updated_at": self._stamp(old)}
            new["title"] = clean_title(new["title"])
            # 縮圖只能有一種：換了一種，另一種就清掉
            if "thumbnail_url" in changes:
                new["thumbnail_file"] = None
            elif "thumbnail_file" in changes:
                new["thumbnail_url"] = None
            return self._put(new)

    def delete(self, url: str) -> bool:
        with self._transaction():
            old = self.find(url)
            if old is None:
                return False
            self._put({**old, "deleted": True, "updated_at": self._stamp(old)})
            return True

    # ---- 手機用的 ----

    def sync(self, since: int, changes: list[dict]) -> dict:
        """收下手機的 [changes]，回 [since] 之後的變更。同一筆兩邊都改過，留 updated_at 較新的。

        一筆有問題只跳過那一筆（rejected），不擋其他的。重送同一批不會有副作用。
        """
        now = self._now_ms()
        stale: set[str] = set()
        rejected: list[dict] = []
        with self._transaction():
            for change in changes:
                url = change["url"]
                old = self._get(url)
                if change["deleted"]:
                    if old is None or old["deleted"]:
                        continue
                    new = {**old, "deleted": True}  # 其他欄位留著，救得回來
                elif reason := _problem(change):
                    rejected.append({"url": url, "reason": reason})
                    continue
                else:
                    new = {**change, "title": clean_title(change["title"])}
                # 手機的時鐘快了的話，不能讓它的修改一直贏到那個時間
                new["updated_at"] = min(change["updated_at"], now)
                if old and new["updated_at"] <= old["updated_at"]:
                    stale.add(url)
                    continue
                self._put(new)
            rev = self._rev()
            if since > rev:  # server 的資料重建過，手機記的 rev 沒有意義了：全部重給
                since = 0
            # 沒收下的那幾筆，rev 可能在 since 以前：一定要回，手機才會換成 server 的版本
            rows = [r for r in self._select("ORDER BY rev") if r["rev"] > since or r["url"] in stale]
            # 每次都重讀：restore.py 是另一個 process，還原後 server 沒有重開
            server_id = self._db.execute("SELECT value FROM meta WHERE key = 'server_id'").fetchone()[0]
        return {"server_id": server_id, "rev": rev, "changes": rows, "rejected": rejected}

    # ---- 登入紀錄 ----

    def note_auth(self, kind: str, source: str, ip: str, agent: str) -> None:
        """記一筆。對方送來的 token 不記：自己打錯一個字的時候，紀錄裡會留下幾乎是對的 token。"""
        ok = kind == "login"
        with self._transaction():
            self._db.execute(
                "INSERT INTO auth_log (at, kind, source, ip, agent) VALUES (?, ?, ?, ?, ?)",
                (self._now_ms(), kind, source, ip, agent),
            )
            self._db.execute(
                """
                DELETE FROM auth_log WHERE (kind = 'login') = ? AND id NOT IN
                    (SELECT id FROM auth_log WHERE (kind = 'login') = ? ORDER BY id DESC LIMIT ?)
                """,
                (ok, ok, AUTH_KEPT),
            )

    def auth_log(self) -> list[dict]:
        """新的在上。"""
        with self._lock:
            rows = self._db.execute("SELECT at, kind, source, ip, agent FROM auth_log ORDER BY id DESC").fetchall()
        return [dict(row) for row in rows]

    def note_sync(self, ip: str, agent: str) -> None:
        """手機同步成功了：只留最後一次。"""
        value = json.dumps({"at": self._now_ms(), "ip": ip, "agent": agent})
        with self._transaction():
            self._db.execute("INSERT OR REPLACE INTO meta VALUES ('last_sync', ?)", (value,))

    def last_sync(self) -> dict | None:
        with self._lock:
            row = self._db.execute("SELECT value FROM meta WHERE key = 'last_sync'").fetchone()
        return json.loads(row[0]) if row else None

    # ---- 備份、還原、整批寫入 ----

    def backup(self, path) -> None:
        """備份到 [path]。用 SQLite 自己的備份，寫到一半也不會是壞的。"""
        with self._lock:
            target = sqlite3.connect(path)
            try:
                self._db.backup(target)
            finally:
                target.close()

    def replace_with(self, path) -> None:
        """整份清單換成備份 [path] 的，中途失敗就跟沒做過一樣。

        - 換一個 server_id，手機才會整份重新核對。只靠 rev 變小看不出來：還原後在網頁多改幾筆就追過去了
        - 還原的每一筆都當作剛剛才改的，不然手機上改錯的（比備份新）會再蓋回來
        - 備份裡已經刪掉的不動 updated_at：備份之後又加回來的，手機送來時還是比較新，會留著
        """
        with self._lock:
            self._db.execute("ATTACH DATABASE ? AS backup", (str(path),))
            try:
                with self._transaction():
                    self._db.execute("DELETE FROM main.links")
                    self._db.execute(
                        f"""
                        INSERT INTO main.links ({COLUMNS}, updated_at)
                        SELECT {COLUMNS}, CASE WHEN deleted THEN updated_at ELSE MAX(updated_at + 1, ?) END
                        FROM backup.links
                        """,
                        (self._now_ms(),),
                    )
                    self._db.execute("UPDATE main.meta SET value = ? WHERE key = 'server_id'", (str(uuid.uuid4()),))
            finally:
                self._db.execute("DETACH DATABASE backup")

    def batch(self):
        """整批寫入放在同一個 transaction（匯入上千筆時快很多，中途失敗就整批不算）。"""
        return self._transaction()

    # ---- 裡面用的 ----

    @contextmanager
    def _transaction(self):
        """可以巢狀，最外面那一層才真的 commit。"""
        with self._lock:
            if self._db.in_transaction:
                yield
                return
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")

    def _stamp(self, old: dict | None) -> int:
        """現在的時間，但一定比那一筆原本的新。"""
        return max(self._now_ms(), old["updated_at"] + 1 if old else 0)

    def _rev(self) -> int:
        return self._db.execute("SELECT COALESCE(MAX(rev), 0) FROM links").fetchone()[0]

    def _get(self, url: str) -> dict | None:
        return next(iter(self._select("WHERE url = ?", url)), None)

    def _select(self, where: str, *args) -> list[dict]:
        with self._lock:
            rows = self._db.execute(f"SELECT * FROM links {where}", args).fetchall()
        return [{**row, "favorite": bool(row["favorite"]), "deleted": bool(row["deleted"])} for row in map(dict, rows)]

    def _put(self, link: dict) -> dict:
        link = {**link, "rev": self._rev() + 1}
        self._db.execute(
            """
            INSERT OR REPLACE INTO links
                (url, title, thumbnail_url, thumbnail_file, created_at, favorite, updated_at, deleted, rev)
            VALUES
                (:url, :title, :thumbnail_url, :thumbnail_file, :created_at, :favorite, :updated_at, :deleted, :rev)
            """,
            link,
        )
        return link


def _problem(change: dict) -> str | None:
    if not is_web_url(change["url"]):
        return "網址不是 http(s)"
    if bool(change["thumbnail_url"]) == bool(change["thumbnail_file"]):
        return "縮圖要剛好一個"
    if change["thumbnail_url"] and not is_web_url(change["thumbnail_url"]):
        return "縮圖網址不是 http(s)"
    if parse_time(change["created_at"]) is None:
        return "created_at 看不懂"
    return None
