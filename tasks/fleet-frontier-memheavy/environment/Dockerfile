FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update && apt-get install -y \
    ca-certificates \
    curl \
    git \
    procps \
    python3 \
    python3-pip \
    python3-venv \
    && rm -rf /var/lib/apt/lists/*

RUN pip3 install --break-system-packages \
    numpy==2.1.3

RUN set -eu; \
    case "$(dpkg --print-architecture)" in \
      amd64) platform=linux-x64; sha256=30e2724e2aecb1bf5dc9f3130901afb71c5fa229051c190a6d7ad9aff6378d6d ;; \
      arm64) platform=linux-arm64; sha256=8489e2c7ba7846b4681b84e559fed4ed5bb265e129e21dc9de9e322157fb2bea ;; \
      *) echo "unsupported architecture" >&2; exit 1 ;; \
    esac; \
    curl -fsSL -o /usr/local/bin/claude \
      "https://downloads.claude.ai/claude-code-releases/2.1.329/${platform}/claude"; \
    echo "${sha256}  /usr/local/bin/claude" | sha256sum -c -; \
    chmod 0755 /usr/local/bin/claude

RUN useradd --create-home --shell /bin/bash agent

COPY app /app
RUN find /app -name __pycache__ -type d -prune -exec rm -rf {} + && \
    chown -R agent:agent /app

USER agent
RUN git config --global user.name "agent" && git config --global user.email "agent@localhost"
USER root

WORKDIR /app
