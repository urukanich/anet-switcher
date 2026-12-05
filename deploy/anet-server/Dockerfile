# Образ anet-server для удалённых нод.
# Build на свитчере или на ноде: docker build -t anet-server:local --build-arg ANET_VERSION=... .

FROM debian:bookworm-slim

ARG ANET_VERSION=latest
ARG ANET_ARCH=amd64
ARG ANET_GITHUB_REPO=ZeroTworu/anet

RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates curl unzip \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /opt/anet-server
RUN set -eux; \
    if [ "$ANET_VERSION" = "latest" ]; then \
      TAG=$(curl -fsSL "https://api.github.com/repos/${ANET_GITHUB_REPO}/releases/latest" | python3 -c "import sys,json; print(json.load(sys.stdin)['tag_name'])" 2>/dev/null \
        || curl -fsSL "https://api.github.com/repos/${ANET_GITHUB_REPO}/releases/latest" | sed -n 's/.*"tag_name": *"\([^"]*\)".*/\1/p' | head -1); \
    else \
      TAG="$ANET_VERSION"; \
    fi; \
    VER=$(echo "$TAG" | sed 's/^v//'); \
    ASSET="server-linux-${ANET_ARCH}_${VER}.zip"; \
    URL="https://github.com/${ANET_GITHUB_REPO}/releases/download/${TAG}/${ASSET}"; \
    curl -fsSL -o /tmp/server.zip "$URL" || curl -fsSL -o /tmp/server.zip "https://github.com/${ANET_GITHUB_REPO}/releases/download/v${VER}/${ASSET}"; \
    unzip -o /tmp/server.zip -d /tmp/extract; \
    find /tmp/extract -type f -name 'anet-server' -exec cp {} /opt/anet-server/anet-server \; ; \
    chmod +x /opt/anet-server/anet-server; \
    echo "$TAG" > /opt/anet-server/anet.tag; \
    rm -rf /tmp/server.zip /tmp/extract

# Конфиг и ключи монтируются с хоста
VOLUME ["/etc/anet-server"]
WORKDIR /etc/anet-server
EXPOSE 8443/udp 8443/tcp

ENTRYPOINT ["/opt/anet-server/anet-server"]
# server.toml берётся из WORKDIR (/etc/anet-server), без --config
CMD []
