#!/usr/bin/env bash
# System part of the install, for Debian 13 (also fine on Debian 12 / Ubuntu 24.04). Run with sudo from the
# account that will run Claude Code:  sudo scripts/install-debian.sh
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
  echo "Run with sudo: sudo $0" >&2
  exit 1
fi
TARGET="${SUDO_USER:-${1:-}}"
if [ -z "$TARGET" ] || [ "$TARGET" = root ]; then
  echo "Run it from your normal account with sudo (or pass the user name: $0 claude)." >&2
  exit 1
fi

export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y \
  git curl ca-certificates tmux ffmpeg python3 python3-venv python3-dev \
  build-essential pkg-config cmake bzip2 patch xmlstarlet \
  libssl-dev libncurses-dev libxml2-dev uuid-dev libsqlite3-dev libedit-dev libjansson-dev libcurl4-openssl-dev \
  dbus-user-session

# Let the user's systemd services run without an open SSH session, and start at boot.
loginctl enable-linger "$TARGET"

echo
echo "System packages installed and lingering enabled for $TARGET."
echo "Next, as $TARGET (not root): scripts/build-asterisk.sh && scripts/build-whisper.sh"
