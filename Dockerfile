FROM python:3.12-slim

LABEL org.opencontainers.image.title="GhubFreeBox" \
      org.opencontainers.image.description="开源项目 Release 追踪与 APK 自动下载" \
      org.opencontainers.image.version="1.0.13"

# /config = 数据库与配置，/data = apk 存放，两个都靠挂载进来（1.0.11 起）
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    TZ=Asia/Shanghai \
    APP_DATA=/config \
    APP_DOWNLOAD_ROOT=/data \
    APP_PORT=28899

WORKDIR /app
COPY app/ /app/

RUN useradd -r -u 10001 -m appuser \
 && mkdir -p /config /data \
 && chown -R 10001:10001 /app /config /data

USER 10001
EXPOSE 28899

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python3 -c "import os,urllib.request;urllib.request.urlopen('http://127.0.0.1:'+os.environ.get('APP_PORT','28899')+'/api/health',timeout=3)"

CMD ["python3", "/app/main.py", "--port", "28899", "--data", "/config"]
