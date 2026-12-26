# QIDI Frankenstein v1.5

Research client for QIDI VIDA MER-A1 on Android/Termux. No root required. Normal modes are read-only with respect to device files.

## Setup

Install Termux:API from the same source as Termux, then:

```sh
pkg install python libusb termux-api git
python -m pip install libusb1
git clone --depth 1 https://github.com/dimaxai/qidi-frankenstein.git ~/frankenstein
```

Update and check syntax:

```sh
git -C ~/frankenstein pull --ff-only && python -m py_compile ~/frankenstein/qidi_frankenstein.py
```

## Modes

Connect only the glasses by USB OTG and close other MTP clients before connected modes. Grant Termux USB access when prompted.

- `--mode all`: existing bounded directory tree and four configuration files, no device file writes.
- `--mode configs`: four configuration files.
- `--mode tree`: directory snapshot and manifest.
- `--mode status`: session and device diagnostics, leaves pre-existing sessions alone.
- `--mode hardware`: USB descriptors, MTP capability lists and battery property if advertised. Not a raw hardware probe.
- `--mode backup --limit 1000`: local backup of MTP-visible files, default maximum 8 MiB per file and 128 MiB total. `--max-file-mib` (1–16) and `--budget-mib` (1–512) are adjustable. Larger/inaccessible files are skipped, not a full disk image.
- `--mode inspect`: local analysis of configurations in the latest completed report, or choose `--report PATH`. No USB required. Only selected fields, hosts and hashes are printed; authentication fields are omitted.
- `--mode compare --before PATH --after PATH`: local comparison of two tree snapshots. Equal sizes do not prove equal contents; missing files may merely be invisible to MTP.
- `--mode put --source PATH --confirm-write`: **experimental write mode**, creates a randomly named new .txt or .apk file in Download (maximum 1 MiB), then reads it back for verification. Does not install APKs or overwrite files. A failed transfer can leave a partial file; no automatic deletion.

Examples:

```sh
python ~/frankenstein/qidi_frankenstein.py --version
python ~/frankenstein/qidi_frankenstein.py --mode all
python ~/frankenstein/qidi_frankenstein.py --mode inspect
```

Reports and configuration contents stay in `~/qidi-research/`; do not commit them or publish credentials. Close other MTP apps before recovery; Android exposes one session and legacy ID 1 alone cannot identify its owner. Unknown active sessions are left alone. Default delay 0.7 seconds, adjustable with `--delay 1`.

Version 1.1 config downloads and v1.2 hardware reports, text/APK uploads with read-back verification, and partial backup have been confirmed on physical glasses. Backup can still stop on MTP General Error (0x2002); inspect and compare have not been independently validated on the user's device. Cleanup AssertionError may still appear after successful MTP closure. No direct access to system partitions, CPU registers or raw flash is provided.

## First native app: confirmed 2026-12-23

On QIDI VIDA MER-A1, firmware `MERC2409101CN100MP0`, a locally built and signed Android APK was transferred by MTP, installed through the glasses' own Settings / App Management interface after the downloaded-app safety warning, then launched from the application menu. The display showed **HELLO FRANKENSTEIN**. No root, ADB, PC or firmware modification was needed.

Reproduce on Termux (use matching, up-to-date package versions):

```sh
pkg install aapt ecj dx apksigner zip openjdk-21
bash ~/frankenstein/build-termux.sh
python ~/frankenstein/qidi_frankenstein.py --mode put --source ~/frankenstein-hello.apk --confirm-write
```

After `UPLOAD VERIFIED` and `SESSION CLOSED`, disconnect USB, open the glasses' app-management settings, select the downloaded APK, review the warning and approve installation of your own trusted test APK. Then open Frankenstein Hello from the app menu. The exact menu labels may vary by firmware/language. The test application requests no permissions. Camera, microphone, sensors and networking are not yet validated from custom applications. Keep the local test signing key private and retain it for subsequent updates; do not commit it.

