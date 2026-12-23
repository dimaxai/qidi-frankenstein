# QIDI Frankenstein v1.2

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

Version 1.1 config downloads were confirmed on physical glasses. New v1.2 modes are experimental and await on-device validation. Cleanup AssertionError may still appear after successful MTP closure. No direct access to system partitions, CPU registers or raw flash is provided.
