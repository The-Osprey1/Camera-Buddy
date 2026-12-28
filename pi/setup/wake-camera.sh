#!/bin/bash
# Runs as root just before Buddy starts (ExecStartPre in desk-presence.service).
# After a cold power-on, the AI Camera's helper chip (an RP2040) sometimes isn't awake yet
# when Linux first looks for it. Linux doesn't ask again, so the camera stays missing until
# someone restarts the Pi. This asks again.
# Linux also switches the chip off a second after finding it, and on again when Buddy opens
# the camera, with only 0.3 seconds to wake up. When it needs longer, Linux gives up on the
# camera until its power is cut, and Buddy sits there blind. So this keeps the chip on.
# Don't test it by unbinding a working camera: that upsets the kernel's video driver until
# the Pi restarts, which isn't what a cold power-on does.
# It never fails: without a camera, the program itself says what's wrong.
I2C="${I2C_ROOT:-/sys/bus/i2c}"
DRIVER="$I2C/drivers/rp2040-gpio-bridge"
WAIT="${WAKE_WAIT:-1}"

[ -d "$DRIVER" ] || exit 0
for device in "$I2C"/devices/*; do
    grep -qa 'rp2040-gpio-bridge' "$device/of_node/compatible" 2>/dev/null || continue
    name="$(basename "$device")"
    for try in 1 2 3 4 5; do
        [ -e "$device/driver" ] && break
        echo "The camera's helper chip isn't running; starting it (try $try)."
        if echo "$name" 2>/dev/null > "$DRIVER/bind" && [ -e "$device/driver" ]; then
            echo "The camera's helper chip is running."
            sleep "$((WAIT * 4))" # the camera itself loads its firmware next
            break
        fi
        sleep "$WAIT"
    done
    control="$device/power/control"
    if [ -e "$device/driver" ] && [ "$(cat "$control" 2>/dev/null)" = auto ]; then
        echo on 2>/dev/null > "$control" && echo "Keeping the camera's helper chip on."
        sleep "$((WAIT * 2))" # it may have been off: let it wake up before anyone talks to it
    fi
done
exit 0