Hosted GitHub Actions did not start successfully on the first attempt; the local Termux build is the verified route. The user-confirmed installation and display output establish a native application proof of concept, not root or unrestricted system access.

## Explorer 0.1 (experimental)

Native Android diagnostics without root. Reports device/build, CPU, memory, logical display, camera metadata, sensors, audio devices, network capabilities, battery, storage and visible system packages. No camera or audio recording, no Internet permission, no collection of account identifiers or network addresses. Some probes may be restricted by Android. One normal network-state permission is requested in the manifest.

```sh
git -C ~/frankenstein pull --ff-only
bash ~/frankenstein/build-explorer.sh
python ~/frankenstein/qidi_frankenstein.py --mode put --source ~/frankenstein-explorer.apk --confirm-write
```

Install and launch Frankenstein Explorer through the glasses' app-management menu. After REPORT SAVED, reconnect USB:

```sh
python ~/frankenstein/qidi_frankenstein.py --mode report
```

The report is saved as explorer.json in the printed local run directory. The app attempts to publish its report in Downloads via MediaStore, with a fallback to its own external files directory. It does not replace Hello. Explorer compilation, installation and report visibility are not yet verified on physical glasses.

## Explorer 0.2 (experimental)

Update Explorer using the existing local signing key. Version code 2; same package as 0.1. The hardware report remains available. The new buttons launch ordinary Android Settings, About Device and Developer Options through Android intents; system policy may block those activities. The app does not enable debugging or change settings automatically.

EXPORT QIDI APKs copies readable base/split APK files of six selected manufacturer packages (OTA, Settings, Screen Cast, Connect Service, Client System, Launcher) into a ZIP containing a SHA-256 manifest, with a 128 MiB source budget. It does not access private application data or modify installed apps. Unreadable/oversized packages are listed as skipped. Export stays on the glasses in Download or the app's external files directory. No Internet permission.

```sh
git -C ~/frankenstein pull --ff-only && python -m py_compile ~/frankenstein/qidi_frankenstein.py && bash ~/frankenstein/build-explorer.sh
python ~/frankenstein/qidi_frankenstein.py --mode put --source ~/frankenstein-explorer.apk --confirm-write
```

Install the new APK from the glasses settings, launch Explorer, select EXPORT QIDI APKs, and keep it open until APK EXPORT SAVED. Reconnect USB:

```sh
python ~/frankenstein/qidi_frankenstein.py --mode apks
```

The local run contains qidi-apks.zip and apk-export.json after successful validation. Large archives are read using standard MTP GetPartialObject in 1 MiB chunks; incomplete copies remain .part and are not automatically resumed. Do not commit or publicly distribute manufacturer APKs or credentials. Start analysis with the manifest. New features await compilation and physical-device validation.

## Faster APK uploads (v1.5)

`put` now skips the storage-capacity query and never performs a recursive traversal. If advertised, GetObjectPropList (0x9805) requests only ObjectFileName for direct children of root, then validates the Download directory using GetObjectInfo. The destination directory is checked for a name collision using the same bulk filename query. A clean unsupported/error response or an invalid property-list payload falls back to individual queries; USB disconnects still abort the run. Individual root lookup stops at an exact Download match, and destination collision checks are not truncated by the tree object limit. The new file name retains a sanitized source stem and a fresh 96-bit random suffix. Read-back verification remains mandatory.

```sh
python ~/frankenstein/qidi_frankenstein.py --mode put --source ~/frankenstein-explorer.apk --confirm-write --delay 3
```

If bulk lookup disconnects the device, reconnect and repeat with `--no-bulk-lookup` after the previous worker has stopped. Object handles are resolved in each session, never reused across connections. No default delay change. The new lookup strategy is not yet validated on hardware.

## Frankenstein Remote 0.1 (experimental)

