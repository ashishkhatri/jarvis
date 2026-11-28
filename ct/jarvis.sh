#!/usr/bin/env bash
# Jarvis: a local, Jarvis-first personal assistant. Proxmox VE installer (community-scripts style).
#
# Run on the Proxmox host shell:
#   bash -c "$(curl -fsSL https://raw.githubusercontent.com/ashishkhatri/jarvis/main/ct/jarvis.sh)"
#
# Creates a Debian LXC, installs Jarvis as a service, and prints the address of his web app.
# To update later, open the container's console and run: update
set -Eeuo pipefail

REPO="${JARVIS_REPO:-https://github.com/ashishkhatri/jarvis}"
BRANCH="${JARVIS_BRANCH:-main}"
RAW="${REPO/github.com/raw.githubusercontent.com}/${BRANCH}"

YW=$'\033[33m'; GN=$'\033[1;92m'; RD=$'\033[01;31m'; BL=$'\033[36m'; CL=$'\033[m'
msg_info()  { echo -e " ${YW}…${CL} $1"; }
msg_ok()    { echo -e " ${GN}✓${CL} $1"; }
msg_error() { echo -e " ${RD}✗${CL} $1" >&2; }
die()       { msg_error "$1"; exit 1; }
trap 'die "Failed at line $LINENO: $BASH_COMMAND"' ERR

