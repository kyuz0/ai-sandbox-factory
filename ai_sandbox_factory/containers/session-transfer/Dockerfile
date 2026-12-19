ARG CODEX_IMAGE
FROM ${CODEX_IMAGE} AS native-codex
FROM docker.io/library/python:3.13-slim-trixie@sha256:608ead88b4be5e5f73e861b3fc7cc07076c9565a907051140a252e4d7be36534
RUN pip install --no-cache-dir session-migrate==0.13.0
COPY --from=native-codex /usr/local/bin/factory-agent /usr/local/bin/factory-codex
COPY transfer.py /opt/transfer.py
ENTRYPOINT ["python3", "-I", "/opt/transfer.py"]
