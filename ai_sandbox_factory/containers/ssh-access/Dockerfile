FROM docker.io/library/debian:trixie-slim@sha256:353279db7fe205451ab3aaf24621c31ce51c344b72fc8a1e9e8003dc03833747
# Refresh OS packages when applying a tested maintenance update, including local builds.
ARG FACTORY_APT_REFRESH=50266914229-1
ARG USER_UID=1000
ARG USER_GID=1000
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get upgrade -y --no-install-recommends \
    && apt-get install -y --no-install-recommends openssh-client python3 tini \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd -g "$USER_GID" sshaccess && useradd -m -u "$USER_UID" -g "$USER_GID" sshaccess \
    && mkdir -p /private /run/ssh-access \
    && chown sshaccess:sshaccess /private /run/ssh-access \
    && chmod 700 /private /run/ssh-access
COPY service.py unlock.py key.py /opt/ssh-access/
ENV SSH_AUTH_SOCK=/run/ssh-access/agent.sock
USER sshaccess
ENTRYPOINT ["/usr/bin/tini", "--", "python3", "/opt/ssh-access/service.py"]
