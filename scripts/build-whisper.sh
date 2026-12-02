#!/usr/bin/env bash
# Build whisper.cpp's whisper-server into ~/.claude-phone/whisper.cpp (CPU, no root needed).
set -euo pipefail

ROOT="${CLAUDE_PHONE_HOME:-$HOME/.claude-phone}"
TAG="${WHISPER_TAG:-v1.9.6}"
DIR="$ROOT/whisper.cpp"

mkdir -p "$ROOT"
if [ ! -d "$DIR/.git" ]; then
  git clone --depth 1 --branch "$TAG" https://github.com/ggml-org/whisper.cpp "$DIR"
fi
cd "$DIR"
# GGML_NATIVE tunes for this CPU (AVX2 etc.); turn it off if the container may move between hosts.
cmake -B build -DCMAKE_BUILD_TYPE=Release -DWHISPER_BUILD_EXAMPLES=ON -DWHISPER_BUILD_TESTS=OFF \
  -DBUILD_SHARED_LIBS=OFF -DGGML_NATIVE="${GGML_NATIVE:-ON}"
cmake --build build -j"$(nproc)" --target whisper-server

test -x build/bin/whisper-server
echo "BUILD OK: $DIR/build/bin/whisper-server"
