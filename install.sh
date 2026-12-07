#!/usr/bin/env bash
# 文件一键转成网盘（file-to-netdisk）一键安装 / 更新脚本
# 用法：curl -fsSL https://raw.githubusercontent.com/czw12599/file-to-netdisk/main/install.sh | bash
# 重复运行同一条命令 = 更新到最新版并重建容器（登录数据在 ./data 里，不会丢）
set -e

REPO_URL="https://github.com/czw12599/file-to-netdisk.git"
DIR="${INSTALL_DIR:-$HOME/file-to-netdisk}"
PORT="${PORT:-7280}"

echo "==> 检查 Docker ..."
if ! command -v docker >/dev/null 2>&1; then
  echo "未检测到 Docker。请先安装 Docker："
  echo "  curl -fsSL https://get.docker.com | sh"
  echo "装好后重新运行本脚本。"
  exit 1
fi
if ! docker compose version >/dev/null 2>&1; then
  echo "未检测到 docker compose 插件，请先安装后重试。"
  exit 1
fi

echo "==> 准备代码到 $DIR ..."
MIRROR_REPO="https://ghfast.top/$REPO_URL"
if [ -d "$DIR/.git" ]; then
  # 优先走国内镜像 ghfast.top，失败再直连 GitHub
  if ! git -C "$DIR" pull "$MIRROR_REPO" main; then
    echo "国内镜像拉取失败，改直连 GitHub 重试 ..."
    git -C "$DIR" pull --ff-only
  fi
elif git clone "$MIRROR_REPO" "$DIR"; then
  git -C "$DIR" remote set-url origin "$REPO_URL"
else
  git clone "$REPO_URL" "$DIR"
fi
cd "$DIR"

# 校验代码新鲜度：镜像可能缓存了旧版，缺最新功能标记就直连 GitHub 强制对齐
if ! grep -q "api/folders" app/main.py 2>/dev/null; then
  echo "镜像拉到的不是最新版，改直连 GitHub 对齐 ..."
  git fetch origin main
  git reset --hard origin/main
fi
if ! grep -q "api/folders" app/main.py 2>/dev/null; then
  echo "错误：代码仍不是最新版（缺文件夹点选功能），请把这段输出发我排查。"
  exit 1
fi
echo "代码已是最新版（带文件夹点选）。"

if [ ! -f .env ]; then
  cp .env.example .env
  echo "已生成 .env（默认端口 7280、默认数据源无极磁力，一般不用改）"
fi

# 预建本地数据目录：profile 登录态、debug 截图、db 数据库（转存记录）
mkdir -p data/profile data/debug data/db
echo "数据目录已就绪：$DIR/data（数据库文件 data/db/transfers.db）"

echo "==> 构建并启动容器（首次构建要下载 Chromium，需要几分钟）..."
docker compose up -d --build

IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
echo ""
echo "完成！打开浏览器访问：http://${IP:-<服务器IP>}:${PORT}"
echo "首次使用先点「登录迅雷（扫码）」，用手机迅雷 App 扫码登录。"
