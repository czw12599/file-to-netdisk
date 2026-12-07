"""文件一键转成网盘：FastAPI 入口。

接口：
  GET  /                    中文 Web 界面
  GET  /api/health          健康检查
  GET  /api/login/status    迅雷登录状态
  POST /api/login           用已保存的账号密码登录迅雷
  POST /api/login/credentials 在网页保存迅雷账号密码（本机存储）
  POST /api/login/creditkey 保存短信验证的 creditkey
  POST /api/login/reset-verify 重置验证状态（清旧 creditkey、用户名切回裸号）
  POST /api/transfer        一键转存 {input, folder}
  GET  /api/history         最近转存记录（本地数据库）
"""

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from . import config, db
from .resolver import ResolverError, magnet_display_name, resolve_to_magnet
from .xunlei import XunleiError, client


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db()
    yield
    await client.close()


app = FastAPI(title="文件一键转成网盘", lifespan=lifespan)


@app.get("/api/health")
async def health() -> dict:
    return {"ok": True}


@app.get("/api/login/status")
async def login_status() -> dict:
    try:
        return await client.login_status()
    except Exception as exc:  # 网络失败等
        return {"logged_in": False, "detail": f"检查失败：{exc}"}


@app.post("/api/login")
async def login() -> dict:
    try:
        return await client.login()
    except Exception as exc:
        return {"logged_in": False, "detail": f"登录失败：{exc}"}


class CredentialsIn(BaseModel):
    username: str
    password: str


@app.post("/api/login/credentials")
async def login_credentials(body: CredentialsIn) -> dict:
    """在网页保存迅雷账号密码：只存本机 data/db，优先于 .env。"""
    try:
        result = await client.set_credentials(body.username, body.password)
    except Exception as exc:
        return {"ok": False, "message": f"保存失败：{exc}"}
    if result.get("ok"):
        result["message"] = "已保存，点「登录 / 重新登录」试登录"
    return result


class CreditKeyIn(BaseModel):
    credit_key: str


@app.post("/api/login/reset-verify")
async def login_reset_verify() -> dict:
    """重置验证状态：清掉旧 creditkey/登录态，用户名切回裸号。"""
    try:
        return await client.reset_verify_state()
    except Exception as exc:
        return {"ok": False, "message": f"重置失败：{exc}"}


@app.post("/api/login/creditkey")
async def login_creditkey(body: CreditKeyIn) -> dict:
    """保存短信验证后拿到的 creditkey，并自动把用户名切换为 +86 形式。"""
    if not body.credit_key.strip():
        return {"ok": False, "message": "creditkey 为空"}
    try:
        result = await client.set_credit_key(body.credit_key)
    except Exception as exc:
        return {"ok": False, "message": f"保存失败：{exc}"}
    return {**result, "message": "已保存，请再点一次「登录 / 重新登录」"}


class TransferIn(BaseModel):
    input: str
    folder: str | None = None


@app.post("/api/transfer")
async def transfer(body: TransferIn) -> dict:
    folder = (body.folder or config.TARGET_FOLDER or "").strip()

    # 第一步：把输入解析成磁力链接
    try:
        magnet = await resolve_to_magnet(body.input)
    except ResolverError as exc:
        db.record_transfer(body.input, "", "", folder, False, "resolve", str(exc))
        return {"ok": False, "stage": "resolve", "message": str(exc)}

    name = magnet_display_name(magnet)

    # 第二步：在迅雷网盘里提交离线任务
    try:
        result = await client.add_offline_task(magnet, folder, name)
    except XunleiError as exc:
        db.record_transfer(
            body.input, magnet, name, folder, False, exc.step or "xunlei", str(exc)
        )
        return {
            "ok": False,
            "stage": exc.step or "xunlei",
            "message": str(exc),
            "magnet": magnet,
        }
    db.record_transfer(
        body.input,
        magnet,
        name,
        folder,
        bool(result.get("ok")),
        "",
        str(result.get("message") or ""),
    )
    return {
        **result,
        "magnet": magnet,
        "name": name,
    }


