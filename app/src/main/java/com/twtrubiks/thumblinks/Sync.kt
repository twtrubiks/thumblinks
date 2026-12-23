package com.twtrubiks.thumblinks

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.asRequestBody
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import java.io.File
import java.io.IOException
import java.util.concurrent.TimeUnit

/**
 * 同步時來回傳的一筆，欄位跟 server（thumblinks-server 的 `POST /api/sync`）一樣。
 * 縮圖兩個剛好一個有值；[deleted] 的只看 [url] 與 [updatedAt]（UTC 毫秒）。
 */
@Serializable
data class SyncLink(
    val url: String,
    val title: String? = null,
    @SerialName("thumbnail_url") val thumbnailUrl: String? = null,
    @SerialName("thumbnail_file") val thumbnailFile: String? = null,
    @SerialName("created_at") val createdAt: String = "",
    val favorite: Boolean = false,
    @SerialName("updated_at") val updatedAt: Long,
    val deleted: Boolean = false,
)

@Serializable
private data class SyncRequest(val since: Long, val changes: List<SyncLink>)

/** [changes] 是上次之後的變更（包含自己剛送的），[missingThumbs] 是清單上有、server 還沒有的圖。 */
@Serializable
data class SyncReply(
    @SerialName("server_id") val serverId: String,
    val rev: Long,
    val changes: List<SyncLink> = emptyList(),
    val rejected: List<SyncRejected> = emptyList(),
    @SerialName("missing_thumbs") val missingThumbs: List<String> = emptyList(),
)

/** server 沒收下的一筆與原因。 */
@Serializable
data class SyncRejected(val url: String, val reason: String = "")

/** 同步的結果：[rejected] 有幾筆 server 沒收下。 */
data class SyncResult(val rejected: Int)

/** 訊息直接給使用者看。 */
class SyncException(message: String, cause: Throwable? = null) : Exception(message, cause)

data class SyncConfig(val url: String, val token: String) {
    companion object {
        /** 使用者填的有什麼問題，沒問題回 null。token 要放進 header，只能是看得到的 ASCII。 */
        fun problem(url: String, token: String): String? = when {
            url.toHttpUrlOrNull() == null -> "server 網址要是 http:// 或 https:// 開頭"
            token.isEmpty() -> "要填 token"
            token.any { it !in '!'..'~' } -> "token 裡有空白或中文，檢查是不是多貼了什麼"
            else -> null
        }
    }
}

private val UPLOADED_NAME = Regex("[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}\\.jpg")

/** 上傳的縮圖檔名固定是 `<uuid>.jpg`（[ThumbPrep]、server 都這樣取）。server 給的檔名要先過這一關才能拿去組路徑。 */
fun isUploadedName(name: String): Boolean = UPLOADED_NAME.matches(name)

/**
 * 跟 server 雙向同步一次。純 Kotlin，有 JVM 測試；什麼時候同步是 [SyncManager] 的事。
 *
 * 送出手機上還沒送的、拿回 server 上次之後的變更，兩邊都改過同一筆時留比較新的（server 判斷）。
 * 重送同一批沒有副作用，所以任何一步失敗都不用收拾，下次再同步一次就好。
 */
class SyncClient(http: OkHttpClient, private val store: LinkStore, private val thumbsDir: File) {
    // 不跟著轉址：http 轉到 https 時 OkHttp 會把 POST 變成 GET、拿掉 token，只會得到看不懂的錯誤
    private val http = http.newBuilder()
        .callTimeout(60, TimeUnit.SECONDS)
        .followRedirects(false)
        .build()

    /**
     * 會等網路，要在 IO 執行緒呼叫。失敗丟 [SyncException]。
     * 手機上的清單變了就馬上呼叫 [onChanged]（同一個執行緒），不等圖傳完：圖很多要傳很久，也可能傳到一半失敗，
     * 畫面還留著舊的話，正開著的編輯頁一存檔就會蓋掉電腦上剛改的。
     */
    fun sync(config: SyncConfig, onChanged: () -> Unit): SyncResult {
        val state = store.syncState()
        var sent = store.pendingSync()
        var reply = exchange(config, state.rev, sent)
        if (state.serverId != null && (state.serverId != reply.serverId || reply.rev < state.rev)) {
            // 換了一台 server，或 server 還原成舊的備份：它少了什麼不知道，整份重新送
            store.resetSync()
            sent = store.pendingSync()
            reply = exchange(config, 0, sent)
        }
        // 先拿圖再改清單：清單一換新，畫面馬上就會去讀圖
        downloadMissing(config, reply)
        if (store.applySync(sent, reply)) onChanged()
        for (name in reply.missingThumbs) upload(config, name)
        return SyncResult(reply.rejected.size)
    }

