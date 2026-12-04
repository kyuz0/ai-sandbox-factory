ARG BASE_IMAGE
FROM ${BASE_IMAGE}
USER root
COPY package.json package-lock.json /opt/pi-communications/
# The direct Slack dependency is a reviewed Git archive pinned in package.json.
RUN npm ci --omit=dev --ignore-scripts --legacy-peer-deps --allow-remote=root --prefix /opt/pi-communications
COPY extension.mjs /opt/pi-communications/
USER node
