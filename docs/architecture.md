# 架構：手機與 server

手機 App 自己就能用；server（[`server/`](../server/README.md)）是選用的，沒有設定同步就完全不連線。
這一頁說明有哪些部分、**連線是誰發起的**、**怎麼認證**。同步的格式與規則在 [`server/README.md`](../server/README.md#同步協定給-app-用)。

## 總覽

箭頭從**發起連線的那一邊**指出去，編號對應下面的表。粗線是手機、電腦跟 server 之間的連線，只有這兩條要認證。

```mermaid
flowchart TB
    subgraph phone["手機 App"]
        ui["清單、新增<br/>內建瀏覽器"]
        appdb[("LinkStore<br/>清單、上傳的圖")]
        sync["SyncManager<br/>SyncClient"]
        ui --> appdb
        sync --> appdb
    end

    pc["電腦的瀏覽器"]

    subgraph host["自己的主機（Docker）"]
        nginx["nginx（選用）<br/>HTTPS"]
        guard["guard<br/>檢查 token<br/>或 cookie"]
        api["app.py<br/>store.py<br/>fetcher.py"]
        data[("volume /data<br/>清單、備份<br/>上傳的圖")]
        nginx --> guard --> api --> data
    end

    web["外面的網站<br/>一般網站、圖床<br/>Mozilla"]

    sync == "① Bearer token" ==> host
    pc == "② 登入後用 cookie" ==> host
    api -- "③" --> web
    pc -- "④" --> web
    ui -- "⑤ ⑥ ⑦" --> web
```

沒有 nginx 時，①、② 直接連到容器的 port 8790。

## 誰發起

**server 不會主動連手機**，也沒有推播：電腦上改的，要等手機下一次同步才看得到。

| | 誰 → 誰 | 什麼時候 | 做什麼 | 認證 |
|---|---|---|---|---|
| ① | 手機 → server | 打開或切回 App、改了清單 3 秒後、按「立即同步」或「儲存並同步」 | `POST /api/sync`，縮圖用 `GET`／`PUT /api/thumbs/<uuid>.jpg` | 每個請求都帶 `Authorization: Bearer <token>` |
| ② | 電腦的瀏覽器 → server | 打開網頁、切回分頁、使用者操作 | 看清單、改清單、匯入匯出 | 用同一個 token 登入一次，之後用 cookie |
| ③ | server → 一般網站 | 在電腦的網頁上新增 | 抓標題與縮圖（`fetcher.py`），內網位址不抓 | 無 |
| ④ | 電腦的瀏覽器 → 圖床 | 顯示清單 | 直接載入網路上的縮圖，不經過 server | 無 |
| ⑤ | 手機 → 一般網站、圖床 | 新增或重新抓縮圖、顯示清單 | 抓標題與縮圖（`MetaFetcher`）、載入圖片（Coil） | 無 |
| ⑥ | 手機 → 一般網站 | 用內建瀏覽器看網頁 | 一般上網 | 網站自己的登入，跟 ThumbLinks 無關 |
| ⑦ | 手機 → Mozilla | 第一次啟動瀏覽器引擎，之後一天最多一次 | 安裝、更新 uBlock Origin | 無，擴充套件有 Mozilla 的簽章 |

token 只會送到使用者自己填的 server（①、②），③～⑦ 都不帶。

## 同步一次

```mermaid
sequenceDiagram
    autonumber
    participant P as 手機 SyncClient
    participant S as server

    Note over P: 打開 App、改了清單 3 秒後、按「立即同步」
    P->>S: POST /api/sync（上次的 rev ＋ 還沒送的變更）
    Note over S: 同一筆兩邊都改過，留 updated_at 較新的
    S-->>P: server_id、rev、變更、server 缺哪些圖
    opt server_id 換了，或 rev 比手機記的小
        Note over P: 換了 server，或 server 還原過備份
        P->>S: POST /api/sync（rev 用 0，整份重送）
        S-->>P: 整份清單
    end
    loop 手機缺的圖
        P->>S: GET /api/thumbs/〈uuid〉.jpg
        S-->>P: JPEG
    end
    Note over P: 套用變更，記住 rev
    loop server 缺的圖
        P->>S: PUT /api/thumbs/〈uuid〉.jpg
        S-->>P: 200
    end
```

中途失敗不用收拾，下次從頭再同步一次就好。

## 認證

整台 server 只有一組 token（`.env` 的 `THUMBLINKS_TOKEN`，至少 24 個字），沒有帳號：有 token 就能讀寫整份清單。

```mermaid
sequenceDiagram
    participant P as 手機 App
    participant S as server
    participant B as 電腦的瀏覽器

    Note over P,S: 手機：每個請求都帶 token
    P->>S: Authorization: Bearer 〈token〉
    S-->>P: 資料

    Note over S,B: 電腦：token 只送一次，換成 cookie
    B->>S: POST /api/login，Bearer 〈token〉
    S-->>B: Set-Cookie（90 天）
    B->>S: 之後的請求帶 cookie
    S-->>B: 資料
```

| | 手機 | 電腦的瀏覽器 |
|---|---|---|
| 怎麼拿到 | 使用者在「同步設定」填 server 網址與 token | 使用者在登入頁填 token |
| 請求帶什麼 | 每次都帶 `Authorization: Bearer <token>` | 只有 `POST /api/login` 帶 token，之後帶 cookie |
| 存在哪裡 | SharedPreferences `sync`，不進系統備份 | cookie `thumblinks`：`HttpOnly`、`SameSite=Strict`，90 天。內容是用 token 算的 HMAC，不是 token |
| 怎麼失效 | 換 token 之後要重填 | 換 token 之後要重新登入。登出只清掉這個瀏覽器的 cookie |

`/api/` 底下的每個請求都先經過 `app.py` 的 `guard`，沒過的連 body 都不讀。網頁本身（`static/`）不用認證，裡面沒有資料。依序檢查：

1. cookie 對 → 放行（不看下面的次數，已經登入的網頁不受別人猜錯影響）
2. 沒帶 token → 401
3. 這個 IP 10 分鐘內已經錯 3 次 → 429，連對的 token 也不收
4. token 對 → 放行；不對 → 記一次錯，回 401

從網頁登入成功、第 4 步的 token 不對，都會寫進資料庫的 `auth_log`（時間、IP、User-Agent，不記送來的 token），
登入後在網頁的「登入紀錄」看；手機同步成功只留最後一次。細節在 [`server/README.md`](../server/README.md#執行)

- **沒有 HTTPS 時 token 與 cookie 都是明碼傳送**：對外開放要放在 nginx 後面，設定在 [`server/README.md`](../server/README.md#放在-nginx-後面https)
- 放在 nginx 後面時，IP 看 nginx 帶的 `X-Real-IP`；沒設好的話所有人算成同一個 IP，一個人猜錯大家一起被擋
