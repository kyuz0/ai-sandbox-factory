ARG BASE_IMAGE
FROM docker.io/nousresearch/hermes-agent@sha256:ddd4943cdf27b97202d3d045490bc4413cddfffd7d91ba7b04f06964b977ec6f AS upstream
FROM ${BASE_IMAGE}
USER root
# Hermes ships Chromium in /opt/hermes. Its shared libraries live in the upstream OS layer.
RUN apt-get -o Acquire::Retries=3 update && \
    DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::Retries=3 install -y --no-install-recommends \
    libasound2t64 libatk-bridge2.0-0t64 libatk1.0-0t64 libatspi2.0-0t64 libcairo2 libcups2t64 \
    libdbus-1-3 libgbm1 libglib2.0-0t64 libnspr4 libnss3 libpango-1.0-0 libx11-6 libxcb1 \
    libxcomposite1 libxdamage1 libxext6 libxfixes3 libxkbcommon0 libxrandr2 \
    fonts-dejavu-core fonts-liberation && rm -rf /var/lib/apt/lists/*
COPY --from=upstream /opt/hermes /opt/hermes
# The upstream venv points at /usr/local/bin/python3 in the original image.
# Use its bundled interpreter without changing the workspace Python.
RUN set -eu; set -- /opt/hermes/tools/python-*/bin/python3; test "$#" = 1; test -x "$1"; \
    ln -sfn "$1" /opt/hermes/.venv/bin/python; test -s /opt/hermes/apps/desktop/dist-webapp/index.html
# Data only. Hermes exposes the bundled desktop catalog in its native language picker.
COPY --chmod=0644 locales/ /opt/hermes/locales/
COPY --chmod=0644 factory/ /opt/hermes/plugins/factory/
COPY --chmod=0755 transcribe.py /usr/local/bin/hermes-transcribe
COPY --chmod=0755 wav.py /usr/local/bin/hermes-wav
COPY --chmod=0755 launch.py /usr/local/bin/hermes
# launch.py sets HERMES_MANAGED_DIR for Factory-owned keys. The separate
# package-manager lock would prevent saving personal preferences too.
ENV HERMES_HOME=/home/node/.hermes HERMES_PYTHON=/opt/hermes/.venv/bin/python
USER node
RUN set -eu; /opt/hermes/.venv/bin/hermes --version; \
    set -- /opt/hermes/tools/chromium-*/chrome-linux*/chrome; test "$#" = 1; "$1" --version
