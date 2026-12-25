#!/bin/bash
# Gives an app that is built and tried the one key for good: bash sign.sh tried.apk Mr-Postman.apk
# With KEY: the password, a colon and the .p12 file as base64. Every download has to have the same key, or no phone takes it as an
# update. This runs in a job of its own, where nothing else does: whatever runs beside a key can take it along. It prints nothing
# of the key, only whether it is the one that fingerprint.txt knows.
set -euo pipefail
from=$(realpath "$1") to=$(realpath -m "$2"); cd "$(dirname "$0")"
if [ -z "${KEY:-}" ] && [ ! -f fingerprint.txt ]; then echo "No key yet, so there is only the copy for trying. See README.md."; exit 0; fi
[ -n "${KEY:-}" ] || { echo "::error::fingerprint.txt is there, but the key is not. Look at the secret ANDROID_KEY of the repo."; exit 1; }
[[ $KEY == ?*:?* ]] || { echo "::error::ANDROID_KEY has to be the password, a colon and the key, in one line."; exit 1; }
export PASSWORD=${KEY%%:*}; KEY=${KEY#*:}
tools=$(ls -d "$ANDROID_HOME"/build-tools/* | sort -V | tail -1)
umask 077
work=$(mktemp -d "${RUNNER_TEMP:-/tmp}/key.XXXXXX"); trap 'rm -rf "$work"' EXIT
base64 -d <<< "$KEY" > "$work/key.p12" 2> /dev/null || { echo "::error::What comes after the colon in ANDROID_KEY is not the base64 of a file."; exit 1; }
unset KEY
"$tools/zipalign" -P 16 4 "$from" "$work/app.apk"
"$tools/apksigner" sign --ks "$work/key.p12" --ks-type PKCS12 --ks-pass env:PASSWORD --out "$work/signed.apk" "$work/app.apk"
"$tools/zipalign" -c -P 16 4 "$work/signed.apk"
# Nothing but the signature may be another one than in the app that was tried.
inside() { unzip -v "$1" | awk 'NF == 8 && $7 ~ /^[0-9a-f]+$/ {print $7, $1, $8}' | grep -v ' META-INF/[^/]*\.\(SF\|RSA\|EC\|MF\)$' | sort; }
[ -n "$(inside "$from")" ] && [ "$(inside "$from")" = "$(inside "$work/signed.apk")" ] || { echo "::error::This is not the app that was tried."; exit 1; }
bash same_key.sh "$work/signed.apk"
mkdir -p "$(dirname "$to")"; cp "$work/signed.apk" "$to"; chmod 644 "$to"
