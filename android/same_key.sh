#!/bin/bash
# Is this app signed with the key whose fingerprint is in fingerprint.txt? bash same_key.sh Mr-Postman.apk
set -euo pipefail
tools=$(ls -d "$ANDROID_HOME"/build-tools/* | sort -V | tail -1)
plain() { sed 's/^.*=//' | tr -d ' :\r\n' | tr A-F a-f; }  # as openssl prints it, or only the letters
its=$("$tools/apksigner" verify --print-certs "$1" | sed -n 's/^.*Signer.* certificate SHA-256 digest: //p' | sort -u | plain)
[ ${#its} = 64 ] || { echo "::error::$1 is not signed"; exit 1; }
[ -f "$(dirname "$0")/fingerprint.txt" ] || { echo "::error::There is no fingerprint.txt to compare the key with. See README.md."; exit 1; }
[ "$its" = "$(plain < "$(dirname "$0")/fingerprint.txt")" ] || { echo "::error::This is not the key of fingerprint.txt. No phone would take this as an update."; exit 1; }
echo "It has the key for good."
