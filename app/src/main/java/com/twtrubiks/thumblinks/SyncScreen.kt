package com.twtrubiks.thumblinks

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.launch

/** 同步設定：填 server 的網址與 token，按「儲存並同步」馬上試一次，下面顯示結果。 */
@Composable
fun SyncScreen(onBack: () -> Unit) {
    val sync = LocalContext.current.container.sync
    val focus = LocalFocusManager.current
    val scope = rememberCoroutineScope()
    val config = sync.config

    var url by rememberSaveable { mutableStateOf(config?.url.orEmpty()) }
    // token 不進 savedInstanceState（系統會存到磁碟），轉螢幕不會重建 Activity，用 remember 就好
    var token by remember { mutableStateOf(config?.token.orEmpty()) }
    var problem by remember { mutableStateOf<String?>(null) }

    fun save() {
        focus.clearFocus()
        val new = SyncConfig(url.trim(), token.trim())
        problem = SyncConfig.problem(new.url, new.token)
        if (problem != null) return
        if (new != sync.config) sync.configure(new)
        scope.launch { sync.sync() }
    }

    BackHandler(onBack = onBack)

    Screen(title = "同步設定", onBack = onBack) { modifier ->
        Column(
            modifier
                .fillMaxSize()
                .verticalScroll(rememberScrollState())
                .padding(horizontal = 20.dp, vertical = 12.dp),
            verticalArrangement = Arrangement.spacedBy(16.dp),
        ) {
            Text(
                "跟自己的 thumblinks-server 雙向同步，電腦上用瀏覽器就能改清單。打開 App、改了清單之後會自動同步。",
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            OutlinedTextField(
                value = url,
                onValueChange = {
                    url = it.oneLine()
                    problem = null
                },
                modifier = Modifier.fillMaxWidth().testTag("sync_url"),
                label = { Text("server 網址") },
                placeholder = { Text("https://…") },
                supportingText = if (url.trim().startsWith("http://", ignoreCase = true)) {
                    { Text("http:// 沒有加密，同一個網路上的人看得到 token 與清單") }
                } else {
                    null
                },
                singleLine = true,
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri, imeAction = ImeAction.Next),
            )
            OutlinedTextField(
                value = token,
                onValueChange = {
                    token = it.oneLine()
                    problem = null
                },
                modifier = Modifier.fillMaxWidth().testTag("sync_token"),
                label = { Text("Token") },
                visualTransformation = PasswordVisualTransformation(),
                singleLine = true,
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password, imeAction = ImeAction.Done),
                keyboardActions = KeyboardActions(onDone = { save() }),
            )
            Button(
                onClick = ::save,
                modifier = Modifier.fillMaxWidth().testTag("sync_save"),
                enabled = sync.status != SyncStatus.Running,
            ) { Text("儲存並同步") }

            val failed = problem ?: (sync.status as? SyncStatus.Failed)?.message
            when {
                failed != null -> Text(failed, Modifier.testTag("sync_status"), color = MaterialTheme.colorScheme.error)
                config != null -> Text(sync.status.message, Modifier.testTag("sync_status"))
            }

            if (config != null) {
                OutlinedButton(
                    onClick = {
                        sync.configure(null)
                        token = ""
                        problem = null
                    },
                    modifier = Modifier.fillMaxWidth(),
                ) { Text("停止同步（清單留在手機上）") }
            }
        }
    }
}
