FROM docker.io/library/python:3.13-slim-trixie@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f
# Refresh OS packages when applying a tested maintenance update, including local builds.
ARG FACTORY_APT_REFRESH=51053118014-1
# The broker uses only the standard library and never installs Python packages.
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/* \
    && python3 -m pip uninstall --yes pip \
    && python3 -c 'import ensurepip, pathlib, shutil; shutil.rmtree(pathlib.Path(ensurepip.__file__).parent)'
WORKDIR /app
# Installed wheels can be private to the host account. The receiver runs unprivileged.
COPY --chmod=0644 *.py ./
ENTRYPOINT ["python3", "-B", "/app/broker.py"]
