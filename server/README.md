# thumblinks-server

[ThumbLinks](../README.md)（收集網址的 Android App）的 server，不架也不影響 App 使用：
用電腦的瀏覽器編輯清單，並提供手機雙向同步的 API。
架構圖、誰發起連線、怎麼認證在 [`docs/architecture.md`](../docs/architecture.md)。

Python 3.13 + FastAPI + 內建的 `sqlite3`，一個容器，記憶體約 60 MB。網頁是原生 JS，沒有 build 步驟。

- 新增（自動抓縮圖與標題）、編輯、愛心、刪除、搜尋、排序，刪掉的在「最近刪除」救得回來。清單可以切成大圖
- 縮圖可以貼圖片網址，或從電腦上傳（瀏覽器先縮到 1024px 以內再傳）
- 匯入、匯出 JSON／zip，跟 App 同一個格式
- 每天自動備份資料庫
- 「登入紀錄」：誰從網頁登入過、哪個 IP 送過錯的 token、手機最後一次同步是什麼時候

## 執行

以下的指令都在 `server/` 這個資料夾裡跑。

```bash
cp .env.example .env     # 填 THUMBLINKS_TOKEN（openssl rand -hex 24）
docker compose up -d --build
```

打開 <http://127.0.0.1:8790>，用 `.env` 裡的 token 登入。

| 環境變數 | 說明 |
|---|---|
| `THUMBLINKS_TOKEN` | 必填，至少 24 個字。換掉之後，已經登入的網頁也要重新登入 |
| `THUMBLINKS_BIND` | 預設 `127.0.0.1`。要從外面用 IP 連改成 `0.0.0.0`（Docker 開的 port 會繞過 ufw） |
| `THUMBLINKS_SECURE_COOKIE` | 接上 HTTPS 之後改成 `1` |
| `THUMBLINKS_IP_HEADER` | 前面有 nginx 時，來源 IP 要看哪個標頭。`docker-compose.nginx.yml` 已經設成 `X-Real-IP`；沒有 nginx 時不要設（標頭是對方自己填的） |

**沒有 HTTPS 時 token 是明碼傳送**，只適合短期測試。接上 HTTPS 之後要換一組 token。

**擋猜 token**：同一個 IP 在 10 分鐘內 token 錯 3 次，接下來回 429，這段時間連對的 token 也不收（手機同步、網頁登入都是），
最舊的那一次滿 10 分鐘就解開。已經登入的網頁不受影響。紀錄只在記憶體，重開 server 就歸零。
被擋的 IP、從網頁登入成功的 IP 都會記在 log（`docker compose logs -t thumblinks | grep -E '登入|擋'`）。
手機上填的是舊的 token 時也會算：同一個網路的電腦要等 10 分鐘才能重新登入。

**登入紀錄**：登入後按網頁右上的「更多」→「登入紀錄」。存在資料庫的 `auth_log`，重建容器也還在；還原備份只換清單，紀錄不會跟著退回去。

- 記：從網頁登入成功、token 錯了（網頁、手機、直接打 API 都算）、錯到開始被擋的那一次。每筆有時間、IP、User-Agent
- 不記：沒帶 token 的請求（多半是亂掃的）、被擋那 10 分鐘裡的重試、對方送來的 token（自己打錯一個字時，等於把 token 寫進紀錄）
- 手機同步成功不逐筆記（一天幾十次），只在最上面顯示最後一次的時間與 IP：看到不認得的 IP 就該換 token
- 成功的、失敗的各留最近 100 筆。分開算：誰都可以一直送錯的 token，不能讓它把成功的紀錄洗掉

## 放在 nginx 後面（HTTPS）

nginx 也在 Docker 裡時，`.env` 這樣設，再 `docker compose up -d`：

```bash
THUMBLINKS_BIND=127.0.0.1
THUMBLINKS_SECURE_COOKIE=1
COMPOSE_FILE=docker-compose.yml:docker-compose.nginx.yml
THUMBLINKS_NETWORK=nginx_default    # nginx 所在的網路，docker network ls 看得到
```

nginx 轉到 `http://thumblinks:8790`，另外要設：

- `client_max_body_size 200m`：匯入的檔案最大 200 MB，nginx 預設只收 1 MB
- `proxy_set_header X-Real-IP $remote_addr`：擋猜 token 是照這個 IP 算的。沒設的話所有人都算成 nginx 那一個 IP，一個人猜錯大家一起被擋
- `proxy_request_buffering off`：沒登入的上傳馬上就會被拒絕，不用先整份收下
- `add_header X-Robots-Tag "noindex, nofollow" always`：不給搜尋引擎收錄（網頁裡也有 `<meta name="robots">`）。
  不要用 `robots.txt` 擋，搜尋引擎會讀不到 noindex

