package com.twtrubiks.thumblinks

import android.content.Intent
import android.os.SystemClock
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.uiautomator.By
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.long
import mockwebserver3.Dispatcher
import mockwebserver3.MockResponse
import mockwebserver3.MockWebServer
import mockwebserver3.RecordedRequest
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File
import java.net.InetAddress
import java.util.UUID

/**
 * 同步的畫面：設定、什麼時候同步（[SyncManager]）、同步拿到變更時清單與編輯頁怎麼換。規則與傳輸在 JVM 測試（`SyncTest`）。
 * server 是假的（[FakeSyncServer]，照 docs/spec.md 寫的，不是真的 thumblinks-server）。不錄影，截圖存成 `sync-*.png`。
 */
@RunWith(AndroidJUnit4::class)
class SyncUiTest : UiTest() {
    private val server = FakeSyncServer()
    private val site = FakeSite().start()

    private val a = "https://a.example/"
    private val b = "https://b.example/"

    @Before
    fun startClean() {
        server.start()
        reset()
    }

    @After
    fun cleanUp() {
        reset()
        server.close()
        site.close()
    }

    /** 沒有設定同步、清單是空的，也沒有還沒送的刪除。 */
    private fun reset() {
        configure(null)
        clearLinks()
        container.links.applySync(container.links.pendingSync(), SyncReply(FakeSyncServer.ID, 0))
    }

    private fun configure(config: SyncConfig?) = instrumentation.runOnMainSync { container.sync.configure(config) }

    /** 設定好同步、打開 App，等 [titles] 都送到 server。 */
    private fun launchSynced(vararg titles: String) {
        configure(SyncConfig(server.url, FakeSyncServer.TOKEN))
        launchApp()
        for (title in titles) waitFor(By.text(title), timeout = 30_000)
        waitUntil(15_000) { container.links.pendingSync().isEmpty() && container.sync.status is SyncStatus.Done }
    }

    /** 切到桌面再回來：Activity 走 onStop、onStart，開著的那一頁留著。等回來那次同步做完。 */
    private fun leaveAndComeBack() {
        val before = server.syncs
        device.pressHome()
        SystemClock.sleep(1000)
        context.startActivity(
            context.packageManager.getLaunchIntentForPackage(context.packageName)!!.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
        )
        waitForSync(before)
    }

    private fun waitForSync(before: Int) {
        waitUntil(20_000) { server.syncs > before && container.sync.status != SyncStatus.Running }
        // 讓畫面有時間重讀、重畫
        pause(1000)
    }

    private fun openEdit(title: String) {
        find(By.text(title)).longClick()
        find(By.text("編輯")).click()
        find(By.res("title_input"))
        pause(500)
    }

    @Test
    fun settingsAndBothWays() {
        container.links.add(a, "手機上原本的", Thumbnail.Remote(site.url("/og.png")))
        server.put(SyncLink(b, "電腦上加的", site.url("/photo.png"), null, "2026-12-20T10:00:00+08:00", false, 5))
        launchApp()
        waitFor(By.text("手機上原本的"), timeout = 30_000)
        assertEquals("沒有設定就不連線", 0, server.requests)

        find(By.res("more_button")).click()
        find(By.text("同步設定")).click()
        find(By.res("sync_url")).text = "links.example"
        find(By.res("sync_save")).click()
        waitFor(By.textStartsWith("server 網址要是"))
        find(By.res("sync_url")).text = server.url
        find(By.res("sync_token")).text = "bad-token"
        find(By.res("sync_save")).click()
        waitFor(By.text("同步失敗：token 不對"))
        find(By.res("sync_token")).text = FakeSyncServer.TOKEN
        find(By.res("sync_save")).click()
        waitFor(By.textStartsWith("同步好了"))
        hideKeyboard()
        screenshot("sync-01-settings")
        assertEquals("手機上原本的", server.link(a)?.title)

        device.pressBack()
        waitFor(By.text("電腦上加的"))
        waitFor(By.text("手機上原本的"))
        pause()
        screenshot("sync-02-list")

        // 改了清單，幾秒後自己送出去
        find(By.res("favorite_button")).click()
        waitUntil(15_000) { server.link(a)?.favorite == true || server.link(b)?.favorite == true }

        // 電腦上改的、刪掉的，切回來就看得到
        server.edit(b) { it.copy(title = "電腦改過的標題") }
        leaveAndComeBack()
        waitFor(By.text("電腦改過的標題"))
        server.edit(b) { it.copy(deleted = true) }
        leaveAndComeBack()
        waitUntil { device.findObject(By.text("電腦改過的標題")) == null }

        find(By.res("more_button")).click()
        find(By.text("立即同步")).click()
        waitFor(By.textStartsWith("同步好了"))

        find(By.res("more_button")).click()
        find(By.text("同步設定")).click()
        find(By.textStartsWith("停止同步")).click()
        waitUntil { container.sync.config == null }
        assertEquals(listOf(a), container.links.all().map { it.url })
    }

