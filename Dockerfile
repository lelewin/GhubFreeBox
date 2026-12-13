FROM python:3.12-slim

LABEL org.opencontainers.image.title="GhubFreeBox" \
      org.opencontainers.image.description="开源项目 Release 追踪与 APK 自动下载" \
      org.opencontainers.image.version="1.0.10"

# /config = 数据库与配置，/downloads = apk 存放，两个都靠 compose 挂进来
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    TZ=Asia/Shanghai \
    APP_DATA=/config \
    APP_DOWNLOAD_ROOT=/downloads \
    APP_PORT=28899

WORKDIR /app
COPY app/ /app/

RUN useradd -r -u 10001 -m appuser \
 && mkdir -p /config /downloads \
 && chown -R 10001:10001 /app /config /downloads

USER 10001
EXPOSE 28899

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python3 -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:28899/api/health',timeout=3)"

CMD ["python3", "/app/main.py", "--port", "28899", "--data", "/config"]
