#!/usr/bin/env bash
# Installs Jarvis in a fresh Debian container. Called by ct/jarvis.sh, which passes the
# settings as environment variables and shows the "STEP"/"OK" lines as progress.
# Details of every step go to /var/log/jarvis-install.log.
set -Eeuo pipefail
export LANG=C.UTF-8 LC_ALL=C.UTF-8 DEBIAN_FRONTEND=noninteractive

REPO="${JARVIS_REPO:-ashishkhatri/jarvis}"
BRANCH="${JARVIS_BRANCH:-main}"
PORT="${JARVIS_PORT:-8000}"
APP=/opt/jarvis
HOME_DIR=/var/lib/jarvis
DATA="$HOME_DIR/data"
LOG=/var/log/jarvis-install.log
: >"$LOG"

step() { echo "STEP $1"; echo "== $1" >>"$LOG"; }
ok()   { echo "OK $1"; }
fail() { echo "Failed: $1 (see $LOG)" >&2; tail -n 20 "$LOG" >&2; exit 1; }
trap 'fail "line $LINENO: $BASH_COMMAND"' ERR
run() { "$@" >>"$LOG" 2>&1; }
as_jarvis() { runuser -u jarvis -- env HOME="$HOME_DIR" UV_CACHE_DIR="$HOME_DIR/.cache/uv" \
  UV_PYTHON_INSTALL_DIR="$HOME_DIR/python" HF_HOME="$HOME_DIR/.cache/huggingface" "$@"; }

[ -e "$APP" ] && fail "$APP already exists: this installer is for fresh containers only."

step "Installing Dependencies"
run apt-get update -qq
run apt-get install -y -qq curl git ca-certificates libgomp1 libportaudio2
ok "Installed Dependencies"

step "Setting up uv"
TMP="$(mktemp -d)"
run bash -c "curl -fsSL https://github.com/astral-sh/uv/releases/latest/download/uv-$(uname -m)-unknown-linux-gnu.tar.gz \
  | tar -xz -C '$TMP' --strip-components=1"
install -m 755 "$TMP/uv" "$TMP/uvx" /usr/local/bin/
rm -rf "$TMP"
UV_VERSION="$(/usr/local/bin/uv --version | awk '{print $2}')"
ok "Set up uv ${UV_VERSION}"

step "Installing Jarvis"
useradd --system --home-dir "$HOME_DIR" --create-home --shell /usr/sbin/nologin jarvis
mkdir -p "$DATA"
run git clone --depth 1 --branch "$BRANCH" "https://github.com/$REPO" "$APP"
rm -rf "$APP/.git"
chown -R jarvis:jarvis "$APP" "$HOME_DIR"
ok "Installed Jarvis"

step "Setting up Python (a few minutes)"
# Python 3.11: the wake-word engine's Linux runtime (tflite) has no 3.12 build.
(cd "$APP" && run as_jarvis /usr/local/bin/uv sync --python 3.11 --extra voice)
ok "Set up Python"

step "Configuring Jarvis"
cat >"$APP/.env" <<CONF
# Jarvis settings. After changing anything: systemctl restart jarvis
LLM_BASE_URL=${LLM_BASE_URL:-http://192.168.1.100:1234/v1}
LLM_MODEL=${LLM_MODEL:-qwen/qwen3.8-27b}
JARVIS_USER_NAME=${JARVIS_USER_NAME:-sir}
JARVIS_TIMEZONE=${JARVIS_TIMEZONE:-America/Chicago}
JARVIS_DATA_DIR=${DATA}
JARVIS_HOST=0.0.0.0
JARVIS_PORT=${PORT}
WEB_PASSWORD=${WEB_PASSWORD:-}
WEB_PUBLIC_URL=
TTS_ENGINE=kokoro
TTS_VOICE=bm_george
STT_MODEL=small.en
# Push notifications (see PHONE-SETUP.md)
NTFY_URL=
NTFY_TOPIC=jarvis
NTFY_TOKEN=
CONF
chown jarvis:jarvis "$APP/.env"
chmod 600 "$APP/.env"
ok "Configured Jarvis"

step "Downloading speech models"
(cd "$APP" && run as_jarvis "$APP/.venv/bin/jarvis" download-models)
ok "Downloaded speech models"

step "Creating Service"
cat >/etc/systemd/system/jarvis.service <<UNIT
[Unit]
Description=Jarvis personal assistant
After=network-online.target
Wants=network-online.target

[Service]
User=jarvis
WorkingDirectory=$APP
Environment=HOME=$HOME_DIR HF_HOME=$HOME_DIR/.cache/huggingface
ExecStart=$APP/.venv/bin/jarvis serve
Restart=always
RestartSec=5
TimeoutStopSec=15

[Install]
WantedBy=multi-user.target
UNIT
# `jarvis ...` runs the CLI as the service user, from the app folder (reads .env).
cat >/usr/local/bin/jarvis <<CMD
#!/usr/bin/env bash
cd $APP && exec runuser -u jarvis -- env HOME=$HOME_DIR HF_HOME=$HOME_DIR/.cache/huggingface $APP/.venv/bin/jarvis "\$@"
CMD
cat >/usr/local/bin/jarvis-restore <<'CMD'
#!/usr/bin/env bash
# Replace Jarvis's memory with a backup zip made by `jarvis backup` (or backup.bat on Windows).
set -e
[ -f "$1" ] || { echo "usage: jarvis-restore /path/to/jarvis-backup.zip"; exit 1; }
install -o jarvis -g jarvis -m 600 "$1" /tmp/jarvis-restore.zip
systemctl stop jarvis
/usr/local/bin/jarvis restore /tmp/jarvis-restore.zip
rm -f /tmp/jarvis-restore.zip
systemctl start jarvis
echo "Restored. Jarvis restarted."
CMD
install -m 755 "$APP/install/jarvis-update.sh" /usr/local/bin/jarvis-update
git -C "$APP" rev-parse HEAD > "$HOME_DIR/installed-commit" 2>/dev/null || true  # for jarvis-update's changelog
chmod 755 /usr/local/bin/jarvis /usr/local/bin/jarvis-restore
run systemctl daemon-reload
run systemctl enable --now jarvis
for _ in $(seq 1 30); do
  curl -fsS "http://127.0.0.1:$PORT/health" >/dev/null 2>&1 && break
  sleep 1
done
curl -fsS "http://127.0.0.1:$PORT/health" >/dev/null 2>&1 || { journalctl -u jarvis -n 30 --no-pager >>"$LOG"; fail "Jarvis didn't start"; }
ok "Created Service"

step "Customizing Container"
# Console logs straight in as root, like the community helper scripts.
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
