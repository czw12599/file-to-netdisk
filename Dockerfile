# 基础镜像走 DaoCloud 国内直连（镜像 Docker Hub），不依赖 Docker 守护进程的镜像源配置
FROM docker.m.daocloud.io/library/python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY app ./app

# 登录 token 与转存记录数据库保存在数据卷 /data 里
VOLUME ["/data"]

EXPOSE 7280

CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-7280}"]
