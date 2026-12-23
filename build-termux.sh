#!/usr/bin/env bash
# Build the minimal Hello app locally in Termux, without GitHub Actions.
set -euo pipefail
cd "$(dirname "$0")"
repo="$PWD"
: "${PREFIX:?Run in Termux}"
jar="$PREFIX/share/java/android.jar"
for tool in ecj dx zip apksigner keytool; do
    command -v "$tool" >/dev/null || { echo "Missing tool: $tool"; exit 1; }
done
test -r "$jar" || { echo "Missing Android platform jar; install ecj"; exit 1; }
umask 077
out="$HOME/frankenstein-local-build"
mkdir -p "$out"
work="$(mktemp -d "$out/build.XXXXXX")"
trap 'rm -rf "$work"' EXIT
mkdir "$work/classes"
if command -v aapt >/dev/null; then
    aapt package -f -M "$repo/hello/AndroidManifest.xml" -I "$jar" -F "$work/unsigned.apk"
elif command -v aapt2 >/dev/null; then
    aapt2 link -I "$jar" --manifest "$repo/hello/AndroidManifest.xml" -o "$work/unsigned.apk"
else
    echo "Missing aapt or aapt2"; exit 1
fi
ecj -d "$work/classes" "$repo/hello/src/com/frankenstein/hello/MainActivity.java"
dx --dex --output="$work/classes.dex" "$work/classes"
(cd "$work" && zip -q unsigned.apk classes.dex)
input="$work/unsigned.apk"
if command -v zipalign >/dev/null; then
    zipalign -f 4 "$input" "$work/aligned.apk"
    input="$work/aligned.apk"
fi
key="$out/test-key.jks"
if [[ ! -f "$key" ]]; then
    keytool -genkeypair -keystore "$key" -storepass android -keypass android -alias test -keyalg RSA -keysize 2048 -validity 3650 -dname "CN=Frankenstein Local Test"
fi
apksigner sign --ks "$key" --ks-key-alias test --ks-pass pass:android --key-pass pass:android --out "$work/frankenstein-hello.apk" "$input"
apksigner verify --verbose "$work/frankenstein-hello.apk"
test "$(wc -c < "$work/frankenstein-hello.apk")" -le 1048576
mv "$work/frankenstein-hello.apk" "$HOME/frankenstein-hello.apk"
sha256sum "$HOME/frankenstein-hello.apk"
echo "APK READY: $HOME/frankenstein-hello.apk"
