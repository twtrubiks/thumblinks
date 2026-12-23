package com.twtrubiks.thumblinks

import mockwebserver3.Dispatcher
import mockwebserver3.MockResponse
import mockwebserver3.MockWebServer
import mockwebserver3.RecordedRequest
import okhttp3.OkHttpClient
import okio.Buffer
import org.junit.After
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.time.Duration
import java.time.OffsetDateTime
import java.time.ZoneOffset

/** 手機這一邊的同步規則（[LinkStore] 記的、[SyncClient] 送的）。server 那一邊的規則在 thumblinks-server 的測試裡。 */
class SyncTest {
    @get:Rule
    val tmp = TemporaryFolder()

    private val sql = JdbcSql()
    private var clock = OffsetDateTime.of(2026, 12, 22, 10, 0, 0, 0, ZoneOffset.ofHours(8))
    private val thumbs by lazy { tmp.newFolder("thumbs") }
    private val store by lazy { LinkStore(sql, thumbs) { clock } }
    private val server = MockWebServer()
    private val client by lazy { SyncClient(OkHttpClient(), store, thumbs) }

    private val a = "https://a.example/"
    private val b = "https://b.example/"
    private val thumb = "0b6c1c1e-4f1a-4b1e-9a0e-3f0f2d7c9a11.jpg"

    @Before
    fun start() = server.start()

    @After
    fun stop() {
        server.close()
        sql.close()
    }

    private fun remote(url: String) = Thumbnail.Remote("${url}og.jpg")

    private fun tick() {
        clock = clock.plus(Duration.ofSeconds(1))
    }

    private fun millis() = clock.toInstant().toEpochMilli()

    /** server 送來的一筆。 */
    private fun row(
        url: String,
        updatedAt: Long,
        title: String? = null,
        file: String? = null,
        createdAt: String = "2026-12-20T10:00:00+08:00",
        favorite: Boolean = false,
        deleted: Boolean = false,
    ) = SyncLink(url, title, if (file == null) "${url}og.jpg" else null, file, createdAt, favorite, updatedAt, deleted)

    private fun reply(rev: Long, vararg changes: SyncLink, serverId: String = "server-1") = SyncReply(serverId, rev, changes.toList())

    /** 把還沒送的都送出去，server 照單全收。 */
    private fun pushAll(rev: Long = 1) {
        val sent = store.pendingSync()
        store.applySync(sent, SyncReply("server-1", rev, sent))
    }

    // ---- LinkStore：記什麼、怎麼套用 ----

    @Test
    fun onlyUnsentChangesArePending() {
        val link = store.add(a, "A", remote(a))
        store.add(b, null, remote(b), favorite = true)

        val pending = store.pendingSync()
        assertEquals(listOf(a, b), pending.map { it.url })
        assertEquals(SyncLink(a, "A", "${a}og.jpg", null, "2026-12-22T10:00:00+08:00", false, millis(), false), pending[0])
        assertTrue(pending[1].favorite)

        pushAll()
        assertEquals(emptyList<SyncLink>(), store.pendingSync())

        tick()
        store.setFavorite(link.id, true)
        assertEquals(listOf(a), store.pendingSync().map { it.url })
    }

    /** 沒有真的改到東西（按了「儲存」但內容一樣）不能算修改，不然會蓋掉電腦上比較新的。 */
    @Test
    fun savingWithoutChangesIsNotAChange() {
        val link = store.add(a, "A", remote(a))
        pushAll()
        var notified = 0
        store.onLocalChange = { notified++ }

        tick()
        store.update(link.id, " A ", remote(a))
        store.setFavorite(link.id, false)

        assertEquals(emptyList<SyncLink>(), store.pendingSync())
        assertEquals(0, notified)
    }

