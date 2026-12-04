#!/bin/sh
# Shared by the production Pi image and dependency integration images.
set -eu
python3 /opt/pi-security/fetch.py
npm ci --omit=dev --prefix /opt/pi-security
python3 /opt/pi-security/scripts/prepare-container.py
# Factory provides its managed goal extension separately.
rm -rf /opt/pi-security/node_modules/pi-goal
