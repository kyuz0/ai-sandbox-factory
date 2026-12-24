ARG BASE_IMAGE
FROM docker.io/nousresearch/hermes-agent@sha256:33935c28e77a282086c6e976adb9887221b846fa7f8ef775a93b8b5d47f0c84e AS upstream
FROM ${BASE_IMAGE}
USER root
COPY --from=upstream /opt/hermes /opt/hermes
# The upstream venv points at /usr/local/bin/python3 in the original image.
# Use its bundled interpreter without changing the workspace Python.
RUN set -eu; set -- /opt/hermes/tools/python-*/bin/python3; test "$#" = 1; test -x "$1"; \
    ln -sfn "$1" /opt/hermes/.venv/bin/python; test -s /opt/hermes/apps/desktop/dist-webapp/index.html
# Data only. Hermes exposes the bundled desktop catalog in its native language picker.
COPY --chmod=0644 locales/ /opt/hermes/locales/
COPY --chmod=0644 factory/ /opt/hermes/plugins/factory/
COPY --chmod=0644 terminal.mjs /opt/pi-security/hermes-terminal.mjs
COPY --chmod=0755 transcribe.py /usr/local/bin/hermes-transcribe
COPY --chmod=0755 wav.py /usr/local/bin/hermes-wav
COPY --chmod=0755 launch.py /usr/local/bin/hermes
# launch.py sets HERMES_MANAGED_DIR for Factory-owned keys. The separate
# package-manager lock would prevent saving personal preferences too.
ENV HERMES_HOME=/home/node/.hermes HERMES_PYTHON=/opt/hermes/.venv/bin/python
USER node
RUN /opt/hermes/.venv/bin/hermes --version
