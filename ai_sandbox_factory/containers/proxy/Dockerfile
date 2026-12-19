FROM docker.io/library/debian:trixie-slim@sha256:353279db7fe205451ab3aaf24621c31ce51c344b72fc8a1e9e8003dc03833747
# Refresh OS packages when applying a tested maintenance update, including local builds.
ARG FACTORY_APT_REFRESH=50266914229-1
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get upgrade -y --no-install-recommends \
    && apt-get install -y --no-install-recommends squid socat tini ca-certificates python3 \
    && dpkg --compare-versions "$(dpkg-query -W -f='${Version}' squid)" ge 6.13 \
    && rm -rf /var/lib/apt/lists/*
COPY entrypoint.sh /usr/local/bin/proxy-entrypoint
RUN chmod 755 /usr/local/bin/proxy-entrypoint
ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/proxy-entrypoint"]
