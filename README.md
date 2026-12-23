# QIDI Frankenstein

Read-only MTP research client for QIDI VIDA MER-A1 on Android/Termux. Version 1.1.

## Setup

Install Termux:API (matching the Termux app source), then in Termux:

```sh
pkg install python libusb termux-api curl
python -m pip install libusb1
```

## Install or update

```sh
curl -fL https://raw.githubusercontent.com/dimaxai/qidi-frankenstein/main/qidi_frankenstein.py -o "$HOME/qidi_frankenstein.py.new" && python -m py_compile "$HOME/qidi_frankenstein.py.new" && mv "$HOME/qidi_frankenstein.py.new" "$HOME/qidi_frankenstein.py"
```

## Run

Connect only the glasses via USB OTG and close other MTP clients. Allow Termux USB access when prompted.

```sh
python ~/qidi_frankenstein.py --mode all
```

Modes: `status`, `configs`, `tree`, `all`. Default delay: 0.7 seconds; optionally use `--delay 1`.

Reports and downloaded configurations stay locally in `~/qidi-research/`. Do not publish device logs, account identifiers, credentials or configuration contents. The client does not write or delete objects on the glasses. Session recovery can close a recognized stale session; close other MTP apps first. Access is limited to the MTP-exposed storage, not raw flash or system partitions. Version 1.1 has corrected configuration paths; hardware validation of this revision is pending. A libusb handle cleanup AssertionError may still appear after successful MTP session closure.