    private fun exchange(config: SyncConfig, since: Long, changes: List<SyncLink>): SyncReply {
        val body = JSON.encodeToString(SyncRequest.serializer(), SyncRequest(since, changes)).toRequestBody(JSON_TYPE)
        return call(config, "api/sync", { post(body) }) { response ->
            response.throwIfFailed()
            try {
                JSON.decodeFromString(SyncReply.serializer(), response.body.string())
            } catch (e: IllegalArgumentException) {
                throw SyncException("這個網址不是 ThumbLinks 的 server", e)
            }
        }
    }

    /** 清單上（包含這次要加進來的）有、手機沒有的圖。拿不到不擋同步，下次再拿。 */
    private fun downloadMissing(config: SyncConfig, reply: SyncReply) {
        val incoming = reply.changes.filter { !it.deleted }.mapNotNull { it.thumbnailFile }
        val existing = store.all().mapNotNull { (it.thumbnail as? Thumbnail.Uploaded)?.fileName }
        val gone = reply.changes.filter { it.deleted }.mapNotNull { it.thumbnailFile }.toSet()
        try {
            for (name in (incoming + existing).distinct() - gone) {
                if (isUploadedName(name) && !File(thumbsDir, name).exists()) download(config, name)
            }
        } catch (e: SyncException) {
            return
        } catch (e: IOException) {
            return // 寫不進去（空間滿了）
        }
    }

    private fun download(config: SyncConfig, name: String) {
        val bytes = call(config, "api/thumbs/$name", { get() }) { response ->
            // 另一支手機還沒傳上去
            if (response.code == 404) return@call null
            response.throwIfFailed()
            response.body.byteStream().readAtMost(MAX_THUMB)
        } ?: return
        thumbsDir.mkdirs()
        // 先寫到旁邊再改名：寫到一半不會留下半張圖
        val partial = File(thumbsDir, "$name.part")
        partial.writeBytes(bytes)
        if (!partial.renameTo(File(thumbsDir, name))) partial.delete()
    }

    private fun upload(config: SyncConfig, name: String) {
        val file = File(thumbsDir, name)
        if (!isUploadedName(name) || !file.exists()) return
        call(config, "api/thumbs/$name", { put(file.asRequestBody(JPEG_TYPE)) }) { it.throwIfFailed() }
    }

    private fun <T> call(config: SyncConfig, path: String, prepare: Request.Builder.() -> Request.Builder, read: (Response) -> T): T {
        val base = config.url.toHttpUrlOrNull() ?: throw SyncException("server 網址不對")
        val request = Request.Builder()
            .url(base.newBuilder().addPathSegments(path).build())
            .header("Authorization", "Bearer ${config.token}")
            .prepare()
            .build()
        return try {
            http.newCall(request).execute().use(read)
        } catch (e: IOException) {
            throw SyncException("連不上 server", e)
        }
    }

    private fun Response.throwIfFailed() {
        when {
            isSuccessful -> Unit
            code == 401 -> throw SyncException("token 不對")
            code == 429 -> throw SyncException("token 錯太多次，server 先擋住了，10 分鐘後再試")
            isRedirect -> throw SyncException("server 換網址了（${header("Location")}），到同步設定改一下")
            else -> throw SyncException("server 出錯了（HTTP $code）")
        }
    }

    private companion object {
        const val MAX_THUMB = 5L * 1024 * 1024
        val JSON = Json { ignoreUnknownKeys = true }
        val JSON_TYPE = "application/json".toMediaType()
        val JPEG_TYPE = "image/jpeg".toMediaType()
    }
}
