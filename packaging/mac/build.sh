#!/bin/bash
# Builds "Mr Postman.dmg" on a Mac: a normal download with nothing else to install.
set -euo pipefail
cd "$(dirname "$0")/../.."
rm -rf build dist; mkdir -p build/icon.iconset
for s in 16 32 128 256 512; do
  sips -z $s $s assets/icon.png --out "build/icon.iconset/icon_${s}x${s}.png" >/dev/null
  sips -z $((s*2)) $((s*2)) assets/icon.png --out "build/icon.iconset/icon_${s}x${s}@2x.png" >/dev/null
done
iconutil -c icns build/icon.iconset -o build/icon.icns
PYTHONPATH=. uv run --frozen --group mac pyinstaller --noconfirm --clean --log-level WARN packaging/mac/app.spec
codesign --verify --deep --strict "dist/Mr Postman.app"
name="Mr-Postman-$([ "$(uname -m)" = arm64 ] && echo Apple-chip || echo Intel).dmg"
uv run --frozen --group mac dmgbuild -s packaging/mac/dmg.py -D app="dist/Mr Postman.app" -D background=packaging/mac/background.png "Mr Postman" "dist/$name"
ls -lh "dist/$name"