    /** 圖傳不上去：電腦上改的還是要馬上出現在清單與正開著的編輯頁，不然一存檔就用舊的標題蓋掉電腦上的。 */
    @Test
    fun remoteEditsShowEvenIfUploadFails() {
        container.links.add(a, "原本的標題", Thumbnail.Remote(site.url("/og.png")))
        launchSynced("原本的標題")
        server.uploadCode = 413
        val name = "${UUID.randomUUID()}.jpg"
        container.thumbsDir.mkdirs()
        File(container.thumbsDir, name).writeBytes(byteArrayOf(-1, -40, -1, 0))
        container.links.add("https://picture.example/", "有上傳的圖", Thumbnail.Uploaded(name))

        server.edit(a) { it.copy(title = "電腦改的標題") }
        leaveAndComeBack()
        assertEquals("同步失敗：server 出錯了（HTTP 413）", container.sync.status.message)
        waitFor(By.text("電腦改的標題"))
        // 切回來時系統先蓋一張離開前的畫面，元件已經是新的、螢幕上還是舊的：等它拿掉再截圖
        pause(1500)
        screenshot("sync-03-upload-failed")

        openEdit("電腦改的標題")
        server.edit(a) { it.copy(title = "電腦又改了一次") }
        leaveAndComeBack()
        waitUntil { find(By.res("title_input")).text == "電腦又改了一次" }
    }

    /** 編輯頁按了愛心、標題打到一半，同步拿到別的連結的變更：打的字要留著，愛心也是。 */
    @Test
    fun typedTitleSurvivesSync() {
        container.links.add(a, "標題甲", Thumbnail.Remote(site.url("/og.png")))
        container.links.add(b, "標題乙", Thumbnail.Remote(site.url("/photo.png")))
        launchSynced("標題甲", "標題乙")

        openEdit("標題甲")
        server.edit(b) { it.copy(title = "標題乙，電腦改過") }
        val before = server.syncs
        find(By.res("favorite_button")).click()
        find(By.res("title_input")).text = "打到一半的字"
        waitForSync(before)
        waitUntil { container.links.findByUrl(b)?.title == "標題乙，電腦改過" }
        assertEquals("打到一半的字", find(By.res("title_input")).text)
        screenshot("sync-04-typing")

        hideKeyboard()
        reveal(By.text("儲存")).click()
        backOnList()
        waitUntil(15_000) { server.link(a)?.title == "打到一半的字" }
        assertEquals(true, server.link(a)?.favorite)
    }
}

/** 照 docs/spec.md「同步」寫的假 server：key 是網址，`updated_at` 新的留下來，每收下一筆 `rev` 加一。 */
private class FakeSyncServer : AutoCloseable {
    private val json = Json { encodeDefaults = true }
    private val server = MockWebServer()
    private val rows = LinkedHashMap<String, Pair<SyncLink, Long>>()
    private var rev = 0L

    /** 上傳圖的回應。 */
    @Volatile var uploadCode = 200

    /** 回了幾次同步。 */
    @Volatile var syncs = 0
        private set
    val requests: Int get() = server.requestCount
    lateinit var url: String
        private set

    fun start() {
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse = when {
                request.headers["Authorization"] != "Bearer $TOKEN" -> MockResponse.Builder().code(401).build()
                request.method == "PUT" -> MockResponse.Builder().code(uploadCode).build()
                request.url.encodedPath == "/api/sync" -> sync(request.body!!.utf8())
                else -> MockResponse.Builder().code(404).build()
            }
        }
        server.start(InetAddress.getByName("127.0.0.1"), 0)
        url = "http://127.0.0.1:${server.port}"
    }

    @Synchronized
    fun link(url: String): SyncLink? = rows[url]?.first

    @Synchronized
    fun put(link: SyncLink) {
        rows[link.url] = link to ++rev
    }

    /** 在電腦上改一筆。 */
    @Synchronized
    fun edit(url: String, change: (SyncLink) -> SyncLink) {
        val old = rows.getValue(url).first
        put(change(old).copy(updatedAt = maxOf(System.currentTimeMillis(), old.updatedAt + 1)))
    }

    @Synchronized
    private fun sync(body: String): MockResponse {
        val request = json.parseToJsonElement(body).jsonObject
        val since = request.getValue("since").jsonPrimitive.long
        for (element in request.getValue("changes").jsonArray) {
            val link = json.decodeFromJsonElement(SyncLink.serializer(), element)
            val current = rows[link.url]?.first
            if (current == null || link.updatedAt > current.updatedAt) put(link)
        }
        val reply = SyncReply(
            serverId = ID,
            rev = rev,
            changes = rows.values.filter { it.second > since }.map { it.first },
            // 圖都沒有真的存下來，所以每次都說缺
            missingThumbs = rows.values.map { it.first }.filter { !it.deleted }.mapNotNull { it.thumbnailFile },
        )
        syncs++
        return MockResponse.Builder()
            .addHeader("Content-Type", "application/json")
            .body(json.encodeToString(SyncReply.serializer(), reply))
            .build()
    }

    override fun close() = server.close()

    companion object {
        const val ID = "fake"
        const val TOKEN = "good-token"
    }
}
