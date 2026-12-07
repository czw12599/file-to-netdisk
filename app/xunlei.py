"""迅雷网盘接口客户端（账号密码登录、离线下载）。

登录方式参考 OpenList / AList 的迅雷网盘驱动（Thunder driver）源码，
不走网页、不扫码，直接调迅雷 App 用的账号接口：

1. v3 核心登录（xluser.core.login/v3/login）用账号密码换 sessionID；
2. shield/captcha/init 取验证码 token；
3. auth/signin/token 用 sessionID 换 access_token / refresh_token；
4. 之后带 token 调 api-pan.xunlei.com/drive/v1 的文件接口，
   用 UPLOAD_TYPE_URL 提交磁力离线任务。

token 保存在 /data/db/xunlei_token.json，容器重启不用重新登录，
过期自动刷新、刷新失败自动重新登录。账号密码在网页上保存
（存同一个 token 文件，只在本机）或从环境变量 XUNLEI_USERNAME /
XUNLEI_PASSWORD 读取（服务器自己的 .env），网页保存的优先。

注意：这套接口是迅雷 App 在用的接口、并非公开文档接口，迅雷调整
接口后可能失效；这样登录可能与手机 App 互踢下线（迅雷的设备策略）。
首次登录若触发短信验证，会返回验证页面地址，完成验证后重新登录即可。
"""

import asyncio
import hashlib
import json
import re
import time
import urllib.parse

import httpx

from . import config

# ---- 与 OpenList 迅雷驱动一致的客户端身份参数 ----
CLIENT_ID = "Xp6vsxz_7IYVw2BB"
CLIENT_SECRET = "Xp6vsy4tN9toTVdMSpomVdXpRmES"
CLIENT_VERSION = "8.31.0.9726"
PACKAGE_NAME = "com.xunlei.downloadprovider"
USER_AGENT = (
    "ANDROID-com.xunlei.downloadprovider/8.31.0.9726 netWorkType/5G appid/40 "
    "deviceName/Xiaomi_M2004j7ac deviceModel/M2004J7AC OSVersion/12 "
    "protocolVersion/301 platformVersion/10 sdkVersion/512000 "
    "Oauth2Client/0.9 (Linux 4_14_186-perf-gddfs8vbb238b) (JAVA 0)"
)
CORE_UA = "android-ok-http-client/xl-acc-sdk/version-5.0.12.512000"
APPID = "40"
APPKEY = "34a062aaa22f906fca4fefe9fb3a3021"
# 验证码签名算法链（驱动内置，与 captcha/init 的签名规则对应）
ALGORITHMS = [
    "9uJNVj/wLmdwKrJaVj/omlQ",
    "Oz64Lp0GigmChHMf/6TNfxx7O9PyopcczMsnf",
    "Eb+L7Ce+Ej48u",
    "jKY0",
    "ASr0zCl6v8W4aidjPK5KHd1Lq3t+vBFf41dqv5+fnOd",
    "wQlozdg6r1qxh0eRmt3QgNXOvSZO6q/GXK",
    "gmirk+ciAvIgA/cxUUCema47jr/YToixTT+Q6O",
    "5IiCoM9B1/788ntB",
    "P07JH0h6qoM6TSUAK2aL9T5s2QBVeY9JWvalf",
    "+oK0AN",
]

API_URL = "https://api-pan.xunlei.com/drive/v1"
FILES_URL = API_URL + "/files"
XLUSER_BASE = "https://xluser-ssl.xunlei.com"
XLUSER_URL = XLUSER_BASE + "/v1"
CORE_LOGIN_URL = XLUSER_BASE + "/xluser.core.login/v3/login"
CAPTCHA_INIT_URL = XLUSER_URL + "/shield/captcha/init"
SIGNIN_URL = XLUSER_URL + "/auth/signin/token"
TOKEN_URL = XLUSER_URL + "/auth/token"
USER_ME_URL = XLUSER_URL + "/user/me"
REDIRECT_URI = "xlaccsdk01://xunlei.com/callback?state=harbor"

FOLDER_KIND = "drive#folder"
FILE_KIND = "drive#file"
UPLOAD_TYPE_URL = "UPLOAD_TYPE_URL"

EMAIL_RE = re.compile(r"\w+([-+.]\w+)*@\w+([-.]\w+)*\.\w+([-.]\w+)*")


def _md5(text: str) -> str:
    return hashlib.md5(text.encode("utf-8")).hexdigest()