## 抓不到縮圖的網站

有真人驗證的網站（Medium、Dcard 這類用 Cloudflare 的）會擋程式，抓不到標題與縮圖。
新增時手動貼圖片網址就可以加入。

## 測試

```bash
docker build --target test .
```

## 升級套件

`requirements.in` 是自己寫的，只列直接用到的套件；`requirements.txt` 是從它算出來的，每個套件（連帶進來的）都釘住版本，
Docker 裝的是這一份。**不要手改 `requirements.txt`**：要加套件改 `requirements.in`，再重新產生（要先裝 [uv](https://docs.astral.sh/uv/)）：

```bash
uv pip compile requirements.in -o requirements.txt --python-version 3.13 --no-header --upgrade
```

`--upgrade` 會把全部套件升到最新，只是加套件、其他的不想動就拿掉它。產生後看 diff、跑上面的測試，過了再 commit。

## 備份

資料都在 volume 的 `/data`：`thumblinks.db`、`thumbs/`（上傳的圖）、`backups/`。

資料庫每天自動備份到 `/data/backups/`，留最近 14 份。圖寫好就不會再改也不會刪，不用另外備份。
**備份跟資料在同一台機器**，擋得住改錯、刪錯，擋不住機器壞掉：偶爾從網頁按「匯出」存一份到別的地方，或整個複製出來：

```bash
docker cp thumblinks:/data ./thumblinks-data
```

還原某一天的（server 不用停，網頁重新整理就看得到）：

```bash
docker compose exec thumblinks python restore.py                             # 列出有哪些備份
docker compose exec thumblinks python restore.py thumblinks-2026-12-22.db    # 還原這一份
```

- 還原前的資料會先存成 `backups/before-restore-<時間>.db`，還原錯了用同一個指令再還原回去。這種不會自動刪
- 手機下次同步會整份重新核對。備份裡有的，以備份的內容為準（手機上後來改的、刪的都退回那一天）；
  備份之後才新增、手機上還有的會留著
- **不要自己複製檔案蓋掉 `thumblinks.db`**：手機可能不知道 server 還原過，兩邊的清單會對不起來

## 檔案

- `store.py`：資料表、同步規則、登入紀錄
- `fetcher.py`：從網頁讀縮圖與標題。規則跟 App 的 `WebUrls`、`PageMeta`、`MetaFetcher` 一樣，**改了要兩邊一起改**
- `importer.py`：匯入，規則跟 App 的 `Import` 一樣
- `restore.py`：還原備份的指令
- `app.py`：API、登入、匯出、每日備份
- `static/`：網頁

## 同步協定（給 App 用）

每個請求都帶 `Authorization: Bearer <token>`。

`POST /api/sync`，手機送上次同步之後改過的，並帶上次拿到的 `rev`（第一次是 0）：

```json
{
  "since": 12,
  "changes": [
    {
      "url": "https://example.com/article",
      "title": "標題",
      "thumbnail_url": "https://example.com/og.jpg",
      "thumbnail_file": null,
      "created_at": "2026-12-22T10:00:00+08:00",
      "favorite": true,
      "updated_at": 1797904800000,
      "deleted": false
    }
  ]
}
```

回應：

```json
{ "server_id": "…", "rev": 15, "changes": [], "rejected": [], "missing_thumbs": [] }
```

- `server_id`：這個資料庫的代號，還原備份時會換一個。跟手機上次記的不一樣，或 `rev` 比手機記的還小，
  就把手機上全部的都當作沒送過、`since` 用 0 再同步一次
- `changes`：`since` 之後的變更（欄位同上，多一個 `rev`），包含手機自己剛送的。手機套用後記住 `rev`
- `rejected`：格式不對、沒收下的（`url`、`reason`）
- `missing_thumbs`：清單上有、server 沒有的圖，用 `PUT /api/thumbs/<uuid>.jpg` 傳上來（JPEG，最大 5 MB）；
  手機缺的圖用 `GET` 同一個網址拿

規則：

- 同步的 key 是 `url`，照字串比對。`thumbnail_url`、`thumbnail_file` 剛好一個有值
- `updated_at` 是 UTC 毫秒。同一筆兩邊都改過，留較新的（整筆比，不是逐欄位）；一樣新時留 server 的
- 手機每次修改要用 `max(現在, 原本的 updated_at + 1)`，時鐘慢了才不會改了沒反應
- 套用 server 的變更時，手機上那一筆如果在同步途中又改過（`updated_at` 比較新），保留手機的，下次再送
- 刪除也是一筆變更（`deleted: true`）。server 只做標記、不真的刪掉，圖也留著
- 重送同一批沒有副作用，沒收到回應就再送一次
