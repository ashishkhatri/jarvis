#!/usr/bin/env bash
# Installs Jarvis Maps in a fresh Debian 12 container. Called by ct/maps.sh, which passes the
# settings as environment variables and shows the "STEP"/"OK" lines as progress.
# Details of every step go to /var/log/maps-install.log.
#
# What it sets up, all from OpenStreetMap data kept in this container:
# - Valhalla (routing): directions and drive times, on port 8002. Its live-traffic file
#   (traffic.tar) is where current speeds go; Jarvis fills it in later (see maps/README.md).
# - Nominatim (address lookup): turns "H-E-B on Broadway" into a place, on port 8088.
# Nothing here talks to an outside service once the map data is downloaded.
set -Eeuo pipefail
export LANG=C.UTF-8 LC_ALL=C.UTF-8 DEBIAN_FRONTEND=noninteractive

REPO="${JARVIS_REPO:-ashishkhatri/jarvis}"
BRANCH="${JARVIS_BRANCH:-main}"
# A Geofabrik extract (https://download.geofabrik.de). Texas by default.
REGION_URL="${MAPS_REGION_URL:-https://download.geofabrik.de/north-america/us/texas-latest.osm.pbf}"
APP=/opt/maps
DATA=/var/lib/maps
LOG=/var/log/maps-install.log
: >"$LOG"

step() { echo "STEP $1"; echo "== $1" >>"$LOG"; }
ok()   { echo "OK $1"; }
fail() { echo "Failed: $1 (see $LOG)" >&2; grep -v -E "For help see|^\s+(valhalla_|print_bin_path)" "$LOG" | tail -n 20 >&2; exit 1; }
trap 'fail "line $LINENO: $BASH_COMMAND"' ERR
run() { "$@" >>"$LOG" 2>&1; }
# Run from the maps user's own folder: tools look in the current folder for settings, and the
# installer starts in /root, which that user can't read.
# The venv's bin goes on PATH: pyvalhalla's wrapper refuses to run its programs unless it finds them there.
as_maps() { (cd "$DATA" 2>/dev/null || cd /; runuser -u maps -- env HOME="$DATA" PATH="$APP/venv/bin:$PATH" "$@"); }

[ -e "$APP" ] && fail "$APP already exists: this installer is for fresh containers only."

step "Installing Dependencies"
run apt-get update -qq
run apt-get install -y -qq curl ca-certificates python3 python3-venv python3-dev build-essential pkg-config \
  libicu-dev postgresql postgresql-contrib postgis postgresql-15-postgis-3 osm2pgsql
ok "Installed Dependencies"

step "Setting up Python (a few minutes)"
useradd --system --home-dir "$DATA" --create-home --shell /usr/sbin/nologin maps
mkdir -p "$APP" "$DATA"
chown maps:maps "$APP" "$DATA"
# uv, as in Jarvis's installer: pyvalhalla is only built for Python 3.12+, and Debian 12 has 3.11.
TMP="$(mktemp -d)"
run bash -c "curl -fsSL https://github.com/astral-sh/uv/releases/latest/download/uv-$(uname -m)-unknown-linux-gnu.tar.gz \
  | tar -xz -C '$TMP' --strip-components=1"
install -m 755 "$TMP/uv" "$TMP/uvx" /usr/local/bin/
rm -rf "$TMP"
UV="env UV_NO_CONFIG=1 UV_CACHE_DIR=$DATA/.cache/uv UV_PYTHON_INSTALL_DIR=$DATA/python /usr/local/bin/uv"
run as_maps $UV venv --python 3.12 "$APP/venv"
# pyvalhalla: the Valhalla project's own package, with its programs built in.
# nominatim-db / nominatim-api: Nominatim's own packages; falcon + uvicorn serve its API.
run as_maps $UV pip install -p "$APP/venv/bin/python" pyvalhalla nominatim-db nominatim-api falcon uvicorn "psycopg[binary]" osmium
run curl -fsSL "https://raw.githubusercontent.com/$REPO/$BRANCH/install/maps-update.sh" -o /usr/local/bin/maps-update
chmod 755 /usr/local/bin/maps-update
ok "Set up Python"

step "Downloading the map ($(basename "$REGION_URL"))"
run as_maps curl -fSL --retry 3 -o "$DATA/region.osm.pbf" "$REGION_URL"
echo "$REGION_URL" > "$DATA/region-url"
ok "Downloaded the map ($(du -h "$DATA/region.osm.pbf" | cut -f1))"

step "Building the road network for directions (20–40 minutes)"
mkdir -p "$DATA/valhalla/tiles"
chown -R maps:maps "$DATA/valhalla"
as_maps "$APP/venv/bin/python" -m valhalla.valhalla_build_config \
  --mjolnir-tile-dir "$DATA/valhalla/tiles" \
  --mjolnir-tile-extract "$DATA/valhalla/tiles.tar" \
  --mjolnir-traffic-extract "$DATA/valhalla/traffic.tar" \
  --mjolnir-concurrency "$(nproc)" \
  --httpd-service-listen "tcp://*:8002" \
  --service-limits-auto-max-distance 1500000 \
  > "$DATA/valhalla/valhalla.json" 2>>"$LOG"
run as_maps "$APP/venv/bin/python" -m valhalla valhalla_build_tiles -c "$DATA/valhalla/valhalla.json" "$DATA/region.osm.pbf"
# One file for the roads, plus the live-traffic file beside it (all speeds unknown to start).
run as_maps "$APP/venv/bin/python" -m valhalla.valhalla_build_extract -c "$DATA/valhalla/valhalla.json" --with-traffic
rm -rf "$DATA/valhalla/tiles"
ok "Built the road network"

