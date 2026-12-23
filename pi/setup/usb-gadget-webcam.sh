#!/bin/bash
# Switchable opt-in USB Video Class (UVC) webcam profile for Camera Buddy.
#
# Companion to pi/setup/usb-gadget.sh (which sets up the keyboard and serial
# helper link). Never modifies usb-gadget.sh; layers functions/uvc.usb0 onto
# the existing composite gadget when explicitly enabled, and detaches it
# cleanly on disable.
#
# Usage:
#   sudo /opt/desk-presence/setup/usb-gadget-webcam.sh enable
#   sudo /opt/desk-presence/setup/usb-gadget-webcam.sh disable
#   /opt/desk-presence/setup/usb-gadget-webcam.sh status
#
# Pi 4B dwc2 FIFO note:
#   The Raspberry Pi 4B USB-C OTG controller (dwc2) shares a 4080-word (~16 KB)
#   FIFO pool across all active gadget endpoints (HID keyboard + ACM serial +
#   UVC webcam). High-bandwidth isochronous settings (maxpacket=3072) can
#   exhaust that FIFO pool and fail to bind with ENOSPC. We default to
#   streaming_maxpacket=1024, streaming_interval=1, streaming_maxburst=0 so
#   720p30 MJPEG coexists cleanly alongside HID and ACM. Override with
#   DESK_UVC_MAXPACKET (e.g. 512) if FIFO space is still tight.
set -euo pipefail

# Testing overrides (same pattern as usb-gadget.sh): keep tests off real sysfs.
CONFIGFS="${DESK_CONFIGFS:-/sys/kernel/config}"
UDC_CLASS="${DESK_UDC_CLASS:-/sys/class/udc}"
UDC_WAIT="${DESK_UDC_WAIT:-30}"
GADGET_NAME="${DESK_GADGET_NAME:-deskpresence}"
G="$CONFIGFS/usb_gadget/$GADGET_NAME"

UVC_MAXPACKET="${DESK_UVC_MAXPACKET:-1024}"
UVC_INTERVAL="${DESK_UVC_INTERVAL:-1}"
UVC_MAXBURST="${DESK_UVC_MAXBURST:-0}"

usage() {
    echo "Usage: $0 {enable|disable|status}" >&2
}

require_root() {
    if [ -z "${DESK_CONFIGFS:-}" ] && [ "$(id -u)" -ne 0 ]; then
        echo "Please run with sudo: sudo $0 ${1:-enable}" >&2
        exit 1
    fi
}

# Linux configfs virtual files report st_size = PAGE_SIZE (4096) even when
# empty, so `[ -s FILE ]` always returns true on real configfs attributes.
# Always inspect contents with `cat | tr | wc -c` instead.
read_attr() {
    if [ -f "$1" ]; then
        cat "$1" 2>/dev/null | tr -d '\0[:space:]' || true
    fi
}

attr_nonempty() {
    local bytes
    bytes="$(read_attr "$1" | wc -c)"
    [ "${bytes:-0}" -gt 0 ]
}

is_linked() {
    [ -L "$1" ] || [ -e "$1" ]
}

link_if_missing() {
    local src="$1"
    local dst="$2"
    if ! is_linked "$dst"; then
        ln -s "$src" "$dst"
    fi
}

unlink_entry() {
    local target="$1"
    if [ -L "$target" ]; then
        rm -f "$target"
    elif [ -e "$target" ]; then
        rm -rf "$target"
    fi
}

find_controller() {
    ls "$UDC_CLASS" 2>/dev/null | head -n 1 || true
}

wait_for_controller() {
    local udc_name=""
    local _
    for _ in $(seq "$UDC_WAIT"); do
        udc_name="$(find_controller)"
        if [ -n "$udc_name" ]; then
            printf '%s\n' "$udc_name"
            return 0
        fi
        sleep 1
    done
    echo "No USB-C controller found. Is dtoverlay=dwc2,dr_mode=peripheral in config.txt?" >&2
    return 1
}

validate_uint() {
    local name="$1"
    local value="$2"
    local min_val="$3"
    case "$value" in
        ''|*[!0-9]*)
            echo "Invalid $name='$value': expected an integer >= $min_val" >&2
            exit 1
            ;;
    esac
    if [ "$value" -lt "$min_val" ]; then
        echo "Invalid $name='$value': must be >= $min_val" >&2
        exit 1
    fi
}

