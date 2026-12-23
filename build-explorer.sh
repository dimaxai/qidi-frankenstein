#!/usr/bin/env bash
# Build Explorer locally in Termux, without GitHub Actions.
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
# ECJ's android.jar deliberately has no Android resource table.
# Use the packaging tool's platform resources or the phone's framework instead.
packaged=0
for platform in "${ANDROID_RES_JAR:-$PREFIX/share/aapt/android.jar}" /system/framework/framework-res.apk; do
    [[ -r "$platform" ]] || continue
    for tool in aapt2 aapt; do
        command -v "$tool" >/dev/null || continue
        rm -f "$work/unsigned.apk"
        echo "PACKAGING: $tool with $platform"
        if [[ "$tool" == aapt2 ]]; then
            if aapt2 link -I "$platform" --manifest "$repo/explorer/AndroidManifest.xml" -o "$work/unsigned.apk"; then
                packaged=1; break 2
            fi
        else
            if aapt package -f -M "$repo/explorer/AndroidManifest.xml" -I "$platform" -F "$work/unsigned.apk"; then
                packaged=1; break 2
            fi
        fi
    done
done
if [[ "$packaged" != 1 ]]; then
    echo "Packaging failed: no usable Android resource table. Set ANDROID_RES_JAR to a full SDK android.jar."
    exit 1
fi
echo "PACKAGING OK"
ecj -1.8 -d "$work/classes" "$repo/explorer/src/com/frankenstein/explorer/MainActivity.java"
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
apksigner sign --ks "$key" --ks-key-alias test --ks-pass pass:android --key-pass pass:android --out "$work/frankenstein-explorer.apk" "$input"
apksigner verify --verbose "$work/frankenstein-explorer.apk"
test "$(wc -c < "$work/frankenstein-explorer.apk")" -le 1048576
mv "$work/frankenstein-explorer.apk" "$HOME/frankenstein-explorer.apk"
sha256sum "$HOME/frankenstein-explorer.apk"
echo "APK READY: $HOME/frankenstein-explorer.apk"
