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
# It says that it is ready, and then parts of it start once more. So it has to answer several times in a row.
good=0
for _ in $(seq 150); do
  if [ "$(adb shell getprop sys.boot_completed 2> /dev/null | tr -d '\r')" = 1 ] && adb shell pm path android > /dev/null 2>&1 \
    && adb shell input keyevent KEYCODE_MENU > /dev/null 2>&1; then good=$((good + 1)); else good=0; fi
  [ $good = 5 ] && break
  sleep 3
done
[ $good = 5 ] || { tail -60 "$log"; exit 1; }
for what in window_animation_scale transition_animation_scale animator_duration_scale; do adb shell settings put global $what 0; done