@app.get("/api/history")
async def history(limit: int = 20) -> dict:
    return {"items": db.list_transfers(limit)}


@app.get("/", response_class=HTMLResponse)
async def index() -> str:
    return HTML_PAGE


HTML_PAGE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>文件一键转成网盘</title>
<style>
  * { box-sizing: border-box; }
  body { margin: 0; font-family: -apple-system, "Segoe UI", "Microsoft YaHei", sans-serif;
         background: #f4f6f8; color: #222; }
  .wrap { max-width: 760px; margin: 0 auto; padding: 24px 16px 48px; }
  h1 { font-size: 24px; margin: 8px 0 4px; }
  .sub { color: #666; font-size: 14px; margin-bottom: 20px; }
  .card { background: #fff; border: 1px solid #e3e7eb; border-radius: 10px;
          padding: 18px; margin-bottom: 16px; }
  .card h2 { font-size: 16px; margin: 0 0 12px; }
  label { display: block; font-size: 14px; color: #444; margin: 10px 0 6px; }
  input[type="text"], input[type="password"] { width: 100%; padding: 10px 12px; font-size: 15px;
    border: 1px solid #c9d1d9; border-radius: 8px; outline: none; }
  input[type="text"]:focus, input[type="password"]:focus { border-color: #2f7cf6; }
  button { background: #2f7cf6; color: #fff; border: 0; border-radius: 8px;
    padding: 10px 22px; font-size: 15px; cursor: pointer; }
  button:disabled { background: #9db9dd; cursor: wait; }
  button.ghost { background: #eef2f7; color: #2f4b7a; }
  .dot { display: inline-block; width: 10px; height: 10px; border-radius: 50%;
    background: #c0392b; vertical-align: middle; margin-right: 6px; }
  .dot.on { background: #27ae60; }
  #log { background: #0d1117; color: #c9d1d9; border-radius: 8px; padding: 12px;
    font-family: ui-monospace, Consolas, monospace; font-size: 13px; line-height: 1.7;
    min-height: 120px; white-space: pre-wrap; word-break: break-all; }
  .hint { color: #888; font-size: 13px; margin-top: 8px; }
  #reviewCall { width: 100%; box-sizing: border-box; background: #f4f6f8;
    border: 1px solid #e3e7eb; border-radius: 8px; padding: 10px;
    font-size: 12px; font-family: monospace; word-break: break-all; }
</style>
</head>
<body>
<div class="wrap">
  <h1>文件一键转成网盘</h1>
  <div class="sub">输入番号 / 关键词或直接粘贴磁力链接，一键转存到迅雷网盘。</div>

  <div class="card">
    <h2>迅雷账号</h2>
    <div><span class="dot" id="loginDot"></span><span id="loginText">正在检查登录状态…</span></div>
    <div style="margin-top:12px">
      <button class="ghost" id="btnLogin">登录 / 重新登录</button>
      <button class="ghost" id="btnStatus">刷新状态</button>
    </div>
    <p class="hint">账号密码登录（与 OpenList 迅雷驱动相同的接口方式，不再扫码）：直接在下面填账号密码保存就行，不用改服务器文件。登录态保存在本地，过期自动刷新。</p>
    <div style="margin-top:14px; border-top: 1px solid #eef2f7; padding-top: 6px">
      <label for="credUser">迅雷账号（手机号 / 邮箱 / 用户名）</label>
      <input type="text" id="credUser" placeholder="手机号首次登录先用不带 +86 的 11 位裸号">
      <label for="credPass">迅雷密码</label>
      <input type="password" id="credPass" placeholder="只保存在飞牛本机，不会发到别处">
      <div style="margin-top:12px">
        <button class="ghost" id="btnCredSave">保存账号密码</button>
        <span class="hint" id="credSaveMsg"></span>
      </div>
      <p class="hint">当前账号：<span id="credCurrent">未设置</span>。账号密码只存放在飞牛的 data/db 里（文件权限 600），网页保存的优先于 .env。</p>
    </div>
    <div id="verifyBox" style="display:none; margin-top:10px">
      <p class="hint" style="color:#c0392b">本次登录触发了迅雷短信验证。验证页面链接单独打开是空白的（迅雷那边的问题，很多人都这样），只能走下面这套控制台流程，其实就是一次复制粘贴：</p>
      <ol class="hint" style="line-height:1.9; padding-left:20px; margin:6px 0">
        <li>把下面输入框里这一整行全部复制（点一下输入框，Ctrl+A 全选，Ctrl+C 复制）；</li>
        <li>打开 <a href="https://i.xunlei.com/xlcaptcha/android.html" target="_blank" rel="noopener">i.xunlei.com/xlcaptcha/android.html</a>（注意是这个页面，不是迅雷首页，reviewCb 只在这个页面里有），按 Ctrl+Shift+J 打开控制台，点最下面带 &gt; 的输入行；</li>
        <li>如果控制台提示先输入 allow pasting，就打这几个字回车，再继续下一步；</li>
        <li>Ctrl+V 粘贴那一整行，按回车，页面中间会出现短信验证框，把验证完成；</li>
        <li>验证完不要刷新页面，回控制台找 VERTIFY_SUCC_FUNC 那一行，复制里面的 creditkey，复制回来；</li>
        <li>把 creditkey 粘贴到下方保存，再点一次「登录 / 重新登录」。</li>
      </ol>
      <textarea id="reviewCall" rows="4" readonly></textarea>
      <div style="margin-top:10px">
        <input type="text" id="creditKey" placeholder="粘贴控制台给出的 creditkey">
      </div>
      <div style="margin-top:10px">
        <button class="ghost" id="btnCredit">保存信用密钥</button>
        <span class="hint" id="creditMsg"></span>
      </div>
      <p class="hint">注意：不要短时间内反复点登录、反复验证，迅雷会临时限制，失败了等几分钟再试。如果反复失败、验证对不上，点下面的「重置验证状态」清掉旧数据（用户名会切回不带 +86 的裸号），再重新点登录生成新的一行验证命令。</p>
      <div style="margin-top:6px">
        <button class="ghost" id="btnResetVerify">重置验证状态</button>
        <span class="hint" id="resetMsg"></span>
      </div>
    </div>
  </div>

  <div class="card">
    <h2>一键转存</h2>
    <label for="inp">番号 / 关键词 / 磁力链接</label>
    <input type="text" id="inp" placeholder="例如：ABC-123，或 magnet:?xt=urn:btih:…">
    <label for="folder">目标文件夹（可空，空 = 网盘根目录）</label>
    <input type="text" id="folder" placeholder="例如：电影">
    <div style="margin-top:16px">
      <button id="btnGo">一键转存</button>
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

function log(msg) {
  const el = $("log");
  const line = "[" + new Date().toLocaleTimeString() + "] " + msg;
  el.textContent = (el.textContent === "（暂无任务）") ? line : el.textContent + "\\n" + line;
  el.scrollTop = el.scrollHeight;
}

function showStatus(j) {
  $("loginDot").className = "dot" + (j.logged_in ? " on" : "");
  $("loginText").textContent = j.logged_in ? "已登录迅雷网盘" : ("未登录：" + (j.detail || ""));
  if (j.username_masked) $("credCurrent").textContent = j.username_masked;
  if (j.need_verify) {
    $("reviewCall").value = j.review_call ||
      (j.review_data ? "reviewCb(" + JSON.stringify(j.review_data) + ")" : "");
    $("verifyBox").style.display = "block";
  } else if (j.logged_in) {
    $("verifyBox").style.display = "none";
  }
}

$("btnCredSave").onclick = async () => {
  const u = $("credUser").value.trim();
  const p = $("credPass").value;
  if (!u || !p) { $("credSaveMsg").textContent = "账号和密码都要填"; return; }
  $("btnCredSave").disabled = true;
  try {
    const r = await fetch("/api/login/credentials", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username: u, password: p })
    });
    const j = await r.json();
    $("credSaveMsg").textContent = j.message || (j.ok ? "已保存" : "保存失败");
    if (j.ok) {
      $("credPass").value = "";
      if (j.username_masked) $("credCurrent").textContent = j.username_masked;
    }
  } catch (e) {
    $("credSaveMsg").textContent = "保存请求失败：" + e;
  } finally {
    $("btnCredSave").disabled = false;
  }
};

$("reviewCall").onclick = () => $("reviewCall").select();

$("btnResetVerify").onclick = async () => {
  $("btnResetVerify").disabled = true;
  try {
    const r = await fetch("/api/login/reset-verify", { method: "POST" });
    const j = await r.json();
    $("resetMsg").textContent = j.ok
      ? "已重置，重新点「登录 / 重新登录」生成新的一行验证命令" : "重置失败";
    if (j.ok) {
      if (j.username_masked) $("credCurrent").textContent = j.username_masked;
      $("verifyBox").style.display = "none";
    }
  } catch (e) {
    $("resetMsg").textContent = "重置请求失败：" + e;
  } finally {
    $("btnResetVerify").disabled = false;
  }
};

$("btnCredit").onclick = async () => {
  const key = $("creditKey").value.trim();
  if (!key) { $("creditMsg").textContent = "先粘贴 creditkey"; return; }
  $("btnCredit").disabled = true;
  try {
    const r = await fetch("/api/login/creditkey", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ credit_key: key })
    });
    const j = await r.json();
    $("creditMsg").textContent = j.message || (j.ok ? "已保存" : "保存失败");
    if (j.ok && j.username_switched) {
      $("creditMsg").textContent += "（用户名已自动切换为 +86 形式）";
    }
  } catch (e) {
    $("creditMsg").textContent = "保存请求失败：" + e;
  } finally {
    $("btnCredit").disabled = false;
  }
};

async function checkStatus() {
  try {
    const r = await fetch("/api/login/status");
    showStatus(await r.json());
  } catch (e) {
    $("loginText").textContent = "状态检查失败：" + e;
  }
}

$("btnLogin").onclick = async () => {
  $("btnLogin").disabled = true;
  $("loginText").textContent = "正在登录…";
  try {
    const r = await fetch("/api/login", { method: "POST" });
    showStatus(await r.json());
  } catch (e) {
    $("loginText").textContent = "登录请求失败：" + e;
  } finally {
    $("btnLogin").disabled = false;
  }
};
$("btnStatus").onclick = checkStatus;

$("btnGo").onclick = async () => {
  const input = $("inp").value.trim();
  const folder = $("folder").value.trim();
  if (!input) { log("请先输入番号、关键词或磁力链接"); return; }
  $("btnGo").disabled = true;
  log("开始转存：" + input + (folder ? "（目标文件夹：" + folder + "）" : ""));
  try {
    const r = await fetch("/api/transfer", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ input: input, folder: folder })
    });
    const j = await r.json();
    if (j.magnet) log("磁力链接：" + j.magnet);
    if (j.name) log("文件名：" + j.name);
    if (j.ok) {
      log("✔ 转存成功：" + (j.message || "") + "，保存到「" + (j.folder || "根目录") + "」");
    } else {
      log("✘ 转存失败（阶段：" + (j.stage || "?") + "）：" + (j.message || "未知错误"));
    }
  } catch (e) {
    log("✘ 请求失败：" + e);
  } finally {
    $("btnGo").disabled = false;
    loadHistory();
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

checkStatus();
loadHistory();
</script>
</body>
</html>
"""