Separate local USB input controller for the owner's QIDI MER-A1. Uses Android Open Accessory 2.0 HID control requests on endpoint zero, not MTP, without sending ACCESSORY_START, changing USB configuration, requiring ADB or installing an app. Reference: https://source.android.com/docs/core/interaction/accessories/aoa2 and https://github.com/Genymobile/scrcpy/blob/master/doc/otg.md. QIDI compatibility is unverified. No screen capture or network listener; private local Unix socket connects the Termux launcher and its USB worker. Shares the research client's lock. Stop all other USB clients before using it.

```sh
git -C ~/frankenstein pull --ff-only && python -m py_compile ~/frankenstein/frankenstein_remote.py
python ~/frankenstein/frankenstein_remote.py --mode check
````

The check only queries the AOA version. Version 2 or higher is a candidate for HID, not proof that registration and events work. If supported:

```sh
python ~/frankenstein/frankenstein_remote.py --mode remote
```

In the interactive prompt type commands (no shell prefix): `tab`, `shift-tab`, `up`, `down`, `enter`, `esc`, `move 30 -10`, `click`, `scroll -1`, `help`, `quit`. Commands are sent only on explicit user input. Check the glasses for actual response. HID devices are released/unregistered on normal exit or lost local connection; unplug the USB cable if cleanup fails. Five-minute idle timeout. Do not run concurrently with MTP transfers. No vendor APKs or private device data are included.

## Frankenstein ADB 0.2 (experimental)

Direct USB transport for QIDI 18d1:4ee2, with USB debugging enabled. The 0.1 CNXN/AUTH probe was confirmed on physical MER-A1. Version 0.2 adds standard RSA authorization using the existing local ~/.android/adbkey (OpenSSL signs the 20-byte prehashed token; adb pubkey derives the public key). If needed, approve the displayed fingerprint on the glasses. No authentication bypass, no private keys in logs or Git, no arbitrary shell commands yet. Stop other ADB and Frankenstein USB clients first.

```sh
command -v openssl || pkg install openssl-tool
git -C ~/frankenstein pull --ff-only && python -m py_compile ~/frankenstein/frankenstein_adb.py
python ~/frankenstein/frankenstein_adb.py --mode id
python ~/frankenstein/frankenstein_adb.py --mode screen
```

Default --mode probe remains handshake-only. The id mode opens shell:id; screen additionally uses exec:screencap -p and validates PNG chunk checksums before saving screen.png locally. Version 0.2 is not yet hardware-validated. No TLS or scrcpy support in this client. Reference: https://android.googlesource.com/platform/system/core/+/refs/tags/android-11.0.0_r20/adb/protocol.txt

## Frankenstein Live 0.1 (experimental)

Local browser mirror and input for the owner's MER-A1 via the direct authenticated USB ADB transport. Requires USB debugging, existing authorized RSA key, Termux:API and libusb1. The single-frame 648x648 capture/pull was confirmed on physical glasses with ADB 0.8; continuous fresh capture and input through Live are not yet hardware-tested.

```sh
git -C ~/frankenstein pull --ff-only && python -m py_compile ~/frankenstein/frankenstein_live.py && python ~/frankenstein/frankenstein_live.py --open
```

Approve USB and matching RSA fingerprint if requested. The browser opens the private session URL printed in Termux. Keep Termux running. Use Pause if automatic refresh gets in the way of tapping, Refresh for a manual frame, touch the image to tap/swipe, or use navigation buttons. PNG frames are requested sequentially with an 800 ms pause, not a video stream. Stop USB or Ctrl+C to exit. Do not run other USB clients concurrently. HTTP binds only to 127.0.0.1 and capture/input requests require a random per-session token; do not share the complete URL. Screenshots are validated in memory and not uploaded. On transport failure Live stops rather than replaying input commands; reconnect and restart if necessary. No root, APK installation or firmware changes required. Logs are in ~/qidi-research/live-*/live.log.
