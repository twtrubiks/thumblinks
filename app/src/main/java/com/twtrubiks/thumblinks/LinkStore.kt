package com.twtrubiks.thumblinks

import java.io.File
import java.time.OffsetDateTime
import java.time.format.DateTimeFormatter
import java.time.format.DateTimeParseException
import java.time.temporal.ChronoUnit
import java.util.UUID

/** 清單上的一筆。縮圖一定有，標題可以沒有。[favorite] 是使用者按了愛心的。 */
data class Link(
    val id: String,
    val url: String,
    val title: String?,
    val thumbnail: Thumbnail,
    val createdAt: OffsetDateTime,
    val favorite: Boolean = false,
)

sealed interface Thumbnail {
    /** 網路上的圖：抓到的 og:image / twitter:image，或使用者自己貼的圖片網址。匯出時直接寫網址。 */
    data class Remote(val url: String) : Thumbnail

    /** 使用者從手機選的圖，縮好存在 `filesDir/thumbs/<fileName>`。匯出時打包進 zip 的 `images/`。 */
    data class Uploaded(val fileName: String) : Thumbnail
}

/** 跟 server 同步到哪裡：[rev] 是上次拿到的編號，[serverId] 是哪一台 server 的（還沒同步過是 null）。 */
data class SyncState(val serverId: String?, val rev: Long)

class DuplicateLinkException(val existing: Link) : Exception("這個網址已經在清單裡了")

/**
 * 連結清單的規則與 SQL，純 Kotlin：手機上接 [AndroidSql]，JVM 測試接 sqlite-jdbc。
 * [thumbsDir] 放使用者上傳的縮圖，刪掉一筆時連圖一起刪。
 *
 * 跟 server 同步（[SyncClient]）要記的東西也在這裡：每一筆的修改時間 `updated_at`、還沒送出去的 `dirty`、
 * 刪掉的網址（`deleted_links`，送出去就清掉）、同步到哪裡（`sync_state`）。同步的 key 是網址，不是 id。
 */
