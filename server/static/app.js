"use strict";

const $ = (id) => document.getElementById(id);
let links = [];

// ---- API ----

async function api(method, path, body, headers = {}) {
  const init = { method, headers };
  if (body instanceof Blob) {
    init.body = body;
  } else if (body !== undefined) {
    init.body = JSON.stringify(body);
    headers["Content-Type"] = "application/json";
  }
  let response;
  try {
    response = await fetch(`api/${path}`, init);
  } catch {
    throw new Error("連不上 server");
  }
  if (response.status === 401) {
    showLogin();
    throw new Error("token 不對，或登入過期了");
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(typeof data.detail === "string" ? data.detail : `出錯了（${response.status}）`);
    error.status = response.status;
    throw error;
  }
  return data;
}

const one = (link) => `links?url=${encodeURIComponent(link.url)}`;

// ---- 登入 ----

function showLogin() {
  $("main").hidden = true;
  $("login").hidden = false;
  for (const dialog of document.querySelectorAll("dialog[open]")) dialog.close();
  $("token").focus();
}

$("login-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  $("login-error").textContent = "";
  try {
    // header 只能放 ASCII，打到中文的話 fetch 會直接丟例外
    const token = $("token").value.trim();
    if (!/^[\x21-\x7e]+$/.test(token)) throw new Error("token 不對，或登入過期了");
    await api("POST", "login", undefined, { Authorization: `Bearer ${token}` });
    $("token").value = "";
    await load();
  } catch (error) {
    $("login-error").textContent = error.message;
  }
});

$("logout").addEventListener("click", () => run(async () => {
  await api("POST", "logout");
  showLogin();
}));

// ---- 清單 ----

async function load() {
  links = (await api("GET", "links")).links;
  $("login").hidden = true;
  $("main").hidden = false;
  render();
}

// server 收的網址比瀏覽器寬鬆（例如 http://1.2.3.4.5）：看不懂的就顯示整個網址，不能讓一筆害整份清單出不來
function domain(url) {
  try {
    return new URL(url).hostname.replace(/^www\./, "");
  } catch {
    return url;
  }
}

function thumbnail(link) {
  return link.thumbnail_url ?? `api/thumbs/${link.thumbnail_file}`;
}

function render() {
  const terms = $("search").value.toLowerCase().split(/\s+/).filter(Boolean);
  const favoritesOnly = $("favorites").getAttribute("aria-pressed") === "true";
  const shown = sorted(links.filter((link) => {
    const text = `${link.title ?? ""}\n${link.url}`.toLowerCase();
    return (!favoritesOnly || link.favorite) && terms.every((term) => text.includes(term));
  }));
  $("count").textContent = shown.length < links.length ? `${shown.length} / ${links.length} 筆` : `${links.length} 筆`;
  $("list").replaceChildren(...shown.map(row));
  $("empty").hidden = shown.length > 0;
  $("empty").textContent = !links.length ? "清單是空的，在上面貼一個網址"
    : favoritesOnly && !terms.length ? "還沒有愛心，點每一筆右邊的愛心就會出現在這裡" : "找不到符合的連結";
}

// 跟 App 的 sortLinks 一樣：server 給的是新的在上；標題、網域一樣的照新的在上，沒有標題的用網址
const collator = new Intl.Collator("zh-Hant", { sensitivity: "accent" });
function sorted(list) {
  const by = (key) => [...list].sort((a, b) => collator.compare(key(a), key(b)));
  switch ($("sort").value) {
    case "oldest": return [...list].reverse();
    case "title": return by((link) => link.title ?? link.url);
    case "domain": return by((link) => domain(link.url));
    default: return list;
  }
}

function element(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
}

