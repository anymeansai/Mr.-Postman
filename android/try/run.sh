#!/bin/bash
# Installs the app on the emulator and uses it like a person would. The workflow runs this once the emulator is up.
set -uo pipefail
cd "$(dirname "$0")/../.."
export PYTHONDONTWRITEBYTECODE=1 APP=io.github.anymeansai.mrpostman.dev
seen=android/out/seen; mkdir -p $seen
end() { code=$?; adb logcat -d > $seen/logcat.txt; adb pull -q /data/data/$APP/files/data/postman.log $seen/ 2>/dev/null; echo "--- what the phone wrote down"; grep -E "python|postman|AndroidRuntime|FATAL|DEBUG  " $seen/logcat.txt | grep -vE "avc:|nativeloader|libsigchain|WindowManager|ImsResolver|BackPreview|vulkan" | tail -${LINES_OF_LOG:-80} | cut -c1-300; exit $code; }
trap end EXIT
# A picture of the whole screen, into the log too, so that it can be looked at without downloading anything.
picture() { adb exec-out screencap -p > "$seen/$1.png"; uv run --no-sync python android/try/picture.py "$seen/$1.png"; }

adb root > /dev/null; sleep 2; adb wait-for-device
echo "Android $(adb shell getprop ro.build.version.release), pages of $(adb shell getconf PAGE_SIZE), $(adb shell getprop ro.product.cpu.abilist), $(adb shell dumpsys package com.google.android.webview | grep -m1 versionName)"
adb shell wm size 1080x2412; adb shell wm density 420  # a Nothing Phone (2)
adb install android/out/try-x86_64.apk || exit 1
adb shell am start -W -n $APP/io.github.anymeansai.mrpostman.Screen
adb forward tcp:8174 tcp:8174
for _ in $(seq 60); do curl -fsS http://127.0.0.1:8174/api/hello 2>/dev/null && break; sleep 1; done; echo
sleep 2; picture "first start"
sleep 8; adb logcat -d | grep -m1 "FreeType" || exit 1

PYTHONPATH=.:tests:android/try uv run --no-sync --with websockets==17.4 python -m pytest -p no:cacheprovider -s --tb=short android/try/test_phone.py
