FROM docker.io/library/python:3.13-slim-trixie@sha256:cf20bb3fefbf62d66eeab943c46dedc1f9258a34420d874a52e6316667b50d2d
# Refresh OS packages when applying a tested maintenance update, including local builds.
ARG FACTORY_APT_REFRESH=50266914229-1
# The broker uses only the standard library and never installs Python packages.
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/* \
    && python3 -m pip uninstall --yes pip \
    && python3 -c 'import ensurepip, pathlib, shutil; shutil.rmtree(pathlib.Path(ensurepip.__file__).parent)'
WORKDIR /app
COPY *.py ./
ENTRYPOINT ["python3", "-B", "/app/broker.py"]
