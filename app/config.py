"""全局配置：全部来自环境变量，见 .env.example。"""

import os
from pathlib import Path

# 服务监听端口（容器内）
PORT = int(os.getenv("PORT", "7280"))

# 数据目录：保存浏览器登录 profile、调试截图等，映射到宿主机卷 /data
DATA_DIR = Path(os.getenv("DATA_DIR", "/data"))
PROFILE_DIR = DATA_DIR / "profile"
DEBUG_DIR = DATA_DIR / "debug"

# 数据库目录：转存记录的 SQLite 文件，宿主机上是 ./data/db/transfers.db
DB_DIR = DATA_DIR / "db"
DB_PATH = DB_DIR / "transfers.db"

# 迅雷登录 token 文件：登录成功后 access/refresh token 存这里，
# 容器重启不用重新登录，过期自动刷新
TOKEN_PATH = DB_DIR / "xunlei_token.json"

# 迅雷账号密码：只从环境变量读（写在服务器自己的 .env 里），
# 不经过网页表单、不进数据库。用户名填手机号时注意 OpenList
# 官方文档的规则：首次登录（触发短信验证之前）先用不带 +86 的
# 11 位裸号；短信验证完成后程序会自动切换为 +86 形式并保存，
# 之后一直用 +86 形式登录。
XUNLEI_USERNAME = os.getenv("XUNLEI_USERNAME", "").strip()
XUNLEI_PASSWORD = os.getenv("XUNLEI_PASSWORD", "")

# 信任密钥：一般留空。首次登录触发短信验证时，程序会把验证数据
# 里的 creditkey 自动存进 token 文件、验证完点「重新登录」即可；
# 只有自动保存失效时才需要手动把 creditkey 填到这里。
XUNLEI_CREDIT_KEY = os.getenv("XUNLEI_CREDIT_KEY", "").strip()

# 磁力搜索数据源基址，URL 中用 {query} 作为关键词占位符。
# 默认使用无极磁力（ØMagnet）：搜索页 → 挑文件最大的结果进详情页 → 提取 magnet。
# 该站域名会轮换，失效时到官方发布页 https://cili.st/ 查最新域名，
# 然后用环境变量 MAGNET_SEARCH_BASE 覆盖即可，例如：
#   MAGNET_SEARCH_BASE=https://0cili.eu/search?q={query}
# 显式设置为空字符串则禁用搜索：此时只能直接粘贴磁力链接。
MAGNET_SEARCH_BASE = os.getenv(
    "MAGNET_SEARCH_BASE", "https://0cili.eu/search?q={query}"
).strip()

# 默认目标文件夹（网盘内的文件夹名）；留空表示根目录。
# 界面里填写的目标文件夹优先于此默认值。
TARGET_FOLDER = os.getenv("TARGET_FOLDER", "").strip()