ensure_base_gadget() {
    mkdir -p "$G"
    if ! attr_nonempty "$G/idVendor"; then
        echo 0x1d6b > "$G/idVendor"    # Linux Foundation
    fi
    if ! attr_nonempty "$G/idProduct"; then
        echo 0x0104 > "$G/idProduct"   # Multifunction composite device
    fi
    if ! attr_nonempty "$G/bcdDevice"; then
        echo 0x0100 > "$G/bcdDevice"
    fi
    if ! attr_nonempty "$G/bcdUSB"; then
        echo 0x0200 > "$G/bcdUSB"
    fi
    if ! attr_nonempty "$G/bDeviceClass"; then
        echo 0xEF > "$G/bDeviceClass"
        echo 0x02 > "$G/bDeviceSubClass"
        echo 0x01 > "$G/bDeviceProtocol"
    fi

    mkdir -p "$G/strings/0x409"
    if ! attr_nonempty "$G/strings/0x409/serialnumber"; then
        echo "deskpresence0001" > "$G/strings/0x409/serialnumber"
    fi
    if ! attr_nonempty "$G/strings/0x409/manufacturer"; then
        echo "Raspberry Pi" > "$G/strings/0x409/manufacturer"
    fi
    if ! attr_nonempty "$G/strings/0x409/product"; then
        echo "Desk Presence" > "$G/strings/0x409/product"
    fi

    mkdir -p "$G/configs/c.1/strings/0x409"
    if ! attr_nonempty "$G/configs/c.1/strings/0x409/configuration"; then
        echo "Keyboard, helper link and webcam" > "$G/configs/c.1/strings/0x409/configuration"
    fi
    if ! attr_nonempty "$G/configs/c.1/MaxPower"; then
        echo 100 > "$G/configs/c.1/MaxPower"
    fi
}

configure_mjpeg_frame() {
    local frame_dir="$1"
    local width="$2"
    local height="$3"
    local max_buf="$4"
    local min_bitrate="$5"
    local max_bitrate="$6"
    local interval_100ns="$7"

    mkdir -p "$frame_dir"
    echo "$width" > "$frame_dir/wWidth"
    echo "$height" > "$frame_dir/wHeight"
    echo "$max_buf" > "$frame_dir/dwMaxVideoFrameBufferSize"
    echo "$min_bitrate" > "$frame_dir/dwMinBitRate"
    echo "$max_bitrate" > "$frame_dir/dwMaxBitRate"
    echo "$interval_100ns" > "$frame_dir/dwDefaultFrameInterval"
    echo "$interval_100ns" > "$frame_dir/dwFrameInterval"
}

configure_uvc_function() {
    local uvc="$G/functions/uvc.usb0"
    mkdir -p "$uvc"

    # Keep endpoint FIFO usage modest for Pi 4B dwc2's 4080-word shared FIFO pool.
    echo "$UVC_MAXPACKET" > "$uvc/streaming_maxpacket"
    echo "$UVC_INTERVAL" > "$uvc/streaming_interval"
    echo "$UVC_MAXBURST" > "$uvc/streaming_maxburst"

    # Control interface descriptor links (Full-Speed + SuperSpeed).
    mkdir -p "$uvc/control/header/h"
    mkdir -p "$uvc/control/class/fs"
    mkdir -p "$uvc/control/class/ss"
    link_if_missing "$uvc/control/header/h" "$uvc/control/class/fs/h"
    link_if_missing "$uvc/control/header/h" "$uvc/control/class/ss/h"

    # Streaming MJPEG formats: 1280x720 @ 30 fps and 640x360 @ 30 fps.
    # 333333 * 100ns = 33.3333 ms (~30 fps).
    configure_mjpeg_frame "$uvc/streaming/mjpeg/m/720p" 1280 720 1843200 29491200 117964800 333333
    configure_mjpeg_frame "$uvc/streaming/mjpeg/m/360p" 640 360 460800 7372800 29491200 333333

    # Streaming header and USB speed class links (FS, HS, SS).
    mkdir -p "$uvc/streaming/header/h"
    mkdir -p "$uvc/streaming/class/fs"
    mkdir -p "$uvc/streaming/class/hs"
    mkdir -p "$uvc/streaming/class/ss"
    link_if_missing "$uvc/streaming/mjpeg/m" "$uvc/streaming/header/h/m"
    link_if_missing "$uvc/streaming/header/h" "$uvc/streaming/class/fs/h"
    link_if_missing "$uvc/streaming/header/h" "$uvc/streaming/class/hs/h"
    link_if_missing "$uvc/streaming/header/h" "$uvc/streaming/class/ss/h"
}

has_other_functions() {
    is_linked "$G/configs/c.1/hid.usb0" || is_linked "$G/configs/c.1/acm.usb0"
}