def _action_of(method: str, url: str) -> str:
    """与驱动 GetAction 一致：METHOD:/url/path（不含 query）。"""
    return f"{method}:{urllib.parse.urlparse(url).path}"


def _mask_username(username: str) -> str:
    """账号打码展示（如 +861****7427），只用于状态接口回显。"""
    if not username:
        return ""
    if "@" in username:
        name, _, domain = username.partition("@")
        return (name[:2] + "***@" + domain) if len(name) > 2 else ("***@" + domain)
    if len(username) > 7:
        return username[:4] + "****" + username[-4:]
    return username[:2] + "****"


class XunleiError(Exception):
    """迅雷接口调用失败。step 表示卡在哪一步。"""

    def __init__(self, message: str, step: str | None = None,
                 screenshot: str | None = None):
        super().__init__(message)
        self.step = step
        self.screenshot = screenshot


class XunleiVerifyError(XunleiError):
    """登录需要人工验证（短信验证 / 人机验证）。

    review_url 是验证页面地址（已按驱动规则拼好 deviceid 参数）；
    review_data 是与 OpenList 驱动一致的验证数据（creditkey /
    reviewurl / deviceid / devicesign），按官方文档流程在
    i.xunlei.com 控制台用 reviewCb(验证数据) 完成短信验证后，
    控制台会给出最终的 creditkey，填回程序即可继续登录。
    """

    def __init__(self, message: str, review_url: str = "",
                 credit_key: str = "", review_data: dict | None = None):
        super().__init__(message, step="verify")
        self.review_url = review_url
        self.credit_key = credit_key
        self.review_data = review_data or {}


