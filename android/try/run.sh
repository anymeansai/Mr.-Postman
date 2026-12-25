#!/bin/bash
# Installs the app on the emulator and uses it like a person would. The workflow runs this once the emulator is up.
set -uo pipefail
cd "$(dirname "$0")/../.."
export PYTHONDONTWRITEBYTECODE=1 APP=io.github.anymeansai.mrpostman.dev
seen=android/out/seen; mkdir -p $seen
end() {
  code=$?
  crashed
  adb logcat -d > $seen/logcat.txt; adb pull -q /data/data/$APP/files/data/postman.log $seen/ 2>/dev/null
  echo "--- what the phone wrote down"
  grep -E "python|postman|AndroidRuntime|FATAL|DEBUG  " $seen/logcat.txt | grep -vE "avc:|nativeloader|libsigchain|WindowManager|ImsResolver|BackPreview|vulkan|AssetManager2|ImeTracker" | tail -60 | cut -c1-300
  exit $code
}
trap end EXIT
crashed() {
  now=$(adb shell pidof system_server)
  [ "$now" = "$system" ] && return
  echo "--- Android itself crashed and started again"; system=$now
  adb logcat -b all -d | grep -E "Abort message|Cmdline:|FATAL EXCEPTION|init *: Service .*(signal|exited)|Watchdog.*(KILL|GOODBYE)" | cut -c1-260 | tail -40
}
# Installs one of the two files, opens it, and waits until its log says what it is made of.
begin() {
  adb uninstall $APP > /dev/null 2>&1; adb logcat -c
  adb install "$1" || return 1
  adb shell am start -W -n $APP/io.github.anymeansai.mrpostman.Screen | grep TotalTime
  adb forward tcp:8174 tcp:8174 > /dev/null
  for _ in $(seq 120); do adb logcat -d | grep -m1 "FreeType" && return; sleep 1; done
  echo "it did not start"; return 1
}

system=$(adb shell pidof system_server)
adb shell wm size 1080x2412; adb shell wm density 420  # a Nothing Phone (2)
abis=$(adb shell getprop ro.product.cpu.abilist)
echo "Android $(adb shell getprop ro.build.version.release), pages of $(adb shell getconf PAGE_SIZE), $abis, $(adb shell dumpsys package com.google.android.webview | grep -m1 versionName)"
begin android/out/try-x86_64.apk || exit 1
PYTHONPATH=.:tests:android/try uv run --no-sync --with websockets==17.4 python -m pytest -p no:cacheprovider -s --tb=short ${ONLY:+-k $ONLY} android/try/test_phone.py; code=$?
crashed

# The very file for the phone. It is made for another processor, which the emulator can imitate: slowly, but nothing is left out.
if [[ $abis == *arm64* ]]; then
  begin android/out/Mr-Postman-dev.apk || exit 1
  key=$(adb shell "sqlite3 /data/data/$APP/files/data/postman.db \"SELECT value FROM settings WHERE key = '_token'\"" | tr -d '"\r')
  COOKIE="key=$key" uv run --no-sync python packaging/mac/try_it.py || code=1
  echo "it takes, in MB:"; adb shell "du -sm /data/app/*/$APP* /data/data/$APP/files/* | sort -rn | head"
fi
exit $code
