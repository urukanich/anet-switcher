# ANet Switcher + anet-client (fat container). client_runtime=process.
# UI: web/dist (собрать локально: cd web && npm run build) или committed dist.
# docker build -t anet-switcher .
# Optional: --build-arg ANET_VERSION=0.7.0 --build-arg ANET_ARCH=amd64

FROM python:3.12-slim-bookworm

ARG ANET_VERSION=latest
ARG ANET_ARCH=amd64
ARG ANET_GITHUB_REPO=ZeroTworu/anet

RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates curl unzip iproute2 iptables wireguard-tools procps \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /opt/anet-switcher
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . /opt/anet-switcher

RUN mkdir -p /opt/anet-client /var/lib/anet-switcher /var/run \
 && set -eux; \
    TAG=""; \
    if [ "$ANET_VERSION" = "latest" ]; then \
      TAG=$(curl -fsSL "https://api.github.com/repos/${ANET_GITHUB_REPO}/releases/latest" \
        | python3 -c "import sys,json; print(json.load(sys.stdin)['tag_name'])" || true); \
    else \
      TAG="$ANET_VERSION"; \
    fi; \
    if [ -n "$TAG" ]; then \
      VER=$(echo "$TAG" | sed 's/^v//'); \
      ASSET="client-linux-${ANET_ARCH}_${VER}.zip"; \
      URL="https://github.com/${ANET_GITHUB_REPO}/releases/download/${TAG}/${ASSET}"; \
      if curl -fsSL -o /tmp/client.zip "$URL" || curl -fsSL -o /tmp/client.zip "https://github.com/${ANET_GITHUB_REPO}/releases/download/v${VER}/${ASSET}"; then \
        unzip -o /tmp/client.zip -d /tmp/anet-client-extract; \
        find /tmp/anet-client-extract -type f -name 'anet-client' -exec cp {} /opt/anet-client/anet-client \; ; \
        chmod +x /opt/anet-client/anet-client || true; \
        echo "$TAG" > /opt/anet-client/anet.tag; \
        rm -rf /tmp/client.zip /tmp/anet-client-extract; \
      else \
        echo "warn: не удалось скачать anet-client — смонтируйте бинарник в /opt/anet-client"; \
      fi; \
    fi

RUN chmod +x /opt/anet-switcher/scripts/docker-entrypoint.sh \
              /opt/anet-switcher/scripts/anet-client-supervise.sh

ENV ANET_CLIENT_RUNTIME=process \
    ANET_CLIENT_INSTALL_DIR=/opt/anet-client \
    ANET_CLIENT_TOML=/opt/anet-client/client.toml \
    ANET_CLIENT_PID_FILE=/var/run/anet-client.pid \
    ANET_CLIENT_VERSION_FILE=/opt/anet-client/anet.tag \
    ANET_SWITCHER_CONFIG=/opt/anet-client/switcher.toml \
    ANET_SWITCHER_API_HOST=0.0.0.0 \
    ANET_SWITCHER_API_PORT=8765 \
    ANET_STATE_FILE=/var/lib/anet-switcher/state.json \
    ANET_SERVER_CONFIG_DB=/var/lib/anet-switcher/anet-server-config.sqlite

VOLUME ["/opt/anet-client", "/var/lib/anet-switcher"]
EXPOSE 8765

ENTRYPOINT ["/opt/anet-switcher/scripts/docker-entrypoint.sh"]
