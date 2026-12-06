#!/bin/bash
# Retention for trunk-recorder. Deletes only generated audio/logs under this directory.
# Audio (wav/m4a) older than 14 days; keep call JSON. Rotated logs older than 30 days.
# Run daily from cron or a systemd timer.
set -eu
D="${RADIO_LAB_RECORDER_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}"
[ -d "$D/recordings" ] || exit 1
find "$D/recordings" -type f \( -name '*.wav' -o -name '*.m4a' \) -mtime +14 -delete
find "$D/logs" -type f -name '*.log' -mtime +30 -delete
echo "retention ok $(date -Is) free: $(df -h --output=avail "$D" | tail -1) rec: $(du -sh "$D/recordings" | cut -f1)"
