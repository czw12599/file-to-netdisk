# Magnet to Cloud

在网页界面输入番号 / 关键词，或直接粘贴磁力链接，点「一键转存」，
程序自动解析出磁力链接，再通过浏览器自动化把离线下载任务添加到你的
迅雷网盘目录里。全程只需要一个 Docker 容器。

## 功能

- 中文 Web 界面：输入框、目标文件夹点选、一键转存、登录状态、任务日志
- 迅雷扫码登录：登录态保存在数据卷里，登录一次长期有效
- 磁力解析：粘贴磁力链接直接用；输入番号 / 关键词则去无极磁力
  （ØMagnet）搜索，在结果里挑文件最大的那条，进详情页取磁力链接
  （数据源可配置替换）
- 转存自动化：自动走迅雷网盘网页的「云添加」流程提交离线任务，
  可指定目标文件夹；卡住时自动保存页面截图便于排查
- 转存记录：每次转存（成功或失败）都记入本地数据库
  `./data/db/transfers.db`（SQLite），网页上能看最近记录

## 部署

前置：已安装 Docker（含 docker compose 插件）。

一键安装（重复运行同一条命令即更新到最新版，登录数据不丢）：

```bash
curl -fsSL https://ghfast.top/https://raw.githubusercontent.com/czw12599/magnet-to-cloud/main/install.sh | bash
```

或手动部署：

```bash
git clone <本仓库地址> file-to-netdisk
cd file-to-netdisk
cp .env.example .env        # 按需修改，见下方「配置」
docker compose up -d --build
```

启动后访问：

```
http://<服务器IP>:7280
```

## 首次使用：扫码登录

1. 打开网页，点「登录迅雷（扫码）」，页面会显示登录二维码截图；
2. 用手机迅雷 App 扫一扫完成登录；
3. 登录成功后页面状态变为「已登录」，登录信息保存在 `./data/profile`
   里，容器重启、升级都不用重新扫码。

二维码截图约 25 秒自动刷新一次，也可以手动点「刷新二维码」。

## 使用

1. 在输入框填番号 / 关键词（默认去无极磁力 ØMagnet 搜索，挑文件最大的那条），
   或直接粘贴 `magnet:?xt=urn:btih:…` 磁力链接；
2. 目标文件夹在页面上点选：登录后文件夹列表会读出网盘里的真实
   文件夹，点文件夹逐级进入，转存就存到当前打开的这一层
   （不选 = 网盘根目录）；
3. 点「一键转存」，结果和失败原因会显示在任务日志区。

## 配置（环境变量）

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `PORT` | `7280` | 服务端口 |
| `MAGNET_SEARCH_BASE` | `https://0cili.eu/search?q={query}` | 磁力搜索数据源（默认无极磁力 ØMagnet），URL 中用 `{query}` 作关键词占位符；该站域名会轮换，失效时到官方发布页 https://cili.st/ 查新域名后改这里；显式设为空则禁用搜索、只能粘贴磁力链接 |
| `TARGET_FOLDER` | 空 | 默认目标文件夹名；界面里点选的优先 |
| `HEADLESS` | `true` | 是否无头运行 Chromium，仅本地调试时需要改 |
| `DATA_DIR` | `/data` | 数据目录（容器内），保存登录 profile 与调试截图 |

## 接口说明

| 方法与路径 | 说明 |
| --- | --- |
| `GET /` | Web 界面 |
| `GET /api/health` | 健康检查 |
| `GET /api/login/status` | 登录状态：`{logged_in, detail, url}` |
| `GET /api/login/qr` | 登录二维码截图（PNG，二维码元素截不到时返回整页截图） |
| `POST /api/login/refresh` | 刷新登录二维码 |
| `POST /api/transfer` | 一键转存，请求体 `{"input": "番号/关键词/磁力链接", "folder_path": ["目标文件夹逐级路径（可空)"]}`；另有 `GET /api/folders?path=/电影` 列出网盘文件夹；返回 `{ok, stage, message, magnet, name, folder, screenshot}`，`ok=false` 时看 `stage`（`resolve` = 解析阶段，`login` = 未登录，其余为自动化卡住的步骤名）和 `message` |
| `GET /api/history` | 最近转存记录（本地数据库），`?limit=` 条数，默认 20 |

## 目录结构

```
.
├── Dockerfile
├── docker-compose.yml
├── requirements.txt
├── .env.example
└── app/
    ├── main.py       # FastAPI 入口 + 内嵌 Web 界面
    ├── config.py     # 环境变量配置
    ├── resolver.py   # 番号/关键词 → 磁力链接（数据源可替换）
    ├── db.py         # 转存记录（本地 SQLite 数据库）
    └── xunlei.py     # 迅雷网盘网页自动化（登录/扫码/云添加）
```

运行数据在宿主机数据目录下（默认 `./data/`；装在飞牛上时一键脚本会
自动放到数据盘 `/vol2/1000/file-to-netdisk/data`，不占系统盘，也可在
`.env` 里用 `DATA_DIR` 指定）：`profile/` 是浏览器登录 profile，
`debug/` 是自动化卡住时保存的页面截图，`db/` 是数据库文件夹
（`transfers.db`，存每次转存的记录）。

## 注意事项

- 构建用的下载源均为国内直连镜像：基础镜像走 DaoCloud、pip 与
  Debian 软件源走清华、Chromium 走 npmmirror、一键脚本拉代码优先
  ghfast.top。Playwright 因此固定在 1.57.x（npmmirror 同步到的
  最新完整版本，对应的 Chromium 在镜像里有 x86_64 完整包）。

- **迅雷没有官方接口**，本项目靠 Playwright 操作网盘网页实现，
  属于网页自动化。迅雷页面改版后，按钮文案 / 页面结构变化可能导致
  自动化失效，届时对照 `data/debug/` 里的截图，调整
  `app/xunlei.py` 顶部的文案候选列表（`ADD_BUTTON_TEXTS` 等）即可。
- 操作过程中**偶尔可能遇到验证码**（滑块等），自动化无法处理，
  表现为转存卡住并留下截图；可稍后重试，或先在浏览器里正常登录一次
  网盘再回来用。
- 解析数据源默认为无极磁力（ØMagnet），通过 `MAGNET_SEARCH_BASE`
  配置、可随时替换；解析逻辑在 `app/resolver.py`（搜索页 → 详情页
  两步提取），拿不到结果会明确报错「未解析到磁力链接」，不会假装成功。
- 浏览器操作是串行执行的：同一时间只处理一个登录 / 转存任务，
  任务耗时（打开页面、提交、等反馈）通常在十几秒量级，请耐心等日志。
- 本项目仅供个人学习与自用，请遵守迅雷网盘服务条款及当地法律法规，
  不要用于侵权内容的传播。
