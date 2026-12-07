FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

WORKDIR /app

# 中文字体：保证扫码截图、页面截图里的中文正常显示
RUN apt-get update \
    && apt-get install -y --no-install-recommends fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
# playwright install --with-deps 会一并装好 Chromium 及其系统依赖
RUN pip install -r requirements.txt \
    && playwright install --with-deps chromium

COPY app ./app

# 登录 profile 与调试截图保存在数据卷 /data 里
VOLUME ["/data"]

EXPOSE 7280

CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-7280}"]
