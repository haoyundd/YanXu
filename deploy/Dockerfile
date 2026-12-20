FROM node:24-alpine@sha256:deb5d6677935319519001805859a80efb24b45a7e9e291f574809f3b938eba6f AS web
WORKDIR /web
COPY app/frontend/package*.json ./
RUN --mount=type=cache,target=/root/.npm npm ci --ignore-scripts --no-audit --no-fund
COPY app/frontend/ ./
RUN npm run build -- --base=/yanxu/

FROM python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2 AS base
FROM base AS python-deps
COPY app/requirements-lock.txt /tmp/requirements-lock.txt
RUN --mount=type=cache,target=/root/.cache/pip python -m pip install --disable-pip-version-check \
    --only-binary=:all: --no-compile --timeout=60 -r /tmp/requirements-lock.txt && python -m pip check

FROM base AS writer
# Linux 导出与版面核验需保留中文字体和无界面的 Writer。
RUN sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources \
    && apt-get -o Acquire::Retries=3 update \
    && DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::Retries=3 install -y --no-install-recommends \
       libreoffice-writer fonts-wqy-zenhei \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd -g 10001 yanxu && useradd -u 10001 -g yanxu -d /tmp --no-create-home yanxu

FROM writer
COPY --from=python-deps /usr/local/ /usr/local/
WORKDIR /srv/yanxu
COPY app/__init__.py app/server.py ./app/
COPY app/backend/ ./app/backend/
COPY --from=web /web/dist/ ./app/frontend/dist/
ENV HOME=/tmp PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 RESEARCH_APP_V5_DATA=/data \
    LANGSMITH_TRACING=false LANGCHAIN_TRACING_V2=false
USER 10001:10001
EXPOSE 8768
HEALTHCHECK --interval=30s --timeout=8s --start-period=60s --retries=3 CMD ["python","-m","app.server","--health"]
CMD ["python","-m","app.server"]
