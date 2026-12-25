#!/bin/bash
# Starts a pretended phone and waits until it can be used: bash emulator.sh "system-images;android-36;google_apis;x86_64"
set -euo pipefail
image=$1 tools=$ANDROID_HOME/cmdline-tools/latest/bin log=${RUNNER_TEMP:-/tmp}/emulator.log
export ANDROID_AVD_HOME=$HOME/.android/avd
mkdir -p "$ANDROID_AVD_HOME"
(yes || true) | "$tools/sdkmanager" --licenses > /dev/null
"$tools/sdkmanager" --install "$image" emulator platform-tools > /dev/null
echo no | "$tools/avdmanager" create avd --force -n try -k "$image" -d pixel_7 > /dev/null
printf 'hw.cpu.ncore=4\nhw.ramSize=6144M\ndisk.dataPartition.size=8G\n' >> "$ANDROID_AVD_HOME/try.avd/config.ini"
nohup "$ANDROID_HOME/emulator/emulator" -avd try -no-window -gpu swiftshader_indirect -no-snapshot -noaudio -no-boot-anim -no-metrics \
  -timezone America/New_York > "$log" 2>&1 &
# It says that it is ready, and on some images parts of it start once more. So the same system has to answer for half a minute.
timeout 240 adb wait-for-device || { tail -40 "$log"; exit 1; }
for _ in $(seq 40); do adb root > /dev/null 2>&1 && break; sleep 3; done
if [ -n "${BUTTONS:-}" ]; then  # and once more from the start, because what crashed before that does not come back whole
  for _ in $(seq 60); do adb shell cmd overlay enable-exclusive --category com.android.internal.systemui.navbar.threebutton > /dev/null 2>&1 && break; sleep 2; done
  sleep 5; adb reboot; sleep 15
  timeout 240 adb wait-for-device; for _ in $(seq 40); do adb root > /dev/null 2>&1 && break; sleep 3; done
fi
sleep 3
same=0 system=
for _ in $(seq 100); do
  now=$(adb shell 'getprop sys.boot_completed; pidof system_server; service check window; ls -d /sdcard/Download 2>&1' 2> /dev/null | tr '\r\n' '  ') || true
  if [ "$now" = "$system" ] && [[ $now == "1 "*"window: found /sdcard/Download"* ]]; then same=$((same + 1)); else same=0; fi
  system=$now
  [ $same = 8 ] && break
  sleep 4
done
if [ $same != 8 ]; then
  echo "it does not come to rest: $system"; tail -30 "$log"
  grep -m1 "emulator version" "$log"
  adb logcat -b crash,main,system -d | grep -E "AndroidRuntime|FATAL|DEBUG  |Watchdog|has died|Fatal signal" | cut -c1-220 | tail -90
  exit 1
fi
# Then it is busy with itself for a while, and says "isn't responding" when it is asked for more.
for _ in $(seq 40); do [ "$(adb shell cut -d. -f1 /proc/loadavg)" -lt 3 ] && break; sleep 5; done
adb shell "input keyevent KEYCODE_WAKEUP; wm dismiss-keyguard"
echo "rested after $SECONDS s, busy: $(adb shell cat /proc/loadavg)"
for what in window_animation_scale transition_animation_scale animator_duration_scale; do adb shell settings put global $what 0; done
