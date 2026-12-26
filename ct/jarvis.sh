#!/usr/bin/env bash
# Jarvis: create a Proxmox VE container and install Jarvis inside (fresh installs only).
# Run in the Proxmox host shell:
#
#   bash -c "$(curl -fsSL https://raw.githubusercontent.com/ashishkhatri/jarvis/main/ct/jarvis.sh)"
#
# Default or advanced settings, like the community helper scripts. If anything fails, the
# half-made container is removed, so you can simply run the command again.
set -euo pipefail

APP="Jarvis"
NSAPP="jarvis"
REPO="${JARVIS_REPO:-ashishkhatri/jarvis}"
BRANCH="${JARVIS_BRANCH:-main}"
OS_TEMPLATE_PATTERN='^debian-12-standard_.*_amd64\.tar\.(zst|gz|xz)$'

# ---------- look ----------
YW=$'\033[33m'; GN=$'\033[1;92m'; RD=$'\033[01;31m'; BL=$'\033[36m'; BGN=$'\033[4;92m'; DGN=$'\033[32m'
CL=$'\033[m'; BOLD=$'\033[1m'; TAB="  "
CM="${TAB}✔️${TAB}"; CROSS="${TAB}✖️${TAB}"; INFO="${TAB}💡${TAB}"
SPINNER_PID=""

