#!/bin/bash
# Start the trunk-recorder container (listen only). Copy config.example.json to config.json and
# talkgroups.example.csv to talkgroups.csv first, and fill in your own system's values.
#
#   RADIO_LAB_DIR        root of this checkout (default: parent of this script's directory)
#   RADIO_LAB_CONTAINER  container name (default: tr-recorder; must match the web page's setting)
set -eu
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RADIO_LAB_DIR="${RADIO_LAB_DIR:-$(dirname "$HERE")}"
NAME="${RADIO_LAB_CONTAINER:-tr-recorder}"
mkdir -p "$HERE/recordings" "$HERE/logs"
# --network none: the recorder only needs the USB dongle, not the network.
# --group-add 46: the "plugdev" group on Debian/Ubuntu, so the container can open the USB device.
docker run -d --name "$NAME" --restart unless-stopped --network none \
  --user "$(id -u):$(id -g)" --group-add 46 \
  --log-opt max-size=10m --log-opt max-file=3 \
  --device /dev/bus/usb \
  -v "$HERE:/app" -w /app \
  robotastic/trunk-recorder:latest trunk-recorder --config=/app/config.json
# Stop: docker stop "$NAME" && docker rm "$NAME"
