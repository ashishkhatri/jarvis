#!/usr/bin/env bash
# Live traffic for Jarvis Maps (TomTom flow -> Valhalla). Run inside the maps container as root;
# maps-install and maps-update run it too. Safe to run again: it updates the service.
#   bash -c "$(curl -fsSL https://raw.githubusercontent.com/ashishkhatri/jarvis/main/install/maps-traffic-install.sh)"
set -Eeuo pipefail
export LANG=C.UTF-8 LC_ALL=C.UTF-8
REPO="${JARVIS_REPO:-ashishkhatri/jarvis}"
BRANCH="${JARVIS_BRANCH:-main}"
APP=/opt/maps
DATA=/var/lib/maps
[ "$(id -u)" -eq 0 ] || { echo "Run as root." >&2; exit 1; }
[ -x "$APP/venv/bin/python" ] || { echo "Jarvis Maps isn't installed here." >&2; exit 1; }

(cd "$DATA" && runuser -u maps -- env HOME="$DATA" UV_NO_CONFIG=1 UV_CACHE_DIR="$DATA/.cache/uv" \
  UV_PYTHON_INSTALL_DIR="$DATA/python" /usr/local/bin/uv pip install -q -p "$APP/venv/bin/python" mapbox-vector-tile)
curl -fsSL "https://raw.githubusercontent.com/$REPO/$BRANCH/install/maps-traffic.py" -o "$APP/traffic.py"
chmod 644 "$APP/traffic.py"
mkdir -p /etc/maps
[ -f /etc/maps/traffic.env ] || printf '# TomTom key for live traffic: TOMTOM_KEY=...\n' > /etc/maps/traffic.env

cat >/etc/systemd/system/maps-traffic.service <<UNIT
[Unit]
Description=Live traffic for Jarvis Maps (TomTom flow into Valhalla)
After=network-online.target valhalla.service

[Service]
User=maps
WorkingDirectory=$DATA
EnvironmentFile=-/etc/maps/traffic.env
Environment=PATH=$APP/venv/bin:/usr/local/bin:/usr/bin:/bin
ExecStart=$APP/venv/bin/python $APP/traffic.py
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable -q maps-traffic
systemctl restart maps-traffic
for _ in $(seq 1 30); do curl -fsS http://127.0.0.1:8003/status >/dev/null 2>&1 && break; sleep 1; done
if curl -fsS http://127.0.0.1:8003/status >/dev/null 2>&1; then
  echo "Live traffic is running: $(curl -fsS http://127.0.0.1:8003/status)"
else
  journalctl -u maps-traffic -n 20 --no-pager
  echo "Live traffic didn't start (see above)." >&2; exit 1
fi
