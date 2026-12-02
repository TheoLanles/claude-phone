#!/usr/bin/env bash
# Build Asterisk 22 from source into ~/.claude-phone/asterisk (Debian/Ubuntu; no root needed for this step).
# Build deps come from scripts/install-debian.sh. The macOS-only fixes from docs/build-notes.md are gone;
# what's left: bundled pjproject, the menuselect choices, a pinned ASTDATADIR for `make install`, and regenerated XML docs.
set -euo pipefail

VER=22.11.0
ROOT="${CLAUDE_PHONE_HOME:-$HOME/.claude-phone}"
PREFIX="$ROOT/asterisk"
SRC="$ROOT/src"
TARBALL="${ASTERISK_TARBALL:-}"

mkdir -p "$SRC" "$PREFIX"
cd "$SRC"
if [ ! -d "asterisk-$VER" ]; then
  if [ -z "$TARBALL" ]; then
    TARBALL="$SRC/asterisk-$VER.tar.gz"
    curl -fL -o "$TARBALL" "https://downloads.asterisk.org/pub/telephony/asterisk/asterisk-$VER.tar.gz" \
      || curl -fL -o "$TARBALL" "https://github.com/asterisk/asterisk/archive/refs/tags/$VER.tar.gz"
  fi
  tar xzf "$TARBALL"
fi
cd "asterisk-$VER"

./configure --prefix="$PREFIX" --with-pjproject-bundled --with-jansson-bundled=no

make menuselect.makeopts
menuselect/menuselect \
  --disable app_voicemail --disable app_voicemail_imap --disable app_voicemail_odbc \
  --enable res_mwi_external --enable res_mwi_external_ami --enable res_ari_mailboxes \
  --disable BUILD_NATIVE --enable codec_opus \
  menuselect.makeopts

make -j"$(nproc)"
# The bundled pjproject exports prefix=/opt/pjproject, which leaks into ASTDATADIR (${prefix}/var/lib/asterisk)
# inside its sub-make; pin it so a non-root install stays under $PREFIX.
make install ASTDATADIR="$PREFIX/var/lib/asterisk"

# Regenerate XML docs or Stasis init fails ("Cannot update type 'declined_message_types'").
rm -f doc/core-en_US.xml
make doc/core-en_US.xml
mkdir -p "$PREFIX/var/lib/asterisk/documentation"
cp doc/core-en_US.xml doc/appdocsxml.* "$PREFIX/var/lib/asterisk/documentation/"

test -x "$PREFIX/sbin/asterisk"
echo "BUILD OK: $PREFIX/sbin/asterisk"
