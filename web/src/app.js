// Deephold web app (D-026, D-035). One page, two hosts: Vercel (cross-origin to the API) and the
// API itself at /upload. Each host fills the <meta name="deephold-..."> tags: the API URL ("" means
// this origin), and the OAuth client id and redirect URI of that host's public client (CIMD).
// Sign-in: OAuth authorization code + PKCE against AuthKit; the code is exchanged through the
// API's /upload/oauth/token. Upload: hash -> POST /v1/uploads -> PUT to the presigned B2 URL ->
// confirm. Files: GET /v1/files (catalog listing, paged). Server data is only set with textContent.
"use strict";

const meta = (name) => document.querySelector('meta[name="deephold-' + name + '"]').content;
const API = meta("api").replace(/\/+$/, "");
const CLIENT_ID = meta("client-id");
const REDIRECT_URI = meta("redirect-uri");

const TOKEN_KEY = "deephold.token";
const PKCE_KEY = "deephold.pkce";

const $ = (id) => document.getElementById(id);

function show(id, visible) {
  $(id).hidden = !visible;
}

function message(text, kind) {
  const el = $("message");
  el.textContent = text || "";
  el.className = kind || "";
}

function randomString(bytes) {
  const data = crypto.getRandomValues(new Uint8Array(bytes));
  return base64url(data);
}

function base64url(bytes) {
  let binary = "";
  for (const b of bytes) binary += String.fromCharCode(b);
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

async function sha256Hex(buffer) {
  const digest = await crypto.subtle.digest("SHA-256", buffer);
  return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, "0")).join("");
}

function storedToken() {
  try {
    const raw = sessionStorage.getItem(TOKEN_KEY);
    if (!raw) return null;
    const token = JSON.parse(raw);
    if (token.expiresAt && Date.now() > token.expiresAt - 30000) {
      sessionStorage.removeItem(TOKEN_KEY);
      return null;
    }
    return token.value;
  } catch (_) {
    return null;
  }
}

function storeToken(value, expiresIn) {
  const expiresAt = expiresIn ? Date.now() + expiresIn * 1000 : null;
  sessionStorage.setItem(TOKEN_KEY, JSON.stringify({ value, expiresAt }));
}

function subjectOf(token) {
  try {
    const payload = token.split(".")[1].replace(/-/g, "+").replace(/_/g, "/");
    return JSON.parse(atob(payload)).sub || "";
  } catch (_) {
    return "";
  }
}

async function getJSON(url, options) {
  const response = await fetchWithRetry(API + url, options);
  let body = null;
  try {
    body = await response.json();
  } catch (_) {
    body = null;
  }
  return { response, body };
}

// A free Render service sleeps when idle; the first request after that can fail outright or get
// a 502/503 while it wakes (about a minute). Retry only requests that are safe to repeat.
async function fetchWithRetry(url, options) {
  const method = ((options && options.method) || "GET").toUpperCase();
  const attempts = method === "GET" ? 6 : 1;
  for (let i = 1; ; i++) {
    try {
      const response = await fetch(url, options);
      if (i < attempts && (response.status === 502 || response.status === 503)) {
        throw new Error("HTTP " + response.status);
      }
      return response;
    } catch (err) {
      if (i >= attempts) throw err;
      message("The server is waking up… (" + i + ")");
      await new Promise((resolve) => setTimeout(resolve, 5000 * i));
    }
  }
}

// --- sign-in ----------------------------------------------------------------------------------

async function startSignIn() {
  message("Opening sign-in…");
  const { response, body } = await getJSON("/upload/config.json");
  if (!response.ok || !body) {
    message("Sign-in is unavailable right now. Try again shortly.", "err");
    return;
  }
  const verifier = randomString(48);
  const state = randomString(24);
  const challenge = base64url(
    new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier)))
  );
  sessionStorage.setItem(PKCE_KEY, JSON.stringify({ verifier, state }));
  const url = new URL(body.authorization_endpoint);
  url.search = new URLSearchParams({
    response_type: "code",
    client_id: CLIENT_ID,
    redirect_uri: REDIRECT_URI,
    code_challenge: challenge,
    code_challenge_method: "S256",
    state,
    resource: body.resource,
    scope: "openid",
  }).toString();
  window.location.assign(url.toString());
}

