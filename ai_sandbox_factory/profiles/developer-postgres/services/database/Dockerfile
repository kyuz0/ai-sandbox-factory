FROM docker.io/library/postgres:17-alpine@sha256:69bacad2d537e24ac7f3e54cf875c3f0c2e8a985a40db3f63d27ab777748cd67
RUN apk add --no-cache openssh-server \
    && mkdir -p /run/sshd \
    && sed -i 's/^root:[^:]*:/root::/' /etc/shadow
# Factory supplies the sandbox's authorized key and host key at runtime.
# The PostgreSQL entrypoint and command are inherited unchanged.
