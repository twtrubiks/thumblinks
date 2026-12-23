# ThumbLinks

收集網址的 Android App。貼上網址後，App 會去抓那個網頁的縮圖和標題；整份清單可以匯出成 Markdown 或 JSON，
也可以把匯出的檔案匯入回來。

- 內建一個會擋廣告的瀏覽器（Firefox 的引擎 ＋ uBlock Origin），看到喜歡的網頁直接「加到清單」
- 清單存在手機上，不用帳號、不用連線就能用。想在電腦上看、改清單，可以跟[自己架的 server](server/README.md) 雙向同步

匯出的 Markdown 一筆一行：

```markdown
[![標題](https://example.com/og.jpg)](https://example.com/article)
```

| 清單 | 新增 | 匯出 |
| :-: | :-: | :-: |
| <img src="docs/screenshots/list.png" width="240" alt="清單，上面是搜尋框，長按一筆跳出選單（編輯、複製網址、刪除）"> | <img src="docs/screenshots/add.png" width="240" alt="新增頁，抓到縮圖和標題"> | <img src="docs/screenshots/export.png" width="240" alt="匯出，選 Markdown 或 JSON"> |

| 內建瀏覽器 | uBlock Origin | 深色模式 |
| :-: | :-: | :-: |
| <img src="docs/screenshots/browser.png" width="240" alt="內建瀏覽器，這個網頁已經在清單裡"> | <img src="docs/screenshots/ublock.png" width="240" alt="uBlock Origin 的面板"> | <img src="docs/screenshots/dark.png" width="240" alt="深色模式的清單"> |

截圖是 GitHub Actions 上 Android 9 模擬器跑測試時存的，畫面裡的網頁是測試用的假網站。

## 功能

- **加入**：貼上網址，或從別的 App「分享」文字過來（取第一個 `http://`、`https://` 網址）。
  縮圖依序找網頁的 `og:image`、`twitter:image` 等標籤，標題找 `og:title`、`twitter:title`、`<title>`。
  網頁沒有縮圖或連不上時，可以自己貼圖片網址，或從手機選一張圖；沒有縮圖不能加入
- **清單**：點一筆用內建瀏覽器打開，長按可以編輯、複製網址或刪除；上面的搜尋框可以找標題和網址。排序有新的在上、舊的在上、標題、網域；
  每一筆可以按愛心，右上角可以只看愛心；深色模式可選跟系統、淺色、深色
- **匯出**：一次匯出整份清單，Markdown 或 JSON。有從手機上傳的縮圖時，會打包成 zip（`links.md` 或 `links.json` ＋ `images/`）
- **匯入**：讀回這個 App 匯出的檔案。網址已經在清單裡的跳過；JSON 會帶回加入的時間和愛心，Markdown 只有網址、標題、縮圖
- **同步**（選用）：跟自己架的 server（[`server/`](server/README.md)）雙向同步，用電腦的瀏覽器也能改清單。在「更多」→「同步設定」填網址與 token；沒設定就不會連線。
  清單本來就存在手機上，不架 server 也能用；要架的話需要一台能跑 Docker 的主機。
  打開 App、改了清單之後會自動同步，同一筆兩邊都改過時留比較晚改的
- **內建瀏覽器**：用 GeckoView（Firefox 的引擎），內建 uBlock Origin。uBlock Origin 不在 APK 裡，
  第一次打開瀏覽器時從 Mozilla 附加元件網站下載安裝，之後一天最多檢查一次更新。
  只有一個分頁，不能下載或上傳檔案，沒有歷史紀錄
- 支援 Android 9 以上的 arm64 手機。因為內含 GeckoView，APK 大約 95 MB

## 下載

[最新版 APK](https://github.com/twtrubiks/thumblinks/releases/latest/download/thumblinks.apk)（[所有版本](https://github.com/twtrubiks/thumblinks/releases)）

沒有上架 Google Play。用手機下載後點開安裝，第一次會要你允許瀏覽器「安裝不明來源的應用程式」。
之後的新版直接安裝就會更新，清單留著。

## 開發

Kotlin + Jetpack Compose，在 [claude.ai/code](https://claude.ai/code) 雲端 session 開發。
不碰 Android 的規則（取網址、解析網頁、匯出、匯入、資料庫）寫成純 Kotlin，用 JVM 單元測試；
畫面、系統的檔案畫面、內建瀏覽器的測試在 GitHub Actions 的 Android 9 模擬器上跑，主要流程會錄成影片（[`record.yml`](.github/workflows/record.yml)）。
同步用的 server 是 Python（FastAPI ＋ SQLite），測試在 [`server.yml`](.github/workflows/server.yml) 跑。

自己 build 的 APK 簽章跟上面下載的正式版不一樣，不能直接蓋過去安裝：要先匯出清單、移除正式版、裝好再匯入。

- 規格：[`docs/spec.md`](docs/spec.md)
- 同步用的 server（Python、Docker）：[`server/README.md`](server/README.md)
- 手機與 server 的架構圖、誰發起連線、怎麼認證：[`docs/architecture.md`](docs/architecture.md)
- 架構、約定：[`CLAUDE.md`](CLAUDE.md)
- 測試與錄影：[`docs/testing.md`](docs/testing.md)
- 雲端環境設定：[`docs/cloud-setup.md`](docs/cloud-setup.md)
- 發版金鑰：[`docs/release-key.md`](docs/release-key.md)
- 之後可能會做：[`docs/ideas.md`](docs/ideas.md)

⭐ **如果這個專案對您有幫助，請給一個 Star！** ⭐

## Donation

文章都是我自己研究內化後原創，如果有幫助到您，也想鼓勵我的話，歡迎請我喝一杯咖啡 :laughing:

綠界科技ECPAY ( 不需註冊會員 )

![alt tag](https://payment.ecpay.com.tw/Upload/QRCode/201906/QRCode_672351b8-5ab3-42dd-9c7c-c24c3e6a10a0.png)

[贊助者付款](http://bit.ly/2F7Jrha)

歐付寶 ( 需註冊會員 )

![alt tag](https://i.imgur.com/LRct9xa.png)

[贊助者付款](https://payment.opay.tw/Broadcaster/Donate/9E47FDEF85ABE383A0F5FC6A218606F8)

## 贊助名單

[贊助名單](https://github.com/twtrubiks/Thank-you-for-donate)
