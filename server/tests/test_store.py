import pytest

from store import AUTH_KEPT, Duplicate, Store

IMG = "https://example.com/og.jpg"


class Clock:
    ms = 1_000_000

    def __call__(self):
        return self.ms


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def store(clock):
    s = Store(":memory:", clock)
    yield s
    s.close()


def change(url, updated_at, **fields):
    """手機送上來的一筆。"""
    return {
        "url": url, "title": None, "thumbnail_url": IMG, "thumbnail_file": None,
        "created_at": "2026-12-20T10:00:00+08:00", "favorite": False, "updated_at": updated_at, "deleted": False,
    } | fields  # fmt: skip


def urls(result):
    return [c["url"] for c in result["changes"]]


def test_add_and_duplicate(store):
    store.add("https://a.example/", "  週末\n去　爬山 ", IMG)
    assert store.find("https://a.example/")["title"] == "週末 去 爬山"
    with pytest.raises(Duplicate):
        store.add("https://a.example/", None, IMG)


def test_update_only_touches_the_given_fields(store):
    store.sync(0, [change("https://a.example/", 1, title="標題", thumbnail_url=None, thumbnail_file="x.jpg")])
    link = store.update("https://a.example/", {"favorite": True})
    assert (link["title"], link["thumbnail_file"], link["favorite"]) == ("標題", "x.jpg", True)
    link = store.update("https://a.example/", {"thumbnail_url": IMG})
    assert (link["thumbnail_url"], link["thumbnail_file"]) == (IMG, None)
    assert store.update("https://none.example/", {"favorite": True}) is None


def test_delete_then_add_again(store):
    store.add("https://a.example/", "舊的", IMG)
    assert store.delete("https://a.example/")
    assert store.all() == [] and not store.delete("https://a.example/")
    assert store.add("https://a.example/", "新的", IMG)["title"] == "新的"
    assert len(store.all()) == 1


def test_trash_and_restore(store, clock):
    rev = store.sync(0, [change("https://a.example/", 1, title="標題", favorite=True)])["rev"]
    store.delete("https://a.example/")
    assert [link["url"] for link in store.trash()] == ["https://a.example/"]
    clock.ms += 1
    assert store.restore("https://a.example/")["favorite"] is True
    assert store.trash() == [] and store.restore("https://a.example/") is None
    # 手機先收到刪除、再收到救回來，最後清單上有這一筆
    assert [c["deleted"] for c in store.sync(rev, [])["changes"]] == [False]


def test_thumbnail_is_always_exactly_one_kind(store):
    store.add("https://a.example/", None, IMG)
    link = store.update("https://a.example/", {"thumbnail_file": "x.jpg"})
    assert (link["thumbnail_url"], link["thumbnail_file"]) == (None, "x.jpg")


def test_a_failed_batch_leaves_nothing(store):
    with pytest.raises(Duplicate), store.batch():
        store.add("https://a.example/", None, IMG)
        store.add("https://a.example/", None, IMG)
    assert store.all() == []
    store.add("https://a.example/", None, IMG)  # 之後還能正常寫


def test_server_id_stays_the_same_for_the_same_database(tmp_path):
    ids = []
    for name in ("one.db", "one.db", "two.db"):
        s = Store(tmp_path / name)
        ids.append(s.sync(0, [])["server_id"])
        s.close()
    assert ids[0] == ids[1] != ids[2]


def test_newest_first_compares_instants_not_strings(store):
    store.sync(0, [
        change("https://later.example/", 1, created_at="2026-12-20T01:00:00+00:00"),  # 台北 09:00
        change("https://earlier.example/", 1, created_at="2026-12-20T08:00:00+08:00"),
    ])  # fmt: skip
    assert [link["url"] for link in store.all()] == ["https://later.example/", "https://earlier.example/"]


def test_first_sync_uploads_everything_and_second_gets_nothing(store):
    result = store.sync(0, [change("https://a.example/", 10), change("https://b.example/", 20)])
    assert len(store.all()) == 2 and result["rejected"] == []
    assert store.sync(result["rev"], [])["changes"] == []


def test_phone_gets_web_changes(store):
    rev = store.sync(0, [change("https://a.example/", 10), change("https://b.example/", 10)])["rev"]
    store.add("https://c.example/", None, IMG)
    store.update("https://a.example/", {"title": "改過"})
    store.delete("https://b.example/")
    rows = {c["url"]: c for c in store.sync(rev, [])["changes"]}
    assert rows["https://c.example/"] and rows["https://a.example/"]["title"] == "改過"
    assert rows["https://b.example/"]["deleted"] is True


