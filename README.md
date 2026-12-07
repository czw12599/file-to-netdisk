# 文件一键转成网盘（file-to-netdisk）

在网页界面输入番号 / 关键词，或直接粘贴磁力链接，点「一键转存」，
程序自动解析出磁力链接，再通过迅雷的账号接口把离线下载任务添加到
你的迅雷网盘目录里。全程只需要一个 Docker 容器，不用开浏览器、不用扫码。

登录方式参考 OpenList / AList 的迅雷网盘驱动（Thunder driver）：
账号密码登录换 token，再带 token 调网盘文件接口提交离线任务。

## 功能

- 中文 Web 界面：输入框、目标文件夹、一键转存、登录状态、任务日志
- 迅雷账号密码登录：账号密码只写在服务器自己的 `.env` 里，
  登录 token 保存在数据卷中，过期自动刷新，不用反复登录
- 磁力解析：粘贴磁力链接直接用；输入番号 / 关键词则去无极磁力
  （ØMagnet）搜索，在结果里挑文件最大的那条，进详情页取磁力链接
  （数据源可配置替换）
- 转存：调迅雷网盘接口提交离线任务，可指定目标文件夹
  （支持 `a/b/c` 多级路径，不存在的文件夹会自动新建）
- 转存记录：每次转存（成功或失败）都记入本地数据库
  `./data/db/transfers.db`（SQLite），网页上能看最近记录

## 部署

前置：已安装 Docker（含 docker compose 插件）。

一键安装（重复运行同一条命令即更新到最新版，登录数据不丢）：

```bash
curl -fsSL https://raw.githubusercontent.com/czw12599/file-to-netdisk/main/install.sh | bash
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

## 首次使用：配置账号密码登录

**直接在网页上操作，不用改服务器文件：**

1. 打开网页，在「迅雷账号」卡片里填迅雷账号和密码，点
   「保存账号密码」。账号密码只存放在本机
   `./data/db/xunlei_token.json`（权限 600），不会发到别处；
2. 用户名是手机号时，**首次登录先填不带 `+86` 的 11 位裸号**
   （这是 OpenList 官方文档的规则：获取验证码之前不带区号，
   验证完成后程序会自动切换成 `+86` 形式）；邮箱、用户名也可以；
3. 点「登录 / 重新登录」。首次登录一般会先触发短信验证（见下），
   完成后状态变为「已登录」即可开始转存。登录 token 同样保存在
   `xunlei_token.json` 里，容器重启、升级都不用重新登录。

也可以用 `.env` 配置账号密码（`XUNLEI_USERNAME` /
`XUNLEI_PASSWORD`，改后需重启容器）；网页保存的优先于 `.env`。

**短信验证**（首次登录的正常流程，与 OpenList 文档一致）：
验证页面链接单独打开是空白的（迅雷那边的问题），只能走控制台
流程。页面会给出一整行 `reviewCb(...)` 命令：整行复制 → 打开
[i.xunlei.com/xlcaptcha/android.html](https://i.xunlei.com/xlcaptcha/android.html)
（reviewCb 只在这个页面里有，不是迅雷首页）按 Ctrl+Shift+J
进控制台粘贴回车 → 页面出现短信验证框，完成後在控制台找
`VERTIFY_SUCC_FUNC` 那一行输出的 `creditkey` → 回本页粘贴保存
（程序会自动把用户名切换为 `+86` 形式）→ 再点一次
「登录 / 重新登录」。注意不要短时间内反复
登录/验证，迅雷会临时限制；反复失败时点页面上的「重置验证
状态」清掉旧 creditkey、把用户名切回裸号，再重新生成。

## 使用

1. 在输入框填番号 / 关键词（默认去无极磁力 ØMagnet 搜索，挑文件最大的那条），
   或直接粘贴 `magnet:?xt=urn:btih:…` 磁力链接；
2. 目标文件夹可空（空 = 网盘根目录），填了就转存到该文件夹
   （不存在会自动新建，支持 `电影/2026` 这样的多级路径）；
3. 点「一键转存」，结果和失败原因会显示在任务日志区。

## 配置（环境变量）

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `PORT` | `7280` | 服务端口 |
| `XUNLEI_USERNAME` | 空 | 迅雷账号（可选，也可在网页里保存，网页的优先）：手机号（首次登录用不带 +86 的裸号，验证后程序自动切换 +86 形式）/ 邮箱 / 用户名 |
| `XUNLEI_PASSWORD` | 空 | 迅雷密码（可选，同上） |
| `XUNLEI_CREDIT_KEY` | 空 | 信任密钥，一般留空（短信验证的 creditkey 在网页界面粘贴保存即可） |
| `MAGNET_SEARCH_BASE` | `https://0cili.eu/search?q={query}` | 磁力搜索数据源（默认无极磁力 ØMagnet），URL 中用 `{query}` 作关键词占位符；该站域名会轮换，失效时到官方发布页 https://cili.st/ 查新域名后改这里；显式设为空则禁用搜索、只能粘贴磁力链接 |
| `TARGET_FOLDER` | 空 | 默认目标文件夹名；界面里填的优先 |
| `DATA_DIR` | `/data` | 数据目录（容器内），保存数据库与登录 token |

