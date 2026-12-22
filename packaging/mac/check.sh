#!/bin/bash
# Installs the finished download the way a person does (open it, copy the app to Applications, open the app)
# and checks that the program answers, makes a real video, and closes cleanly.
set -euo pipefail
cd "$(dirname "$0")/../.."
LOG="$HOME/Library/Application Support/MrPostman/postman.log"
trap 'code=$?; if [ $code != 0 ]; then echo "--- what the app wrote down:"; tail -n 60 "$LOG" || true; fi' EXIT
hdiutil attach -nobrowse -mountpoint /tmp/mp dist/*.dmg >/dev/null
rm -rf "/Applications/Mr Postman.app"; cp -R "/tmp/mp/Mr Postman.app" /Applications/; hdiutil detach /tmp/mp >/dev/null
open "/Applications/Mr Postman.app"
up() { for _ in $(seq 90); do curl -fsS http://127.0.0.1:8174/api/state -o /tmp/state.json 2>/dev/null && return 0; sleep 1; done; echo "the app did not answer"; return 1; }
up; echo "app opened"
uv run --frozen python packaging/mac/try_it.py
sleep 3; screencapture -x dist/window.png || true
# A small copy goes into the log, so the window can be looked at without downloading anything.
sips -Z 1100 -s format jpeg -s formatOptions 55 dist/window.png --out dist/window.jpg >/dev/null && { echo "WINDOW-START"; base64 -b 200 -i dist/window.jpg; echo "WINDOW-END"; } || true
osascript -e 'tell application "Mr Postman" to quit' || pkill -f "Mr Postman" || true
for _ in $(seq 20); do curl -fsS http://127.0.0.1:8174/api/state -o /dev/null 2>/dev/null || { echo "app closed cleanly"; exit 0; }; sleep 1; done
echo "the program kept running after the app closed"; exit 1
