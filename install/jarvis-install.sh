#!/usr/bin/env bash
# Installs (or updates) Jarvis inside a Debian container. Called by ct/jarvis.sh, and by the
# container's `update` command. Safe to re-run: settings and memory are kept.
set -Eeuo pipefail
trap 'echo "Install failed at line $LINENO: $BASH_COMMAND" >&2; exit 1' ERR
export LANG=C.UTF-8 LC_ALL=C.UTF-8   # the Debian template ships without locales

[[ -f /root/jarvis-setup.env ]] && source /root/jarvis-setup.env
REPO="${JARVIS_REPO:-https://github.com/ashishkhatri/jarvis}"
BRANCH="${JARVIS_BRANCH:-main}"
APP=/opt/jarvis
HOME_DIR=/var/lib/jarvis
DATA="$HOME_DIR/data"
step() { echo -e " \033[33m…\033[m $1"; }
ok()   { echo -e " \033[1;92m✓\033[m $1"; }
as_jarvis() { runuser -u jarvis -- env HOME="$HOME_DIR" UV_CACHE_DIR="$HOME_DIR/.cache/uv" \
  UV_PYTHON_INSTALL_DIR="$HOME_DIR/python" HF_HOME="$HOME_DIR/.cache/huggingface" "$@"; }

step "System packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq curl git ca-certificates libgomp1 libportaudio2 >/dev/null
ok "System packages"

id jarvis >/dev/null 2>&1 || useradd --system --home-dir "$HOME_DIR" --create-home --shell /usr/sbin/nologin jarvis
mkdir -p "$DATA"

if [[ ! -x /usr/local/bin/uv ]]; then
  step "Installing uv"
  ARCH=$(uname -m)   # x86_64 or aarch64
  TMP=$(mktemp -d)
  curl -fsSL "https://github.com/astral-sh/uv/releases/latest/download/uv-${ARCH}-unknown-linux-gnu.tar.gz" \
    | tar -xz -C "$TMP" --strip-components=1
  install -m 755 "$TMP/uv" "$TMP/uvx" /usr/local/bin/
  rm -rf "$TMP"
fi
UV_VERSION=$(/usr/local/bin/uv --version)
ok "$UV_VERSION"

step "Getting Jarvis"
git config --global --get-all safe.directory | grep -qx "$APP" || git config --global --add safe.directory "$APP"
if [[ -d "$APP/.git" ]]; then
  git -C "$APP" fetch -q origin "$BRANCH"
  git -C "$APP" reset -q --hard "origin/$BRANCH"   # code only; .env and data are not in git
else
  git clone -q --branch "$BRANCH" "$REPO" "$APP"
fi
chown -R jarvis:jarvis "$APP" "$HOME_DIR"
VERSION=$(git -C "$APP" log -1 --format='%h %cd' --date=short)
ok "Jarvis $VERSION"

step "Python packages (first time takes a few minutes)"
# Python 3.11: the wake-word engine's Linux runtime (tflite) has no 3.12 build.
(cd "$APP" && as_jarvis /usr/local/bin/uv sync -q --python 3.11 --extra voice)
ok "Python packages"

if [[ ! -f "$APP/.env" ]]; then
  cat >"$APP/.env" <<CONF
# Jarvis settings. After changing anything: systemctl restart jarvis
LLM_BASE_URL=${LLM_BASE_URL:-http://192.168.1.100:1234/v1}
LLM_MODEL=${LLM_MODEL:-qwen/qwen3.8-27b}
JARVIS_USER_NAME=${JARVIS_USER_NAME:-sir}
JARVIS_TIMEZONE=${JARVIS_TIMEZONE:-America/Chicago}
JARVIS_DATA_DIR=${DATA}
JARVIS_HOST=0.0.0.0
JARVIS_PORT=8000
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
  ok "Settings written to $APP/.env"
fi

step "Speech models"
(cd "$APP" && as_jarvis "$APP/.venv/bin/jarvis" download-models >/dev/null)
ok "Speech models"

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
# Replace Jarvis's memory with a backup zip made by `jarvis backup`.
set -e
[[ -f "$1" ]] || { echo "usage: jarvis-restore /path/to/jarvis-backup.zip"; exit 1; }
cp "$1" /tmp/jarvis-restore.zip && chown jarvis:jarvis /tmp/jarvis-restore.zip
systemctl stop jarvis
jarvis restore /tmp/jarvis-restore.zip
rm -f /tmp/jarvis-restore.zip
systemctl start jarvis
echo "Restored. Jarvis restarted."
CMD
cat >/usr/bin/update <<CMD
#!/usr/bin/env bash
# Update Jarvis to the latest version (keeps settings and memory).
set -e
curl -fsSL ${REPO/github.com/raw.githubusercontent.com}/${BRANCH}/install/jarvis-install.sh -o /root/jarvis-install.sh
JARVIS_REPO=$REPO JARVIS_BRANCH=$BRANCH bash /root/jarvis-install.sh
CMD
chmod 755 /usr/local/bin/jarvis /usr/local/bin/jarvis-restore /usr/bin/update

systemctl daemon-reload
systemctl enable -q jarvis
systemctl restart jarvis
sleep 3
systemctl is-active -q jarvis && ok "Jarvis service running" || { journalctl -u jarvis -n 30 --no-pager; exit 1; }
