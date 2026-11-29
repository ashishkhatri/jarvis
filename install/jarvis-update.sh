#!/usr/bin/env bash
# Update Jarvis to the latest version from GitHub. Keeps settings (.env) and memory (data).
# Inside the container:   jarvis-update
# From the Proxmox host:  pct exec <CTID> -- /usr/local/bin/jarvis-update
set -Eeuo pipefail
export LANG=C.UTF-8 LC_ALL=C.UTF-8

REPO="${JARVIS_REPO:-ashishkhatri/jarvis}"
BRANCH="${JARVIS_BRANCH:-main}"
APP=/opt/jarvis
HOME_DIR=/var/lib/jarvis
PORT="$(grep -E '^JARVIS_PORT=' "$APP/.env" 2>/dev/null | cut -d= -f2 || true)"
PORT="${PORT:-8000}"

ok()   { echo -e "  ✔️  $1"; }
info() { echo -e "  …  $1"; }
die()  { echo -e "  ✖️  $1" >&2; exit 1; }
[ "$(id -u)" -eq 0 ] || die "Run as root."
[ -d "$APP" ] || die "Jarvis isn't installed in $APP."

info "Downloading the latest Jarvis"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
curl -fsSL "https://github.com/$REPO/archive/refs/heads/$BRANCH.tar.gz" | tar -xz -C "$TMP" --strip-components=1 \
  || die "Download failed."
ok "Downloaded"

info "Installing the new code (settings and memory are kept)"
# Replace everything except the Python environment, settings and data.
find "$APP" -mindepth 1 -maxdepth 1 ! -name .venv ! -name .env ! -name data -exec rm -rf {} +
(cd "$TMP" && tar --exclude=./.git -cf - .) | tar -xf - -C "$APP"
chown -R jarvis:jarvis "$APP"
install -m 755 "$APP/install/jarvis-update.sh" /usr/local/bin/jarvis-update
ok "Installed the new code"

info "Updating Python packages"
(cd "$APP" && runuser -u jarvis -- env HOME="$HOME_DIR" UV_CACHE_DIR="$HOME_DIR/.cache/uv" \
  UV_PYTHON_INSTALL_DIR="$HOME_DIR/python" /usr/local/bin/uv sync -q --python 3.11 --extra voice) \
  || die "Updating packages failed."
ok "Packages up to date"

info "Restarting Jarvis"
systemctl restart jarvis
for _ in $(seq 1 30); do
  curl -fsS "http://127.0.0.1:$PORT/health" >/dev/null 2>&1 && break
  sleep 1
done
curl -fsS "http://127.0.0.1:$PORT/health" >/dev/null 2>&1 || die "Jarvis didn't come back up. Check: journalctl -u jarvis -n 50"
ok "Jarvis updated and running"
