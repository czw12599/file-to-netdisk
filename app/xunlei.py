"""迅雷网盘网页自动化（登录、扫码、云添加离线任务）。

迅雷没有开放的官方接口，只能通过 Playwright 操作 pan.xunlei.com 网页。
登录态保存在持久化浏览器 profile（/data/profile）里，扫码登录一次后
长期有效，容器重启不用重新登录。

注意：页面改版后下面的文案候选 / 选择器可能失效。自动化卡住时会在
/data/debug/ 里留下当时的页面截图，对照截图调整候选列表即可。
"""

import asyncio
import json
import time
import urllib.parse

from playwright.async_api import (
    BrowserContext,
    Page,
    Playwright,
    async_playwright,
)

from . import config

PAN_URL = config.XUNLEI_PAN_URL

# ---- 页面文案候选（按优先级依次尝试，改版时改这里） ----
ADD_BUTTON_TEXTS = ["云添加", "添加链接", "添加离线任务", "新建任务", "离线下载"]
CONFIRM_TEXTS = ["确定", "开始下载", "立即下载", "立即添加", "确认", "提交", "保存"]
SUCCESS_TEXTS = ["添加成功", "创建成功", "已添加", "任务已创建"]
LOGIN_TEXTS = ["登录", "立即登录", "扫码登录"]
FAIL_TEXTS = ["添加失败", "链接无效", "无法下载", "包含违规内容"]

# 已登录时主界面常见的元素特征（任一可见即视为已登录）
LOGGED_IN_SELECTORS = [
    '[class*="file-list"]',
    '[class*="avatar"]',
    "text=我的网盘",
    "text=传输列表",
    "text=云添加",
    "text=新建",
]

# 二维码元素候选（扫码登录区域）
QR_SELECTORS = [
    'canvas[class*="qr"]',
    'img[class*="qr"]',
    '[class*="qrcode"] canvas',
    '[class*="qr-code"] img',
    'div[class*="scan"] canvas',
    'div[class*="scan"] img',
]


class XunleiError(Exception):
    """自动化失败。step 表示卡在哪一步，screenshot 是调试截图路径。"""

    def __init__(self, message: str, step: str | None = None,
                 screenshot: str | None = None):
        super().__init__(message)
        self.step = step
        self.screenshot = screenshot