cmd_enable() {
    require_root enable
    validate_uint "DESK_UVC_MAXPACKET" "$UVC_MAXPACKET" 64
    validate_uint "DESK_UVC_INTERVAL" "$UVC_INTERVAL" 1
    validate_uint "DESK_UVC_MAXBURST" "$UVC_MAXBURST" 0

    if [ -z "${DESK_CONFIGFS:-}" ]; then
        modprobe libcomposite
        modprobe dwc2 2>/dev/null || true
        mountpoint -q "$CONFIGFS" || mount -t configfs none "$CONFIGFS"
    fi

    local udc_name
    udc_name="$(wait_for_controller)"

    if is_linked "$G/configs/c.1/uvc.usb0" && attr_nonempty "$G/UDC"; then
        echo "UVC webcam gadget already enabled and connected"
        exit 0
    fi

    # Configfs refuses to link new functions while bound to a UDC.
    if attr_nonempty "$G/UDC"; then
        echo "" > "$G/UDC"
    fi

    ensure_base_gadget
    configure_uvc_function
    link_if_missing "$G/functions/uvc.usb0" "$G/configs/c.1/uvc.usb0"

    if ! echo "$udc_name" > "$G/UDC" 2>/dev/null; then
        echo "Failed to bind USB gadget with UVC webcam to $udc_name." >&2
        echo "Pi 4B dwc2 shares a 4080-word FIFO pool across HID + ACM + UVC endpoints." >&2
        echo "Try a smaller DESK_UVC_MAXPACKET (default 1024, e.g. 512) or disable unused functions." >&2
        unlink_entry "$G/configs/c.1/uvc.usb0"
        if has_other_functions; then
            echo "$udc_name" > "$G/UDC" 2>/dev/null || true
        fi
        exit 1
    fi

    echo "UVC webcam gadget enabled: 720p30/360p30 MJPEG (maxpacket=$UVC_MAXPACKET) on $udc_name"
}

cmd_disable() {
    require_root disable

    if ! is_linked "$G/configs/c.1/uvc.usb0" && [ ! -d "$G/functions/uvc.usb0" ]; then
        echo "UVC webcam gadget is already disabled"
        exit 0
    fi

    local prev_udc
    prev_udc="$(read_attr "$G/UDC")"

    if attr_nonempty "$G/UDC"; then
        echo "" > "$G/UDC"
    fi

    unlink_entry "$G/configs/c.1/uvc.usb0"

    local uvc="$G/functions/uvc.usb0"
    if [ -d "$uvc" ]; then
        unlink_entry "$uvc/streaming/class/fs/h"
        unlink_entry "$uvc/streaming/class/hs/h"
        unlink_entry "$uvc/streaming/class/ss/h"
        unlink_entry "$uvc/streaming/header/h/m"
        unlink_entry "$uvc/control/class/fs/h"
        unlink_entry "$uvc/control/class/ss/h"
        # Use rmdir (never rm -rf) on configfs function directories so kernel-owned
        # attributes are not touched if the kernel cleans them up automatically.
        rmdir "$uvc/streaming/mjpeg/m/720p" 2>/dev/null || true
        rmdir "$uvc/streaming/mjpeg/m/360p" 2>/dev/null || true
        rmdir "$uvc/streaming/mjpeg/m" 2>/dev/null || true
        rmdir "$uvc/streaming/header/h" 2>/dev/null || true
        rmdir "$uvc/control/header/h" 2>/dev/null || true
        rmdir "$uvc" 2>/dev/null || true
    fi

    if [ -n "$prev_udc" ] && has_other_functions; then
        echo "$prev_udc" > "$G/UDC"
    fi

    echo "UVC webcam gadget disabled"
}

cmd_status() {
    local bound_udc
    bound_udc="$(read_attr "$G/UDC")"
    local state="disabled"
    if is_linked "$G/configs/c.1/uvc.usb0"; then
        if attr_nonempty "$G/UDC"; then
            state="enabled"
        else
            state="configured (unbound)"
        fi
    fi

    echo "gadget_dir: $G"
    echo "udc: ${bound_udc:-unbound}"
    echo "uvc: $state"
    if attr_nonempty "$G/functions/uvc.usb0/streaming_maxpacket"; then
        echo "maxpacket: $(read_attr "$G/functions/uvc.usb0/streaming_maxpacket")"
    fi
}

case "${1:-}" in
    enable)
        cmd_enable
        ;;
    disable)
        cmd_disable
        ;;
    status)
        cmd_status
        ;;
    -h|--help)
        usage
        exit 0
        ;;
    *)
        usage
        exit 2
        ;;
esac
