FROM python:3.12-slim

ARG WEBSOCKETS_VERSION=12.0

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    OCPP_BIND=0.0.0.0 \
    OCPP_PORT=8080

RUN pip install --no-cache-dir "websockets==${WEBSOCKETS_VERSION}"

WORKDIR /app
COPY ocpp_proxy.py selftest.py ./

# Debian already ships a "proxy" account (uid 13), so create our own and keep
# the id explicit for the Kubernetes securityContext.
RUN set -eux; \
    if ! getent passwd 10001 >/dev/null; then \
        useradd --system --uid 10001 --home-dir /app --shell /usr/sbin/nologin ocppproxy; \
    fi; \
    chown -R 10001:10001 /app
USER 10001

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
    CMD ["python", "-c", "import os,urllib.request;urllib.request.urlopen('http://127.0.0.1:'+os.environ.get('OCPP_PORT','8080')+os.environ.get('OCPP_HEALTH_PATH','/healthz'),timeout=2).read()"]

ENTRYPOINT ["python", "ocpp_proxy.py"]
