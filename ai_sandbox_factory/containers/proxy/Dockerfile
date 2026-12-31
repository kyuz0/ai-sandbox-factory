FROM docker.io/library/debian:trixie-slim@sha256:faa19aad47c2bab02ff384beff2e98af8a452d6a089015a639b502e123d48979
# Refresh OS packages when applying a tested maintenance update, including local builds.
ARG FACTORY_APT_REFRESH=51053118014-1
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get upgrade -y --no-install-recommends \
    && apt-get install -y --no-install-recommends squid socat tini ca-certificates python3 \
    && dpkg --compare-versions "$(dpkg-query -W -f='${Version}' squid)" ge 6.13 \
    && rm -rf /var/lib/apt/lists/*
LABEL io.ai-sandbox-factory.network-activity="1"
COPY --chmod=0644 network_events.py /usr/local/lib/network_events.py
COPY entrypoint.sh /usr/local/bin/proxy-entrypoint
RUN chmod 755 /usr/local/bin/proxy-entrypoint
ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/proxy-entrypoint"]
