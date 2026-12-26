#!/usr/bin/env bash
# Newer map data for Jarvis Maps. Inside the container: maps-update
# From the Proxmox host:  pct exec <CTID> -- /usr/local/bin/maps-update
#
# - Directions: downloads the area again and rebuilds the road network beside the old one
#   (20-40 minutes for Texas), then swaps it in. Directions keep working until the swap.
# - Addresses: applies OpenStreetMap's changes since the last update (Geofabrik's daily diffs).
set -Eeuo pipefail
export LANG=C.UTF-8 LC_ALL=C.UTF-8
APP=/opt/maps
DATA=/var/lib/maps
ok()   { echo -e "  ✔️  $1"; }
info() { echo -e "  …  $1"; }
die()  { echo -e "  ✖️  $1" >&2; exit 1; }
as_maps() { (cd "$DATA" && runuser -u maps -- env HOME="$DATA" PATH="$APP/venv/bin:$PATH" "$@"); }

[ "$(id -u)" -eq 0 ] || die "Run as root."
[ -d "$APP/venv" ] || die "Jarvis Maps isn't installed here."
URL="$(cat "$DATA/region-url")"

info "Updating the map programs"
as_maps env UV_NO_CONFIG=1 UV_CACHE_DIR="$DATA/.cache/uv" UV_PYTHON_INSTALL_DIR="$DATA/python" /usr/local/bin/uv pip install -q \
  -p "$APP/venv/bin/python" --upgrade pyvalhalla nominatim-db nominatim-api osmium >/dev/null
ok "Updated the map programs"

info "Downloading $(basename "$URL")"
as_maps curl -fsSL --retry 3 -o "$DATA/region.osm.pbf" "$URL"
ok "Downloaded"

info "Rebuilding the road network (20-40 minutes)"
NEW="$DATA/valhalla.new"
rm -rf "$NEW"; mkdir -p "$NEW/tiles"; chown -R maps:maps "$NEW"
sed -e "s#$DATA/valhalla/#$NEW/#g" "$DATA/valhalla/valhalla.json" > "$NEW/valhalla.json"
as_maps "$APP/venv/bin/python" -m valhalla valhalla_build_tiles -c "$NEW/valhalla.json" "$DATA/region.osm.pbf" >"$NEW/build.log" 2>&1 \
  || die "Building failed; the old road network is still in use (log: $NEW/build.log)"
as_maps "$APP/venv/bin/python" -m valhalla.valhalla_build_extract -c "$NEW/valhalla.json" --with-traffic >>"$NEW/build.log" 2>&1
rm -rf "$NEW/tiles" "$DATA/region.osm.pbf"
sed -i -e "s#$NEW/#$DATA/valhalla/#g" "$NEW/valhalla.json"
systemctl stop valhalla
rm -rf "$DATA/valhalla.old"; mv "$DATA/valhalla" "$DATA/valhalla.old"; mv "$NEW" "$DATA/valhalla"
systemctl start valhalla
for _ in $(seq 1 60); do curl -fsS http://127.0.0.1:8002/status >/dev/null 2>&1 && break; sleep 1; done
if curl -fsS http://127.0.0.1:8002/status >/dev/null 2>&1; then
  rm -rf "$DATA/valhalla.old"; ok "Directions use the new map"
else
  systemctl stop valhalla; rm -rf "$DATA/valhalla"; mv "$DATA/valhalla.old" "$DATA/valhalla"; systemctl start valhalla
  die "The new road network didn't start; put the old one back"
fi

info "Updating addresses"
if as_maps "$APP/venv/bin/nominatim" replication --once --project-dir "$DATA/nominatim" >/dev/null 2>&1; then
  ok "Addresses are up to date"
else
  echo "  ⚠️  Couldn't update addresses (directions are updated)."
fi

info "Updating live traffic"
if bash -c "$(curl -fsSL https://raw.githubusercontent.com/ashishkhatri/jarvis/main/install/maps-traffic-install.sh)" >/dev/null 2>&1; then
  ok "Live traffic is up to date"
else
  echo "  ⚠️  Couldn't update live traffic (journalctl -u maps-traffic)."
fi