    @Test
    fun localChangesNotifyButAppliedOnesDoNot() {
        var notified = 0
        store.onLocalChange = { notified++ }
        val link = store.add(a, "A", remote(a))
        store.update(link.id, "A2", remote(a))
        store.setFavorite(link.id, true)
        store.delete(link.id)
        assertEquals(4, notified)

        store.applySync(emptyList(), reply(5, row(b, 1)))
        assertEquals(4, notified)
    }

    @Test
    fun deletionIsSentOnceAndAddingAgainCancelsIt() {
        val link = store.add(a, "A", remote(a))
        pushAll()
        tick()
        store.delete(link.id)
        assertEquals(listOf(SyncLink(url = a, updatedAt = millis(), deleted = true)), store.pendingSync())

        tick()
        store.add(a, "又加回來", remote(a))
        assertEquals(listOf(false), store.pendingSync().map { it.deleted })

        pushAll(rev = 2)
        store.delete(store.findByUrl(a)!!.id)
        pushAll(rev = 3)
        assertEquals(emptyList<SyncLink>(), store.pendingSync())
    }

    /** 手機的時鐘往回調：修改時間還是要比上一次的新，不然 server 會當成舊的不收。 */
    @Test
    fun updatedAtAlwaysMovesForward() {
        val link = store.add(a, "A", remote(a))
        val first = store.pendingSync().single().updatedAt
        clock = clock.minusHours(1)
        store.update(link.id, "A2", remote(a))
        assertEquals(first + 1, store.pendingSync().single().updatedAt)
        store.delete(link.id)
        assertEquals(first + 2, store.pendingSync().single().updatedAt)
    }

    @Test
    fun serverChangesAreApplied() {
        val link = store.add(a, "A", remote(a))
        store.add(b, "B", remote(b))
        pushAll()

        val changed = store.applySync(
            emptyList(),
            reply(
                9,
                row(a, millis() + 1, title = "電腦改的", favorite = true, createdAt = "2026-12-22T10:00:00+08:00"),
                row(b, millis() + 1, deleted = true),
                row("https://c.example/", millis() + 1, title = "電腦加的"),
            ),
        )

        assertTrue(changed)
        assertEquals(listOf("電腦改的", "電腦加的"), store.all().map { it.title })
        // id 不變：正開著的編輯頁、清單的 key 都還認得
        assertEquals(link.copy(title = "電腦改的", favorite = true), store.find(link.id))
        assertEquals(SyncState("server-1", 9), store.syncState())
        assertEquals("套用來的不用再送回去", emptyList<SyncLink>(), store.pendingSync())
    }

    /** 自己剛送的那些 server 也會回：清單沒有變，畫面不用重讀。 */
    @Test
    fun echoOfOwnChangesIsNotAChange() {
        store.add(a, "A", remote(a))
        val sent = store.pendingSync()
        assertFalse(store.applySync(sent, SyncReply("server-1", 1, sent)))
    }

    /** 送出去之後、收到回應之前又改了：手機的比較新，不能被剛送的那一版蓋掉，而且下次要再送。 */
    @Test
    fun editDuringSyncIsKept() {
        val link = store.add(a, "A", remote(a))
        val other = store.add(b, "B", remote(b))
        val sent = store.pendingSync()
        tick()
        store.update(link.id, "途中改的", remote(a))
        store.delete(other.id)

        store.applySync(sent, SyncReply("server-1", 2, sent))

        assertEquals(listOf("途中改的"), store.all().map { it.title })
        assertEquals(setOf(a to false, b to true), store.pendingSync().map { it.url to it.deleted }.toSet())
    }

    @Test
    fun newerServerVersionWins() {
        store.add(a, "手機", remote(a))
        val sent = store.pendingSync()
        store.applySync(sent, reply(3, row(a, millis() + 5000, title = "電腦")))
        assertEquals("電腦", store.findByUrl(a)!!.title)
        assertEquals(emptyList<SyncLink>(), store.pendingSync())
    }

