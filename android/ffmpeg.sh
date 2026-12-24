#!/bin/bash
# Builds ffmpeg for Android, as one program that needs nothing else: bash ffmpeg.sh arm64-v8a|x86_64 [API]
# It lands where Gradle packs it: src/main/jniLibs/<abi>/libffmpeg.so. The name has to look like a library, or Android does not
# unpack it at install, and only what Android itself unpacked may be started.
# x264 makes the whole program GPL (version 2 or later): sources.sh puts together what has to lie next to the download.
set -euo pipefail
cd "$(dirname "$0")"
ABI=$1
source ./sources.sh
case $ABI in
  arm64-v8a) CPU=aarch64; EXTRA="--cpu=armv8-a" ;;
  x86_64) CPU=x86_64; EXTRA="" ;;  # only for the emulator. Needs nasm
esac
API=29
T=${NDK:-${ANDROID_NDK_LATEST_HOME:-$ANDROID_NDK_HOME}}/toolchains/llvm/prebuilt/linux-x86_64/bin
export CC=$T/$CPU-linux-android$API-clang AR=$T/llvm-ar RANLIB=$T/llvm-ranlib STRIP=$T/llvm-strip NM=$T/llvm-nm
HERE=$PWD OUT=$PWD/build/ffmpeg/$ABI
rm -rf "$OUT"; mkdir -p "$OUT"
export PKG_CONFIG_PATH=$OUT/lib/pkgconfig PKG_CONFIG_LIBDIR=$OUT/lib/pkgconfig
get_sources build/src
quiet() { local log=$OUT/$1.log; shift; "$@" > "$log" 2>&1 || { tail -60 "$log"; exit 1; }; }

echo "x264"; mkdir -p "$OUT/x264"; cd "$OUT/x264"
AS=$([ $CPU = x86_64 ] && echo nasm || echo "$CC") quiet x264-configure "$HERE/build/src/x264/configure" --host=$CPU-linux-android \
  --cross-prefix="$T/llvm-" --prefix="$OUT" --enable-static --enable-pic --disable-cli --disable-opencl --bit-depth=8 --chroma-format=420
quiet x264-make make -j"$(nproc)" install

echo "dav1d"  # for clips in AV1
cat > "$OUT/cross.ini" <<INI
[binaries]
c = '$CC'
ar = '$AR'
strip = '$STRIP'
[host_machine]
system = 'android'
cpu_family = '$CPU'
cpu = '$CPU'
endian = 'little'
INI
quiet dav1d-setup meson setup "$OUT/dav1d" "$HERE/build/src/dav1d" --cross-file "$OUT/cross.ini" --prefix="$OUT" --libdir=lib --buildtype=release \
  --default-library=static -Denable_tools=false -Denable_tests=false -Db_pie=true
quiet dav1d-make ninja -C "$OUT/dav1d" install

echo "ffmpeg"; mkdir -p "$OUT/ffmpeg"; cd "$OUT/ffmpeg"
quiet ffmpeg-configure "$HERE/build/src/ffmpeg/configure" --prefix="$OUT" --target-os=android --enable-cross-compile --arch=$CPU $EXTRA \
  --cc="$CC" --ar="$AR" --nm="$NM" --ranlib="$RANLIB" --strip="$STRIP" --pkg-config=pkg-config --pkg-config-flags=--static \
  --enable-pic --enable-static --disable-shared --enable-gpl --enable-libx264 --enable-libdav1d --disable-autodetect --enable-zlib \
  --disable-doc --disable-debug --disable-network --disable-devices --disable-ffplay --disable-ffprobe \
  --disable-encoders --enable-encoder=libx264,aac,mjpeg,rawvideo,pcm_f32le,pcm_s16le \
  --disable-muxers --enable-muxer=mp4,adts,pcm_f32le,rawvideo,framecrc,image2,wav,null \
  --disable-protocols --enable-protocol=file,pipe \
  --disable-filters --enable-filter=bwdif,crop,scale,format,lut3d,setparams,setsar,trim,fps,loop,perspective,eq,gblur,lutyuv,aresample,aformat,atrim,anull,null,transpose,hflip,vflip,rotate \
  --extra-cflags="-I$OUT/include" --extra-ldflags="-L$OUT/lib -Wl,-z,max-page-size=16384 -Wl,-z,common-page-size=16384"
quiet ffmpeg-make make -j"$(nproc)" ffmpeg

LIB=$HERE/src/main/jniLibs/$ABI/libffmpeg.so
mkdir -p "$(dirname "$LIB")"; "$STRIP" -o "$LIB" ffmpeg
ls -l "$LIB"
"$T/llvm-readelf" -lW "$LIB" | grep LOAD
"$T/llvm-readelf" -lW "$LIB" | grep LOAD | grep -qv 0x4000 && { echo "a part is not aligned for pages of 16 KB"; exit 1; }
"$T/llvm-readelf" -d "$LIB" | grep NEEDED
