"""磁力搜索一键转存网盘：FastAPI 入口。

接口：
  GET  /                    中文 Web 界面
  GET  /api/health          健康检查
  GET  /api/login/status    迅雷登录状态
  GET  /api/login/qr        登录二维码截图（PNG）
  POST /api/login/refresh   刷新登录二维码
  POST /api/search          搜索番号/关键词，返回结果列表供人工挑
  POST /api/transfer        一键转存 {input, folder_path, cleanup, cleanup_mb}
  GET  /api/history         最近转存记录（本地数据库）
"""

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel

from . import config, db
from .resolver import (
    ResolverError,
    magnet_display_name,
    resolve_to_magnet,
    search_magnets,
)
from .xunlei import XunleiError, client


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db()
    yield
    await client.close()


app = FastAPI(title="磁力搜索一键转存网盘", lifespan=lifespan)

# 界面版本号：每次发新版手动 +1，页面标题旁和 /api/health 都会显示，
# 用来确认飞牛上跑的是不是最新版。
# 1.0.0 首版（扫码登录）→ 1.1.0 扫码角标点击修复 → 1.2.0 文件夹点选
# → 1.3.0 文件夹列表改走网盘文件接口（根目录/子目录都能列全）
# → 1.3.1 修复接口请求头带 HTTP/2 伪造头导致 fetch 报 Invalid name
# → 1.3.2 数据目录可迁到数据盘（/vol2/1000），不占系统盘
# → 1.4.0 按实拍页面改「添加」按钮开离线任务弹窗（旧「云添加」已不存在）
# → 1.4.1 标题改为「磁力搜索一键转存网盘」
# → 1.5.0 手动选择文件：先解析种子文件列表，用户勾选后再提交
# → 1.6.0 改为搜索优先：先列搜索结果人工挑一条，再解析其文件列表
# → 1.6.1 「搜索」按钮移到输入框旁边同行显示
# → 1.6.2 修复勾选误伤主列表：文件扫描/勾选只在弹窗内进行
# → 1.7.0 转存后自动清理：进新建的种子文件夹删小于阈值 MB 的文件
# → 1.8.0 移除手动勾选两步流程（网页版弹窗根本不给文件列表，勾选
#         逻辑无用武之地且曾误伤主列表）：搜索挑一条 → 直接转存
# → 1.9.0 搜索结果加勾选：可多选结果后点「转存所选」逐条批量转存
#         （顺带修复 1.8.0 误删的 showResults 函数）
# → 1.9.1 任务日志改成固定高度小框，内容多了上下滚动
APP_VERSION = "1.9.1"


@app.get("/api/health")
async def health() -> dict:
    return {"ok": True, "version": APP_VERSION}


@app.get("/api/login/status")
async def login_status() -> dict:
    try:
        return await client.login_status()
    except Exception as exc:  # 浏览器启动失败等
        return {"logged_in": False, "detail": f"检查失败：{exc}", "url": ""}


@app.get("/api/login/qr")
async def login_qr() -> Response:
    try:
        png = await client.login_qr_png()
    except Exception as exc:  # 浏览器启动失败、页面打不开等，返回明确错误
        return JSONResponse(
            status_code=502,
            content={"ok": False, "message": f"二维码获取失败：{exc}"},
        )
    return Response(
        content=png,
        media_type="image/png",
        headers={"Cache-Control": "no-store"},
    )


@app.post("/api/login/refresh")
async def login_refresh() -> dict:
    return await client.login_refresh()


@app.get("/api/folders")
async def folders(path: str = "") -> dict:
    """列出网盘某路径下的文件夹，path 用 / 分隔（如 /电影/2024）。"""
    segments = [s for s in path.split("/") if s.strip()]
    try:
        return await client.list_folders(segments)
    except XunleiError as exc:
        return {"ok": False, "stage": exc.step or "folders",
                "message": str(exc), "path": segments, "folders": []}
    except Exception as exc:
        return {"ok": False, "stage": "folders",
                "message": f"读取文件夹失败：{exc}", "path": segments,
                "folders": []}