def test_phone_delete_reaches_the_web(store, clock):
    store.add("https://a.example/", None, IMG)
    clock.ms += 1000
    store.sync(0, [change("https://a.example/", clock.ms, deleted=True, thumbnail_url=None)])
    assert store.all() == []


def test_newer_edit_wins_both_ways(store, clock):
    store.add("https://a.example/", "網頁", IMG)  # updated_at = 1_000_000
    rev = store.sync(0, [])["rev"]
    # 手機的比較舊：不收，而且就算 rev 沒變也要把 server 的版本給它
    result = store.sync(rev, [change("https://a.example/", 999_999, title="手機舊的")])
    assert [(c["url"], c["title"]) for c in result["changes"]] == [("https://a.example/", "網頁")]
    # 手機的比較新：收下
    clock.ms += 5000
    store.sync(rev, [change("https://a.example/", clock.ms - 1, title="手機新的")])
    assert store.find("https://a.example/")["title"] == "手機新的"


def test_same_url_added_on_both_sides_becomes_one(store, clock):
    store.add("https://a.example/", "網頁", IMG)
    clock.ms += 1000
    store.sync(0, [change("https://a.example/", clock.ms, title="手機")])
    assert [link["title"] for link in store.all()] == ["手機"]


def test_resending_the_same_batch_changes_nothing(store):
    batch = [change("https://a.example/", 10, title="一"), change("https://b.example/", 10)]
    first = store.sync(0, batch)
    assert store.sync(0, batch) == first


def test_phone_clock_in_the_future_does_not_win_forever(store, clock):
    store.sync(0, [change("https://a.example/", clock.ms + 10**9, title="未來")])
    clock.ms += 1000
    store.update("https://a.example/", {"title": "網頁"})
    clock.ms += 1000
    store.sync(0, [change("https://a.example/", clock.ms, title="手機之後改的")])
    assert store.find("https://a.example/")["title"] == "手機之後改的"


def test_web_edit_is_always_newer_even_if_the_clock_went_back(store, clock):
    store.add("https://a.example/", "一", IMG)
    clock.ms -= 5000
    assert store.update("https://a.example/", {"title": "二"})["updated_at"] == 1_000_001


def test_one_bad_change_does_not_block_the_others(store):
    result = store.sync(0, [
        change("javascript:alert(1)", 1),
        change("https://no-thumb.example/", 1, thumbnail_url=None),
        change("https://bad-time.example/", 1, created_at="昨天"),
        change("https://good.example/", 1),
    ])  # fmt: skip
    assert len(result["rejected"]) == 3 and urls(result) == ["https://good.example/"]


def test_rebuilt_server_resends_everything(store):
    store.add("https://a.example/", None, IMG)
    assert urls(store.sync(999, [])) == ["https://a.example/"]


def test_data_survives_reopening(tmp_path):
    path = tmp_path / "links.db"
    first = Store(path)
    first.add("https://a.example/", "標題", IMG)
    first.close()
    second = Store(path)
    assert second.all()[0]["title"] == "標題"
    second.close()


def test_wrong_tokens_cannot_push_the_logins_out_of_the_auth_log(store, clock):
    store.note_auth("login", "web", "198.51.100.7", "Firefox")
    for n in range(AUTH_KEPT + 20):
        clock.ms += 1
        store.note_auth("blocked" if n % 3 == 2 else "wrong", "api", "203.0.113.9", "curl")
    log = store.auth_log()
    assert len(log) == AUTH_KEPT + 1 and log[0]["at"] == clock.ms  # 新的在上
    assert log[-1] == {"at": 1_000_000, "kind": "login", "source": "web", "ip": "198.51.100.7", "agent": "Firefox"}
    for _ in range(AUTH_KEPT + 20):
        store.note_auth("login", "web", "198.51.100.7", "Firefox")
    assert [e["kind"] for e in store.auth_log()].count("login") == AUTH_KEPT and len(store.auth_log()) == 2 * AUTH_KEPT


def test_auth_log_survives_reopening_and_a_restore(tmp_path):
    path = tmp_path / "links.db"
    first = Store(path)
    first.backup(tmp_path / "old.db")
    first.note_auth("login", "web", "198.51.100.7", "Firefox")
    first.note_sync("203.0.113.9", "okhttp")
    first.close()
    second = Store(path)
    second.replace_with(tmp_path / "old.db")  # 還原的是清單；誰登入過不能跟著退回去
    assert [e["kind"] for e in second.auth_log()] == ["login"] and second.last_sync()["ip"] == "203.0.113.9"
    second.close()