## 接口说明

| 方法与路径 | 说明 |
| --- | --- |
| `GET /` | Web 界面 |
| `GET /api/health` | 健康检查 |
| `GET /api/login/status` | 登录状态：`{logged_in, configured, detail}`，触发验证时带 `need_verify` 和 `review_url` |
| `POST /api/login` | 用已保存的账号密码登录迅雷，返回同上结构 |
| `POST /api/login/credentials` | 在网页保存迅雷账号密码：`{"username": "...", "password": "..."}`，只存本机、优先于 .env，保存后旧登录态作废 |
| `POST /api/login/creditkey` | 保存短信验证的 creditkey：`{"credit_key": "..."}`，并自动把用户名切换为 +86 形式 |
| `POST /api/transfer` | 一键转存，请求体 `{"input": "番号/关键词/磁力链接", "folder": "目标文件夹（可空）"}`；返回 `{ok, stage, message, magnet, name, folder}`，`ok=false` 时看 `stage`（`resolve` = 解析阶段，`config` = 未配置账号，`login` = 登录失败，`verify` = 需要验证，其余为接口调用阶段）和 `message` |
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
    └── xunlei.py     # 迅雷接口客户端（账号密码登录/离线下载）
```

运行数据在宿主机 `./data/db/` 下：`transfers.db` 存每次转存的记录，
`xunlei_token.json` 存登录 token（权限 600，不要外传）。

## 注意事项

- 构建用的下载源均为国内直连镜像：基础镜像走 DaoCloud、
  pip 走清华源、代码拉取优先 ghfast.top。
- 本项目用的登录与离线下载接口，是迅雷 App 在用的接口
  （实现参考 OpenList / AList 的迅雷驱动），**并非迅雷公开的官方
  接口**。迅雷调整接口后可能失效，届时需要跟着上游驱动更新。
- 这样登录可能与手机迅雷 App **互踢下线**（迅雷的设备登录策略），
  属正常现象；被踢后在本页面点一次「登录 / 重新登录」即可。
- 首次登录可能触发短信验证，按「首次使用」一节的说明处理；
  频繁登录失败时先停一停，避免账号被风控。
- 解析数据源默认为无极磁力（ØMagnet），通过 `MAGNET_SEARCH_BASE`
  配置、可随时替换；解析逻辑在 `app/resolver.py`（搜索页 → 详情页
  两步提取），拿不到结果会明确报错「未解析到磁力链接」，不会假装成功。
- 接口调用是串行执行的：同一时间只处理一个登录 / 转存任务，
  单次任务通常几秒内完成。
- 本项目仅供个人学习与自用，请遵守迅雷网盘服务条款及当地法律法规，
  不要用于侵权内容的传播。