    /** 同步來的照加入的時間排，不是照寫進這支手機的順序。 */
    @Test
    fun syncedLinksAreSortedByTimeAdded() {
        store.add(a, "剛加的", remote(a))
        store.applySync(
            emptyList(),
            reply(2, row(b, 1, title = "兩天前", createdAt = "2026-12-20T10:00:00+08:00"), row("https://c.example/", 1, title = "昨天", createdAt = "2026-12-21T02:00:00Z")),
        )
        assertEquals(listOf("剛加的", "昨天", "兩天前"), store.all().map { it.title })
    }

    @Test
    fun replacedAndDeletedThumbnailFilesAreRemoved() {
        val file = thumbs.resolve(thumb).apply { writeText("jpeg") }
        val keep = thumbs.resolve("keep.jpg").apply { writeText("jpeg") }
        store.add(a, "A", Thumbnail.Uploaded(thumb))
        store.add(b, "B", Thumbnail.Uploaded("keep.jpg"))
        pushAll()

        // 只改標題：圖不能刪
        store.applySync(emptyList(), reply(2, row(a, millis() + 1, title = "A2", file = thumb)))
        assertTrue(file.exists())
        // 電腦上換了縮圖
        store.applySync(emptyList(), reply(3, row(a, millis() + 2, title = "A2")))
        assertFalse(file.exists())
        store.applySync(emptyList(), reply(4, row(b, millis() + 2, deleted = true)))
        assertFalse(keep.exists())
    }

    /** server 給的檔名會拿去組路徑：不是 `<uuid>.jpg` 的那一筆不收，其他的照收。 */
    @Test
    fun unsafeRowsAreSkipped() {
        store.applySync(
            emptyList(),
            reply(2, row(a, 1, file = "../databases/thumblinks.db"), row(b, 1, createdAt = "昨天"), row("https://c.example/", 1)),
        )
        assertEquals(listOf("https://c.example/"), store.all().map { it.url })
    }

    /** server 沒收下的還是「沒送出去」，不會無聲無息地不見。 */
    @Test
    fun rejectedStaysPending() {
        store.add(a, "A", remote(a))
        val sent = store.pendingSync()
        store.applySync(sent, SyncReply("server-1", 1, rejected = listOf(SyncRejected(a, "不收"))))
        assertEquals(listOf(a), store.pendingSync().map { it.url })
    }

    /** 有同步功能之前的資料庫：每一筆都還沒送過，修改時間是最舊的（server 上有同一個網址時以 server 為準）。 */
    @Test
    fun listFromBeforeSyncIsSentOnce() {
        sql.execute(
            """
            CREATE TABLE links (
                id TEXT PRIMARY KEY, url TEXT NOT NULL UNIQUE, title TEXT, thumbnail_url TEXT, thumbnail_file TEXT,
                created_at TEXT NOT NULL, favorite INTEGER NOT NULL DEFAULT 0
            )
            """.trimIndent(),
        )
        sql.execute(
            "INSERT INTO links (id, url, title, thumbnail_url, created_at, favorite) VALUES ('old', '$a', '舊的', '${a}og.jpg', '2026-10-30T09:12:00+08:00', 1)",
        )
        assertEquals(listOf(SyncLink(a, "舊的", "${a}og.jpg", null, "2026-10-30T09:12:00+08:00", true, 0, false)), store.pendingSync())
        assertEquals(SyncState(null, 0), store.syncState())
    }

    // ---- SyncClient：來回傳的 ----

    private val config get() = SyncConfig(server.url("/").toString(), "secret-token")

    /** [SyncClient] 說了幾次「手機上的清單變了」。 */
    private var changes = 0

    private fun sync(config: SyncConfig = this.config) = client.sync(config) { changes++ }

    private fun json(body: String) = MockResponse.Builder().addHeader("Content-Type", "application/json").body(body).build()

