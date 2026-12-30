#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$(realpath -- "$0")")"
lamp=$(python3 -IB profile/scripts/tuf_lamp.py path)
sudo install -Dm644 70-revelation-tuf.rules /etc/udev/rules.d/70-revelation-tuf.rules
sudo udevadm control --reload-rules
sudo udevadm trigger --action=change --settle "/sys/class/hidraw/${lamp##*/}"
python3 -IB profile/scripts/tuf_lamp.py info
