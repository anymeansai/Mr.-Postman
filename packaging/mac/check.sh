#!/bin/bash
# Installs the finished download the way a person does (open it, copy the app to Applications, open the app)
# and checks that the program answers, makes a real video, and closes cleanly.
set -uo pipefail
cd "$(dirname "$0")/../.."
LOG="$HOME/Library/Application Support/MrPostman/postman.log"
trap 'code=$?; if [ $code != 0 ]; then echo "--- what the app wrote down:"; tail -n 60 "$LOG" || true; fi' EXIT
hdiutil attach -nobrowse -mountpoint /tmp/mp dist/*.dmg >/dev/null || exit 1
rm -rf "/Applications/Mr Postman.app"; cp -R "/tmp/mp/Mr Postman.app" /Applications/; hdiutil detach /tmp/mp >/dev/null
open "/Applications/Mr Postman.app"
up() { for _ in $(seq 90); do curl -fsS http://127.0.0.1:8174/api/state -o /tmp/state.json 2>/dev/null && return 0; sleep 1; done; echo "the app did not answer"; return 1; }
up || exit 1; echo "app opened"
uv run --frozen --group mac python packaging/mac/try_it.py --keep || exit 1
entries=$(security dump-keychain 2>/dev/null | grep -c '"svce"<blob>="Mr Postman"')
[ "$entries" = 1 ] && [ ! -e "$(dirname "$LOG")/secrets.json" ] && echo "made-up login is in the Keychain, in one entry" || { echo "the Keychain was not used: $entries entries"; ls -la "$(dirname "$LOG")"; exit 1; }
sleep 3; screencapture -x dist/window.png || true
# A small copy goes into the log, so the window can be looked at without downloading anything.
sips -Z 1100 -s format jpeg -s formatOptions 55 dist/window.png --out dist/window.jpg >/dev/null && { echo "WINDOW-START"; base64 -b 200 -i dist/window.jpg; echo "WINDOW-END"; } || true
uv run --frozen --group mac python packaging/mac/look.py; looked=$?
quit_app() { osascript -e 'tell application "Mr Postman" to quit'; for _ in $(seq 20); do pgrep -f "Mr Postman.app" >/dev/null || return 0; sleep 1; done; echo "the program kept running after the app closed"; pgrep -fl "Mr Postman.app"; return 1; }
quit_app || exit 1; echo "app closed cleanly"
open "/Applications/Mr Postman.app"; up && echo "app opened again" && quit_app || exit 1
# The very first open of a copy that came from the internet: "could not verify" is right (Open Anyway helps), "damaged" would be a dead end.
xattr -r -w com.apple.quarantine "0081;$(printf %x "$(date +%s)");Safari;$(uuidgen)" "/Applications/Mr Postman.app"
echo "first open: $(spctl --status 2>&1); $(spctl -a -vv "/Applications/Mr Postman.app" 2>&1 | tr '\n' ' ')"
open "/Applications/Mr Postman.app" >/dev/null 2>&1 & asking=$!  # comes back only when somebody has answered
sleep 12; screencapture -x /tmp/first.png
sips -Z 1000 -s format jpeg -s formatOptions 50 /tmp/first.png --out /tmp/first.jpg >/dev/null && { echo "PICTURE-START first open"; base64 -b 400 -i /tmp/first.jpg; echo "PICTURE-END"; }
pgrep -f "Mr Postman.app" >/dev/null && echo "first open: it runs" || echo "first open: it waits for the person"
kill $asking 2>/dev/null
exit $looked