    @Test
    fun sendsTheFieldsTheServerExpects() {
        store.add(a, "標題", remote(a))
        server.enqueue(json("""{"server_id": "s", "rev": 7, "changes": [], "rejected": [], "missing_thumbs": []}"""))
        server.enqueue(json("""{"server_id": "s", "rev": 7, "changes": [], "多的欄位": 1}"""))

        assertEquals(SyncResult(rejected = 0), sync())
        assertEquals(0, changes)
        val request = server.takeRequest()
        assertEquals("POST /api/sync", "${request.method} ${request.url.encodedPath}")
        assertEquals("Bearer secret-token", request.headers["Authorization"])
        assertEquals(
            """{"since":0,"changes":[{"url":"$a","title":"標題","thumbnail_url":"${a}og.jpg","created_at":"2026-12-22T10:00:00+08:00","updated_at":${millis()}}]}""",
            request.body?.utf8(),
        )

        sync()
        assertEquals("""{"since":7,"changes":[]}""", server.takeRequest().body?.utf8())
    }

    @Test
    fun readsWhatTheServerSends() {
        server.enqueue(
            json(
                """{"server_id": "s", "rev": 2, "rejected": [], "missing_thumbs": [], "changes": [
                    {"url": "$a", "title": null, "thumbnail_url": "${a}og.jpg", "thumbnail_file": null,
                     "created_at": "2026-12-20T10:00:00+08:00", "favorite": true, "updated_at": 5, "deleted": false, "rev": 2}]}""",
            ),
        )
        sync()
        assertEquals(1, changes)
        val link = store.all().single()
        assertNull(link.title)
        assertTrue(link.favorite)
        assertEquals(remote(a), link.thumbnail)
    }

    /** 換了 server，或 server 還原成舊的備份（rev 變小）：整份清單重新送一次。 */
    @Test
    fun anotherOrRestoredServerGetsEverythingAgain() {
        store.add(a, "A", remote(a))
        pushAll(rev = 10)
        for ((id, rev) in listOf("server-2" to 50, "server-2" to 3)) {
            server.enqueue(json("""{"server_id": "$id", "rev": $rev}"""))
            server.enqueue(json("""{"server_id": "$id", "rev": $rev}"""))
            sync()
            assertTrue(server.takeRequest().body!!.utf8().endsWith(""""changes":[]}"""))
            val again = server.takeRequest().body!!.utf8()
            assertTrue(again, again.startsWith("""{"since":0,""") && a in again)
            assertEquals(SyncState(id, rev.toLong()), store.syncState())
        }
    }

