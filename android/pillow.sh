#!/bin/bash
# Builds Pillow for Android into wheels/: bash pillow.sh arm64_v8a,x86_64
# Only until Pillow 13.1.0 is out (planned for January 2027). It comes with files for Android: then this script goes, and
# requirements.txt gets the plain version.
set -euo pipefail
cd "$(dirname "$0")"
rm -rf build/pillow; git init -q build/pillow; cd build/pillow
git fetch -q --depth 1 https://github.com/python-pillow/Pillow 4f4ae53c0e31c59e0912e856b34000155efab62d
git checkout -q FETCH_HEAD
git submodule update -q --init --depth 1
export CIBW_BUILD="cp313-android_*" CIBW_TEST_SKIP="*" CIBW_ARCHS=$1
uvx cibuildwheel==4.4.0 --platform android --output-dir ../../wheels
ls -l ../../wheels
