# The review image: git, ripgrep and one pinned Claude Code. Build it once, before the tasks:
#   podman build -t two-draws-base:2.1.356 --build-arg CLAUDE_CODE=2.1.356 docker
FROM docker.io/library/debian:trixie-slim
RUN apt-get update && apt-get install -y --no-install-recommends bash ca-certificates curl git jq procps ripgrep \
    && rm -rf /var/lib/apt/lists/*
ARG CLAUDE_CODE
RUN curl -fsSL https://downloads.claude.ai/claude-code-releases/bootstrap.sh | bash -s -- "$CLAUDE_CODE" \
    && ln -s /root/.local/bin/claude /usr/local/bin/claude \
    && claude --version | grep -qF "$CLAUDE_CODE"
# A reviewed project's own hooks and servers never run.
COPY managed-settings.json /etc/claude-code/managed-settings.json
ENV DISABLE_AUTOUPDATER=1
WORKDIR /app
