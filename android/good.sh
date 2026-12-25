#!/bin/bash
# Makes out/Mr-Postman.apk with the one key for good, from KEY (the file as base64) and ANDROID_KEYSTORE_PW. Every download has to
# have the same key, or no phone takes it as an update. Without the two nothing is made. Prints nothing of the key, not even its
# fingerprint: only whether it is the one that fingerprint.txt knows.
set -euo pipefail
cd "$(dirname "$0")"
[ -n "${KEY:-}" ] || { echo "No key here, so there is only the copy for trying."; exit 0; }
[ -n "${ANDROID_KEYSTORE_PW:-}" ] || { echo "::error::ANDROID_KEYSTORE_B64 is there, but ANDROID_KEYSTORE_PW is not."; exit 1; }
umask 077
file=$(mktemp "${RUNNER_TEMP:-/tmp}/key.XXXXXX"); trap 'rm -f "$file"' EXIT
base64 -d <<< "$KEY" > "$file" 2> /dev/null || { echo "::error::ANDROID_KEYSTORE_B64 is not the base64 of a file."; exit 1; }
unset KEY
gradle -q --no-daemon assembleRelease -Pabi=arm64-v8a "-Pnumber=${number:?}" "-Pkey=$file"
mkdir -p out; cp build/outputs/apk/release/*.apk out/Mr-Postman.apk; chmod 644 out/Mr-Postman.apk
bash same_key.sh out/Mr-Postman.apk
