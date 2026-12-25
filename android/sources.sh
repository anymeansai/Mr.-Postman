#!/bin/bash
# The exact sources of ffmpeg and what is built into it. ffmpeg.sh builds them. "bash sources.sh pack" puts them, with the
# scripts, into one file: the licence of x264 and ffmpeg (GPL) asks for it to be offered wherever the app is.
get_sources() {
  mkdir -p "$1"
  one() {  # folder, address, commit
    [ -d "$1" ] && [ "$(git -C "$1" rev-parse HEAD)" = "$3" ] && return
    rm -rf "$1"; git init -q "$1"
    git -C "$1" fetch -q --depth 1 "$2" "$3" && git -C "$1" checkout -q FETCH_HEAD
  }
  one "$1/ffmpeg" https://github.com/FFmpeg/FFmpeg 74e4393595cf2b5857f0da925c4e0dd74ea306e5  # 9.1
  one "$1/x264" https://github.com/mirror/x264 b35605ace3ddf7c1a5d67a2eb553f034aef41d55       # stable, April 2025
  one "$1/dav1d" https://github.com/videolan/dav1d 6c7bee685677fd997a431302be4fea8ea4017606   # 1.5.5
}
if [ "${1:-}" = pack ]; then
  set -euo pipefail
  cd "$(dirname "$0")"
  get_sources build/src
  tar --exclude=.git -cJf build/ffmpeg-sources.tar.xz ffmpeg.sh sources.sh -C build src
  ls -l build/ffmpeg-sources.tar.xz
fi