class XunleiClient:
    """单例浏览器客户端：全局共用一个持久化 context，所有操作串行执行。"""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._pw: Playwright | None = None
        self._ctx: BrowserContext | None = None
        self._page: Page | None = None
        # 手动选择模式下，第一步解析出的待确认任务（弹窗保持打开）
        self._pending: dict | None = None

    # ---------- 基础设施 ----------

    async def _ensure_page(self) -> Page:
        config.PROFILE_DIR.mkdir(parents=True, exist_ok=True)
        config.DEBUG_DIR.mkdir(parents=True, exist_ok=True)
        if self._page is not None and not self._page.is_closed():
            return self._page
        if self._pw is None:
            self._pw = await async_playwright().start()
        if self._ctx is None:
            self._ctx = await self._pw.chromium.launch_persistent_context(
                user_data_dir=str(config.PROFILE_DIR),
                headless=config.HEADLESS,
                viewport={"width": 1440, "height": 900},
                locale="zh-CN",
                # 容器环境稳定性：无沙箱、不用 /dev/shm（Docker 默认 shm 太小）、关 GPU
                args=[
                    "--no-sandbox",
                    "--disable-dev-shm-usage",
                    "--disable-gpu",
                ],
            )
        self._page = (
            self._ctx.pages[0] if self._ctx.pages
            else await self._ctx.new_page()
        )
        self._page.set_default_timeout(15000)
        return self._page

    async def close(self) -> None:
        async with self._lock:
            if self._ctx is not None:
                await self._ctx.close()
                self._ctx = None
                self._page = None
            if self._pw is not None:
                await self._pw.stop()
                self._pw = None

    async def _debug_shot(self, page: Page, step: str) -> str:
        """把当前页面截图存到 /data/debug/，返回路径（失败也不抛异常）。"""
        name = f"{step}-{time.strftime('%Y%m%d-%H%M%S')}.png"
        path = config.DEBUG_DIR / name
        try:
            await page.screenshot(path=str(path), full_page=True)
        except Exception:
            pass
        return str(path)

    # ---------- 登录 ----------

    async def _detect_login(self, page: Page) -> tuple[bool, str]:
        """启发式判断登录态，返回 (是否已登录, 说明)。"""
        url = page.url
        if "login" in url or "account.xunlei.com" in url:
            return False, f"页面已跳转到登录页（{url}）"
        for sel in LOGGED_IN_SELECTORS:
            try:
                if await page.locator(sel).first.is_visible(timeout=1500):
                    return True, "已检测到网盘主界面"
            except Exception:
                continue
        for text in LOGIN_TEXTS:
            try:
                loc = page.get_by_text(text, exact=False).first
                if await loc.is_visible(timeout=1000):
                    return False, "检测到登录入口，尚未登录"
            except Exception:
                continue
        return False, "无法确认登录状态（页面结构可能已变化）"

    async def login_status(self) -> dict:
        async with self._lock:
            page = await self._ensure_page()
            # 已停在登录相关页面时不要重新导航，否则会把用户正在扫的
            # 二维码页面刷掉（前端每 5 秒轮询一次状态）
            on_login_page = (
                "login" in page.url or "account.xunlei.com" in page.url
            )
            if not on_login_page:
                await page.goto(PAN_URL, wait_until="domcontentloaded")
                await page.wait_for_timeout(2500)
            logged_in, detail = await self._detect_login(page)
            return {
                "logged_in": logged_in,
                "detail": detail,
                "url": page.url,
            }

    async def _goto_login(self, page: Page) -> bool:
        """打开网盘并进入登录界面；返回是否已经登录。"""
        await page.goto(PAN_URL, wait_until="domcontentloaded")
        try:
            await page.wait_for_load_state("networkidle", timeout=4000)
        except Exception:
            pass
        await page.wait_for_timeout(2000)
        logged_in, _ = await self._detect_login(page)
        if logged_in:
            return True
        if "/login" in page.url:
            # 已在登录页：不要去点「登录」按钮，那会提交空表单
            return False
        # 未登录时页面通常已自动跳到登录页；若还停在主页，点一下登录入口
        for text in LOGIN_TEXTS:
            try:
                loc = page.get_by_text(text, exact=False).first
                if await loc.is_visible(timeout=1000):
                    await loc.click()
                    await page.wait_for_timeout(2000)
                    break
            except Exception:
                continue
        return False

    async def _find_qr_element(self, page: Page):
        """在主页面和所有子 frame 里找真正的二维码元素。

        要求边长 ≥ 90px：登录卡片右上角的扫码切换角标只有约 40px，
        也带 qr 类名，不能把它误当成二维码截下来。
        先用 count() 快速排除不存在的元素，避免每个选择器都等满超时。
        """
        for frame in page.frames:
            for sel in QR_SELECTORS:
                try:
                    el = frame.locator(sel).first
                    if await el.count() == 0:
                        continue
                    if not await el.is_visible(timeout=300):
                        continue
                    box = await el.bounding_box()
                    if box and box["width"] >= 90 and box["height"] >= 90:
                        return el
                except Exception:
                    continue
        # 兜底：页面右半侧、近正方形、90~280px 的 canvas/img
        # （二维码常由无类名的 canvas 绘制，或用普通 img 显示）
        for frame in page.frames:
            for sel in ("canvas", "img"):
                try:
                    els = frame.locator(sel)
                    for i in range(await els.count()):
                        el = els.nth(i)
                        box = await el.bounding_box()
                        if (
                            box
                            and 90 <= box["width"] <= 280
                            and 90 <= box["height"] <= 280
                            and abs(box["width"] - box["height"]) <= 30
                            and box["x"] > 500
                        ):
                            return el
                except Exception:
                    continue
        return None

    # 在单个 frame 里运行：找到登录卡片，点它右上角的角标切到扫码模式。
    # 卡片可能在主页面里，也可能在 iframe 里，所以每个 frame 都试一遍。
    # 旧实现失败的原因：「登录」是 div 不是 <button>，get_by_role 找不到；
    # 且主 frame 的定位器看不见 iframe 里的卡片。
    _SWITCH_JS = r"""
    (inset) => {
      const visible = (el) => {
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && s.display !== 'none'
               && s.visibility !== 'hidden';
      };
      // 1) 找蓝色的「登录」按钮：叶子元素、文本恰为“登录”、宽度够大
      let btn = null;
      for (const el of document.querySelectorAll('div, button, a, span')) {
        if (el.childElementCount === 0
            && (el.textContent || '').trim() === '登录'
            && visible(el)) {
          const r = el.getBoundingClientRect();
          if (r.width >= 100) { btn = el; break; }
        }
      }
      if (!btn) return {ok: false, reason: 'no-login-button'};
      // 2) 向上找卡片：宽 300~560、高 280~620 的祖先
      let card = btn;
      for (let i = 0; i < 10 && card.parentElement; i++) {
        card = card.parentElement;
        const r = card.getBoundingClientRect();
        if (r.width >= 300 && r.width <= 560
            && r.height >= 280 && r.height <= 620) break;
      }
      const cr = card.getBoundingClientRect();
      if (cr.width < 300) return {ok: false, reason: 'no-card'};
      // 3) 点卡片右上角：角标丝带就贴在角上，用 elementFromPoint 取它
      const x = cr.right - inset;
      const y = cr.top + inset;
      const el = document.elementFromPoint(x, y);
      if (!el || !card.contains(el)) {
        return {ok: false, reason: 'no-element-at-corner'};
      }
      const target = el.closest('a, button, [role="button"]') || el;
      target.click();
      return {ok: true, tag: target.tagName,
              cls: String(target.className || '').slice(0, 60)};
    }
    """

    async def _switch_to_qr_login(self, page: Page) -> None:
        """把登录卡片切到扫码登录模式（逐个 frame 用 JS 点右上角标）。"""
        if await self._find_qr_element(page) is not None:
            return
        for frame in page.frames:
            for inset in (14, 30, 48):
                try:
                    res = await frame.evaluate(self._SWITCH_JS, inset)
                except Exception:
                    res = None
                if res and res.get("ok"):
                    await page.wait_for_timeout(2000)
                    if await self._find_qr_element(page) is not None:
                        return
        # 兜底：点带 switch/corner/toggle 语义的小元素
        for sel in ('[class*="switch"]', '[class*="corner"]', '[class*="toggle"]'):
            for frame in page.frames:
                try:
                    els = frame.locator(sel)
                    for i in range(await els.count()):
                        el = els.nth(i)
                        box = await el.bounding_box()
                        if (
                            box
                            and box["width"] <= 72
                            and box["height"] <= 72
                            and box["x"] > 720
                        ):
                            await el.click()
                            await page.wait_for_timeout(1800)
                            if await self._find_qr_element(page) is not None:
                                return
                except Exception:
                    continue

    async def login_qr_png(self) -> bytes:
        """返回登录二维码截图 PNG（截不到二维码元素时返回整页截图）。"""
        async with self._lock:
            page = await self._ensure_page()
            # 快路径：页面已停在登录页且二维码可见（自动刷新时走这里，
            # 不再重新导航，几秒就能返回）
            if "/login" in page.url:
                el = await self._find_qr_element(page)
                if el is not None:
                    return await el.screenshot()
            await self._goto_login(page)
            await self._switch_to_qr_login(page)
            for _ in range(4):
                el = await self._find_qr_element(page)
                if el is not None:
                    return await el.screenshot()
                await page.wait_for_timeout(1200)
            # 兜底整页截图，同时存一份到 debug 目录便于事后排查
            await self._debug_shot(page, "qr-fallback")
            return await page.screenshot(full_page=False)

    async def login_refresh(self) -> dict:
        """重新打开登录页以刷新二维码。"""
        async with self._lock:
            page = await self._ensure_page()
            logged_in = await self._goto_login(page)
            return {"ok": True, "logged_in": logged_in}

    # ---------- 文件夹浏览（给网页端选目标文件夹用） ----------

    # 在网盘文件列表里找文件夹（DOM 兜底方案）：文件夹图标（img src 或
    # class 带 folder）所在的行/格子里，第一个不像日期/大小的文本就是名字。
    _LIST_FOLDERS_JS = r"""
    () => {
      const out = [];
      const seen = new Set();
      const visible = (el) => {
        const r = el.getBoundingClientRect();
        return r.width > 0 && r.height > 0;
      };
      const looksLikeMeta = (t) =>
        /^\d{4}[-/]\d{1,2}[-/]\d{1,2}/.test(t)
        || /^\d{1,2}:\d{2}/.test(t)
        || /^\d+(\.\d+)?\s*(B|KB|MB|GB|TB)$/i.test(t)
        || t === '-' || t === '—';
      const icons = document.querySelectorAll(
        'img[src*="folder" i], [class*="folder" i]');
      for (const ic of icons) {
        if (!visible(ic)) continue;
        let row = ic;
        for (let i = 0; i < 8 && row.parentElement; i++) {
          row = row.parentElement;
          const texts = [...row.querySelectorAll('*')]
            .filter((e) => e.childElementCount === 0)
            .map((e) => (e.textContent || '').trim())
            .filter((t) => t && t.length <= 120 && !looksLikeMeta(t));
          if (texts.length) {
            const name = texts[0];
            if (!seen.has(name)) { seen.add(name); out.push(name); }
            break;
          }
        }
      }
      return out;
    }
    """

    # 在页面内用网页自己的登录态调网盘文件接口
    _API_FETCH_JS = r"""
    async (args) => {
      const resp = await fetch(args.url, {
        headers: args.headers,
        credentials: 'include',
      });
      return {status: resp.status, body: await resp.text()};
    }
    """

    async def _capture_files_api(self, page: Page):
        """打开网盘首页，截获网页自己发出的文件列表请求（URL + 请求头）。

        之后就能借它的登录态直接调 drive/v1/files 接口按文件夹 id 列目录，
        比在页面上抓 DOM 稳定得多。截获不到时返回 None，走 DOM 兜底。
        """
        try:
            async with page.expect_request(
                lambda r: "api-pan.xunlei.com/drive/v1/files" in r.url,
                timeout=20000,
            ) as req_info:
                await page.goto(PAN_URL, wait_until="domcontentloaded")
            req = await req_info.value
            headers = await req.all_headers()
            return req.url, self._api_headers(headers)
        except Exception:
            return None

    @staticmethod
    def _api_headers(headers: dict) -> dict:
        """从截获的请求头里挑 fetch 能用的鉴权头。

        all_headers() 会带上 HTTP/2 伪造头（:authority 等）和浏览器托管头，
        原样塞给 fetch 会报 “Invalid name”。接口真正需要的只有
        authorization 和 x- 开头的几个头（captcha token、device id 等）。
        """
        keep = {}
        for k, v in headers.items():
            lk = k.lower()
            if lk == "authorization" or lk.startswith("x-"):
                keep[k] = v
        return keep

    async def _api_list_children(
        self, page: Page, url_tpl: str, headers: dict, parent_id: str,
    ) -> list[dict]:
        """调文件接口列一层目录，返回原始 file 条目列表（自动翻页）。"""
        parts = urllib.parse.urlsplit(url_tpl)
        query = dict(urllib.parse.parse_qsl(parts.query))
        query["parent_id"] = parent_id
        query.setdefault("limit", "100")
        items: list[dict] = []
        for _ in range(5):  # 最多 5 页 × 100 条
            url = urllib.parse.urlunsplit(
                (parts.scheme, parts.netloc, parts.path,
                 urllib.parse.urlencode(query), parts.fragment))
            res = await page.evaluate(
                self._API_FETCH_JS, {"url": url, "headers": headers})
            if res["status"] != 200:
                raise XunleiError(
                    f"读取网盘目录失败（接口状态 {res['status']}）",
                    step="folders")
            data = json.loads(res["body"])
            items.extend(data.get("files") or [])
            token = data.get("next_page_token") or ""
            if not token:
                break
            query["page_token"] = token
        return items

    async def _list_folders_via_api(
        self, page: Page, captured, path: list[str],
    ) -> dict:
        """按文件夹名逐级下钻接口目录，返回目标层的子文件夹。"""
        url_tpl, headers = captured
        parent_id = ""
        children: list[dict] = []
        for depth, seg in enumerate(path + [None]):
            children = await self._api_list_children(
                page, url_tpl, headers, parent_id)
            if seg is None:
                break
            nxt = next(
                (f for f in children
                 if f.get("kind") == "drive#folder"
                 and f.get("name") == seg),
                None,
            )
            if nxt is None:
                raise XunleiError(
                    f"网盘里找不到文件夹：{'/'.join(path[:depth + 1])}",
                    step="folders")
            parent_id = str(nxt.get("id") or "")
        names = [
            str(f.get("name"))
            for f in children
            if f.get("kind") == "drive#folder" and f.get("name")
        ]
        return {
            "ok": True,
            "path": path,
            "folders": [{"name": n} for n in names],
        }

    async def list_folders(self, path: list[str]) -> dict:
        """列出网盘里某个路径下的文件夹（path 是逐级文件夹名）。

        主方案：借网页自己的文件接口按 id 逐级下钻（kind=drive#folder）；
        接口截获失败时退回 DOM 抓取。
        """
        async with self._lock:
            page = await self._ensure_page()
            captured = await self._capture_files_api(page)
            logged_in, detail = await self._detect_login(page)
            if not logged_in:
                raise XunleiError(
                    f"未登录迅雷网盘（{detail}），请先扫码登录。", step="login")
            if captured is not None:
                try:
                    return await self._list_folders_via_api(
                        page, captured, path)
                except XunleiError:
                    raise
                except Exception:
                    pass  # 接口调用异常时退回下面的 DOM 兜底
            # 兜底：DOM 抓取（先进目录再抓当前层）
            for seg in path:
                await self._enter_folder(page, seg)
            names = []
            for _ in range(5):  # 列表是异步渲染的，轮询等一会儿
                try:
                    names = await page.evaluate(self._LIST_FOLDERS_JS) or []
                except Exception:
                    names = []
                if names:
                    break
                await page.wait_for_timeout(2000)
            return {
                "ok": True,
                "path": path,
                "folders": [{"name": n} for n in names],
            }

    # ---------- 云添加（离线下载） ----------

    async def _click_first_text(self, page: Page, texts: list[str],
                                step: str) -> str:
        """依次尝试点击文案候选按钮，全部找不到时截图并报错。"""
        for text in texts:
            locators = (
                page.get_by_role("button", name=text),
                page.get_by_text(text, exact=False),
            )
            for locator in locators:
                try:
                    el = locator.first
                    if await el.is_visible(timeout=1200):
                        await el.click()
                        return text
                except Exception:
                    continue
        shot = await self._debug_shot(page, step)
        raise XunleiError(
            f"找不到按钮（已尝试：{' / '.join(texts)}），"
            f"已保存页面截图：{shot}",
            step=step,
            screenshot=shot,
        )

    async def _try_click_texts(
        self, page: Page, texts: list[str], exact: bool = False,
    ) -> str | None:
        """依次尝试点击文案候选，点中返回文案，全部失败返回 None（不抛错）。"""
        for text in texts:
            locators = (
                page.get_by_role("button", name=text, exact=exact),
                page.get_by_text(text, exact=exact),
            )
            for locator in locators:
                try:
                    el = locator.first
                    if await el.is_visible(timeout=1000):
                        await el.click()
                        return text
                except Exception:
                    continue
        return None

    # 判断一个输入框是不是弹窗里的链接输入框（JS 在元素上执行）：
    # 向上找 8 层祖先，class 含 dialog/modal/popup/drawer 即算在弹窗里
    _IN_DIALOG_JS = r"""
    (e) => {
      let n = e;
      for (let i = 0; i < 8 && n; i++) {
        const c = String(n.className || '');
        if (/dialog|modal|popup|drawer|layer/i.test(c)) return true;
        n = n.parentElement;
      }
      return false;
    }
    """

    async def _find_link_input(self, page: Page):
        """找离线任务弹窗里的链接输入框，找不到返回 None。

        关键排除：页面右上角常驻的「搜索我的文件」输入框永远可见，
        绝不能把它当成链接框（早期版本会把磁力填进搜索框）。
        判定：textarea 优先；文本 input 必须 placeholder 带链接类
        提示词，或位于 dialog/modal 类容器内。
        """
        for sel in ("textarea", "input[type='url']",
                    "input[type='text']", "input:not([type])"):
            try:
                els = page.locator(sel)
                for i in range(await els.count()):
                    el = els.nth(i)
                    try:
                        if not await el.is_visible(timeout=400):
                            continue
                        ph = (await el.get_attribute("placeholder")) or ""
                        if "搜索" in ph:
                            continue
                        if sel == "textarea":
                            return el
                        if any(k in ph for k in
                               ("链接", "地址", "磁力", "http", "magnet")):
                            return el
                        if await el.evaluate(self._IN_DIALOG_JS):
                            return el
                    except Exception:
                        continue
            except Exception:
                continue
        return None

    async def _input_visible(self, page: Page) -> bool:
        """弹窗里的链接输入框是否已经出现。"""
        return await self._find_link_input(page) is not None

    async def _open_add_dialog(self, page: Page) -> None:
        """打开「添加离线任务」弹窗。

        现行版网盘界面（2026-12-07 用户发来的实拍截图确认）：
        文件列表左上方是蓝色「＋ 添加」按钮，旁边是「传输列表」，
        旧版的「云添加」按钮已不存在。点「添加」后通常先弹出
        下拉菜单，再点其中的离线/链接入口才出输入框弹窗。
        """
        if await self._try_click_texts(page, ADD_BUTTON_TEXTS):
            await page.wait_for_timeout(1500)
            if await self._input_visible(page):
                return
        clicked = await self._try_click_texts(page, ["添加"], exact=True)
        if clicked:
            await page.wait_for_timeout(1200)
            if await self._input_visible(page):
                return  # 点「添加」直接弹出了输入框
            # 下拉菜单里再点离线任务入口（菜单渲染慢，最多试 3 轮）
            menu_texts = [
                "添加链接", "离线下载", "云添加", "添加离线任务",
                "新建离线任务", "离线任务", "新建任务", "BT任务",
            ]
            for _ in range(3):
                if await self._try_click_texts(page, menu_texts):
                    await page.wait_for_timeout(1500)
                    if await self._input_visible(page):
                        return
                    break
                await page.wait_for_timeout(1000)
            if await self._input_visible(page):
                return
        # 失败时把页面上可见的短文本一并带回日志，下次照着真实菜单改文案
        seen = ""
        try:
            texts = await page.evaluate(r"""
            () => {
              const out = [];
              for (const el of document.querySelectorAll('*')) {
                if (el.childElementCount) continue;
                const t = (el.textContent || '').trim();
                if (!t || t.length > 20) continue;
                const r = el.getBoundingClientRect();
                if (r.width > 0 && r.height > 0) out.push(t);
              }
              return [...new Set(out)].slice(0, 60);
            }
            """)
            seen = "；页面可见文案：" + " / ".join(texts or [])
        except Exception:
            pass
        shot = await self._debug_shot(page, "open-add-dialog")
        raise XunleiError(
            f"找不到「添加」按钮或离线任务入口，已保存页面截图：{shot}{seen}",
            step="open-add-dialog",
            screenshot=shot,
        )

    async def _enter_folder(self, page: Page, folder: str) -> None:
        try:
            el = page.get_by_text(folder, exact=True).first
            if await el.is_visible(timeout=3000):
                await el.dblclick()
                await page.wait_for_timeout(2000)
                return
        except Exception:
            pass
        shot = await self._debug_shot(page, "enter-folder")
        raise XunleiError(
            f"目标文件夹不存在或无法打开：{folder}，已保存页面截图：{shot}",
            step="enter-folder",
            screenshot=shot,
        )

    async def _fill_magnet(self, page: Page, magnet: str) -> bool:
        """把磁力链接填进弹窗的链接输入框（排除常驻搜索框）。"""
        for _ in range(3):  # 弹窗渲染可能稍慢，重试几次
            el = await self._find_link_input(page)
            if el is not None:
                try:
                    await el.click()
                    await el.fill(magnet)
                    return True
                except Exception:
                    pass
            await page.wait_for_timeout(1000)
        return False

    async def _read_result(self, page: Page) -> str:
        """提交后读取页面反馈：成功提示文案，或失败原因。"""
        for text in SUCCESS_TEXTS:
            try:
                loc = page.get_by_text(text, exact=False).first
                if await loc.is_visible(timeout=1500):
                    return text
            except Exception:
                continue
        for text in FAIL_TEXTS:
            try:
                loc = page.get_by_text(text, exact=False).first
                if await loc.is_visible(timeout=800):
                    shot = await self._debug_shot(page, "add-result")
                    raise XunleiError(
                        f"提交后页面提示「{text}」，已保存页面截图：{shot}",
                        step="add-result",
                        screenshot=shot,
                    )
            except XunleiError:
                raise
            except Exception:
                continue
        return ""

    # ---------- 手动选择文件（两步转存） ----------

    # 扫描弹窗里的种子文件列表：带 checkbox 且同一行里有文件大小的行。
    # 表头的「全选」checkbox 所在行没有大小，会被自然跳过。
    # 教训（v1.6.1 实测翻车）：绝不能在找不到弹窗时退回扫描整个页面，
    # 也不能向上走太多层祖先——主文件列表的行向上走到大容器时，
    # 文本里混进了左下角「已用5.2TB / 40.2TB」，TB 会被误认成文件
    # 大小，于是把网盘主列表的文件夹当成了种子文件。所以：只扫
    # 弹窗容器内、行高 ≤ 90px、行文本 ≤ 300 字的行。
    _SCAN_FILES_JS = r"""
    () => {
      const sizeRe = /(\d+(?:\.\d+)?)\s*(B|KB|MB|GB|TB)/i;
      const mult = {B: 1, KB: 1024, MB: 1048576, GB: 1073741824,
                    TB: 1099511627776};
      const vis = (el) => {
        const r = el.getBoundingClientRect();
        return r.width > 0 && r.height > 0;
      };
      const roots = [...document.querySelectorAll(
        '[class*="dialog" i], [class*="modal" i], [class*="drawer" i],'
        + ' [class*="popup" i], [role="dialog"]')]
        .filter((r) => vis(r) && r.querySelector('input[type="checkbox"]'));
      if (!roots.length) return [];
      const root = roots[roots.length - 1];
      const findRow = (cb) => {
        let row = cb;
        for (let i = 0; i < 6 && row.parentElement; i++) {
          row = row.parentElement;
          const t = row.textContent || '';
          const r = row.getBoundingClientRect();
          if (sizeRe.test(t) && r.height <= 90 && t.length <= 300) {
            return row;
          }
          if (r.height > 120) return null;
        }
        return null;
      };
      const out = [];
      for (const cb of root.querySelectorAll('input[type="checkbox"]')) {
        const row = findRow(cb);
        if (!row) continue;
        const texts = [...row.querySelectorAll('*')]
          .filter((e) => e.childElementCount === 0)
          .map((e) => (e.textContent || '').trim())
          .filter(Boolean);
        const sizeText = texts.find((t) => sizeRe.test(t)) || '';
        const m = sizeText.match(sizeRe);
        const sizeBytes = m
          ? parseFloat(m[1]) * (mult[m[2].toUpperCase()] || 1) : 0;
        const names = texts.filter((t) => !sizeRe.test(t) && t.length >= 2);
        names.sort((a, b) => b.length - a.length);
        if (!names.length) continue;
        out.push({name: names[0], size: sizeText,
                  size_bytes: Math.round(sizeBytes),
                  checked: !!cb.checked});
      }
      return out;
    }
    """

    # 按序号勾选/取消弹窗文件列表（keep 是要保留的文件序号数组）
    # 同样只在弹窗容器内操作；弹窗不在就返回 total=0，绝不碰主列表。
    _APPLY_SELECTION_JS = r"""
    (keep) => {
      const sizeRe = /(\d+(?:\.\d+)?)\s*(B|KB|MB|GB|TB)/i;
      const vis = (el) => {
        const r = el.getBoundingClientRect();
        return r.width > 0 && r.height > 0;
      };
      const roots = [...document.querySelectorAll(
        '[class*="dialog" i], [class*="modal" i], [class*="drawer" i],'
        + ' [class*="popup" i], [role="dialog"]')]
        .filter((r) => vis(r) && r.querySelector('input[type="checkbox"]'));
      if (!roots.length) return {total: 0, changed: 0, states: []};
      const root = roots[roots.length - 1];
      const cbs = [];
      for (const cb of root.querySelectorAll('input[type="checkbox"]')) {
        let row = cb;
        let ok = false;
        for (let i = 0; i < 6 && row.parentElement; i++) {
          row = row.parentElement;
          const t = row.textContent || '';
          const r = row.getBoundingClientRect();
          if (sizeRe.test(t) && r.height <= 90 && t.length <= 300) {
            ok = true;
            break;
          }
          if (r.height > 120) break;
        }
        if (ok) cbs.push(cb);
      }
      let changed = 0;
      cbs.forEach((cb, i) => {
        const want = keep.includes(i);
        if (!!cb.checked !== want) {
          (cb.closest('label') || cb).click();
          if (!!cb.checked !== want) cb.click();
          changed++;
        }
      });
      return {total: cbs.length, changed,
              states: cbs.map((cb) => !!cb.checked)};
    }
    """

    # 页面上有没有打开着的弹窗（dialog/modal/drawer/popup 类容器）
    _DIALOG_OPEN_JS = r"""
    () => {
      const vis = (el) => {
        const r = el.getBoundingClientRect();
        return r.width > 0 && r.height > 0;
      };
      return [...document.querySelectorAll(
        '[class*="dialog" i], [class*="modal" i], [class*="drawer" i],'
        + ' [class*="popup" i], [role="dialog"]')].some(vis);
    }
    """

    async def _close_dialog(self, page: Page) -> None:
        """关掉当前弹窗（点取消/关闭，或按 Esc）。"""
        if await self._try_click_texts(page, ["取消", "关闭"]):
            await page.wait_for_timeout(800)
            return
        try:
            await page.keyboard.press("Escape")
            await page.wait_for_timeout(800)
        except Exception:
            pass

    async def start_offline_task(
        self,
        magnet: str,
        folder: str = "",
        folder_path: list[str] | None = None,
    ) -> dict:
        """第一步：进目标文件夹 → 打开弹窗 → 填磁力 → 等种子文件列表。

        解析出文件列表后保持弹窗打开，返回列表给前端让用户勾选；
        若这个弹窗没有文件列表、点确认后任务直接建好，则返回
        completed=True（等同一步转存完成）。
        """
        segments = list(folder_path) if folder_path else (
            [folder] if folder else [])
        async with self._lock:
            page = await self._ensure_page()
            if self._pending is not None:
                await self._close_dialog(page)
                self._pending = None
            await page.goto(PAN_URL, wait_until="domcontentloaded")
            await page.wait_for_timeout(2500)
            logged_in, detail = await self._detect_login(page)
            if not logged_in:
                shot = await self._debug_shot(page, "not-logged-in")
                raise XunleiError(
                    f"未登录迅雷网盘（{detail}），请先扫码登录。"
                    f"已保存页面截图：{shot}",
                    step="login", screenshot=shot)
            for seg in segments:
                await self._enter_folder(page, seg)
            await self._open_add_dialog(page)
            if not await self._fill_magnet(page, magnet):
                shot = await self._debug_shot(page, "fill-magnet")
                raise XunleiError(
                    f"找不到磁力链接输入框，已保存页面截图：{shot}",
                    step="fill-magnet", screenshot=shot)
            files: list[dict] = []
            clicked_confirm = False
            for round_ in range(10):  # 最多等约 20 秒解析
                try:
                    files = await page.evaluate(self._SCAN_FILES_JS) or []
                except Exception:
                    files = []
                if files:
                    break
                if round_ >= 3 and not clicked_confirm:
                    # 有的版本要点一下弹窗里的确认才开始解析
                    if await self._try_click_texts(
                            page, ["确定", "立即添加", "开始下载", "确认"]):
                        clicked_confirm = True
                if clicked_confirm:
                    # 点了确认后任务可能直接建好（没有文件列表这一步）
                    msg = await self._read_result(page)
                    if msg:
                        return {
                            "ok": True, "completed": True, "message": msg,
                            "folder": "/".join(segments) if segments
                            else "根目录",
                            "files": [],
                        }
                    # 弹窗已消失又没读到成功提示：多半是确认即提交、
                    # 弹窗直接关了。明确报错，不要再去主列表里乱扫。
                    try:
                        dialog_open = await page.evaluate(
                            self._DIALOG_OPEN_JS)
                    except Exception:
                        dialog_open = True
                    if not dialog_open:
                        shot = await self._debug_shot(
                            page, "dialog-closed")
                        raise XunleiError(
                            "点确认后弹窗直接关闭了（这类任务没有文件"
                            "选择步骤，可能已直接提交），请到迅雷"
                            "「传输列表」确认任务是否已创建。"
                            f"已保存页面截图：{shot}",
                            step="dialog-closed", screenshot=shot)
                await page.wait_for_timeout(2000)
            if not files:
                shot = await self._debug_shot(page, "parse-file-list")
                raise XunleiError(
                    f"磁力已填入，但没等到种子文件列表出现，"
                    f"已保存页面截图：{shot}",
                    step="parse-file-list", screenshot=shot)
            self._pending = {
                "magnet": magnet, "segments": segments,
                "files": files, "confirm_clicked": clicked_confirm,
            }
            return {
                "ok": True, "completed": False, "files": files,
                "folder": "/".join(segments) if segments else "根目录",
            }

    async def confirm_offline_task(self, selected: list[int]) -> dict:
        """第二步：按用户勾选设置弹窗里的 checkbox，再点确认提交。"""
        async with self._lock:
            if self._pending is None:
                raise XunleiError(
                    "没有待确认的任务，请重新发起转存。", step="confirm-add")
            page = await self._ensure_page()
            pending = self._pending
            try:
                try:
                    dialog_open = await page.evaluate(self._DIALOG_OPEN_JS)
                except Exception:
                    dialog_open = True
                if not dialog_open:
                    shot = await self._debug_shot(page, "apply-selection")
                    raise XunleiError(
                        "确认时弹窗已经关掉了，无法勾选文件（任务可能"
                        "已在第一步直接提交，请看迅雷「传输列表」确认）。"
                        f"已保存页面截图：{shot}",
                        step="apply-selection", screenshot=shot)
                res = await page.evaluate(
                    self._APPLY_SELECTION_JS, selected)
                if not res or res.get("total", 0) == 0:
                    shot = await self._debug_shot(page, "apply-selection")
                    raise XunleiError(
                        f"弹窗里的文件列表不见了，已保存页面截图：{shot}",
                        step="apply-selection", screenshot=shot)
                await page.wait_for_timeout(600)
                if not pending.get("confirm_clicked"):
                    await self._click_first_text(
                        page, CONFIRM_TEXTS, "confirm-add")
                else:
                    # 第一步已点过一次确认（触发解析），这次点的是保存/确定
                    await self._click_first_text(
                        page, ["保存", "确定", "确认", "立即下载"],
                        "confirm-add")
                await page.wait_for_timeout(3000)
                message = await self._read_result(page)
            finally:
                self._pending = None
            segments = pending["segments"]
            return {
                "ok": True,
                "message": message or "离线任务已提交",
                "folder": "/".join(segments) if segments else "根目录",
                "selected": len(selected),
            }

    async def cancel_offline_task(self) -> dict:
        """取消待确认的任务并关掉弹窗。"""
        async with self._lock:
            page = await self._ensure_page()
            await self._close_dialog(page)
            self._pending = None
            return {"ok": True}

    # ---------- 转存后自动清理小文件 ----------

    async def _walk_children(
        self, page: Page, captured, path: list[str],
    ) -> list[dict]:
        """借文件接口走到 path 指向的文件夹，返回它这一层的原始条目。"""
        url_tpl, headers = captured
        parent_id = ""
        children: list[dict] = []
        for depth, seg in enumerate(path + [None]):
            children = await self._api_list_children(
                page, url_tpl, headers, parent_id)
            if seg is None:
                break
            nxt = next(
                (f for f in children
                 if f.get("kind") == "drive#folder"
                 and f.get("name") == seg),
                None,
            )
            if nxt is None:
                raise XunleiError(
                    f"网盘里找不到文件夹：{'/'.join(path[:depth + 1])}",
                    step="cleanup")
            parent_id = str(nxt.get("id") or "")
        return children

    # 在文件列表里勾选指定名字那一行的 checkbox
    _CHECK_ROW_JS = r"""
    (name) => {
      const vis = (el) => {
        const r = el.getBoundingClientRect();
        return r.width > 0 && r.height > 0;
      };
      let leaf = null;
      for (const el of document.querySelectorAll('*')) {
        if (el.childElementCount === 0
            && (el.textContent || '').trim() === name && vis(el)) {
          leaf = el;
          break;
        }
      }
      if (!leaf) return false;
      let row = leaf;
      for (let i = 0; i < 8 && row.parentElement; i++) {
        row = row.parentElement;
        const cb = row.querySelector('input[type="checkbox"]');
        if (cb) {
          if (!cb.checked) {
            (cb.closest('label') || cb).click();
            if (!cb.checked) cb.click();
          }
          return true;
        }
        if (row.getBoundingClientRect().height > 120) break;
      }
      return false;
    }
    """

    async def cleanup_small_files(
        self,
        folder_path: list[str],
        torrent_name: str,
        threshold_bytes: int,
    ) -> dict:
        """转存成功后，进目标文件夹里新建的种子文件夹，删掉小文件。

        只动这个种子文件夹里面的文件（不删文件夹、不动目标目录里
        原有的东西）。删文件走网页 UI（勾选行 → 删除 → 确认），
        找文件和大小判断走文件接口。返回 {deleted: [...], note: str}。
        """
        async with self._lock:
            page = await self._ensure_page()
            captured = await self._capture_files_api(page)
            if captured is None:
                raise XunleiError(
                    "清理失败：没截获到网盘文件接口", step="cleanup")
            url_tpl, headers = captured
            entry = None
            small: list[dict] = []
            # 离线任务建文件夹可能稍有延迟，最多等约 60 秒
            for attempt in range(12):
                children = await self._walk_children(
                    page, captured, list(folder_path))
                entry = next(
                    (f for f in children
                     if f.get("kind") == "drive#folder"
                     and torrent_name
                     and f.get("name") == torrent_name),
                    None,
                )
                if entry is None and torrent_name:
                    entry = next(
                        (f for f in children
                         if f.get("kind") == "drive#folder"
                         and str(f.get("name", "")).startswith(
                             torrent_name[:16])),
                        None,
                    )
                if entry is not None:
                    inner = await self._api_list_children(
                        page, url_tpl, headers, str(entry.get("id") or ""))
                    small = [
                        f for f in inner
                        if f.get("kind") != "drive#folder"
                        and 0 < int(f.get("size") or 0) < threshold_bytes
                    ]
                    if small or attempt >= 3:
                        break
                await page.wait_for_timeout(5000)
            if entry is None:
                return {"ok": True, "deleted": [],
                        "note": "没找到新建的种子文件夹，跳过清理"}
            if not small:
                return {"ok": True, "deleted": [],
                        "note": "种子里没有小于阈值的文件，无需清理"}
            names = [str(f.get("name")) for f in small]
            # 走 UI 删除：进目标文件夹 → 进种子文件夹 → 逐个勾选 → 删除
            await page.goto(PAN_URL, wait_until="domcontentloaded")
            await page.wait_for_timeout(2500)
            for seg in folder_path:
                await self._enter_folder(page, seg)
            await self._enter_folder(page, str(entry.get("name")))
            checked = 0
            for name in names:
                try:
                    ok = await page.evaluate(self._CHECK_ROW_JS, name)
                except Exception:
                    ok = False
                if ok:
                    checked += 1
                await page.wait_for_timeout(300)
            if checked == 0:
                shot = await self._debug_shot(page, "cleanup-check")
                raise XunleiError(
                    f"清理时一个小文件都没勾上，已保存截图：{shot}",
                    step="cleanup")
            if not await self._try_click_texts(page, ["删除"]):
                shot = await self._debug_shot(page, "cleanup-delete")
                raise XunleiError(
                    f"找不到「删除」按钮，已保存截图：{shot}",
                    step="cleanup")
            await page.wait_for_timeout(1200)
            await self._try_click_texts(page, ["确定", "确认", "删除"])
            await page.wait_for_timeout(2500)
            return {"ok": True, "deleted": names,
                    "note": f"已清理 {len(names)} 个小文件"}

    async def add_offline_task(
        self,
        magnet: str,
        folder: str = "",
        folder_path: list[str] | None = None,
    ) -> dict:
        """在迅雷网盘里提交一个磁力离线任务，可选先进入目标文件夹。

        folder_path 是逐级文件夹名（如 ["电影", "2024"]）；不给时把
        单个 folder 当作一级文件夹名，保持旧调用兼容。
        """
        segments = list(folder_path) if folder_path else (
            [folder] if folder else [])
        async with self._lock:
            page = await self._ensure_page()
            await page.goto(PAN_URL, wait_until="domcontentloaded")
            await page.wait_for_timeout(2500)

            logged_in, detail = await self._detect_login(page)
            if not logged_in:
                shot = await self._debug_shot(page, "not-logged-in")
                raise XunleiError(
                    f"未登录迅雷网盘（{detail}），请先扫码登录。"
                    f"已保存页面截图：{shot}",
                    step="login",
                    screenshot=shot,
                )

            for seg in segments:
                await self._enter_folder(page, seg)

            await self._open_add_dialog(page)

            if not await self._fill_magnet(page, magnet):
                shot = await self._debug_shot(page, "fill-magnet")
                raise XunleiError(
                    f"找不到磁力链接输入框，已保存页面截图：{shot}",
                    step="fill-magnet",
                    screenshot=shot,
                )

            await self._click_first_text(
                page, CONFIRM_TEXTS, "confirm-add")
            await page.wait_for_timeout(3000)

            message = await self._read_result(page)
            return {
                "ok": True,
                "message": message or "离线任务已提交",
                "folder": "/".join(segments) if segments else "根目录",
            }


# 全局单例
client = XunleiClient()