class TransferIn(BaseModel):
    input: str
    folder: str | None = None
    folder_path: list[str] | None = None
    title: str | None = None  # 搜索结果的标题，磁力无 dn 时用作显示名
    cleanup: bool = True  # 转存后自动清理种子里的小文件
    cleanup_mb: int = 50  # 小于多少 MB 的文件会被清理


async def _run_cleanup(
    segments: list[str], name: str, enabled: bool, mb: int,
) -> str:
    """转存成功后跑自动清理，返回一句附加说明（失败不影响转存结果）。"""
    if not enabled or mb <= 0 or not name:
        return ""
    try:
        res = await client.cleanup_small_files(
            segments, name, int(mb) * 1024 * 1024)
    except XunleiError as exc:
        return f"；自动清理失败：{exc}"
    except Exception as exc:
        return f"；自动清理出错：{exc}"
    deleted = res.get("deleted") or []
    if deleted:
        return (f"；已自动清理 {len(deleted)} 个小文件："
                + "、".join(deleted))
    return f"；清理：{res.get('note') or '无'}"


class SearchIn(BaseModel):
    query: str


@app.post("/api/search")
async def search(body: SearchIn) -> dict:
    """搜索番号/关键词，返回结果列表供用户手动选择（不自动挑）。"""
    try:
        results = await search_magnets(body.query)
    except ResolverError as exc:
        return {"ok": False, "message": str(exc), "results": []}
    return {"ok": True, "results": results}


@app.post("/api/transfer")
async def transfer(body: TransferIn) -> dict:
    segments = list(body.folder_path) if body.folder_path else None
    if segments is None:
        single = (body.folder or config.TARGET_FOLDER or "").strip()
        segments = [single] if single else []
    folder = "/".join(segments)

    # 第一步：把输入解析成磁力链接
    try:
        magnet = await resolve_to_magnet(body.input)
    except ResolverError as exc:
        db.record_transfer(body.input, "", "", folder, False, "resolve", str(exc))
        return {"ok": False, "stage": "resolve", "message": str(exc)}

    name = magnet_display_name(magnet)

    # 第二步：在迅雷网盘里提交离线任务
    try:
        result = await client.add_offline_task(
            magnet, folder_path=segments)
    except XunleiError as exc:
        db.record_transfer(
            body.input, magnet, name, folder, False, exc.step or "xunlei", str(exc)
        )
        return {
            "ok": False,
            "stage": exc.step or "xunlei",
            "message": str(exc),
            "screenshot": exc.screenshot,
            "magnet": magnet,
        }
    note = await _run_cleanup(
        segments, name, body.cleanup, body.cleanup_mb)
    message = str(result.get("message") or "") + note
    db.record_transfer(
        body.input,
        magnet,
        name,
        folder,
        bool(result.get("ok")),
        "",
        message,
    )
    return {
        **result,
        "message": message,
        "magnet": magnet,
        "name": name,
    }


@app.get("/api/history")
async def history(limit: int = 20) -> dict:
    return {"items": db.list_transfers(limit)}


@app.get("/", response_class=HTMLResponse)
async def index() -> str:
    return HTML_PAGE.replace("__APP_VERSION__", APP_VERSION)