header_info() {
  clear 2>/dev/null || true
  cat <<"EOF"
       __                  _
      / /___ _______   __(_)____
 __  / / __ `/ ___/ | / / / ___/
/ /_/ / /_/ / /   | |/ / (__  )
\____/\__,_/_/    |___/_/____/

EOF
}

spinner() {
  local frames=('⠋' '⠙' '⠹' '⠸' '⠼' '⠴' '⠦' '⠧' '⠇' '⠏') i=0
  while true; do printf "\r${TAB}%s${TAB}${YW}%s${CL}" "${frames[i]}" "$1"; i=$(( (i + 1) % 10 )); sleep 0.1; done
}
msg_info() { stop_spinner; if [ -t 1 ]; then spinner "$1" & SPINNER_PID=$!; else echo -e "${TAB}…${TAB}${YW}$1${CL}"; fi; }
stop_spinner() { if [ -n "$SPINNER_PID" ]; then kill "$SPINNER_PID" 2>/dev/null || true; wait "$SPINNER_PID" 2>/dev/null || true; SPINNER_PID=""; printf "\r\033[K"; fi; }
msg_ok() { stop_spinner; echo -e "${CM}${GN}$1${CL}"; }
msg_error() { stop_spinner; echo -e "${CROSS}${RD}$1${CL}" >&2; }

CREATED=0
cleanup_failed() {
  if [ "$CREATED" -eq 1 ]; then
    msg_info "Removing the unfinished container ${CTID}"
    pct stop "$CTID" >/dev/null 2>&1 || true
    pct destroy "$CTID" --purge >/dev/null 2>&1 || true
    msg_ok "Removed container ${CTID}; run the install command again when ready"
  fi
}
die() { msg_error "$1"; cleanup_failed; exit 3; }
trap 'rc=$?; stop_spinner; if [ "$rc" -ne 3 ]; then msg_error "Stopped at line $LINENO: $BASH_COMMAND"; cleanup_failed; fi' ERR
trap 'stop_spinner' EXIT

wt() { whiptail --backtitle "Proxmox VE Helper Scripts" "$@" 3>&1 1>&2 2>&3 </dev/tty; }

# ---------- checks ----------
header_info
command -v pct >/dev/null || die "Run this on a Proxmox VE host (pct not found)."
[ "$(id -u)" -eq 0 ] || die "Run this as root."
case "$(dpkg --print-architecture 2>/dev/null || uname -m)" in amd64|x86_64) ;; *) die "Only amd64 Proxmox hosts are supported." ;; esac
command -v whiptail >/dev/null || die "whiptail is missing (apt install whiptail)."
[ -r /dev/tty ] || die "Run this from an interactive shell."

wt --title "${APP} LXC" --yesno "This will create a New ${APP} LXC. Proceed?" 10 58 || { clear; echo -e "${CROSS}${RD}User exited script${CL}"; exit 0; }

# ---------- storage ----------
list_storage() {  # $1 = content type -> "name type free" lines
  pvesm status -content "$1" 2>/dev/null | awk 'NR>1 && $3=="active" {printf "%s %s %.1fG\n", $1, $2, $6/1048576}'
}
pick_storage() {  # $1 = content type, $2 = label
  local content="$1" label="$2" lines n menu=() name type free
  lines="$(list_storage "$content")"
  [ -n "$lines" ] || die "No active storage can hold the $label. Enable that content type on a storage (Datacenter → Storage)."
  n=$(echo "$lines" | wc -l)
  if [ "$n" -eq 1 ]; then echo "$lines" | head -n1 | awk '{print $1}'; return; fi
  while read -r name type free; do menu+=("$name" "$type, $free free" "OFF"); done <<<"$lines"
  menu[2]="ON"
  wt --title "STORAGE POOLS" --radiolist "Which storage pool would you like to use for the ${label}?\n(Spacebar to select)" 16 60 6 "${menu[@]}" \
    || die "Cancelled."
}

# ---------- settings ----------
CTID="$(pvesh get /cluster/nextid)"
CT_HOSTNAME="$NSAPP"
CORES=4
MEMORY=6144
DISK=16
BRIDGE="vmbr0"
IP="dhcp"
GW=""
PORT=8000

default_settings() {
  echo -e "${TAB}🖥️${TAB}${BOLD}Operating System:${CL} ${BGN}debian${CL}"
  echo -e "${TAB}🌟${TAB}${BOLD}Version:${CL} ${BGN}12${CL}"
  echo -e "${TAB}📦${TAB}${BOLD}Container Type:${CL} ${BGN}Unprivileged${CL}"
  echo -e "${TAB}💾${TAB}${BOLD}Disk Size:${CL} ${BGN}${DISK} GB${CL}"
  echo -e "${TAB}🧠${TAB}${BOLD}CPU Cores:${CL} ${BGN}${CORES}${CL}"
  echo -e "${TAB}🛠️${TAB}${BOLD}RAM Size:${CL} ${BGN}${MEMORY} MiB${CL}"
  echo -e "${TAB}🆔${TAB}${BOLD}Container ID:${CL} ${BGN}${CTID}${CL}"
}

advanced_settings() {
  CTID=$(wt --title "CONTAINER ID" --inputbox "Set Container ID" 8 58 "$CTID") || die "Cancelled."
  CT_HOSTNAME=$(wt --title "HOSTNAME" --inputbox "Set Hostname" 8 58 "$CT_HOSTNAME") || die "Cancelled."
  DISK=$(wt --title "DISK SIZE" --inputbox "Set Disk Size in GB" 8 58 "$DISK") || die "Cancelled."
  CORES=$(wt --title "CORE COUNT" --inputbox "Allocate CPU Cores" 8 58 "$CORES") || die "Cancelled."
  MEMORY=$(wt --title "RAM" --inputbox "Allocate RAM in MiB (the speech models need about 3 GB)" 8 64 "$MEMORY") || die "Cancelled."
  BRIDGE=$(wt --title "BRIDGE" --inputbox "Set a Bridge" 8 58 "$BRIDGE") || die "Cancelled."
  IP=$(wt --title "IP ADDRESS" --inputbox "Set a Static IPv4 CIDR Address (/24), or dhcp" 8 58 "$IP") || die "Cancelled."
  if [ "$IP" != "dhcp" ]; then
    GW=$(wt --title "GATEWAY IP" --inputbox "Enter gateway IP address" 8 58 "$GW") || die "Cancelled."
  fi
  PORT=$(wt --title "PORT" --inputbox "Port for Jarvis's web app" 8 58 "$PORT") || die "Cancelled."
  echo -e "${TAB}🆔${TAB}${BOLD}Container ID:${CL} ${BGN}${CTID}${CL}"
  echo -e "${TAB}🏠${TAB}${BOLD}Hostname:${CL} ${BGN}${CT_HOSTNAME}${CL}"
  echo -e "${TAB}💾${TAB}${BOLD}Disk Size:${CL} ${BGN}${DISK} GB${CL}"
  echo -e "${TAB}🧠${TAB}${BOLD}CPU Cores:${CL} ${BGN}${CORES}${CL}"
  echo -e "${TAB}🛠️${TAB}${BOLD}RAM Size:${CL} ${BGN}${MEMORY} MiB${CL}"
  echo -e "${TAB}🌉${TAB}${BOLD}Bridge:${CL} ${BGN}${BRIDGE}${CL}"
  echo -e "${TAB}📡${TAB}${BOLD}IP Address:${CL} ${BGN}${IP}${GW:+ via $GW}${CL}"
  echo -e "${TAB}🔌${TAB}${BOLD}Port:${CL} ${BGN}${PORT}${CL}"
  wt --title "ADVANCED SETTINGS COMPLETE" --yesno "Ready to create ${APP} LXC?" 10 58 || die "Cancelled."
}

MODE=$(wt --title "SETTINGS" --menu "Choose an option:" 12 58 3 \
  "1" "Default Settings" "2" "Advanced Settings" "3" "Exit") || MODE=3
case "$MODE" in
  1) header_info; echo -e "${TAB}⚙️${TAB}${BOLD}${BL}Using Default Settings on node $(hostname)${CL}"; default_settings ;;
  2) header_info; echo -e "${TAB}🧩${TAB}${BOLD}${YW}Using Advanced Settings on node $(hostname)${CL}"; advanced_settings ;;
  *) clear; echo -e "${CROSS}${RD}User exited script${CL}"; exit 0 ;;
esac

# ---------- Jarvis settings ----------
LLM_BASE_URL=$(wt --title "MODEL SERVER" --inputbox \
  "Address of the OpenAI-compatible model server.\n\nLM Studio on your PC: http://<PC IP>:1234/v1\n(turn on 'Serve on Local Network' in LM Studio)" \
  13 64 "http://192.168.1.100:1234/v1") || die "Cancelled."
LLM_MODEL=$(wt --title "MODEL" --inputbox "Model name, exactly as the server lists it" 8 64 "qwen/qwen3.8-27b") || die "Cancelled."
USER_NAME=$(wt --title "FORM OF ADDRESS" --inputbox "How should Jarvis address you? (\"Good morning, sir\")\n\nA title like sir, or your first name. He learns your name separately." 11 64 "sir") || die "Cancelled."
WEB_PASSWORD=$(wt --title "WEB APP PASSWORD" --passwordbox "Password for Jarvis's web app\n(leave empty to generate one)" 10 58) || die "Cancelled."
GENERATED=0
if [ -z "$WEB_PASSWORD" ]; then WEB_PASSWORD="$(tr -dc 'A-Za-z0-9' </dev/urandom | head -c 20)"; GENERATED=1; fi
HOST_TZ="$(timedatectl show -p Timezone --value 2>/dev/null || cat /etc/timezone 2>/dev/null || echo America/Chicago)"

[[ "$CTID" =~ ^[0-9]+$ ]] || die "Container ID must be a number."
pct status "$CTID" >/dev/null 2>&1 && die "Container $CTID already exists. Pick another ID (Advanced Settings)."
ip link show "$BRIDGE" >/dev/null 2>&1 || die "Network bridge '$BRIDGE' not found."

STORAGE="$(pick_storage rootdir "container disk")"
TEMPLATE_STORAGE="$(pick_storage vztmpl "template")"
echo -e "${TAB}🚀${TAB}${BOLD}${GN}Creating a ${APP} LXC using the above settings${CL}"
msg_ok "Using ${BL}${STORAGE}${CL}${GN} for container storage and ${BL}${TEMPLATE_STORAGE}${CL}${GN} for templates"

# ---------- template ----------
msg_info "Updating LXC Template List"
pveam update >/dev/null 2>&1 || true
TEMPLATE="$(pveam available --section system 2>/dev/null | awk '{print $2}' | grep -E "$OS_TEMPLATE_PATTERN" | sort -V | tail -n1)"
[ -n "$TEMPLATE" ] || die "Couldn't find a Debian 12 template (pveam available --section system)."
msg_ok "Updated LXC Template List"
if ! pveam list "$TEMPLATE_STORAGE" 2>/dev/null | grep -q "$TEMPLATE"; then
  msg_info "Downloading LXC Template"
  pveam download "$TEMPLATE_STORAGE" "$TEMPLATE" >/dev/null
  msg_ok "Downloaded LXC Template"
fi

# ---------- container ----------
NET="name=eth0,bridge=$BRIDGE,ip=$IP"
[ -n "$GW" ] && NET="$NET,gw=$GW"
msg_info "Creating LXC Container"
pct create "$CTID" "$TEMPLATE_STORAGE:vztmpl/$TEMPLATE" \
  --hostname "$CT_HOSTNAME" --cores "$CORES" --memory "$MEMORY" --swap 1024 \
  --rootfs "$STORAGE:$DISK" --net0 "$NET" \
  --unprivileged 1 --features nesting=1 --onboot 1 --timezone host --tags "$NSAPP" \
  --description "<div align='center'><h2>Jarvis</h2><a href='https://github.com/$REPO'>github.com/$REPO</a></div>" >/dev/null
CREATED=1
msg_ok "LXC Container ${BL}${CTID}${CL}${GN} was successfully created"

msg_info "Starting LXC Container"
pct start "$CTID"
msg_ok "Started LXC Container"
msg_info "Waiting for network"
for _ in $(seq 1 30); do
  pct exec "$CTID" -- bash -c "getent hosts github.com >/dev/null 2>&1" && break
  sleep 2
done
pct exec "$CTID" -- bash -c "getent hosts github.com >/dev/null 2>&1" \
  || die "Container ${CTID} started but has no internet access. Check its network settings."
msg_ok "Network in LXC is reachable"

# ---------- install inside the container ----------
# The installer prints "STEP <text>" / "OK <text>" lines; everything else goes to its log.
LOG="/tmp/jarvis-install-${CTID}.log"
INSTALL_ENV="JARVIS_REPO='$REPO' JARVIS_BRANCH='$BRANCH' LLM_BASE_URL='$LLM_BASE_URL' LLM_MODEL='$LLM_MODEL' \
JARVIS_USER_NAME='$USER_NAME' JARVIS_TIMEZONE='$HOST_TZ' WEB_PASSWORD='$WEB_PASSWORD' JARVIS_PORT='$PORT'"
trap - ERR   # (an ERR trap still fires under set +e: it would remove the container before we show why)
set +e
pct exec "$CTID" -- env LANG=C.UTF-8 LC_ALL=C.UTF-8 bash -c \
  "apt-get update -qq >/dev/null 2>&1 && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq curl ca-certificates >/dev/null 2>&1 \
   && curl -fsSL https://raw.githubusercontent.com/$REPO/$BRANCH/install/jarvis-install.sh -o /root/jarvis-install.sh \
   && $INSTALL_ENV bash /root/jarvis-install.sh" 2>&1 | while IFS= read -r line; do
  case "$line" in
    "STEP "*) msg_info "${line#STEP }" ;;
    "OK "*)   msg_ok "${line#OK }" ;;
    *)        echo "$line" >>"$LOG" ;;
  esac
done
RC=${PIPESTATUS[0]}
set -e
trap 'rc=$?; stop_spinner; if [ "$rc" -ne 3 ]; then msg_error "Stopped at line $LINENO: $BASH_COMMAND"; cleanup_failed; fi' ERR
if [ "$RC" -ne 0 ]; then
  stop_spinner
  pct exec "$CTID" -- cat /var/log/jarvis-install.log >>"$LOG" 2>/dev/null || true
  echo -e "${INFO}${YW}Last lines of the install log (${LOG}):${CL}"
  tail -n 15 "$LOG" | sed "s/^/${TAB}${TAB}/"
  die "Installing ${APP} failed."
fi
pct exec "$CTID" -- rm -f /root/jarvis-install.sh

CTIP="$(pct exec "$CTID" -- hostname -I 2>/dev/null | awk '{print $1}')"
msg_ok "Completed Successfully!\n"
echo -e "${TAB}🚀${TAB}${GN}${APP} setup has been successfully initialized!${CL}"
echo -e "${INFO}${YW}Access it using the following URL:${CL}"
echo -e "${TAB}🌐${TAB}${BGN}http://${CTIP:-<container-ip>}:${PORT}${CL}"
if [ "$GENERATED" -eq 1 ]; then
  echo -e "${INFO}${YW}Web app password:${CL} ${BL}${WEB_PASSWORD}${CL} (also in /opt/jarvis/.env)"
fi
echo -e "${INFO}${YW}Update later:${CL} pct exec ${CTID} -- /usr/local/bin/jarvis-update"
echo -e "${INFO}${YW}Bring over memory from a PC install (jarvis-backup.zip copied to this host):${CL}"
echo -e "${TAB}${TAB}pct push ${CTID} jarvis-backup.zip /root/jarvis-backup.zip && pct exec ${CTID} -- /usr/local/bin/jarvis-restore /root/jarvis-backup.zip"