header() {
  clear
  cat <<'ART'
       _                  _
      | | __ _ _ ____   _(_)___
   _  | |/ _` | '__\ \ / / / __|
  | |_| | (_| | |   \ V /| \__ \
   \___/ \__,_|_|    \_/ |_|___/   local personal assistant
ART
  echo
}

[[ $EUID -eq 0 ]] || die "Run this as root on the Proxmox host."
command -v pct >/dev/null || die "This must run on a Proxmox VE host (pct not found)."
command -v whiptail >/dev/null || die "whiptail is missing (apt install whiptail)."

header
TITLE="Jarvis LXC"
whiptail --title "$TITLE" --yesno "This creates a new LXC container and installs Jarvis in it.\n\nProceed?" 10 60 || exit 0

# --- container settings ------------------------------------------------------------------
CTID=$(pvesh get /cluster/nextid)
HN="jarvis"; CORES=4; RAM=6144; DISK=16; BRIDGE="vmbr0"; IP="dhcp"; GW=""

mapfile -t STORAGES < <(pvesm status --content rootdir | awk 'NR>1 {print $1}')
mapfile -t TSTORAGES < <(pvesm status --content vztmpl | awk 'NR>1 {print $1}')
[[ ${#STORAGES[@]} -gt 0 ]] || die "No storage on this host can hold containers."
[[ ${#TSTORAGES[@]} -gt 0 ]] || die "No storage on this host can hold container templates."
STORAGE="${STORAGES[0]}"; TSTORAGE="${TSTORAGES[0]}"
if [[ ${#STORAGES[@]} -gt 1 ]]; then
  MENU=(); for s in "${STORAGES[@]}"; do MENU+=("$s" ""); done
  STORAGE=$(whiptail --title "$TITLE" --menu "Storage for the container's disk:" 15 60 6 "${MENU[@]}" 3>&1 1>&2 2>&3) || exit 0
fi

if whiptail --title "$TITLE" --yesno "Use default container settings?\n\n  ID ${CTID}, hostname ${HN}\n  ${CORES} cores, $((RAM / 1024)) GB RAM, ${DISK} GB disk\n  network ${BRIDGE}, DHCP" \
    --yes-button "Defaults" --no-button "Advanced" 14 60; then :; else
  CTID=$(whiptail --title "$TITLE" --inputbox "Container ID" 8 50 "$CTID" 3>&1 1>&2 2>&3) || exit 0
  HN=$(whiptail --title "$TITLE" --inputbox "Hostname" 8 50 "$HN" 3>&1 1>&2 2>&3) || exit 0
  CORES=$(whiptail --title "$TITLE" --inputbox "CPU cores" 8 50 "$CORES" 3>&1 1>&2 2>&3) || exit 0
  RAM=$(whiptail --title "$TITLE" --inputbox "RAM in MB (speech models need ~3 GB)" 8 50 "$RAM" 3>&1 1>&2 2>&3) || exit 0
  DISK=$(whiptail --title "$TITLE" --inputbox "Disk size in GB" 8 50 "$DISK" 3>&1 1>&2 2>&3) || exit 0
  BRIDGE=$(whiptail --title "$TITLE" --inputbox "Network bridge" 8 50 "$BRIDGE" 3>&1 1>&2 2>&3) || exit 0
  IP=$(whiptail --title "$TITLE" --inputbox "IP address: dhcp, or static like 192.168.1.50/24" 8 60 "$IP" 3>&1 1>&2 2>&3) || exit 0
  if [[ "$IP" != "dhcp" ]]; then
    GW=$(whiptail --title "$TITLE" --inputbox "Gateway, e.g. 192.168.1.1" 8 50 "" 3>&1 1>&2 2>&3) || exit 0
  fi
fi
pct status "$CTID" >/dev/null 2>&1 && die "Container ID $CTID is already in use."

# --- Jarvis settings -----------------------------------------------------------------------
LLM_BASE_URL=$(whiptail --title "$TITLE" --inputbox \
  "Where does the language model run? (an OpenAI-compatible URL)\n\nLM Studio on your PC: http://<PC's IP>:1234/v1\n(in LM Studio, turn on 'Serve on Local Network')" \
  13 70 "http://192.168.1.100:1234/v1" 3>&1 1>&2 2>&3) || exit 0
LLM_MODEL=$(whiptail --title "$TITLE" --inputbox "Model name, exactly as the server lists it" 8 70 "qwen/qwen3.8-27b" 3>&1 1>&2 2>&3) || exit 0
USER_NAME=$(whiptail --title "$TITLE" --inputbox "What should Jarvis call you?" 8 50 "sir" 3>&1 1>&2 2>&3) || exit 0
HOST_TZ=$(timedatectl show -p Timezone --value 2>/dev/null || cat /etc/timezone 2>/dev/null || echo "America/Chicago")
TZ_NAME=$(whiptail --title "$TITLE" --inputbox "Time zone" 8 50 "$HOST_TZ" 3>&1 1>&2 2>&3) || exit 0
WEB_PASSWORD=$(whiptail --title "$TITLE" --passwordbox "Password for Jarvis's web app\n(leave empty to generate one)" 10 60 3>&1 1>&2 2>&3) || exit 0
GENERATED=0
if [[ -z "$WEB_PASSWORD" ]]; then WEB_PASSWORD=$(tr -dc 'A-Za-z0-9' </dev/urandom | head -c 20); GENERATED=1; fi

header
# --- template --------------------------------------------------------------------------------
msg_info "Finding the latest Debian template"
pveam update >/dev/null 2>&1 || true
TEMPLATE=$(pveam available --section system | awk '{print $2}' | grep -E '^debian-1[2-9]-standard' | sort -V | tail -1)
[[ -n "$TEMPLATE" ]] || die "No Debian template available from pveam."
if ! pveam list "$TSTORAGE" | grep -q "$TEMPLATE"; then
  msg_info "Downloading $TEMPLATE"
  pveam download "$TSTORAGE" "$TEMPLATE" >/dev/null
fi
msg_ok "Template $TEMPLATE"

# --- container -------------------------------------------------------------------------------
NET="name=eth0,bridge=${BRIDGE},ip=${IP}"
[[ -n "$GW" ]] && NET+=",gw=${GW}"
msg_info "Creating container $CTID"
pct create "$CTID" "${TSTORAGE}:vztmpl/${TEMPLATE}" \
  --hostname "$HN" --cores "$CORES" --memory "$RAM" --swap 1024 \
  --rootfs "${STORAGE}:${DISK}" --net0 "$NET" \
  --unprivileged 1 --features nesting=1 --onboot 1 --tags jarvis \
  --description "Jarvis personal assistant. Web app on port 8000. Update: run 'update' in the console." >/dev/null
msg_ok "Created container $CTID ($HN)"

msg_info "Starting container"
pct start "$CTID"
for _ in $(seq 1 30); do
  pct exec "$CTID" -- getent hosts github.com >/dev/null 2>&1 && break
  sleep 2
done
pct exec "$CTID" -- getent hosts github.com >/dev/null 2>&1 || die "The container has no internet access."
msg_ok "Container is online"

# --- install ---------------------------------------------------------------------------------
SETUP=$(mktemp); chmod 600 "$SETUP"
cat >"$SETUP" <<CONF
JARVIS_REPO='${REPO}'
JARVIS_BRANCH='${BRANCH}'
LLM_BASE_URL='${LLM_BASE_URL}'
LLM_MODEL='${LLM_MODEL}'
JARVIS_USER_NAME='${USER_NAME}'
JARVIS_TIMEZONE='${TZ_NAME}'
WEB_PASSWORD='${WEB_PASSWORD}'
CONF
INSTALLER=$(mktemp)
curl -fsSL "${RAW}/install/jarvis-install.sh" -o "$INSTALLER" || die "Couldn't download the install script from ${RAW}"
pct push "$CTID" "$SETUP" /root/jarvis-setup.env --perms 600
pct push "$CTID" "$INSTALLER" /root/jarvis-install.sh --perms 700
rm -f "$SETUP" "$INSTALLER"
msg_info "Installing Jarvis inside the container (a few minutes: Python, packages, speech models)"
pct exec "$CTID" -- env LANG=C.UTF-8 LC_ALL=C.UTF-8 bash /root/jarvis-install.sh
pct exec "$CTID" -- rm -f /root/jarvis-setup.env

CT_IP=$(pct exec "$CTID" -- hostname -I | awk '{print $1}')
echo
msg_ok "Jarvis is running."
echo
echo -e "  Web app:   ${BL}http://${CT_IP}:8000${CL}"
[[ $GENERATED -eq 1 ]] && echo -e "  Password:  ${BL}${WEB_PASSWORD}${CL}   (saved in /opt/jarvis/.env)"
echo
echo "  Next:"
echo "   - Bring over memory from another Jarvis: copy its jarvis-backup.zip to this host, then"
echo "       pct push ${CTID} jarvis-backup.zip /root/jarvis-backup.zip && pct exec ${CTID} -- jarvis-restore /root/jarvis-backup.zip"
echo "   - Publish it: Nginx Proxy Manager -> http://${CT_IP}:8000 (see PHONE-SETUP.md)"
echo "   - Settings live in /opt/jarvis/.env inside the container (then: systemctl restart jarvis)"
echo "   - Update later: pct enter ${CTID}, then run: update"
