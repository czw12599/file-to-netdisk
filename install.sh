#!/usr/bin/env bash
# Magnet to Cloud 一键安装 / 更新脚本
# 用法：curl -fsSL https://raw.githubusercontent.com/czw12599/magnet-to-cloud/main/install.sh | bash
# 重复运行同一条命令 = 更新到最新版并重建容器（登录数据在 ./data 里，不会丢）
set -e

REPO_URL="https://github.com/czw12599/magnet-to-cloud.git"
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

# 数据目录：优先放数据盘 /vol2/1000（飞牛），不占系统盘；
# .env 里已写 DATA_DIR 的以 .env 为准，不再改动
if grep -q "^DATA_DIR=" .env; then
  DATA_DIR="$(grep "^DATA_DIR=" .env | head -1 | cut -d= -f2-)"
elif [ -d /vol2/1000 ]; then
  DATA_DIR="/vol2/1000/file-to-netdisk/data"
  echo "DATA_DIR=$DATA_DIR" >> .env
  echo "数据目录设为数据盘：$DATA_DIR"
else
  DATA_DIR="$DIR/data"
fi

# 预建数据目录：profile 登录态、debug 截图、db 数据库（转存记录）
mkdir -p "$DATA_DIR/profile" "$DATA_DIR/debug" "$DATA_DIR/db"
# 旧数据还在项目 ./data 里时搬过去（保住登录态和转存记录）
if [ "$DATA_DIR" != "$DIR/data" ] && [ -d "$DIR/data" ] \
   && [ ! -f "$DATA_DIR/db/transfers.db" ]; then
  cp -a "$DIR/data/." "$DATA_DIR/" 2>/dev/null || true
  echo "已把旧数据（登录态 / 转存记录）迁移到 $DATA_DIR"
fi
echo "数据目录已就绪：$DATA_DIR（数据库文件 $DATA_DIR/db/transfers.db）"

echo "==> 拉取最新镜像并启动容器 ..."
if docker compose pull; then
  docker compose up -d
else
  echo "镜像拉取失败，改本地构建（首次构建要下载 Chromium，需要几分钟）..."
  docker compose up -d --build
fi

IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
echo ""
echo "完成！打开浏览器访问：http://${IP:-<服务器IP>}:${PORT}"
echo "首次使用先点「登录迅雷（扫码）」，用手机迅雷 App 扫码登录。"