step "Starting directions"
cat >/etc/systemd/system/valhalla.service <<UNIT
[Unit]
Description=Valhalla routing (Jarvis Maps)
After=network-online.target

[Service]
User=maps
WorkingDirectory=$DATA/valhalla
Environment=PATH=$APP/venv/bin:/usr/local/bin:/usr/bin:/bin
ExecStart=$APP/venv/bin/python -m valhalla valhalla_service $DATA/valhalla/valhalla.json $(nproc)
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
UNIT
run systemctl daemon-reload
run systemctl enable --now valhalla
for _ in $(seq 1 60); do curl -fsS "http://127.0.0.1:8002/status" >/dev/null 2>&1 && break; sleep 1; done
curl -fsS "http://127.0.0.1:8002/status" >/dev/null 2>&1 || { journalctl -u valhalla -n 30 --no-pager >>"$LOG"; fail "Valhalla didn't start"; }
ok "Started directions"

step "Preparing the address database"
PGV="$(ls /etc/postgresql | sort -V | tail -n1)"
# Nominatim needs a UTF-8 database. Debian creates the cluster from the container's locale, and a
# container without one gets SQL_ASCII (psycopg then hands back bytes and the import crashes).
# The cluster is still empty here, so recreate it as UTF-8.
ENC="$(runuser -u postgres -- psql -tAc "SELECT pg_encoding_to_char(encoding) FROM pg_database WHERE datname='template1'" 2>>"$LOG")"
if [ "$ENC" != "UTF8" ]; then
  echo "Postgres cluster was ${ENC:-unknown}; recreating it as UTF-8" >>"$LOG"
  run pg_dropcluster --stop "$PGV" main
  run pg_createcluster --locale C.UTF-8 --encoding UTF8 "$PGV" main
fi
# Import settings from Nominatim's install guide; the safety ones come back on after the import.
cat >"/etc/postgresql/$PGV/main/conf.d/nominatim.conf" <<PG
shared_buffers = 2GB
maintenance_work_mem = 4GB
autovacuum_work_mem = 1GB
work_mem = 50MB
synchronous_commit = off
max_wal_size = 1GB
checkpoint_timeout = 60min
checkpoint_completion_target = 0.9
random_page_cost = 1.0
wal_level = minimal
max_wal_senders = 0
fsync = off
full_page_writes = off
PG
run systemctl restart "postgresql@$PGV-main"
run runuser -u postgres -- psql -c "CREATE ROLE maps SUPERUSER LOGIN"
mkdir -p "$DATA/nominatim"
# Geofabrik publishes daily changes beside each extract (…/texas-updates), for maps-update.
cat >"$DATA/nominatim/.env" <<ENV
NOMINATIM_DATABASE_WEBUSER=maps
NOMINATIM_REPLICATION_URL=${REGION_URL%-latest.osm.pbf}-updates
ENV
chown -R maps:maps "$DATA/nominatim"
ok "Prepared the address database"

step "Importing addresses (an hour or two)"
(run as_maps "$APP/venv/bin/nominatim" import --project-dir "$DATA/nominatim" --osm-file "$DATA/region.osm.pbf" \
  --threads "$(nproc)" --osm2pgsql-cache 2000)
(run as_maps "$APP/venv/bin/nominatim" replication --init --project-dir "$DATA/nominatim") || echo "replication setup failed; maps-update will skip addresses" >>"$LOG"
sed -i -e 's/^fsync = off/fsync = on/' -e 's/^full_page_writes = off/full_page_writes = on/' \
  "/etc/postgresql/$PGV/main/conf.d/nominatim.conf"
run systemctl restart "postgresql@$PGV-main"
ok "Imported addresses"

step "Starting address lookup"
cat >/etc/systemd/system/nominatim.service <<UNIT
[Unit]
Description=Nominatim address lookup (Jarvis Maps)
After=network-online.target postgresql.service
Requires=postgresql.service

[Service]
User=maps
WorkingDirectory=$DATA/nominatim
ExecStart=$APP/venv/bin/uvicorn --factory nominatim_api.server.falcon.server:run_wsgi --host 0.0.0.0 --port 8088 --workers 2
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
UNIT
run systemctl daemon-reload
run systemctl enable --now nominatim
for _ in $(seq 1 60); do curl -fsS "http://127.0.0.1:8088/status" >/dev/null 2>&1 && break; sleep 1; done
curl -fsS "http://127.0.0.1:8088/status" >/dev/null 2>&1 || { journalctl -u nominatim -n 30 --no-pager >>"$LOG"; fail "Nominatim didn't start"; }
rm -f "$DATA/region.osm.pbf"
ok "Started address lookup"

step "Setting up live traffic"
# Waits for a TomTom key in /etc/maps/traffic.env; until then directions use normal speeds.
run env JARVIS_REPO="$REPO" JARVIS_BRANCH="$BRANCH" bash -c "$(curl -fsSL "https://raw.githubusercontent.com/$REPO/$BRANCH/install/maps-traffic-install.sh")"
ok "Set up live traffic"

step "Customizing Container"
mkdir -p /etc/systemd/system/container-getty@1.service.d
cat >/etc/systemd/system/container-getty@1.service.d/override.conf <<'GETTY'
[Service]
ExecStart=
ExecStart=-/sbin/agetty --autologin root --noclear --keep-baud tty%I 115200,38400,9600 $TERM
GETTY
run systemctl daemon-reload
run systemctl restart container-getty@1.service
ok "Customized Container"

step "Cleaning up"
run apt-get -y autoremove
run apt-get -y autoclean
ok "Cleaned"
