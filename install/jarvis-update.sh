#!/usr/bin/env bash
# Update Jarvis to the latest version from GitHub. Keeps settings (.env) and memory (data).
# Inside the container:   jarvis-update            (add --force to reinstall the same version)
# From the Proxmox host:  pct exec <CTID> -- /usr/local/bin/jarvis-update
set -Eeuo pipefail
export LANG=C.UTF-8 LC_ALL=C.UTF-8

REPO="${JARVIS_REPO:-ashishkhatri/jarvis}"
BRANCH="${JARVIS_BRANCH:-main}"
APP=/opt/jarvis
HOME_DIR=/var/lib/jarvis
STAMP="$HOME_DIR/installed-commit"   # which commit is installed, for "already up to date" and the changelog
API="https://api.github.com/repos/$REPO"

BOLD=$'\e[1m'; DIM=$'\e[2m'; GN=$'\e[32m'; CL=$'\e[0m'
ok()   { echo -e "  ✔️  $1"; }
info() { echo -e "  …  $1"; }
die()  { echo -e "  ✖️  $1" >&2; exit 1; }

# A JSON helper that works whether or not the system has python3 (Jarvis's own Python always exists).
py() { if [ -x "$APP/.venv/bin/python" ]; then "$APP/.venv/bin/python" "$@"; else python3 "$@"; fi; }

version_of() {  # the version in a pyproject.toml
  grep -m1 -E '^version *= *"' "$1" 2>/dev/null | sed -E 's/^version *= *"([^"]+)".*/\1/' || true
}

changelog() {  # bullet list of commit titles between two commits, oldest first
  curl -fsSL -H "Accept: application/vnd.github+json" "$API/compare/$1...$2" 2>/dev/null | py -c '
import json, sys
data = json.load(sys.stdin)
commits = data.get("commits", [])
for c in commits[-40:]:
    title = c["commit"]["message"].splitlines()[0].strip()
    print("     • " + title)
if len(commits) > 40:
    print(f"     • …and {len(commits) - 40} earlier changes")
' 2>/dev/null || true
}

main() {
  [ "$(id -u)" -eq 0 ] || die "Run as root."
  [ -d "$APP" ] || die "Jarvis isn't installed in $APP."
  local force=0
  [ "${1:-}" = "--force" ] && force=1

  local port
  port="$(grep -E '^JARVIS_PORT=' "$APP/.env" 2>/dev/null | cut -d= -f2 || true)"
  port="${port:-8000}"

  local old_version old_sha new_sha
  old_version="$(version_of "$APP/pyproject.toml")"
  old_sha="$(cat "$STAMP" 2>/dev/null || true)"
  if [ -z "$old_sha" ] && [ -d "$APP/.git" ] && command -v git >/dev/null; then
    old_sha="$(git -C "$APP" rev-parse HEAD 2>/dev/null || true)"
  fi

  info "Checking for updates"
  # Ask git first: GitHub's API answer is cached for up to a minute (Cache-Control: s-maxage=60),
  # so right after a push it can still name the previous commit and say "already up to date".
  new_sha=""
  if command -v git >/dev/null; then
    new_sha="$(git ls-remote "https://github.com/$REPO" "refs/heads/$BRANCH" 2>/dev/null | cut -f1 || true)"
  fi
  if [ -z "$new_sha" ]; then
    new_sha="$(curl -fsSL -H "Accept: application/vnd.github.sha" -H "Cache-Control: no-cache" \
      "$API/commits/$BRANCH?nocache=$(date +%s)" 2>/dev/null || true)"
  fi
  if [ -n "$new_sha" ] && [ "$new_sha" = "$old_sha" ] && [ "$force" -eq 0 ]; then
    ok "Already up to date: ${BOLD}Jarvis ${old_version:-?}${CL} ${DIM}(${old_sha:0:7})${CL}"
    exit 0
  fi

  local notes=""
  if [ -z "$new_sha" ]; then
    info "Couldn't reach GitHub's API, so updating to the latest code without a changelog"
  elif [ -n "$old_sha" ] && [ "$old_sha" != "$new_sha" ]; then
    notes="$(changelog "$old_sha" "$new_sha")"
  fi

  info "Downloading the latest Jarvis"
  TMP="$(mktemp -d)"
  trap 'rm -rf "$TMP"' EXIT
  curl -fsSL "https://github.com/$REPO/archive/${new_sha:-refs/heads/$BRANCH}.tar.gz" \
    | tar -xz -C "$TMP" --strip-components=1 || die "Download failed."
  local new_version
  new_version="$(version_of "$TMP/pyproject.toml")"
  ok "Downloaded Jarvis ${new_version:-?}"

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

  # Older installs: don't let a slow stop hold up the restart (systemd's default wait is 90 s).
  if [ ! -f /etc/systemd/system/jarvis.service.d/stop.conf ]; then
    mkdir -p /etc/systemd/system/jarvis.service.d
    printf '[Service]\nTimeoutStopSec=15\n' > /etc/systemd/system/jarvis.service.d/stop.conf
    systemctl daemon-reload
  fi

  info "Restarting Jarvis"
  local stop_started=$SECONDS
  systemctl restart jarvis
  for _ in $(seq 1 30); do
    curl -fsS "http://127.0.0.1:$port/health" >/dev/null 2>&1 && break
    sleep 1
  done
  curl -fsS "http://127.0.0.1:$port/health" >/dev/null 2>&1 \
    || die "Jarvis didn't come back up. Check: journalctl -u jarvis -n 50"
  ok "Restarted in $((SECONDS - stop_started)) s"
  [ -n "$new_sha" ] && echo "$new_sha" > "$STAMP"

  echo
  if [ "${old_version:-}" = "${new_version:-}" ]; then
    echo -e "  ${GN}${BOLD}Jarvis updated: ${new_version:-?}${CL} ${DIM}(${old_sha:0:7} → ${new_sha:0:7})${CL}"
  else
    echo -e "  ${GN}${BOLD}Jarvis updated: ${old_version:-?} → ${new_version:-?}${CL} ${DIM}(${new_sha:0:7})${CL}"
  fi
  if [ -n "$notes" ]; then
    echo -e "\n  ${BOLD}What's new:${CL}"
    echo "$notes"
  elif [ -z "$old_sha" ]; then
    echo -e "  ${DIM}(The previous version wasn't recorded, so there's no changelog this time. Future updates will list what changed.)${CL}"
  fi
  echo
}

# Everything runs from main, so bash has read the whole script before the update replaces it.
main "$@"
exit