    /** 上傳的圖：server 缺的傳上去，手機缺的拿下來。 */
    @Test
    fun thumbnailsGoBothWays() {
        val mine = "11111111-4f1a-4b1e-9a0e-3f0f2d7c9a11.jpg"
        val jpeg = byteArrayOf(-1, -40, 1, 2, 3)
        thumbs.resolve(mine).writeBytes(jpeg)
        store.add(a, "手機的圖", Thumbnail.Uploaded(mine))
        val requests = mutableListOf<RecordedRequest>()
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                requests += request
                return when {
                    request.method == "PUT" -> json("""{"ok": true}""")
                    request.method == "GET" -> MockResponse.Builder().body(Buffer().write(jpeg)).build()
                    else -> json(
                        """{"server_id": "s", "rev": 2, "missing_thumbs": ["$mine", "../x.jpg"], "changes": [
                            {"url": "$b", "thumbnail_file": "$thumb", "created_at": "2026-12-20T10:00:00+08:00", "updated_at": 5}]}""",
                    )
                }
            }
        }

        sync()
        assertEquals(1, changes)

        assertEquals(
            listOf("POST /api/sync", "GET /api/thumbs/$thumb", "PUT /api/thumbs/$mine"),
            requests.map { "${it.method} ${it.url.encodedPath}" },
        )
        assertArrayEquals(jpeg, requests.last().body?.toByteArray())
        assertArrayEquals(jpeg, thumbs.resolve(thumb).readBytes())
        assertEquals("不留寫到一半的檔案", setOf(mine, thumb), thumbs.list()!!.toSet())
    }

    /**
     * 清單變了要馬上說，不等圖傳完、圖傳不上去也要說：畫面還留著舊的話，
     * 正開著的編輯頁一存檔就會蓋掉電腦上剛改的（而且下次同步已經沒有新的變更，不會再說一次）。
     */
    @Test
    fun listChangeIsReportedBeforeUploads() {
        thumbs.resolve(thumb).writeText("jpeg")
        store.add(a, "手機的圖", Thumbnail.Uploaded(thumb))
        val changesAtUpload = mutableListOf<Int>()
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                if (request.method == "PUT") {
                    changesAtUpload += changes
                    return MockResponse.Builder().code(413).build()
                }
                return json(
                    """{"server_id": "s", "rev": 2, "missing_thumbs": ["$thumb"], "changes": [
                        {"url": "$b", "title": "電腦改的", "thumbnail_url": "${b}og.jpg", "created_at": "2026-12-20T10:00:00+08:00", "updated_at": 5}]}""",
                )
            }
        }

        assertEquals("server 出錯了（HTTP 413）", assertThrows(SyncException::class.java) { sync() }.message)
        assertEquals(listOf(1), changesAtUpload)
        assertEquals("電腦改的", store.findByUrl(b)!!.title)
    }

    /** 圖拿不到（另一支手機還沒傳上去、server 出錯）：清單照樣同步，下次再拿。 */
    @Test
    fun missingPictureDoesNotBlockTheList() {
        for (code in listOf(404, 500)) {
            server.enqueue(
                json(
                    """{"server_id": "s", "rev": $code, "changes": [
                        {"url": "https://$code.example/", "thumbnail_file": "$thumb", "created_at": "2026-12-20T10:00:00+08:00", "updated_at": 5}]}""",
                ),
            )
            server.enqueue(MockResponse.Builder().code(code).build())
            sync()
            assertNotNull(store.findByUrl("https://$code.example/"))
            assertFalse(thumbs.resolve(thumb).exists())
        }
    }

    @Test
    fun failuresHaveReadableMessagesAndKeepEverythingPending() {
        store.add(a, "A", remote(a))
        fun failure(response: MockResponse): String? {
            server.enqueue(response)
            return assertThrows(SyncException::class.java) { sync() }.message
        }
        assertEquals("token 不對", failure(MockResponse.Builder().code(401).body("{}").build()))
        assertEquals("token 錯太多次，server 先擋住了，10 分鐘後再試", failure(MockResponse.Builder().code(429).body("{}").build()))
        assertEquals("server 出錯了（HTTP 500）", failure(MockResponse.Builder().code(500).build()))
        assertEquals("這個網址不是 ThumbLinks 的 server", failure(json("<html>")))
        assertEquals("這個網址不是 ThumbLinks 的 server", failure(json("{}")))
        val moved = failure(MockResponse.Builder().code(301).addHeader("Location", "https://new.example/api/sync").build())
        assertTrue(moved, moved!!.contains("https://new.example/api/sync"))

        val gone = config
        server.close()
        assertEquals("連不上 server", assertThrows(SyncException::class.java) { sync(gone) }.message)
        assertEquals(listOf(a), store.pendingSync().map { it.url })
        assertEquals(SyncState(null, 0), store.syncState())
    }

    @Test
    fun configProblems() {
        assertNull(SyncConfig.problem("http://192.0.2.1:8790", "abc123"))
        assertNull(SyncConfig.problem("https://links.example/", "abc123"))
        assertNotNull(SyncConfig.problem("links.example", "abc123"))
        assertNotNull(SyncConfig.problem("https://links.example/", ""))
        assertNotNull(SyncConfig.problem("https://links.example/", "abc 123"))
        assertNotNull(SyncConfig.problem("https://links.example/", "密碼"))
    }
}
