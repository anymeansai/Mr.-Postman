#!/bin/bash
# Installs the app on the emulator and uses it like a person would. The workflow runs this once the emulator is up.
set -uo pipefail
cd "$(dirname "$0")/../.."
export PYTHONDONTWRITEBYTECODE=1 APP=io.github.anymeansai.mrpostman.dev PORT=8274  # the copy for trying, see build.gradle.kts and androidapp.py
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
# Installs a file (over the one that is there), opens it, and waits until its log says what it is made of. The app that is there may
# still be open, but not on top: a person comes from the browser. Never "incremental", as adb likes to: no phone gets it that way.
begin() {  # file, app, port
  adb logcat -c
  adb shell "input keyevent KEYCODE_WAKEUP; input keyevent KEYCODE_HOME"; sleep 2
  adb install --no-incremental -r "$1" || return 1
  adb shell am start -W -n $2/io.github.anymeansai.mrpostman.Screen | grep TotalTime
  adb forward tcp:$3 tcp:$3 > /dev/null
  for _ in $(seq 120); do adb logcat -d --pid="$(adb shell pidof $2)" 2> /dev/null | grep -m1 "FreeType" && return; sleep 1; done
  echo "it did not start"; adb shell "dumpsys power | grep -m1 mWakefulness=; dumpsys activity activities | grep -E 'ResumedActivity|Hist '; pidof $2"
  adb logcat -d | grep -E "ActivityManager|ActivityTaskManager|WindowManager" | grep "$2" | cut -c1-300 | tail -30; return 1
}
# What a person has in it: every clip, song and video by its content, and what the app says about them.
library() {  # app, port
  adb shell "cd /data/data/$1/files/home && find Clips Songs Videos -type f -exec sha256sum {} + | sort -k2"
  for what in clips state; do curl -fsS -H "Cookie: key=$(its_key $1)" "http://127.0.0.1:$2/api/$what"; echo; done | python3 -c '
import json, sys
clips, state = map(json.loads, sys.stdin.read().strip().splitlines())
for c in sorted(clips, key=lambda c: c["id"]): print("clip", c["id"], c["name"])
for s in state["songs"]: print("song", s["id"], s["title"], s["status"])
for v in state["videos"]: print("video", v["id"], v["status"])
print("logins", json.dumps(state["keys"], sort_keys=True))'
}
its_key() { adb shell "sqlite3 /data/data/$1/files/data/postman.db \"SELECT value FROM settings WHERE key = '_token'\"" | tr -d '"\r'; }

system=$(adb shell pidof system_server)
adb shell wm size 1080x2412; adb shell wm density 420  # a Nothing Phone (2)
abis=$(adb shell getprop ro.product.cpu.abilist)
echo "Android $(adb shell getprop ro.build.version.release), pages of $(adb shell getconf PAGE_SIZE), $abis, $(adb shell dumpsys package com.google.android.webview | grep -m1 versionName)"
begin android/out/try-x86_64.apk $APP $PORT || exit 1
PYTHONPATH=.:tests:android/try uv run --no-sync --with websockets==17.4 python -m pytest -p no:cacheprovider -s --tb=short ${ONLY:+-k $ONLY} android/try/test_phone.py; code=$?
crashed

# The very file for the phone. It is made for another processor, which the emulator can imitate: slowly, but nothing is left out.
if [[ $abis == *arm64* ]]; then
  # The one for good, beside the copy for trying. First the one that people have, then this one over it: everything has to stay.
  # The key for good is not here, so the one that people have gets the key of this run as well.
  file=android/out/to-sign.apk before=android/out/before.apk app=${APP%.dev}.app port=8174
  if curl -fsSL -o $before https://github.com/anymeansai/Mr.-Postman/releases/latest/download/Mr-Postman.apk; then
    echo "over the last one that is out"
    "$(ls -d "$ANDROID_HOME"/build-tools/* | sort -V | tail -1)/apksigner" sign --ks android/out/try.p12 --ks-pass pass:try-only $before || exit 1
  else
    cp $file $before
  fi
  adb shell am start -W -n $APP/io.github.anymeansai.mrpostman.Screen > /dev/null
  begin $before $app $port || exit 1
  adb shell pm grant $app android.permission.POST_NOTIFICATIONS  # else that question stays open in front of the app: nobody is there to answer it
  COOKIE="key=$(its_key $app)" uv run --no-sync python packaging/mac/try_it.py --keep http://127.0.0.1:$port || code=1
  key=$(its_key $app) had=$(library $app $port)
  begin $file $app $port || exit 1
  [ -n "$key" ] && [ "$(its_key $app)" = "$key" ] || { echo "the update lost what was in the app"; code=1; }
  echo "in the library before the update:"; echo "$had"
  for _ in $(seq 60); do has=$(library $app $port); [ "$has" = "$had" ] && break; sleep 1; done  # the clips are read again at the start
  [ "$(grep -c "Clips/" <<< "$had")" -ge 4 ] && [ "$has" = "$had" ] && echo "after it: all of it is still there" || { echo "the update changed the library:"; echo "$has"; code=1; }
  adb shell pidof $APP > /dev/null || { echo "the two do not run beside each other"; code=1; }
  COOKIE="key=$(its_key $app)" uv run --no-sync python packaging/mac/try_it.py http://127.0.0.1:$port || code=1
  echo "it takes, in MB:"; adb shell "du -sm /data/app/*/$app* /data/data/$app/files/* | sort -rn | head"
fi
exit $code