async function finishSignIn(params) {
  const saved = JSON.parse(sessionStorage.getItem(PKCE_KEY) || "null");
  sessionStorage.removeItem(PKCE_KEY);
  history.replaceState(null, "", new URL(REDIRECT_URI).pathname);
  if (params.get("error")) {
    message("Sign-in was cancelled or refused (" + params.get("error") + ").", "err");
    return;
  }
  if (!saved || params.get("state") !== saved.state) {
    message("Sign-in could not be verified. Please sign in again.", "err");
    return;
  }
  message("Finishing sign-in…");
  const { response, body } = await getJSON("/upload/oauth/token", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      code: params.get("code"),
      code_verifier: saved.verifier,
      redirect_uri: REDIRECT_URI,
    }),
  });
  if (!response.ok || !body || !body.access_token) {
    message("Sign-in failed (" + ((body && body.error) || response.status) + ").", "err");
    return;
  }
  storeToken(body.access_token, body.expires_in);
  message("");
}

function signOut(text) {
  sessionStorage.removeItem(TOKEN_KEY);
  render();
  message(text || "Signed out.", text ? "err" : "");
}

// --- upload -----------------------------------------------------------------------------------

function joinPath(folder, name) {
  let dir = folder.trim();
  if (!dir.startsWith("/")) dir = "/" + dir;
  dir = dir.replace(/\/+$/, "");
  return dir + "/" + name;
}

function addRow(file, path) {
  const row = document.createElement("tr");
  for (const text of [file.name, path, "Waiting…"]) {
    const cell = document.createElement("td");
    cell.textContent = text;
    row.appendChild(cell);
  }
  $("results").querySelector("tbody").appendChild(row);
  show("results", true);
  return (text, kind) => {
    row.cells[2].textContent = text;
    row.cells[2].className = kind || "";
  };
}

async function uploadOne(file, path, token, setStatus) {
  const auth = { Authorization: "Bearer " + token };
  setStatus("Hashing…");
  const buffer = await file.arrayBuffer();
  const sha256 = await sha256Hex(buffer);

  setStatus("Starting…");
  const begun = await getJSON("/v1/uploads", {
    method: "POST",
    headers: { ...auth, "Content-Type": "application/json" },
    body: JSON.stringify({
      path,
      size_bytes: file.size,
      sha256,
      mime_type: file.type || null,
    }),
  });
  if (begun.response.status === 401) throw new Error("signed out — sign in again");
  if (begun.response.status === 403) throw new Error("your account can view files but not upload");
  if (!begun.response.ok) throw new Error(errorText(begun));
  const result = begun.body;
  if (result.outcome === "unchanged") return "Unchanged (same file already at this path)";
  if (result.outcome === "duplicate") return "Stored (same bytes already uploaded) · v" + result.version;

  setStatus("Uploading…");
  const put = await putToStorage(result.upload, buffer, setStatus);
  if (!put.ok) throw new Error("storage refused the upload (HTTP " + put.status + ")");

  setStatus("Confirming…");
  const confirmed = await getJSON(
    "/v1/uploads/" + encodeURIComponent(result.doc_id) + "/" + result.version + "/confirm",
    { method: "POST", headers: auth }
  );
  if (!confirmed.response.ok) throw new Error(errorText(confirmed));
  return "Uploaded · v" + result.version + " · " + confirmed.body.status;
}

// PUT to the presigned URL, up to 3 attempts on a stall, a dropped connection or a B2 500/503
// (Backblaze asks clients to retry those). Safe to repeat: the URL names one fixed key.
async function putToStorage(upload, buffer, setStatus) {
  const attempts = 3;
  for (let attempt = 1; ; attempt++) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 60000);
    try {
      const response = await fetch(upload.url, {
        method: "PUT",
        headers: upload.headers,
        body: buffer,
        signal: controller.signal,
      });
      if ((response.status !== 500 && response.status !== 503) || attempt >= attempts) {
        return response;
      }
    } catch (err) {
      if (attempt >= attempts) throw new Error("storage did not respond; try again");
    } finally {
      clearTimeout(timer);
    }
    setStatus("Uploading… (retrying)");
    await new Promise((resolve) => setTimeout(resolve, 1000 * attempt));
  }
}

function errorText(result) {
  const body = result.body;
  if (body && typeof body.error === "string") return body.error;
  if (body && Array.isArray(body.detail) && body.detail[0]) return body.detail[0].msg;
  return "HTTP " + result.response.status;
}

async function onSubmit(event) {
  event.preventDefault();
  const token = storedToken();
  if (!token) {
    render();
    return;
  }
  const files = Array.from($("files").files);
  if (!files.length) return;
  $("upload").disabled = true;
  message("");
  let failures = 0;
  for (const file of files) {
    const path = joinPath($("folder").value, file.name);
    const setStatus = addRow(file, path);
    try {
      setStatus(await uploadOne(file, path, token, setStatus), "ok");
    } catch (err) {
      failures += 1;
      setStatus(err.message || String(err), "err");
    }
  }
  $("upload").disabled = false;
  $("files").value = "";
  message(
    failures ? failures + " of " + files.length + " failed." : "Done.",
    failures ? "err" : "ok"
  );
  loadFiles(false);
}

