#!/bin/bash
# Is this app signed with the key whose fingerprint is in fingerprint.txt? bash same_key.sh Mr-Postman.apk
# With "note" behind it, it writes that file: once, for the first app that was made with the key for good.
set -euo pipefail
known=$(dirname "$0")/fingerprint.txt
tools=$(ls -d "$ANDROID_HOME"/build-tools/* | sort -V | tail -1)
plain() { tr -d ' :\r\n' | tr A-F a-f; }
its=$("$tools/apksigner" verify --print-certs "$1" | sed -n 's/^.*Signer.* certificate SHA-256 digest: //p' | sort -u | plain)
[ ${#its} = 64 ] || { echo "::error::$1 is not signed"; exit 1; }
if [ "${2:-}" = note ]; then echo "$its" > "$known"; echo "noted"; exit; fi
[ -f "$known" ] || { echo "::warning::There is no fingerprint.txt yet to compare the key with. See README.md."; exit 0; }
[ "$its" = "$(plain < "$known")" ] || { echo "::error::This is not the key of the app that is out there. No phone would take it as an update."; exit 1; }
echo "It has the key for good."
