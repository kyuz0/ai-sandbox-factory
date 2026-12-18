FROM docker.io/library/postgres:17-alpine@sha256:84962f84a57fd2e6333de040999ad81cb6497e10bbf428579955fec06c5db325
RUN apk add --no-cache openssh-server \
    && mkdir -p /run/sshd \
    && sed -i 's/^root:[^:]*:/root::/' /etc/shadow
# Factory supplies the sandbox's authorized key and host key at runtime.
# The PostgreSQL entrypoint and command are inherited unchanged.