HTML_PAGE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>磁力搜索一键转存网盘</title>
<style>
  * { box-sizing: border-box; }
  body { margin: 0; font-family: -apple-system, "Segoe UI", "Microsoft YaHei", sans-serif;
         background: #f4f6f8; color: #222; }
  .wrap { max-width: 760px; margin: 0 auto; padding: 24px 16px 48px; }
  h1 { font-size: 24px; margin: 8px 0 4px; }
  .ver { font-size: 13px; color: #fff; background: #2f7cf6; border-radius: 6px;
    padding: 2px 8px; vertical-align: middle; margin-left: 6px; }
  .sub { color: #666; font-size: 14px; margin-bottom: 20px; }
  .card { background: #fff; border: 1px solid #e3e7eb; border-radius: 10px;
          padding: 18px; margin-bottom: 16px; }
  .card h2 { font-size: 16px; margin: 0 0 12px; }
  label { display: block; font-size: 14px; color: #444; margin: 10px 0 6px; }
  input[type="text"] { width: 100%; padding: 10px 12px; font-size: 15px;
    border: 1px solid #c9d1d9; border-radius: 8px; outline: none; }
  input[type="text"]:focus { border-color: #2f7cf6; }
  button { background: #2f7cf6; color: #fff; border: 0; border-radius: 8px;
    padding: 10px 22px; font-size: 15px; cursor: pointer; }
  button:disabled { background: #9db9dd; cursor: wait; }
  button.ghost { background: #eef2f7; color: #2f4b7a; }
  .dot { display: inline-block; width: 10px; height: 10px; border-radius: 50%;
    background: #c0392b; vertical-align: middle; margin-right: 6px; }
  .dot.on { background: #27ae60; }
  #qrBox { display: none; margin-top: 12px; text-align: center; }
  #qrBox img { max-width: 320px; width: 100%; border: 1px solid #e3e7eb;
    border-radius: 8px; background: #fff; }
  #log { background: #0d1117; color: #c9d1d9; border-radius: 8px; padding: 12px;
    font-family: ui-monospace, Consolas, monospace; font-size: 13px; line-height: 1.7;
    height: 150px; overflow-y: auto; white-space: pre-wrap; word-break: break-all; }
  .hint { color: #888; font-size: 13px; margin-top: 8px; }
  #crumbs { font-size: 14px; margin: 6px 0; }
  #crumbs a { color: #2f7cf6; cursor: pointer; }
  #folderList { border: 1px solid #e3e7eb; border-radius: 8px;
    max-height: 220px; overflow: auto; }
  .frow { padding: 9px 12px; font-size: 15px; cursor: pointer;
    border-bottom: 1px solid #f0f2f4; }
  .frow:last-child { border-bottom: 0; }
  .frow:hover { background: #f2f7ff; }
  .frow .go { float: right; color: #2f7cf6; font-size: 13px; }
</style>
</head>
<body>
<div class="wrap">
  <h1>磁力搜索一键转存网盘<span class="ver">v__APP_VERSION__</span></h1>
  <div class="sub">输入番号 / 关键词或直接粘贴磁力链接，一键转存到迅雷网盘。</div>

  <div class="card">
    <h2>迅雷账号</h2>
    <div><span class="dot" id="loginDot"></span><span id="loginText">正在检查登录状态…</span></div>
    <div style="margin-top:12px">
      <button class="ghost" id="btnLogin">登录迅雷（扫码）</button>
      <button class="ghost" id="btnStatus">刷新状态</button>
    </div>
    <div id="qrBox">
      <p class="hint">用迅雷 App 扫一扫下面的二维码登录（首次出图较慢，约 40 秒自动刷新一次）</p>
      <p class="hint" id="qrMsg" style="color:#c0392b"></p>
      <img id="qrImg" alt="登录二维码">
      <div style="margin-top:10px">
        <button class="ghost" id="btnQrRefresh">刷新二维码</button>
      </div>
    </div>
  </div>

  <div class="card">
    <h2>一键转存</h2>
    <label for="inp">搜索番号 / 关键词（也可直接粘贴磁力链接）</label>
    <div style="display:flex;gap:10px;align-items:stretch">
      <input type="text" id="inp" style="flex:1" placeholder="例如：ABC-123，或 magnet:?xt=urn:btih:…">
      <button id="btnGo" type="button">搜索</button>
    </div>
    <div id="searchBox" style="display:none;margin-top:12px">
      <label>搜索结果（勾选要转存的，可多选）：</label>
      <div id="resultList" style="border:1px solid #e3e7eb;border-radius:8px;max-height:320px;overflow:auto"></div>
      <div style="margin-top:10px">
        <button class="ghost" id="btnSelAllRes" type="button">全选</button>
        <button class="ghost" id="btnSelNoneRes" type="button">全不选</button>
        <button id="btnBatch" type="button">转存所选</button>
        <span class="hint" id="resInfo"></span>
      </div>
    </div>
    <label>目标文件夹（点文件夹进入，转存就存到当前打开的这一层）</label>
    <div id="crumbs"></div>
    <div id="folderList"><div class="hint" style="padding:10px 12px">登录后点「加载文件夹」读取网盘目录</div></div>
    <div style="margin-top:10px">
      <button class="ghost" id="btnFolders" type="button">加载文件夹</button>
      <span class="hint" id="folderTarget"></span>
    </div>
    <div style="margin-top:12px;font-size:14px">
      <label style="display:inline;margin:0">
        <input type="checkbox" id="ckCleanup" checked>
        转存后自动清理小文件：删掉种子文件夹里小于
      </label>
      <input type="number" id="inpCleanupMb" value="50" min="1" max="10240"
        style="width:70px;padding:4px 6px;border:1px solid #c9d1d9;border-radius:6px">
      MB 的文件（只清这次新建的种子文件夹，不动其他文件）
    </div>
    </div>
  </div>

  <div class="card">
    <h2>任务日志</h2>
    <div id="log">（暂无任务）</div>
  </div>

  <div class="card">
    <h2>转存记录</h2>
    <div id="history" class="hint">加载中…</div>
    <div style="margin-top:10px">
      <button class="ghost" id="btnHistory">刷新记录</button>
    </div>
    <p class="hint">记录保存在本地数据库 data/db/transfers.db，容器重建也不会丢。</p>
  </div>
</div>

<script>
const $ = (id) => document.getElementById(id);
let qrTimer = null, statusTimer = null;

function log(msg) {
  const el = $("log");
  const line = "[" + new Date().toLocaleTimeString() + "] " + msg;
  el.textContent = (el.textContent === "（暂无任务）") ? line : el.textContent + "\\n" + line;
  el.scrollTop = el.scrollHeight;
}

async function checkStatus() {
  try {
    const r = await fetch("/api/login/status");
    const j = await r.json();
    $("loginDot").className = "dot" + (j.logged_in ? " on" : "");
    $("loginText").textContent = j.logged_in ? "已登录迅雷网盘" : ("未登录：" + (j.detail || ""));
    if (j.logged_in) {
      stopQr();
      if (!foldersLoaded) loadFolders();
    }
    return j.logged_in;
  } catch (e) {
    $("loginText").textContent = "状态检查失败：" + e;
    return false;
  }
}

let qrObjectUrl = null;
let qrLoading = false;
async function loadQr() {
  if (qrLoading) return;  // 上一张还没回来就不重复请求（服务端是串行处理的）
  qrLoading = true;
  try {
    const r = await fetch("/api/login/qr?t=" + Date.now());
    if (!r.ok) {
      let msg = "HTTP " + r.status;
      try { const j = await r.json(); if (j.message) msg = j.message; } catch (e) {}
      $("qrMsg").textContent = msg + "（可把这行发给我排查）";
      return;
    }
    const blob = await r.blob();
    if (qrObjectUrl) URL.revokeObjectURL(qrObjectUrl);
    qrObjectUrl = URL.createObjectURL(blob);
    $("qrImg").src = qrObjectUrl;
    $("qrMsg").textContent = "";
  } catch (e) {
    $("qrMsg").textContent = "二维码请求失败：" + e;
  } finally {
    qrLoading = false;
  }
}

function startQr() {
  $("qrBox").style.display = "block";
  loadQr();
  stopQrTimers();
  qrTimer = setInterval(loadQr, 40000);
  statusTimer = setInterval(checkStatus, 5000);
}
function stopQrTimers() {
  if (qrTimer) clearInterval(qrTimer);
  if (statusTimer) clearInterval(statusTimer);
  qrTimer = statusTimer = null;
}
function stopQr() {
  stopQrTimers();
  $("qrBox").style.display = "none";
}

$("btnLogin").onclick = startQr;
$("btnStatus").onclick = checkStatus;
$("btnQrRefresh").onclick = async () => {
  await fetch("/api/login/refresh", { method: "POST" });
  loadQr();
};

let curPath = [];
let targetPath = [];
let foldersLoaded = false;

function pathText(p) { return p.length ? p.join(" / ") : "根目录"; }

function renderCrumbs() {
  const box = $("crumbs");
  let html = '<a data-i="-1">根目录</a>';
  curPath.forEach((seg, i) => {
    html += ' / <a data-i="' + i + '">' + esc(seg) + '</a>';
  });
  box.innerHTML = html;
  box.querySelectorAll("a").forEach((a) => {
    a.onclick = () => {
      const i = parseInt(a.getAttribute("data-i"), 10);
      curPath = (i < 0) ? [] : curPath.slice(0, i + 1);
      targetPath = curPath.slice();
      loadFolders();
    };
  });
  $("folderTarget").textContent = "将保存到：" + pathText(targetPath);
}

async function loadFolders() {
  renderCrumbs();
  const box = $("folderList");
  box.innerHTML = '<div class="hint" style="padding:10px 12px">正在读取文件夹…</div>';
  try {
    const r = await fetch("/api/folders?path=" + encodeURIComponent("/" + curPath.join("/")));
    const j = await r.json();
    if (!j.ok) {
      box.innerHTML = '<div class="hint" style="padding:10px 12px;color:#c0392b">' + esc(j.message || "读取失败") + '</div>';
      return;
    }
    foldersLoaded = true;
    if (!j.folders || !j.folders.length) {
      box.innerHTML = '<div class="hint" style="padding:10px 12px">（这里没有子文件夹，转存将保存到当前文件夹）</div>';
      return;
    }
    box.innerHTML = "";
    j.folders.forEach((f) => {
      const row = document.createElement("div");
      row.className = "frow";
      row.innerHTML = "📁 " + esc(f.name) + '<span class="go">进入 ›</span>';
      row.onclick = () => {
        curPath = curPath.concat([f.name]);
        targetPath = curPath.slice();
        loadFolders();
      };
      box.appendChild(row);
    });
  } catch (e) {
    box.innerHTML = '<div class="hint" style="padding:10px 12px;color:#c0392b">读取文件夹失败：' + esc(String(e)) + '</div>';
  }
}
$("btnFolders").onclick = loadFolders;

let lastResults = [];

function renderResInfo() {
  const n = document.querySelectorAll(".resck:checked").length;
  $("resInfo").textContent = n ? ("已勾选 " + n + " 条") : "";
}

function showResults(results) {
  lastResults = results;
  const box = $("resultList");
  box.innerHTML = "";
  results.forEach((it, i) => {
    const row = document.createElement("div");
    row.style.cssText = "display:flex;gap:8px;align-items:flex-start;padding:9px 12px;border-bottom:1px solid #f0f2f4;cursor:pointer;font-size:14px";
    const cb = document.createElement("input");
    cb.type = "checkbox"; cb.className = "resck"; cb.value = i;
    cb.style.cssText = "margin-top:2px";
    cb.onclick = (e) => { e.stopPropagation(); renderResInfo(); };
    const span = document.createElement("span");
    const meta = [it.size, it.date].filter(Boolean).join(" · ");
    span.innerHTML = "<div>" + esc(it.title) + "</div>" +
      (meta ? '<div class="hint">' + esc(meta) + "</div>" : "");
    row.onclick = () => { cb.checked = !cb.checked; renderResInfo(); };
    row.appendChild(cb); row.appendChild(span);
    box.appendChild(row);
  });
  $("searchBox").style.display = "block";
  renderResInfo();
}

$("btnSelAllRes").onclick = () => {
  document.querySelectorAll(".resck").forEach((b) => { b.checked = true; });
  renderResInfo();
};
$("btnSelNoneRes").onclick = () => {
  document.querySelectorAll(".resck").forEach((b) => { b.checked = false; });
  renderResInfo();
};

async function transferOne(input, title) {
  log("开始转存：" + (title || input) + "（目标文件夹：" + pathText(targetPath) + "）…");
  try {
    const r = await fetch("/api/transfer", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ input: input, title: title || "", folder_path: targetPath,
        cleanup: $("ckCleanup").checked,
        cleanup_mb: parseInt($("inpCleanupMb").value, 10) || 50 })
    });
    const j = await r.json();
    if (j.magnet) log("磁力链接：" + j.magnet);
    if (j.ok) {
      log("✔ 转存成功：" + (j.message || "") + "，保存到「" + (j.folder || "根目录") + "」");
      return true;
    }
    log("✘ 转存失败（阶段：" + (j.stage || "?") + "）：" + (j.message || "未知错误"));
    if (j.screenshot) log("调试截图：" + j.screenshot);
    return false;
  } catch (e) {
    log("✘ 请求失败：" + e);
    return false;
  } finally {
    loadHistory();
  }
}

async function startPrepare(input, title) {
  $("btnGo").disabled = true;
  try { await transferOne(input, title); }
  finally { $("btnGo").disabled = false; }
}

$("btnBatch").onclick = async () => {
  const picked = [...document.querySelectorAll(".resck:checked")]
    .map((b) => lastResults[parseInt(b.value, 10)]).filter(Boolean);
  if (!picked.length) { log("请先在搜索结果里勾选要转存的条目"); return; }
  $("btnBatch").disabled = true;
  $("btnGo").disabled = true;
  log("开始批量转存，共 " + picked.length + " 条（一条一条来，急不得）…");
  let okCount = 0;
  for (let i = 0; i < picked.length; i++) {
    log("—— 第 " + (i + 1) + " / " + picked.length + " 条 ——");
    if (await transferOne(picked[i].detail_url, picked[i].title)) okCount++;
  }
  log("批量转存完成：成功 " + okCount + " / " + picked.length + " 条");
  $("btnBatch").disabled = false;
  $("btnGo").disabled = false;
};

$("btnGo").onclick = async () => {
  const input = $("inp").value.trim();
  if (!input) { log("请先输入番号、关键词或磁力链接"); return; }
  if (input.toLowerCase().startsWith("magnet:?")) {
    startPrepare(input, "");
    return;
  }
  $("btnGo").disabled = true;
  $("searchBox").style.display = "none";
  log("正在搜索：" + input + " …");
  try {
    const r = await fetch("/api/search", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ query: input })
    });
    const j = await r.json();
    if (!j.ok) {
      log("✘ 搜索失败：" + (j.message || "未知错误"));
    } else {
      log("搜到 " + j.results.length + " 条结果，勾选要转存的，再点「转存所选」（会存到当前选定的目标文件夹）");
      showResults(j.results);
    }
  } catch (e) {
    log("✘ 搜索请求失败：" + e);
  } finally {
    $("btnGo").disabled = false;
  }
};

function esc(s) {
  return String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  }[c]));
}

async function loadHistory() {
  try {
    const r = await fetch("/api/history");
    const j = await r.json();
    const box = $("history");
    if (!j.items || !j.items.length) { box.textContent = "暂无记录"; return; }
    box.innerHTML = j.items.map((it) =>
      "<div>" + esc(it.created_at) + " " + (it.ok ? "✔" : "✘") + " " +
      esc(it.name || it.input) + " → 「" + esc(it.folder || "根目录") + "」" +
      (it.message ? "：" + esc(it.message) : "") + "</div>"
    ).join("");
  } catch (e) {
    $("history").textContent = "记录加载失败：" + e;
  }
}
$("btnHistory").onclick = loadHistory;

renderCrumbs();
checkStatus();
loadHistory();
</script>
</body>
</html>
"""