class XunleiClient:
    """迅雷接口客户端：全局共用一个实例，所有操作串行执行。"""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        # trust_env=False：不读环境里的代理变量（格式异常会让 httpx
        # 构造客户端时直接抛错），本客户端固定直连迅雷接口
        self._http = httpx.AsyncClient(
            timeout=30, follow_redirects=True, trust_env=False
        )
        self._username = config.XUNLEI_USERNAME
        self._password = config.XUNLEI_PASSWORD
        # 与驱动一致：设备 ID = md5(用户名 + 密码)
        self._device_id = (
            _md5(self._username + self._password) if self._username else ""
        )
        self._access_token = ""
        self._refresh_token = ""
        self._token_type = "Bearer"
        self._user_id = ""
        self._captcha_token = ""
        self._credit_key = config.XUNLEI_CREDIT_KEY
        self._store_loaded = False
        # 密码是否来自网页保存（是则持久化到 token 文件、优先于 .env）
        self._password_from_ui = False

    # ---------- token 持久化 ----------

    def _load_store(self) -> None:
        if self._store_loaded:
            return
        self._store_loaded = True
        try:
            data = json.loads(config.TOKEN_PATH.read_text("utf-8"))
        except Exception:
            return
        self._access_token = data.get("access_token", "")
        self._refresh_token = data.get("refresh_token", "")
        self._token_type = data.get("token_type", "Bearer")
        self._user_id = data.get("user_id", "")
        self._captcha_token = data.get("captcha_token", "")
        if not self._credit_key:
            self._credit_key = data.get("credit_key", "")
        # 网页保存的账号密码优先于 .env；短信验证后自动切换的
        # +86 用户名也存在这里（见 set_credentials / set_credit_key）
        creds_changed = False
        if data.get("password"):
            self._password = data["password"]
            self._password_from_ui = True
            creds_changed = True
        if data.get("username"):
            self._username = data["username"]
            creds_changed = True
        if creds_changed and self._username:
            self._device_id = _md5(self._username + self._password)

    def _save_store(self) -> None:
        try:
            config.DB_DIR.mkdir(parents=True, exist_ok=True)
            payload = {
                "access_token": self._access_token,
                "refresh_token": self._refresh_token,
                "token_type": self._token_type,
                "user_id": self._user_id,
                "captcha_token": self._captcha_token,
                "credit_key": self._credit_key,
                "username": self._username,
                # 只有网页保存的密码才落盘；.env 的密码不往文件里抄
                "password": self._password if self._password_from_ui else "",
            }
            tmp = config.TOKEN_PATH.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload), "utf-8")
            tmp.replace(config.TOKEN_PATH)
            try:
                config.TOKEN_PATH.chmod(0o600)
            except Exception:
                pass
        except Exception:
            pass  # 保存失败不阻断主流程，下次操作会重新登录

    @property
    def configured(self) -> bool:
        return bool(self._username and self._password)

    async def close(self) -> None:
        await self._http.aclose()

    # ---------- 签名 ----------

    def _device_sign(self) -> str:
        """与驱动 generateDeviceSign 一致。"""
        base = f"{self._device_id}{PACKAGE_NAME}{APPID}{APPKEY}"
        sha1_hex = hashlib.sha1(base.encode("utf-8")).hexdigest()
        return f"div101.{self._device_id}{_md5(sha1_hex)}"

    def _captcha_sign(self) -> tuple[str, str]:
        """与驱动 GetCaptchaSign 一致，返回 (timestamp, sign)。"""
        timestamp = str(int(time.time() * 1000))
        s = CLIENT_ID + CLIENT_VERSION + PACKAGE_NAME + self._device_id + timestamp
        for algorithm in ALGORITHMS:
            s = _md5(s + algorithm)
        return timestamp, "1." + s

    # ---------- 基础请求 ----------

    def _base_headers(self, user_agent: str = USER_AGENT) -> dict:
        return {
            "user-agent": user_agent,
            "accept": "application/json;charset=UTF-8",
            "x-device-id": self._device_id,
            "x-client-id": CLIENT_ID,
            "x-client-version": CLIENT_VERSION,
        }

    @staticmethod
    def _error_of(data) -> dict | None:
        """按驱动 ErrResp 的规则判断响应是否为错误。"""
        if not isinstance(data, dict):
            return None
        code = data.get("error_code") or 0
        msg = data.get("error") or ""
        desc = data.get("error_description") or ""
        if msg == "success":
            return None
        if code or msg or desc:
            return {"code": code, "msg": msg, "desc": desc}
        return None

    def _raise_if_error(self, data, step: str) -> None:
        """登录类请求的统一错误处理：短信验证转 XunleiVerifyError。"""
        if isinstance(data, dict) and data.get("error") == "review_panel":
            # 注意：这里只把响应里的 creditkey 放进验证数据展示，
            # 不自动存下来当正式密钥用——正式 creditkey 是用户在
            # i.xunlei.com 完成短信验证后从控制台拿到的那个，
            # 提前存下响应里的值反而会让后续验证数据对不上
            # （OpenList 也是这样处理的）。
            credit_key = data.get("creditkey", "")
            device_sign = self._device_sign()
            review_url = data.get("reviewurl", "")
            if review_url:
                review_url += "&deviceid=" + device_sign
            # 与驱动 ReviewData 一致的验证数据（文档的 reviewCb 流程要用）
            review_data = {
                "creditkey": credit_key,
                "reviewurl": review_url,
                "deviceid": device_sign,
                "devicesign": device_sign,
            }
            raise XunleiVerifyError(
                "本次登录触发了迅雷短信验证：复制页面上那一整行验证"
                "命令完成验证、拿到 creditkey 填回后，再点一次"
                "「登录 / 重新登录」即可。",
                review_url=review_url,
                credit_key=credit_key,
                review_data=review_data,
            )
        err = self._error_of(data)
        if err:
            detail = err["desc"] or err["msg"] or f"错误码 {err['code']}"
            raise XunleiError(f"迅雷接口返回错误：{detail}", step=step)

    async def _request_json(self, method: str, url: str, *,
                            json_body=None, params=None,
                            headers: dict | None = None):
        try:
            resp = await self._http.request(
                method, url, json=json_body, params=params, headers=headers
            )
        except httpx.HTTPError as exc:
            raise XunleiError(f"请求迅雷接口失败：{exc}", step="network") from exc
        try:
            return resp.json()
        except Exception:
            raise XunleiError(
                f"迅雷接口返回了无法解析的响应（HTTP {resp.status_code}）",
                step="network",
            )

    # ---------- 登录流程（与驱动 Login 一致） ----------

    async def _core_login(self) -> str:
        """v3 核心登录，返回 sessionID。"""
        body = {
            "protocolVersion": "301",
            "sequenceNo": "1000012",
            "platformVersion": "10",
            "isCompressed": "0",
            "appid": APPID,
            "clientVersion": CLIENT_VERSION,
            "peerID": "00000000000000000000000000000000",
            "appName": "ANDROID-com.xunlei.downloadprovider",
            "sdkVersion": "512000",
            "devicesign": self._device_sign(),
            "netWorkType": "WIFI",
            "providerName": "NONE",
            "deviceModel": "M2004J7AC",
            "deviceName": "Xiaomi_M2004j7ac",
            "osVersion": "12",
            "creditkey": self._credit_key,
            "hl": "zh-CN",
            "userName": self._username,
            "passWord": self._password,
            "verifyKey": "",
            "verifyCode": "",
            "isMd5Pwd": "0",
        }
        data = await self._request_json(
            "POST", CORE_LOGIN_URL, json_body=body,
            headers=self._base_headers(CORE_UA),
        )
        self._raise_if_error(data, "login")
        if isinstance(data, dict) and data.get("creditkey"):
            self._credit_key = data["creditkey"]
        session_id = (data or {}).get("sessionID", "")
        if not session_id:
            desc = ""
            if isinstance(data, dict):
                desc = data.get("errorDesc") or data.get("error_description") or ""
            raise XunleiError(
                f"核心登录未返回 sessionID{('：' + desc) if desc else ''}",
                step="login",
            )
        return session_id

    async def _captcha_init(self, action: str, metas: dict) -> None:
        body = {
            "action": action,
            "captcha_token": self._captcha_token,
            "client_id": CLIENT_ID,
            "device_id": self._device_id,
            "meta": metas,
            "redirect_uri": REDIRECT_URI,
        }
        data = await self._request_json(
            "POST", CAPTCHA_INIT_URL, json_body=body,
            headers=self._base_headers(),
        )
        self._raise_if_error(data, "captcha")
        if isinstance(data, dict) and data.get("url"):
            raise XunleiVerifyError(
                "迅雷要求完成人机验证：打开验证页面完成后，"
                "再点一次「登录 / 重新登录」。",
                review_url=data["url"],
            )
        token = (data or {}).get("captcha_token", "")
        if not token:
            raise XunleiError("验证码 token 获取失败（返回为空）", step="captcha")
        self._captcha_token = token
        self._save_store()

    async def _captcha_for_login(self) -> None:
        username = self._username
        if EMAIL_RE.search(username):
            metas = {"email": username}
        elif 11 <= len(username) <= 18:
            metas = {"phone_number": username}
        else:
            metas = {"username": username}
        await self._captcha_init(_action_of("POST", SIGNIN_URL), metas)

    async def _captcha_at_login(self, action: str) -> None:
        timestamp, sign = self._captcha_sign()
        metas = {
            "client_version": CLIENT_VERSION,
            "package_name": PACKAGE_NAME,
            "user_id": self._user_id,
            "timestamp": timestamp,
            "captcha_sign": sign,
        }
        await self._captcha_init(action, metas)

    def _apply_token(self, data: dict) -> None:
        self._access_token = data.get("access_token", "")
        self._refresh_token = data.get("refresh_token", "")
        self._token_type = data.get("token_type", "Bearer") or "Bearer"
        self._user_id = data.get("user_id", "") or self._user_id
        self._save_store()

    async def _signin(self, session_id: str) -> None:
        body = {
            "client_id": CLIENT_ID,
            "client_secret": CLIENT_SECRET,
            "provider": "access_end_point_token",
            "signin_token": session_id,
        }
        data = await self._request_json(
            "POST", SIGNIN_URL, json_body=body, headers=self._base_headers()
        )
        self._raise_if_error(data, "login")
        if not (data or {}).get("access_token"):
            raise XunleiError("登录未返回 access_token", step="login")
        self._apply_token(data)

    async def _refresh_tokens(self) -> None:
        body = {
            "grant_type": "refresh_token",
            "refresh_token": self._refresh_token,
            "client_id": CLIENT_ID,
            "client_secret": CLIENT_SECRET,
        }
        data = await self._request_json(
            "POST", TOKEN_URL, json_body=body, headers=self._base_headers()
        )
        self._raise_if_error(data, "refresh")
        if not (data or {}).get("refresh_token"):
            raise XunleiError("刷新 token 失败（未返回新 token）", step="refresh")
        self._apply_token(data)

    async def _full_login(self) -> None:
        if not self.configured:
            raise XunleiError(
                "未设置迅雷账号：请在网页的「迅雷账号」卡片里填账号密码"
                "保存，或在服务器的 .env 里填写 XUNLEI_USERNAME / "
                "XUNLEI_PASSWORD 后重启容器。",
                step="config",
            )
        session_id = await self._core_login()
        await self._captcha_for_login()
        await self._signin(session_id)

    async def _ensure_token(self) -> None:
        self._load_store()
        if self._access_token:
            return
        if self._refresh_token:
            try:
                await self._refresh_tokens()
                return
            except XunleiError:
                pass  # 刷新失败就走完整登录
        await self._full_login()

    # ---------- 带鉴权的接口请求（与驱动 Request 的重试规则一致） ----------

    async def _auth_request(self, method: str, url: str, *,
                            json_body=None, params=None):
        for attempt in range(3):
            await self._ensure_token()
            headers = self._base_headers()
            headers["Authorization"] = f"{self._token_type} {self._access_token}"
            headers["X-Captcha-Token"] = self._captcha_token
            data = await self._request_json(
                method, url, json_body=json_body, params=params, headers=headers
            )
            err = self._error_of(data)
            if err is None:
                return data
            code = err["code"]
            if code == 9 and attempt < 2:
                # 验证码 token 过期：按驱动规则刷新后重试
                await self._captcha_at_login(_action_of(method, url))
                continue
            if code in (4122, 4121, 10, 16) and attempt < 2:
                # 登录态失效：先刷新 token，失败则重新登录，再重试
                try:
                    await self._refresh_tokens()
                except XunleiError:
                    await self._full_login()
                continue
            detail = err["desc"] or err["msg"] or f"错误码 {code}"
            raise XunleiError(f"迅雷接口返回错误：{detail}", step="api")
        raise XunleiError("迅雷接口多次重试后仍失败", step="api")

    # ---------- 对外接口 ----------

    async def set_credentials(self, username: str, password: str) -> dict:
        """在网页上保存迅雷账号密码（存本机 token 文件，优先于 .env）。

        保存后旧登录态全部作废，下一次登录用新账号重新走流程；
        设备 ID 随账号密码重算（与驱动规则一致）。
        """
        async with self._lock:
            self._load_store()
            username = username.strip()
            password = password.strip()
            if not username or not password:
                return {"ok": False, "message": "账号和密码都不能为空"}
            self._username = username
            self._password = password
            self._password_from_ui = True
            self._device_id = _md5(username + password)
            self._access_token = ""
            self._refresh_token = ""
            self._captcha_token = ""
            self._user_id = ""
            self._credit_key = config.XUNLEI_CREDIT_KEY
            self._save_store()
            return {"ok": True, "username_masked": _mask_username(username)}

    async def set_credit_key(self, credit_key: str) -> dict:
        """保存短信验证后拿到的 creditkey（界面上粘贴提交）。

        按 OpenList 官方文档的流程：验证完成后用户名要切换成带
        +86 的形式。如果当前用户名是 11 位裸手机号，这里自动切换
        并持久化（存进 token 文件），设备 ID 随之重算。
        """
        async with self._lock:
            self._load_store()
            self._credit_key = credit_key.strip()
            switched = False
            if re.fullmatch(r"1\d{10}", self._username):
                self._username = "+86" + self._username
                self._device_id = _md5(self._username + self._password)
                switched = True
            self._save_store()
            return {"ok": True, "username_switched": switched}

    @staticmethod
    def _review_call(review_data: dict) -> str:
        """把验证数据拼成一整行 reviewCb(...) 命令，方便整行复制粘贴。"""
        if not review_data:
            return ""
        return "reviewCb(" + json.dumps(review_data, ensure_ascii=False) + ")"

    async def reset_verify_state(self) -> dict:
        """重置验证状态，回到「干净」的验证前状态。

        清掉 creditkey、验证码 token 和登录态；用户名如果是 +86
        形式则切回 11 位裸号（设备 ID 随之重算）。反复验证失败、
        或者之前自动存下的旧 creditkey 让验证数据对不上时用：
        OpenList 的经验是信用密钥和验证码都为空时生成的验证
        数据才是对的。
        """
        async with self._lock:
            self._load_store()
            self._credit_key = config.XUNLEI_CREDIT_KEY
            self._captcha_token = ""
            self._access_token = ""
            self._refresh_token = ""
            self._user_id = ""
            switched_back = False
            m = re.fullmatch(r"\+86(1\d{10})", self._username)
            if m:
                self._username = m.group(1)
                self._device_id = _md5(self._username + self._password)
                switched_back = True
            self._save_store()
            return {
                "ok": True,
                "username_masked": _mask_username(self._username),
                "switched_back": switched_back,
            }

    async def login(self) -> dict:
        """主动完整登录一次（界面上的「登录 / 重新登录」按钮）。"""
        async with self._lock:
            self._load_store()
            try:
                await self._full_login()
            except XunleiVerifyError as exc:
                return {
                    "logged_in": False,
                    "configured": self.configured,
                    "need_verify": True,
                    "review_url": exc.review_url,
                    "review_data": exc.review_data,
                    "review_call": self._review_call(exc.review_data),
                    "detail": str(exc),
                }
            except XunleiError as exc:
                return {
                    "logged_in": False,
                    "configured": self.configured,
                    "detail": str(exc),
                }
            return {
                "logged_in": True,
                "configured": True,
                "username_masked": _mask_username(self._username),
                "detail": "已登录迅雷网盘",
            }

    async def login_status(self) -> dict:
        async with self._lock:
            self._load_store()
            if not self.configured and not self._access_token \
                    and not self._refresh_token:
                return {
                    "logged_in": False,
                    "configured": False,
                    "detail": "未设置迅雷账号：在下方填账号密码保存即可，"
                              "或在服务器的 .env 里填写 "
                              "XUNLEI_USERNAME / XUNLEI_PASSWORD 后重启容器",
                }
            try:
                await self._auth_request("GET", USER_ME_URL)
            except XunleiVerifyError as exc:
                return {
                    "logged_in": False,
                    "configured": self.configured,
                    "need_verify": True,
                    "review_url": exc.review_url,
                    "review_data": exc.review_data,
                    "review_call": self._review_call(exc.review_data),
                    "detail": str(exc),
                }
            except XunleiError as exc:
                return {
                    "logged_in": False,
                    "configured": self.configured,
                    "detail": str(exc),
                }
            return {
                "logged_in": True,
                "configured": True,
                "username_masked": _mask_username(self._username),
                "detail": "已登录迅雷网盘",
            }

    # ---------- 文件夹与离线下载 ----------

    async def _list_children(self, parent_id: str) -> list[dict]:
        files: list[dict] = []
        page_token = ""
        while True:
            params = {
                "space": "",
                "__type": "drive",
                "refresh": "true",
                "__sync": "true",
                "parent_id": parent_id,
                "page_token": page_token,
                "with_audit": "true",
                "limit": "100",
                "filters": '{"phase":{"eq":"PHASE_TYPE_COMPLETE"},'
                           '"trashed":{"eq":false}}',
            }
            data = await self._auth_request("GET", FILES_URL, params=params)
            files.extend((data or {}).get("files", []))
            page_token = (data or {}).get("next_page_token", "")
            if not page_token:
                return files

    async def _resolve_folder_id(self, folder: str) -> str:
        """按名字逐级找文件夹（支持 a/b/c 路径），不存在的自动新建。"""
        parent_id = ""
        for name in [p for p in folder.split("/") if p.strip()]:
            name = name.strip()
            found = ""
            for item in await self._list_children(parent_id):
                if item.get("kind") == FOLDER_KIND and item.get("name") == name:
                    found = item.get("id", "")
                    break
            if not found:
                data = await self._auth_request(
                    "POST", FILES_URL,
                    json_body={
                        "kind": FOLDER_KIND,
                        "name": name,
                        "parent_id": parent_id,
                        "space": "",
                    },
                )
                found = (data or {}).get("id", "")
                if not found:  # 创建响应没带 id 时再列一次目录找
                    for item in await self._list_children(parent_id):
                        if item.get("kind") == FOLDER_KIND \
                                and item.get("name") == name:
                            found = item.get("id", "")
                            break
                if not found:
                    raise XunleiError(
                        f"目标文件夹「{name}」创建失败", step="folder"
                    )
            parent_id = found
        return parent_id

    async def add_offline_task(self, magnet: str, folder: str = "",
                               name: str = "") -> dict:
        """提交一个磁力离线任务到迅雷网盘（可选目标文件夹）。"""
        async with self._lock:
            parent_id = ""
            if folder:
                parent_id = await self._resolve_folder_id(folder)
            data = await self._auth_request(
                "POST", FILES_URL,
                json_body={
                    "kind": FILE_KIND,
                    "name": name,
                    "parent_id": parent_id,
                    "upload_type": UPLOAD_TYPE_URL,
                    "space": "",
                    "url": {"url": magnet},
                },
            )
            task = (data or {}).get("task") or {}
            if task.get("phase") == "PHASE_TYPE_ERROR":
                raise XunleiError(
                    task.get("message") or "迅雷离线任务创建失败",
                    step="offline",
                )
            message = task.get("message") or "离线任务已提交"
            if task.get("id"):
                message += f"（任务 ID：{task['id']}）"
            return {
                "ok": True,
                "message": message,
                "folder": folder or "根目录",
            }


# 全局单例
client = XunleiClient()
