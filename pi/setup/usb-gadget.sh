#!/bin/bash
# Makes the Pi's USB-C port show up on the PC as three things on one cable:
#   1. an ordinary boot keyboard (/dev/hidg0 on the Pi), used to press Windows+L
#   2. a USB HID Consumer Control device (/dev/hidg1 on the Pi), used for media keys
#   3. a simple serial data line (/dev/ttyGS0 on the Pi, a COM port on Windows),
#      used by the PC helper to say whether the PC is locked.
# Run as root at every boot (desk-presence-gadget.service does this).
#
# Safe to run again at any time: it finishes a setup that stopped half way,
# upgrades an older gadget missing /dev/hidg1, and reconnects to the PC if the
# link was dropped, without touching a working link.
# Optional arguments: start (default), teardown (or stop), rebind (or restart).
set -euo pipefail

ACTION="${1:-start}"
case "$ACTION" in
    start|setup|up) ACTION="start" ;;
    stop|teardown|--teardown) ACTION="teardown" ;;
    rebind|restart|--rebind) ACTION="rebind" ;;
    *)
        echo "Usage: $0 [start|teardown|rebind]" >&2
        exit 2
        ;;
esac

# The three DESK_ settings exist only so the tests can run this on a fake folder.
CONFIGFS="${DESK_CONFIGFS:-/sys/kernel/config}"
UDC_CLASS="${DESK_UDC_CLASS:-/sys/class/udc}"
G="$CONFIGFS/usb_gadget/deskpresence"

has_no_out_ep() {
    local f="$1/no_out_endpoint"
    if [ -f "$f" ]; then
        [ "$(cat "$f" 2>/dev/null || true)" = "1" ]
    else
        [ -z "${DESK_CONFIGFS:-}" ]
    fi
}

set_no_out_ep() {
    local f="$1/no_out_endpoint"
    if [ -n "${DESK_CONFIGFS:-}" ] || [ -e "$f" ]; then
        echo 1 > "$f"
    fi
}

has_report_desc() {
    local f="$1/report_desc"
    local expected="$2"
    [ -f "$f" ] || return 1
    local size
    # Pipe through cat so GNU wc cannot shortcut via fstat() on configfs (where st_size is PAGE_SIZE).
    size="$( (cat "$f" 2>/dev/null || true) | wc -c | tr -d '[:space:]' )"
    [ "$size" = "$expected" ]
}

gadget_complete() {
    [ -L "$G/configs/c.1/hid.usb0" ] \
        && [ -L "$G/configs/c.1/hid.usb1" ] \
        && [ -L "$G/configs/c.1/acm.usb0" ] \
        && has_report_desc "$G/functions/hid.usb0" 63 \
        && has_report_desc "$G/functions/hid.usb1" 23 \
        && [ "$(cat "$G/functions/hid.usb0/report_length" 2>/dev/null || true)" = "8" ] \
        && [ "$(cat "$G/functions/hid.usb1/report_length" 2>/dev/null || true)" = "2" ] \
        && has_no_out_ep "$G/functions/hid.usb0" \
        && has_no_out_ep "$G/functions/hid.usb1"
}

