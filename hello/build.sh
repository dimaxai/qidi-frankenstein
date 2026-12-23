#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
SDK="${ANDROID_HOME:-${ANDROID_SDK_ROOT:-}}"
: "${SDK:?Set ANDROID_HOME to the Android SDK path}"
BT="$SDK/build-tools/34.0.0"
JAR="$SDK/platforms/android-34/android.jar"
mkdir -p build/classes build/dex
"$BT/aapt2" link -I "$JAR" --manifest AndroidManifest.xml -o build/base.apk
javac --release 8 -classpath "$JAR" -d build/classes src/com/frankenstein/hello/MainActivity.java
"$BT/d8" --min-api 23 --lib "$JAR" --output build/dex build/classes/com/frankenstein/hello/MainActivity.class
cp build/base.apk build/unsigned.apk
(cd build/dex && zip -q ../unsigned.apk classes.dex)
"$BT/zipalign" -f 4 build/unsigned.apk build/aligned.apk
if [[ ! -f build/test-key.jks ]]; then
    keytool -genkeypair -keystore build/test-key.jks -storepass android -keypass android -alias test -keyalg RSA -keysize 2048 -validity 3650 -dname "CN=Frankenstein Test"
fi
"$BT/apksigner" sign --ks build/test-key.jks --ks-key-alias test --ks-pass pass:android --key-pass pass:android --out build/frankenstein-hello.apk build/aligned.apk
"$BT/apksigner" verify --verbose build/frankenstein-hello.apk
test "$(wc -c < build/frankenstein-hello.apk)" -le 1048576
sha256sum build/frankenstein-hello.apk
