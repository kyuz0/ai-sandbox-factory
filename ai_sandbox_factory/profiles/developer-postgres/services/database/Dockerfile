FROM docker.io/library/postgres:17-alpine@sha256:cc4e2396139bef278ab10859a6c70354cdf388d845381a01ca0aadce12f104c0
RUN apk add --no-cache openssh-server \
    && mkdir -p /run/sshd \
    && sed -i 's/^root:[^:]*:/root::/' /etc/shadow
# Factory supplies the sandbox's authorized key and host key at runtime.
# The PostgreSQL entrypoint and command are inherited unchanged.
