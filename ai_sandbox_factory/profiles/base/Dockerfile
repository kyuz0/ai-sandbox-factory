ARG BASE_IMAGE
FROM ${BASE_IMAGE}
COPY --chmod=0644 profile.md /opt/sandbox/profile.md
COPY --chmod=0644 check.py /opt/sandbox/profile-check.py
ENV SANDBOX_PROFILE=base
USER node
RUN python3 /opt/sandbox/profile-check.py
