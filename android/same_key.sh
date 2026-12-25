#!/bin/bash
# Is this app signed with the key whose fingerprint is in fingerprint.txt? bash same_key.sh Mr-Postman.apk
# Or, with - in place of the app: is what comes in that fingerprint?
set -euo pipefail
tools=$(ls -d "$ANDROID_HOME"/build-tools/* | sort -V | tail -1)
plain() { sed 's/^.*=//' | tr -d ' :\r\n' | tr A-F a-f; }  # as openssl prints it, or only the letters
if [ "$1" = - ]; then its=$(plain)
else its=$("$tools/apksigner" verify --print-certs "$1" | sed -n 's/^.*Signer.* certificate SHA-256 digest: //p' | sort -u | plain); fi
[ ${#its} = 64 ] || { [ "$1" = - ] && echo "::error::The key does not open: it is cut off, or this is not its password." || echo "::error::$1 is not signed"; exit 1; }
[ -f "$(dirname "$0")/fingerprint.txt" ] || { echo "::error::There is no fingerprint.txt to compare the key with. See README.md."; exit 1; }
[ "$its" = "$(plain < "$(dirname "$0")/fingerprint.txt")" ] || { echo "::error::This is not the key of fingerprint.txt. No phone would take this as an update."; exit 1; }
echo "It has the key for good."
