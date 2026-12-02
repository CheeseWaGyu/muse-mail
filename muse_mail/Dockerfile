ARG BUILD_FROM=ghcr.io/home-assistant/base:latest
FROM ${BUILD_FROM}

ARG BUILD_ARCH=amd64
ARG NATS_VERSION=2.11.11

# HA のベースイメージは版により Alpine / Debian の両方があるため、両対応にする
RUN if command -v apk >/dev/null 2>&1; then \
        apk add --no-cache python3 py3-pip curl; \
    else \
        apt-get update \
        && apt-get install -y --no-install-recommends python3 python3-venv python3-pip curl \
        && rm -rf /var/lib/apt/lists/*; \
    fi \
    && python3 -m venv /opt/venv

# NATS Server (JetStream) バイナリを同梱する
RUN case "${BUILD_ARCH}" in \
        amd64) NATS_ARCH=amd64 ;; \
        aarch64) NATS_ARCH=arm64 ;; \
        *) echo "unsupported arch: ${BUILD_ARCH}" && exit 1 ;; \
    esac \
    && curl -fsSL -o /tmp/nats.tar.gz \
        "https://github.com/nats-io/nats-server/releases/download/v${NATS_VERSION}/nats-server-v${NATS_VERSION}-linux-${NATS_ARCH}.tar.gz" \
    && tar -xzf /tmp/nats.tar.gz -C /tmp \
    && cp "/tmp/nats-server-v${NATS_VERSION}-linux-${NATS_ARCH}/nats-server" /usr/local/bin/nats-server \
    && chmod +x /usr/local/bin/nats-server \
    && rm -rf /tmp/nats.tar.gz "/tmp/nats-server-v${NATS_VERSION}-linux-${NATS_ARCH}"

ENV PATH="/opt/venv/bin:${PATH}" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /srv
COPY requirements.txt /srv/requirements.txt
RUN pip install --no-cache-dir -r /srv/requirements.txt

COPY app /srv/app
COPY nats.conf.tmpl /srv/nats.conf.tmpl
COPY run.sh /run.sh
RUN chmod a+x /run.sh

CMD ["/run.sh"]