function row(link) {
  const name = link.title ?? link.url;
  const heart = element("button", { className: "heart", textContent: link.favorite ? "♥" : "♡", title: "愛心" });
  heart.setAttribute("aria-label", `愛心：${name}`);
  heart.setAttribute("aria-pressed", link.favorite);
  heart.addEventListener("click", () => run(() => change(link, { favorite: !link.favorite })));

  const edit = element("button", { textContent: "編輯" });
  edit.addEventListener("click", () => openEditor(link));

  const remove = element("button", { textContent: "刪除" });
  remove.addEventListener("click", () => run(async () => {
    if (!confirm(`刪除「${name}」？\n手機同步後也會刪掉。`)) return;
    await api("DELETE", one(link));
    await load();
  }));

  return element("li", {},
    element("a", { href: link.url, target: "_blank", rel: "noreferrer" },
      element("img", { src: thumbnail(link), alt: "", loading: "lazy" }),
      element("div", { className: "text" },
        element("div", { className: "title", textContent: name }),
        element("div", { className: "muted", textContent: domain(link.url) }))),
    element("div", { className: "actions" }, heart, edit, remove));
}

async function change(link, changes) {
  await api("PATCH", one(link), changes);
  await load();
}

$("search").addEventListener("input", render);

// 「更多」選單：點了裡面的、點到外面、按 Esc 都收起來
document.addEventListener("click", (event) => {
  if (!$("menu").contains(event.target) || event.target.closest(".menu-items")) $("menu").open = false;
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") $("menu").open = false;
});

// 大圖、排序都記在這個瀏覽器
function showView(grid) {
  $("view").setAttribute("aria-pressed", grid);
  $("list").classList.toggle("grid", grid);
  $("main").classList.toggle("wide", grid);
}
showView(localStorage.getItem("view") === "grid");
$("view").addEventListener("click", () => {
  const grid = $("view").getAttribute("aria-pressed") !== "true";
  localStorage.setItem("view", grid ? "grid" : "list");
  showView(grid);
});

// 排序記在這個瀏覽器；只看愛心不記，下次打開看到的是全部（跟 App 一樣）
$("sort").value = localStorage.getItem("sort") ?? "newest";
if (!$("sort").value) $("sort").value = "newest";
$("sort").addEventListener("change", () => {
  localStorage.setItem("sort", $("sort").value);
  render();
});
$("favorites").addEventListener("click", () => {
  const on = $("favorites").getAttribute("aria-pressed") !== "true";
  $("favorites").setAttribute("aria-pressed", on);
  $("favorites").textContent = on ? "♥" : "♡";
  render();
});

// ---- 匯入 ----

$("import-button").addEventListener("click", () => $("import-file").click());
$("import-file").addEventListener("change", () => run(async () => {
  const file = $("import-file").files[0];
  $("import-file").value = ""; // 同一個檔案可以再選一次
  if (!file) return;
  toast("匯入中…");
  const result = await api("POST", "import", file);
  await load();
  toast([
    `加入 ${result.added} 筆`,
    result.duplicates && `${result.duplicates} 筆已經在清單裡`,
    result.broken && `${result.broken} 筆讀不出來`,
  ].filter(Boolean).join("，"));
}));

// ---- 最近刪除 ----

$("trash-button").addEventListener("click", () => run(async () => {
  await loadTrash();
  $("trash").showModal();
}));
$("trash-close").addEventListener("click", () => $("trash").close());

async function loadTrash() {
  const deleted = (await api("GET", "trash")).links;
  $("trash-empty").hidden = deleted.length > 0;
  $("trash-list").replaceChildren(...deleted.map((link) => {
    const name = link.title ?? link.url;
    const restore = element("button", { textContent: "救回來" });
    restore.setAttribute("aria-label", `救回來：${name}`);
    restore.addEventListener("click", () => run(async () => {
      await api("POST", `trash/restore?url=${encodeURIComponent(link.url)}`);
      await Promise.all([load(), loadTrash()]);
    }));
    return element("li", {},
      element("div", { className: "text grow" },
        element("div", { className: "title", textContent: name }),
        element("div", { className: "muted", textContent: `${domain(link.url)}・${new Date(link.updated_at).toLocaleString("zh-TW")} 刪除` })),
      restore);
  }));
}

// ---- 登入紀錄 ----

const AUTH_KINDS = { login: "登入成功", wrong: "token 錯誤", blocked: "token 錯誤，這個 IP 先擋 10 分鐘" };
const AUTH_SOURCES = { web: "網頁", api: "手機或 API" };
const when = (ms) => new Date(ms).toLocaleString("zh-TW");

