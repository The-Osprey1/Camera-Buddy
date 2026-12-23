#!/bin/bash
# Runs as root just before Buddy starts (ExecStartPre in desk-presence.service).
# After a cold power-on, the AI Camera's helper chip (an RP2040) sometimes isn't awake yet
# when Linux first looks for it. Linux doesn't ask again, so the camera stays missing until
# someone restarts the Pi. This asks again. It does nothing when the camera is fine.
# Don't test it by unbinding a working camera: that upsets the kernel's video driver until
# the Pi restarts, which isn't what a cold power-on does.
# It never fails: without a camera, the program itself says what's wrong.
I2C="${I2C_ROOT:-/sys/bus/i2c}"
DRIVER="$I2C/drivers/rp2040-gpio-bridge"
WAIT="${WAKE_WAIT:-1}"

[ -d "$DRIVER" ] || exit 0
for device in "$I2C"/devices/*; do
    grep -qa 'rp2040-gpio-bridge' "$device/of_node/compatible" 2>/dev/null || continue
    [ -e "$device/driver" ] && continue
    name="$(basename "$device")"
    for try in 1 2 3 4 5; do
        echo "The camera's helper chip isn't running; starting it (try $try)."
        if echo "$name" 2>/dev/null > "$DRIVER/bind" && [ -e "$device/driver" ]; then
            echo "The camera's helper chip is running."
            sleep "$((WAIT * 4))" # the camera itself loads its firmware next
            break
        fi
        sleep "$WAIT"
    done
done
exit 0
