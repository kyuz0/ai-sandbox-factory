ARG BASE_IMAGE
FROM ${BASE_IMAGE}
USER root
RUN set -eu; case "$(uname -m)" in \
      x86_64) arch=x64; sha=da3079ad0a80fa2c4c751ac5a14e1d6f7877f2529cbc417a039fe563e7171c60 ;; \
      aarch64) arch=arm64; sha=15ed34ebf68256a86b808ccbd99d32e9ab654186487c06d8199acb662edb498a ;; \
      *) echo "OpenCode requires Linux x86_64 or arm64" >&2; exit 1 ;; \
    esac; \
    curl -fsSL --retry 3 "https://github.com/anomalyco/opencode/releases/download/v2.7.0/opencode-linux-$arch.tar.gz" -o /tmp/opencode.tar.gz; \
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
