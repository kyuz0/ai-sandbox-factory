ARG BASE_IMAGE
FROM docker.io/nousresearch/hermes-agent@sha256:23c880e74ba785f7a6a39455a712bf2a1d4c798d63aa29034919a1464383c68f AS upstream
FROM ${BASE_IMAGE}
USER root
COPY --from=upstream /opt/hermes /opt/hermes
# The upstream venv points at /usr/local/bin/python3 in the original image.
# Use its bundled interpreter without changing the workspace Python.
RUN set -eu; set -- /opt/hermes/tools/python-*/bin/python3; test "$#" = 1; test -x "$1"; \
    ln -sfn "$1" /opt/hermes/.venv/bin/python; test -s /opt/hermes/apps/desktop/dist-webapp/index.html
COPY --chmod=0644 factory/ /opt/hermes/plugins/factory/
COPY --chmod=0644 terminal.mjs /opt/pi-security/hermes-terminal.mjs
COPY --chmod=0755 launch.py /usr/local/bin/hermes
ENV HERMES_MANAGED=1 HERMES_HOME=/home/node/.hermes HERMES_PYTHON=/opt/hermes/.venv/bin/python
USER node
RUN /opt/hermes/.venv/bin/hermes --version
