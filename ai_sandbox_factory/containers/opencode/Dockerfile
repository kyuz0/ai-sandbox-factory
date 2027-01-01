ARG BASE_IMAGE
FROM ${BASE_IMAGE}
USER root
RUN set -eu; case "$(uname -m)" in \
      x86_64) arch=x64; sha=528ca8f31e1260ac12e3a1898227637fec5254fd0286f0b56dbe740b8ba87217 ;; \
      aarch64) arch=arm64; sha=0dfa90d9c80b232d017b6d14432306e47ed491eb9e99efdf2a8c2b4e261ee184 ;; \
      *) echo "OpenCode requires Linux x86_64 or arm64" >&2; exit 1 ;; \
    esac; \
    curl -fsSL --retry 3 "https://github.com/anomalyco/opencode/releases/download/v2.6.7/opencode-linux-$arch.tar.gz" -o /tmp/opencode.tar.gz; \
    echo "$sha  /tmp/opencode.tar.gz" | sha256sum -c -; \
    mkdir -p /opt/opencode /run/primary-runtime; \
    tar -xzf /tmp/opencode.tar.gz -C /opt/opencode opencode; rm /tmp/opencode.tar.gz; \
    ln -s /opt/pi-security/config/opencode.json /run/primary-runtime/settings.json
COPY --chmod=0644 worker-tools.mjs /opt/opencode/
COPY --chmod=0644 searxng.mjs /opt/opencode/searxng/index.js
COPY --chmod=0644 tool-ids.mjs /opt/opencode/tool-ids/index.js
COPY --chmod=0755 launch.py /usr/local/bin/opencode
USER node
RUN /opt/opencode/opencode --version
