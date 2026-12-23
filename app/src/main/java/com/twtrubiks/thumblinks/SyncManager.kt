package com.twtrubiks.thumblinks

import android.content.SharedPreferences
import android.util.Log
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.core.content.edit
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.MainScope
import kotlinx.coroutines.async
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import java.time.LocalTime
import java.time.format.DateTimeFormatter

/** [message] 顯示在同步設定、「立即同步」的提示。 */
sealed interface SyncStatus {
    val message: String

    data object Idle : SyncStatus {
        override val message = "還沒同步"
    }

    data object Running : SyncStatus {
        override val message = "同步中…"
    }

    data class Done(val at: LocalTime, val rejected: Int) : SyncStatus {
        override val message
            get() = "同步好了（${at.format(DateTimeFormatter.ofPattern("HH:mm"))}）" +
                if (rejected > 0) "，$rejected 筆 server 沒收下" else ""
    }

    data class Failed(val reason: String) : SyncStatus {
        override val message get() = "同步失敗：$reason"
    }
}

/**
 * 什麼時候同步：打開 App（[start]）、改了清單幾秒後（[schedule]）、使用者自己按（[sync]）。沒有背景排程。
 * 自動同步失敗（沒網路）不打擾使用者，狀態看同步設定；沒送出去的下次再送。
 * [exchange] 是真的去同步（[SyncClient.sync]），在 IO 執行緒呼叫，清單變了會在途中呼叫它的第二個參數。
 * 其他的都在主執行緒，狀態給 Compose 直接讀。
 */
class SyncManager(
    private val prefs: SharedPreferences,
    private val exchange: (config: SyncConfig, onChanged: () -> Unit) -> SyncResult,
) {
    private val scope = MainScope()
    private val mutex = Mutex()
    private var scheduled: Job? = null

    /** null 是沒有設定同步，什麼都不會送出去。 */
    var config by mutableStateOf(load())
        private set

    var status by mutableStateOf<SyncStatus>(SyncStatus.Idle)
        private set

    /** 同步讓手機上的清單變了就加一（不等同步做完），畫面看到它變了就重讀。 */
    var changes by mutableIntStateOf(0)
        private set

    /** 改設定；null 是停止同步（清單留著，之後再填同一台 server 會接著同步）。 */
    fun configure(new: SyncConfig?) {
        config = new
        status = SyncStatus.Idle
        prefs.edit {
            if (new == null) {
                clear()
            } else {
                putString(URL, new.url)
                putString(TOKEN, new.token)
            }
        }
    }

    /** 在自己的 scope 裡跑：離開畫面只是不等結果，同步會做完。 */
    suspend fun sync(): SyncStatus = scope.async { syncOnce() }.await()

    fun start() {
        if (config != null) scope.launch { syncOnce() }
    }

    /** 可以在任何執行緒呼叫。連續改好幾筆（匯入）只同步一次。 */
    fun schedule() {
        scope.launch {
            if (config == null) return@launch
            scheduled?.cancel()
            scheduled = scope.launch {
                delay(DELAY_MILLIS)
                // 另外開：已經開始同步了，不能被下一次 schedule 取消
                scope.launch { syncOnce() }
            }
        }
    }

    private suspend fun syncOnce(): SyncStatus = mutex.withLock {
        val config = config ?: return@withLock SyncStatus.Idle
        status = SyncStatus.Running
        val result = try {
            val done = withContext(Dispatchers.IO) {
                exchange(config) { scope.launch { changes++ } }
            }
            SyncStatus.Done(LocalTime.now(), done.rejected)
        } catch (e: SyncException) {
            Log.w(TAG, "同步失敗：${e.message}", e.cause)
            SyncStatus.Failed(e.message.orEmpty())
        } catch (e: CancellationException) {
            throw e
        } catch (e: RuntimeException) {
            // 自動同步出了沒想到的錯（例如資料庫），不能讓整個 App 閃退
            Log.e(TAG, "同步出錯", e)
            SyncStatus.Failed(e.message ?: e.javaClass.simpleName)
        }
        // 同步到一半使用者改了設定或停止同步：這個結果是舊設定的，不要顯示
        if (this.config == config) status = result
        result
    }

    private fun load(): SyncConfig? {
        val url = prefs.getString(URL, null) ?: return null
        val token = prefs.getString(TOKEN, null) ?: return null
        return SyncConfig(url, token)
    }

    private companion object {
        const val URL = "url"
        const val TOKEN = "token"
        const val DELAY_MILLIS = 3_000L
    }
}