teardown_gadget() {
    [ -d "$G" ] || return 0
    if [ -f "$G/UDC" ] && [ -n "$(cat "$G/UDC" 2>/dev/null || true)" ]; then
        echo "" > "$G/UDC"
    fi
    for link in "$G"/configs/c.1/*; do
        if [ -L "$link" ]; then
            rm -f "$link"
        fi
    done
    if [ -n "${DESK_CONFIGFS:-}" ]; then
        # Fake folder in tests uses plain files rather than kernel configfs attributes.
        rm -rf "$G"
        return 0
    fi
    rmdir "$G/configs/c.1/strings/0x409" 2>/dev/null || true
    rmdir "$G/configs/c.1" 2>/dev/null || true
    rmdir "$G/functions/hid.usb0" "$G/functions/hid.usb1" "$G/functions/acm.usb0" 2>/dev/null || true
    rmdir "$G/strings/0x409" 2>/dev/null || true
    rmdir "$G" 2>/dev/null || true
}

ensure_hid_permissions() {
    # 99-desk-presence.rules covers hidg[0-9]* -> plugdev (0660). Settle udev and
    # apply matching group/mode as a safeguard when /dev/hidg0 or /dev/hidg1 appear.
    [ -z "${DESK_CONFIGFS:-}" ] || return 0
    if command -v udevadm >/dev/null 2>&1; then
        udevadm settle --timeout=5 2>/dev/null || true
    fi
    for dev in /dev/hidg0 /dev/hidg1; do
        if [ -c "$dev" ]; then
            chgrp plugdev "$dev" 2>/dev/null || true
            chmod 0660 "$dev" 2>/dev/null || true
        fi
    done
}

if [ "$ACTION" = "teardown" ]; then
    teardown_gadget
    echo "USB gadget torn down"
    exit 0
fi

if [ -z "${DESK_CONFIGFS:-}" ]; then
    modprobe libcomposite
    modprobe dwc2 2>/dev/null || true
    mountpoint -q "$CONFIGFS" || mount -t configfs none "$CONFIGFS"
fi

# The USB-C controller can appear a few seconds after boot. Writing to the
# gadget before it exists used to fail once and leave the PC with no keyboard
# until the next restart.
controller() { ls "$UDC_CLASS" 2>/dev/null | head -n 1 || true; }
for _ in $(seq "${DESK_UDC_WAIT:-30}"); do
    [ -n "$(controller)" ] && break
    sleep 1
done
UDC_NAME="$(controller)"
if [ -z "$UDC_NAME" ]; then
    echo "No USB-C controller found. Is dtoverlay=dwc2,dr_mode=peripheral in config.txt?" >&2
    exit 1
fi

if [ "$ACTION" = "rebind" ]; then
    teardown_gadget
elif [ -n "$(cat "$G/UDC" 2>/dev/null || true)" ]; then
    if gadget_complete; then
        ensure_hid_permissions
        echo "USB gadget already set up and connected"
        exit 0
    fi
    echo "Upgrading existing USB gadget configuration..."
    teardown_gadget
fi

# Every step below checks first, so a half-made gadget gets finished.
mkdir -p "$G"
cd "$G"
echo 0x1d6b > idVendor    # Linux Foundation
echo 0x0104 > idProduct   # Multifunction composite device
echo 0x0100 > bcdDevice
echo 0x0200 > bcdUSB
# Lets Windows use its built-in drivers for HID interfaces plus serial port on one cable.
echo 0xEF > bDeviceClass
echo 0x02 > bDeviceSubClass
echo 0x01 > bDeviceProtocol

mkdir -p strings/0x409
echo "deskpresence0001" > strings/0x409/serialnumber
echo "Raspberry Pi"     > strings/0x409/manufacturer
echo "Desk Presence"    > strings/0x409/product

mkdir -p configs/c.1/strings/0x409
echo "Keyboard, media control, and helper link" > configs/c.1/strings/0x409/configuration
echo 100 > configs/c.1/MaxPower

# Keyboard (/dev/hidg0): standard 8-byte boot keyboard. Setting no_out_endpoint=1
# reclaims 1 OUT endpoint on dwc2 (keyboard LEDs still work over EP0 SET_REPORT).
if ! has_report_desc functions/hid.usb0 63 \
    || [ "$(cat functions/hid.usb0/report_length 2>/dev/null || true)" != "8" ] \
    || ! has_no_out_ep functions/hid.usb0; then
    if [ -L configs/c.1/hid.usb0 ]; then
        rm -f configs/c.1/hid.usb0
    fi
    mkdir -p functions/hid.usb0
    echo 1 > functions/hid.usb0/protocol
    echo 1 > functions/hid.usb0/subclass
    echo 8 > functions/hid.usb0/report_length
    set_no_out_ep functions/hid.usb0
    printf '\x05\x01\x09\x06\xa1\x01\x05\x07\x19\xe0\x29\xe7\x15\x00\x25\x01\x75\x01\x95\x08\x81\x02\x95\x01\x75\x08\x81\x03\x95\x05\x75\x01\x05\x08\x19\x01\x29\x05\x91\x02\x95\x01\x75\x03\x91\x03\x95\x06\x75\x08\x15\x00\x25\x65\x05\x07\x19\x00\x29\x65\x81\x00\xc0' \
        > functions/hid.usb0/report_desc
fi

# Media keys (/dev/hidg1): standard 16-bit USB HID Consumer Control device
# (Usage Page 0x0C, Usage 0x01, 2-byte little-endian usage array, 1 IN EP only).
# Supports 0x00CD Play/Pause, 0x00B5 Next, 0x00B6 Prev, 0x00B7 Stop,
# 0x00E9 Vol+, 0x00EA Vol-, 0x00E2 Mute, 0x006F Brightness+, 0x0070 Brightness-.
if ! has_report_desc functions/hid.usb1 23 \
    || [ "$(cat functions/hid.usb1/report_length 2>/dev/null || true)" != "2" ] \
    || ! has_no_out_ep functions/hid.usb1; then
    if [ -L configs/c.1/hid.usb1 ]; then
        rm -f configs/c.1/hid.usb1
    fi
    mkdir -p functions/hid.usb1
    echo 0 > functions/hid.usb1/protocol
    echo 0 > functions/hid.usb1/subclass
    echo 2 > functions/hid.usb1/report_length
    set_no_out_ep functions/hid.usb1
    printf '\x05\x0c\x09\x01\xa1\x01\x15\x00\x26\xff\x03\x19\x00\x2a\xff\x03\x95\x01\x75\x10\x81\x00\xc0' \
        > functions/hid.usb1/report_desc
fi

# Serial data line for the PC helper.
mkdir -p functions/acm.usb0

[ -L configs/c.1/hid.usb0 ] || ln -s functions/hid.usb0 configs/c.1/
[ -L configs/c.1/hid.usb1 ] || ln -s functions/hid.usb1 configs/c.1/
[ -L configs/c.1/acm.usb0 ] || ln -s functions/acm.usb0 configs/c.1/

echo "$UDC_NAME" > UDC
ensure_hid_permissions
echo "USB gadget ready: keyboard, media control, and helper link"