// User-Agent 整串沒人看得懂：認得的寫成「Chrome・Windows」，不認得的照原樣。順序有差：Edge、Chrome 的字串裡也有 Safari
function client(agent) {
  if (agent.startsWith("okhttp/")) return "ThumbLinks App";
  const browser = [["Firefox", /Firefox\//], ["Edge", /Edg\//], ["Chrome", /Chrom(e|ium)\//], ["Safari", /Safari\//]]
    .find(([, pattern]) => pattern.test(agent))?.[0];
  const system = [["Android", /Android/], ["iOS", /iPhone|iPad/], ["Windows", /Windows/], ["macOS", /Mac OS X/], ["Linux", /Linux/]]
    .find(([, pattern]) => pattern.test(agent))?.[0];
  return browser && system ? `${browser}・${system}` : agent || "沒有說是什麼程式";
}

$("auth-button").addEventListener("click", () => run(async () => {
  const { events, last_sync: sync } = await api("GET", "auth-log");
  $("auth-sync").textContent = sync ? `手機上次同步：${when(sync.at)}・${sync.ip}・${client(sync.agent)}` : "手機還沒有同步過";
  $("auth-empty").hidden = events.length > 0;
  $("auth-list").replaceChildren(...events.map((event) => element("li", {},
    element("div", { className: "text grow" },
      element("div", { className: event.kind === "login" ? "" : "error", textContent: AUTH_KINDS[event.kind] ?? event.kind }),
      element("div", { className: "muted", textContent: `${when(event.at)}・${AUTH_SOURCES[event.source] ?? event.source}・${event.ip}` }),
      element("div", { className: "muted agent", textContent: client(event.agent), title: event.agent })))));
  $("auth").showModal();
}));
$("auth-close").addEventListener("click", () => $("auth").close());

// ---- 新增、編輯（同一個對話框） ----

let editing = null; // { link, isNew, upload }；upload 是選好、還沒傳的圖 { blob, src }

$("add-form").addEventListener("submit", (event) => {
  event.preventDefault();
  run(async () => {
    $("add-button").disabled = true;
    $("add-button").textContent = "抓縮圖…";
    try {
      const found = await api("POST", "preview", { text: $("add-input").value });
      if (found.existing) {
        toast("已經在清單裡了");
        $("search").value = found.url;
        await load();
      } else {
        openEditor(found, true);
      }
    } finally {
      $("add-button").disabled = false;
      $("add-button").textContent = "新增";
    }
  });
});

const PROBLEMS = {
  no_image: "這個網頁沒有提供縮圖，請在下面貼圖片網址",
  unreachable: "連不上這個網頁，請在下面貼圖片網址",
};

function openEditor(link, isNew = false) {
  dropUpload();
  editing = { link, isNew, upload: null };
  $("editor-title").textContent = isNew ? "加入清單" : "編輯";
  $("editor-save").textContent = isNew ? "加入" : "儲存";
  $("editor-url").textContent = link.url;
  $("editor-name").value = link.title ?? "";
  $("editor-thumb").value = link.thumbnail_url ?? "";
  $("editor-thumb").placeholder = link.thumbnail_file ? "手機上傳的圖，貼網址可以換掉" : "https://…";
  $("editor-error").textContent = "";
  showPreview();
  $("editor").showModal();
  $("editor-name").focus();
}

// 沒有縮圖、圖載不出來就不能存（跟 App 一樣）
function showPreview() {
  const { link, upload } = editing;
  const typed = $("editor-thumb").value.trim();
  const source = typed || upload?.src || (link.thumbnail_file ? thumbnail(link) : "");
  const image = $("editor-image");
  $("editor-save").disabled = true;
  image.hidden = true;
  if (!source) {
    image.removeAttribute("src");
    $("editor-problem").textContent = PROBLEMS[link.problem] ?? "沒有縮圖，請貼圖片網址";
  } else if (typed && !/^https?:\/\//i.test(typed)) {
    image.removeAttribute("src");
    $("editor-problem").textContent = "圖片網址要是 http:// 或 https:// 開頭";
  } else {
    $("editor-problem").textContent = "載入縮圖…";
    image.src = source;
  }
}

$("editor-image").addEventListener("load", () => {
  $("editor-image").hidden = false;
  $("editor-problem").textContent = "";
  $("editor-save").disabled = false;
});
$("editor-image").addEventListener("error", () => {
  if ($("editor-image").hasAttribute("src")) $("editor-problem").textContent = "這張圖載不出來，換一個圖片網址";
});
$("editor-thumb").addEventListener("input", () => {
  dropUpload(); // 改貼網址，就不用剛才選的圖了
  showPreview();
});
$("editor-cancel").addEventListener("click", () => $("editor").close());
$("editor").addEventListener("close", dropUpload);

// 上傳的圖先在瀏覽器整理好（跟 App 的 ThumbPrep 一樣：轉正、長邊 1024 以內、白底、JPEG），按「儲存」才傳
$("editor-upload").addEventListener("click", () => $("editor-file").click());
$("editor-file").addEventListener("change", async () => {
  const file = $("editor-file").files[0];
  $("editor-file").value = "";
  if (!file) return;
  const target = editing;
  try {
    const blob = await shrink(file);
    if (editing !== target || !$("editor").open) return;
    dropUpload();
    const src = await dataUrl(blob);
    editing.upload = { blob, src };
    $("editor-thumb").value = "";
    $("editor-error").textContent = "";
    showPreview();
  } catch {
    $("editor-error").textContent = "這張圖打不開，換一張試試（瀏覽器多半不支援 HEIC）";
  }
});

function dropUpload() {
  if (editing) editing.upload = null;
}

async function shrink(file) {
  const bitmap = await createImageBitmap(file);
  const scale = Math.min(1, 1024 / Math.max(bitmap.width, bitmap.height));
  const canvas = element("canvas", {
    width: Math.max(1, Math.round(bitmap.width * scale)),
    height: Math.max(1, Math.round(bitmap.height * scale)),
  });
  const context = canvas.getContext("2d");
  context.fillStyle = "#fff";
  context.fillRect(0, 0, canvas.width, canvas.height);
  context.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
  bitmap.close();
  return new Promise((resolve, reject) => {
    canvas.toBlob((blob) => (blob ? resolve(blob) : reject(new Error("toBlob"))), "image/jpeg", 0.85);
  });
}

function dataUrl(blob) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = reject;
    reader.readAsDataURL(blob);
  });
}

