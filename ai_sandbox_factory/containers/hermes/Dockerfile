ARG BASE_IMAGE
FROM docker.io/nousresearch/hermes-agent@sha256:9e2becbb852d515be0261ae813bffbfc5bd0389446e90e7518f93b4d58be90a0 AS upstream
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
