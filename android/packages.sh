#!/bin/bash
# Fetches the packages of requirements.txt into wheels/: bash packages.sh arm64_v8a,x86_64
# Each of them has to be the very file whose fingerprint is written down there. The build then takes nothing from anywhere else.
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p build
grep -- --hash= requirements.txt > build/fetched.txt
sed 's/ .*//; /^#/d' requirements.txt > build/requirements.txt  # for Chaquopy: Pillow comes from pillow.sh, so nobody knows its fingerprint before
for abi in ${1//,/ }; do
  python -m pip download -q --disable-pip-version-check --no-deps --require-hashes -r build/fetched.txt -d wheels \
    --only-binary :all: --implementation cp --python-version 3.13 --abi cp313 --platform "android_24_$abi" --platform any
done
ls -l wheels