$("editor-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if ($("editor-save").disabled) return;
  const { link, isNew, upload } = editing;
  const title = $("editor-name").value;
  const thumb = $("editor-thumb").value.trim();
  $("editor-save").disabled = true;
  try {
    // 先傳圖、再存清單：清單上不會出現還沒有圖的一筆
    const picture = upload ? { thumbnail_file: (await api("POST", "thumbs", upload.blob)).name } : { thumbnail_url: thumb };
    if (isNew) {
      await api("POST", "links", { url: link.url, title, ...picture });
      $("add-input").value = "";
      $("search").value = "";
    } else {
      // 只送改過的，不蓋掉手機剛同步上來的其他修改
      const changes = {};
      if (title !== (link.title ?? "")) changes.title = title;
      if (upload || (thumb && thumb !== link.thumbnail_url)) Object.assign(changes, picture);
      if (Object.keys(changes).length) await api("PATCH", one(link), changes);
    }
    $("editor").close();
    await load();
    toast(isNew ? "已加入" : "已儲存");
  } catch (error) {
    $("editor-error").textContent = error.message;
    $("editor-save").disabled = false;
  }
});

// ---- 其他 ----

let toastTimer;
function toast(text) {
  $("toast").textContent = text;
  $("toast").hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { $("toast").hidden = true; }, 3000);
}

async function run(action) {
  try {
    await action();
  } catch (error) {
    if (error.status === 404) await load().catch(() => {});
    if (!$("main").hidden) toast(error.message);
  }
}

// 切回這個分頁時重新讀：手機可能剛同步過
document.addEventListener("visibilitychange", () => {
  if (!document.hidden && !$("main").hidden && !document.querySelector("dialog[open]")) run(load);
});

load().catch((error) => {
  if ($("login").hidden) {
    $("main").hidden = false;
    toast(error.message);
  }
});