class LinkStore(
    private val sql: Sql,
    private val thumbsDir: File,
    private val now: () -> OffsetDateTime = OffsetDateTime::now,
) {
    /** 使用者改了清單（新增、匯入、編輯、愛心、刪除）之後呼叫，用來排同步；套用 server 的變更時不會呼叫。可能在任何執行緒。 */
    var onLocalChange: () -> Unit = {}

    init {
        // 縮圖二選一、一定要有一個：資料庫自己擋，畫面或匯入寫錯也存不進來
        sql.execute(
            """
            CREATE TABLE IF NOT EXISTS links (
                id TEXT PRIMARY KEY,
                url TEXT NOT NULL UNIQUE,
                title TEXT,
                thumbnail_url TEXT,
                thumbnail_file TEXT,
                created_at TEXT NOT NULL,
                CHECK ((thumbnail_url IS NULL) <> (thumbnail_file IS NULL))
            )
            """.trimIndent(),
        )
        // 後來加的欄位：手機上已經有的表用 ALTER TABLE 補上（舊的每一筆都不是愛心），新裝的也走這裡，只有一條路
        val columns = sql.query("PRAGMA table_info(links)").map { it.string("name") }
        if ("favorite" !in columns) sql.execute("ALTER TABLE links ADD COLUMN favorite INTEGER NOT NULL DEFAULT 0")
        // 有同步功能之前就在的每一筆：都還沒送過（dirty），修改時間當作最舊的，server 上已經有同一個網址時以 server 為準
        if ("updated_at" !in columns) sql.execute("ALTER TABLE links ADD COLUMN updated_at INTEGER NOT NULL DEFAULT 0")
        if ("dirty" !in columns) sql.execute("ALTER TABLE links ADD COLUMN dirty INTEGER NOT NULL DEFAULT 1")
        sql.execute("CREATE TABLE IF NOT EXISTS deleted_links (url TEXT PRIMARY KEY, updated_at INTEGER NOT NULL)")
        // 跟清單放在同一個資料庫，不放 SharedPreferences：從系統備份還原時，清單與進度才會是同一個時間點的
        sql.execute("CREATE TABLE IF NOT EXISTS sync_state (name TEXT PRIMARY KEY, value TEXT NOT NULL)")
    }

    /**
     * 新加的在上面，匯出也照這個順序。看的是加入的時間，不是寫進這支手機的順序（rowid）：同步來的才會排在對的位置。
     * 時差可能不同，比的是時間點；同一秒的照寫進來的順序。
     */
    fun all(): List<Link> = sql.query("SELECT * FROM links ORDER BY rowid DESC").map(::toLink)
        .sortedByDescending { it.createdAt.toEpochSecond() }

    fun find(id: String): Link? = sql.query("SELECT * FROM links WHERE id = ?", id).firstOrNull()?.let(::toLink)

    /** 網址照字串比對，不做正規化。 */
    fun findByUrl(url: String): Link? = sql.query("SELECT * FROM links WHERE url = ?", url).firstOrNull()?.let(::toLink)

    /**
     * 標題前後的空白去掉，剩下空字串就當作沒有標題。同一個網址已經在清單裡的話丟 [DuplicateLinkException]。
     * [createdAt]、[favorite] 是匯入時照檔案裡的；新增的用現在、沒有愛心。
     */
    fun add(
        url: String,
        title: String?,
        thumbnail: Thumbnail,
        createdAt: OffsetDateTime? = null,
        favorite: Boolean = false,
    ): Link = sql.transaction {
        findByUrl(url)?.let { throw DuplicateLinkException(it) }
        val link = Link(
            id = UUID.randomUUID().toString(),
            url = url,
            title = title?.trim()?.ifEmpty { null },
            thumbnail = thumbnail,
            createdAt = (createdAt ?: now()).truncatedTo(ChronoUnit.SECONDS),
            favorite = favorite,
        )
        val updatedAt = stamp(url)
        sql.execute("DELETE FROM deleted_links WHERE url = ?", url)
        insert(link, updatedAt, dirty = true)
        link
    }.also { onLocalChange() }

    /**
     * 改標題、換縮圖（網址不能改）。標題的規則同 [add]。換掉的縮圖如果是上傳的，舊的檔案一起刪掉。
     * 那一筆已經不在了回 null。什麼都沒改就不算修改（不然按一次「儲存」就會蓋掉電腦上比較新的）。
     */
    fun update(id: String, title: String?, thumbnail: Thumbnail): Link? {
        val (old, link) = sql.transaction {
            val old = find(id) ?: return@transaction null
            val link = old.copy(title = title?.trim()?.ifEmpty { null }, thumbnail = thumbnail)
            if (link != old) {
                sql.execute(
                    "UPDATE links SET title = ?, thumbnail_url = ?, thumbnail_file = ?, updated_at = ?, dirty = 1 WHERE id = ?",
                    link.title,
                    link.remoteUrl,
                    link.uploadedFile,
                    stamp(old.url),
                    id,
                )
            }
            old to link
        } ?: return null
        if (link != old) {
            if (old.thumbnail != link.thumbnail) deleteFile(old)
            onLocalChange()
        }
        return link
    }

    /** 按愛心、取消愛心。只改這一個欄位，不會蓋掉同時在編輯頁改的標題、縮圖。 */
    fun setFavorite(id: String, favorite: Boolean) {
        val changed = sql.transaction {
            val old = find(id)
            if (old == null || old.favorite == favorite) {
                false
            } else {
                sql.execute("UPDATE links SET favorite = ?, updated_at = ?, dirty = 1 WHERE id = ?", if (favorite) 1 else 0, stamp(old.url), id)
                true
            }
        }
        if (changed) onLocalChange()
    }

    /** 刪掉的網址記在 `deleted_links`，同步時 server 才知道要跟著刪。 */
    fun delete(id: String) {
        val link = sql.transaction {
            find(id)?.also {
                val updatedAt = stamp(it.url)
                sql.execute("DELETE FROM links WHERE id = ?", id)
                sql.execute("INSERT OR REPLACE INTO deleted_links (url, updated_at) VALUES (?, ?)", it.url, updatedAt)
            }
        } ?: return
        deleteFile(link)
        onLocalChange()
    }

    // ---- 同步（SyncClient 用的） ----

    fun syncState(): SyncState {
        val saved = sql.query("SELECT name, value FROM sync_state").associate { it.string("name") to it.string("value") }
        return SyncState(saved["server_id"], saved["rev"]?.toLongOrNull() ?: 0L)
    }

    /** 還沒送給 server 的修改與刪除。 */
    fun pendingSync(): List<SyncLink> = sql.transaction {
        val changed = sql.query("SELECT * FROM links WHERE dirty = 1 ORDER BY rowid").map { row ->
            val link = toLink(row)
            SyncLink(
                url = link.url,
                title = link.title,
                thumbnailUrl = link.remoteUrl,
                thumbnailFile = link.uploadedFile,
                createdAt = link.createdAt.format(DateTimeFormatter.ISO_OFFSET_DATE_TIME),
                favorite = link.favorite,
                updatedAt = row.long("updated_at"),
            )
        }
        val deleted = sql.query("SELECT url, updated_at FROM deleted_links").map { row ->
            SyncLink(url = row.string("url"), updatedAt = row.long("updated_at"), deleted = true)
        }
        changed + deleted
    }

    /** 換了一台 server，或 server 的資料重建過：之前記的進度沒有意義了，整份清單重新送一次。 */
    fun resetSync() {
        sql.transaction {
            sql.execute("UPDATE links SET dirty = 1")
            sql.execute("DELETE FROM sync_state")
        }
    }

    /**
     * 套用 server 的回應。[sent] 是這次送出去的（[pendingSync]）。清單真的有變才回 true（自己剛送的那些 server 也會回，不算）。
     * 全部在同一個 transaction：中途失敗就當作這次沒同步過，下次重來。
     */
    fun applySync(sent: List<SyncLink>, reply: SyncReply): Boolean {
        val replaced = mutableListOf<Link>()
        val changed = sql.transaction {
            val rejected = reply.rejected.map { it.url }.toSet()
            // 送出去之後又改過的（updated_at 不一樣了）不能當作送過了
            for (link in sent) {
                when {
                    link.url in rejected -> Unit
                    link.deleted -> sql.execute("DELETE FROM deleted_links WHERE url = ? AND updated_at = ?", link.url, link.updatedAt)
                    else -> sql.execute("UPDATE links SET dirty = 0 WHERE url = ? AND updated_at = ?", link.url, link.updatedAt)
                }
            }
            var changed = false
            for (row in reply.changes) if (applyChange(row, replaced)) changed = true
            sql.execute("INSERT OR REPLACE INTO sync_state (name, value) VALUES ('server_id', ?)", reply.serverId)
            sql.execute("INSERT OR REPLACE INTO sync_state (name, value) VALUES ('rev', ?)", reply.rev.toString())
            changed
        }
        replaced.forEach(::deleteFile)
        return changed
    }

    /** 套用一筆 server 的變更。縮圖換掉或整筆刪掉的，原本那一筆放進 [replaced]（commit 之後才刪檔案）。 */
    private fun applyChange(row: SyncLink, replaced: MutableList<Link>): Boolean {
        // 同步途中使用者又改過（或刪掉）的，手機的比較新：留著，下次再送
        val pending = sql.query(
            "SELECT updated_at FROM links WHERE url = ? AND dirty = 1 UNION ALL SELECT updated_at FROM deleted_links WHERE url = ?",
            row.url,
            row.url,
        ).firstOrNull()?.long("updated_at")
        if (pending != null && pending > row.updatedAt) return false

        val old = findByUrl(row.url)
        if (row.deleted) {
            sql.execute("DELETE FROM deleted_links WHERE url = ?", row.url)
            if (old == null) return false
            sql.execute("DELETE FROM links WHERE url = ?", row.url)
            replaced += old
            return true
        }
        val new = fromServer(row, id = old?.id ?: UUID.randomUUID().toString()) ?: return false
        sql.execute("DELETE FROM deleted_links WHERE url = ?", row.url)
        if (old == null) {
            insert(new, row.updatedAt, dirty = false)
        } else {
            sql.execute(
                "UPDATE links SET title = ?, thumbnail_url = ?, thumbnail_file = ?, created_at = ?, favorite = ?, updated_at = ?, dirty = 0 WHERE url = ?",
                new.title,
                new.remoteUrl,
                new.uploadedFile,
                new.createdAt.format(DateTimeFormatter.ISO_OFFSET_DATE_TIME),
                if (new.favorite) 1 else 0,
                row.updatedAt,
                new.url,
            )
            if (old.thumbnail != new.thumbnail) replaced += old
        }
        return new != old
    }

    /** server 來的一筆。時間、縮圖看不懂的回 null（跳過）：檔名會拿去組路徑，只收自己產生的那種。 */
    private fun fromServer(row: SyncLink, id: String): Link? {
        val thumbnail = when {
            row.thumbnailUrl != null -> Thumbnail.Remote(row.thumbnailUrl)
            row.thumbnailFile != null && isUploadedName(row.thumbnailFile) -> Thumbnail.Uploaded(row.thumbnailFile)
            else -> return null
        }
        val createdAt = try {
            OffsetDateTime.parse(row.createdAt)
        } catch (e: DateTimeParseException) {
            return null
        }
        return Link(id, row.url, row.title, thumbnail, createdAt, row.favorite)
    }

    // ---- 裡面用的 ----

    /** 這個網址這次修改的時間（UTC 毫秒），一定比上一次的新：手機的時鐘往回調時，改的東西才不會被 server 當成舊的。 */
    private fun stamp(url: String): Long {
        val previous = sql.query(
            "SELECT updated_at FROM links WHERE url = ? UNION ALL SELECT updated_at FROM deleted_links WHERE url = ?",
            url,
            url,
        ).maxOfOrNull { it.long("updated_at") } ?: 0L
        return maxOf(now().toInstant().toEpochMilli(), previous + 1)
    }

    private fun insert(link: Link, updatedAt: Long, dirty: Boolean) = sql.execute(
        "INSERT INTO links (id, url, title, thumbnail_url, thumbnail_file, created_at, favorite, updated_at, dirty) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        link.id,
        link.url,
        link.title,
        link.remoteUrl,
        link.uploadedFile,
        link.createdAt.format(DateTimeFormatter.ISO_OFFSET_DATE_TIME),
        if (link.favorite) 1 else 0,
        updatedAt,
        if (dirty) 1 else 0,
    )

    private fun deleteFile(link: Link) {
        link.uploadedFile?.let { File(thumbsDir, it).delete() }
    }

    private val Link.remoteUrl: String? get() = (thumbnail as? Thumbnail.Remote)?.url

    private val Link.uploadedFile: String? get() = (thumbnail as? Thumbnail.Uploaded)?.fileName

    private fun toLink(row: Row) = Link(
        id = row.string("id"),
        url = row.string("url"),
        title = row.stringOrNull("title"),
        thumbnail = row.stringOrNull("thumbnail_url")?.let { Thumbnail.Remote(it) }
            ?: Thumbnail.Uploaded(row.string("thumbnail_file")),
        createdAt = OffsetDateTime.parse(row.string("created_at")),
        favorite = row.long("favorite") != 0L,
    )
}
