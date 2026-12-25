#!/bin/bash
# Gives an app that is built and tried the one key for good: bash sign.sh tried.apk Mr-Postman.apk
# Without the two files it only looks whether the key is the right one. That takes seconds, and the try takes half an hour.
# KEY is the secret number of a P-256 key, as 64 letters and digits: one word, so nobody copies half of it. The part of the key that
# everybody may see is cert.crt. Every download has to have the same key, or no phone takes it as an update. This runs in a job of
# its own, where nothing else does: whatever runs beside a key can take it along. It prints nothing of the key.
set -euo pipefail
[ $# = 0 ] || { from=$(realpath "$1") to=$(realpath -m "$2"); }; cd "$(dirname "$0")"
if [ -z "${KEY:-}" ] && [ ! -f fingerprint.txt ]; then echo "No key yet, so there is only the copy for trying. See README.md."; exit 0; fi
[ -n "${KEY:-}" ] || { echo "::error::fingerprint.txt is there, but the key is not. Look at the secret ANDROID_KEY of the repo."; exit 1; }
KEY=$(tr -d '[:space:]' <<< "$KEY" | tr A-F a-f); wrong=${KEY//[0-9a-f]/}
[ ${#KEY} = 64 ] && [ -z "$wrong" ] || { echo "::error::ANDROID_KEY has to be 64 letters and digits. It is ${#KEY} long, and ${#wrong} of them do not belong there. Was all of it copied, and nothing else?"; exit 1; }
umask 077
work=$(mktemp -d "${RUNNER_TEMP:-/tmp}/key.XXXXXX"); trap 'rm -rf "$work"' EXIT
# The number, in the wrapping that openssl knows: "a private key, 32 bytes long, on the curve P-256".
sed 's/../\\x&/g' <<< "30310201010420${KEY}a00a06082a8648ce3d030107" | { read -r bytes; printf '%b' "$bytes"; } > "$work/number"
unset KEY
openssl pkcs8 -topk8 -nocrypt -inform DER -outform DER -in "$work/number" -out "$work/key" 2> /dev/null || { echo "::error::ANDROID_KEY is not a key."; exit 1; }
[ "$(openssl pkey -inform DER -in "$work/key" -pubout)" = "$(openssl x509 -in cert.crt -noout -pubkey)" ] || { echo "::error::ANDROID_KEY is not the key of cert.crt. No phone would take this as an update."; exit 1; }
openssl x509 -in cert.crt -noout -fingerprint -sha256 | bash same_key.sh - > /dev/null || { echo "::error::cert.crt is not the one that fingerprint.txt knows."; exit 1; }
[ $# = 0 ] && { echo "It has the key for good."; exit 0; }
tools=$(ls -d "$ANDROID_HOME"/build-tools/* | sort -V | tail -1)
"$tools/zipalign" -P 16 4 "$from" "$work/app.apk"
"$tools/apksigner" sign --key "$work/key" --cert cert.crt --out "$work/signed.apk" "$work/app.apk"
"$tools/zipalign" -c -P 16 4 "$work/signed.apk"
# Nothing but the signature may be another one than in the app that was tried.
inside() { unzip -v "$1" | awk 'NF == 8 && $7 ~ /^[0-9a-f]+$/ {print $7, $1, $8}' | grep -v ' META-INF/[^/]*\.\(SF\|RSA\|EC\|MF\)$' | sort; }
[ -n "$(inside "$from")" ] && [ "$(inside "$from")" = "$(inside "$work/signed.apk")" ] || { echo "::error::This is not the app that was tried."; exit 1; }
bash same_key.sh "$work/signed.apk"
mkdir -p "$(dirname "$to")"; cp "$work/signed.apk" "$to"; chmod 644 "$to"