// --- stored files -----------------------------------------------------------------------------

const list = { cursor: null, loading: false, seq: 0 };

function formatSize(bytes) {
  if (bytes < 1024) return bytes + " B";
  const units = ["KB", "MB", "GB"];
  let value = bytes / 1024;
  let i = 0;
  while (value >= 1024 && i < units.length - 1) {
    value /= 1024;
    i++;
  }
  return value.toFixed(value < 10 ? 1 : 0) + " " + units[i];
}

function formatDate(iso) {
  const date = new Date(iso);
  return isNaN(date) ? "" : date.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

const STATUS_CLASS = { failed: "err", pending_upload: "muted" };

function fileRow(card) {
  const row = document.createElement("tr");
  const path = document.createElement("td");
  path.textContent = card.path;
  path.title = card.doc_id + " · " + card.type;
  if (card.deleted) {
    const tag = document.createElement("span");
    tag.className = "tag";
    tag.textContent = "deleted";
    path.append(" ", tag);
    row.className = "deleted";
  }
  const cell = (text, className) => {
    const td = document.createElement("td");
    td.textContent = text;
    if (className) td.className = className;
    return td;
  };
  row.append(
    path,
    cell("v" + card.version),
    cell(String(card.status).replace(/_/g, " "), STATUS_CLASS[card.status]),
    cell(formatSize(card.size_bytes)),
    cell(formatDate(card.updated_at))
  );
  return row;
}

async function loadFiles(append) {
  const token = storedToken();
  if (!token) return render();
  const seq = ++list.seq; // a newer request wins over a slower older one
  if (!append) list.cursor = null;
  list.loading = true;
  $("more").disabled = true;
  const params = new URLSearchParams({ page_size: "50" });
  const q = $("search").value.trim();
  if (q) params.set("q", q);
  else {
    params.set("sort", $("sort").value);
    if ($("deleted").checked) params.set("include_deleted", "true");
  }
  if (append && list.cursor) params.set("cursor", list.cursor);
  try {
    const { response, body } = await getJSON("/v1/files?" + params, {
      headers: { Authorization: "Bearer " + token },
    });
    if (seq !== list.seq) return;
    if (response.status === 401) return signOut("Your sign-in expired. Please sign in again.");
    if (response.status === 403) {
      message("Your account is not allowed to view files.", "err");
      return;
    }
    if (!response.ok || !body) {
      message("Could not load files (" + errorText({ response, body }) + ").", "err");
      return;
    }
    const tbody = $("files-table").querySelector("tbody");
    if (!append) tbody.replaceChildren();
    for (const card of body.items) tbody.append(fileRow(card));
    list.cursor = body.next_cursor;
    show("more", Boolean(list.cursor));
    show("list-empty", !tbody.children.length);
    if ($("message").textContent.startsWith("The server is waking")) message("");
  } catch (err) {
    if (seq === list.seq) message("Could not load files: " + (err.message || err), "err");
  } finally {
    if (seq === list.seq) {
      list.loading = false;
      $("more").disabled = false;
    }
  }
}

let searchTimer = null;
function onFilterChange() {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => loadFiles(false), 300);
  const searching = Boolean($("search").value.trim());
  $("sort").disabled = searching;
  $("deleted").disabled = searching;
}

// --- start ------------------------------------------------------------------------------------

function render() {
  const token = storedToken();
  show("signed-in", Boolean(token));
  show("signed-out", !token);
  show("sign-out", Boolean(token));
  $("who").textContent = token ? "Signed in as " + subjectOf(token) : "";
}

document.addEventListener("DOMContentLoaded", async () => {
  $("sign-in").addEventListener("click", () => startSignIn().catch((e) => message(String(e), "err")));
  $("sign-out").addEventListener("click", () => signOut());
  $("upload-form").addEventListener("submit", onSubmit);
  $("list-form").addEventListener("submit", (e) => {
    e.preventDefault();
    loadFiles(false);
  });
  $("search").addEventListener("input", onFilterChange);
  $("sort").addEventListener("change", onFilterChange);
  $("deleted").addEventListener("change", onFilterChange);
  $("refresh").addEventListener("click", () => loadFiles(false));
  $("more").addEventListener("click", () => loadFiles(true));
  const params = new URLSearchParams(window.location.search);
  if (params.has("code") || params.has("error")) {
    try {
      await finishSignIn(params);
    } catch (err) {
      message("Sign-in failed: " + (err.message || err), "err");
    }
  }
  render();
  if (storedToken()) loadFiles(false);
});
