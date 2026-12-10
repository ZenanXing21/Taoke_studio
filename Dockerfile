ARG NODE_IMAGE=public.ecr.aws/docker/library/node:22-bookworm-slim
FROM ${NODE_IMAGE}

ENV LANG=C.UTF-8 \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH=/opt/studio-python/bin:$PATH \
    PLAYWRIGHT_BROWSERS_PATH=/opt/studio-browsers

WORKDIR /opt/studio

RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt/lists,sharing=locked \
    sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources \
    && printf 'Acquire::Retries "4";\n' > /etc/apt/apt.conf.d/80-retries \
    && rm -f /etc/apt/apt.conf.d/docker-clean \
    && node -p 'require("node:tls").rootCertificates.join("\n")' > /tmp/studio-apt-ca.pem \
    && apt-get -o Acquire::https::CaInfo=/tmp/studio-apt-ca.pem update \
    && apt-get -o Acquire::https::CaInfo=/tmp/studio-apt-ca.pem install -y --no-install-recommends ca-certificates python3 python3-venv ffmpeg \
    && rm /tmp/studio-apt-ca.pem \
    && python3 -m venv /opt/studio-python \
    && pip install --no-cache-dir Pillow==12.0.0 pypdf==6.19.0

COPY [".agents/skills/ppt-microcourse/assets/portable-kit/package.json", ".agents/skills/ppt-microcourse/assets/portable-kit/package-lock.json", ".agents/skills/ppt-microcourse/assets/portable-kit/"]
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt/lists,sharing=locked \
    --mount=type=cache,target=/root/.npm \
    cd .agents/skills/ppt-microcourse/assets/portable-kit \
    && npm ci --omit=dev --no-audit --no-fund \
    && npx --no-install playwright install --with-deps --no-shell chromium

COPY ["微课程生产工作流/短视频工作台/requirements-oidc.txt", "/tmp/requirements-oidc.txt"]
RUN pip install --no-cache-dir -r /tmp/requirements-oidc.txt

COPY . .
RUN python "微课程生产工作流/scripts/workflow_version.py" verify --scope microcourse \
    && install -d -o node -g node "/opt/studio/短视频工作台项目" "/opt/studio/资产库"

USER node
EXPOSE 8766
HEALTHCHECK --interval=25s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "from urllib.request import urlopen; assert urlopen('http://127.0.0.1:8766/api/health', timeout=3).status == 200"

ENTRYPOINT ["python", "微课程生产工作流/短视频工作台/server.py"]
CMD ["--host", "0.0.0.0", "--port", "8766"]
