#!/bin/bash
# Turns on the Pi features the version 3 body needs. Run it once, after building the body:
#   sudo /opt/desk-presence/setup/enable-v3-hardware.sh
# then restart the Pi, run desk-body to try each part, and switch the parts on in
# ~/desk-presence/config.toml ([motors], [light_ring], [touch], [speaker], [radar]), and
# set i2c_bus = 6 under [display] (the screen moves to its own bus, below).
#
# What it changes (each line only once, so running it again is harmless):
#   - the two-wire bus on (pins 3 and 5), for the PCA9685 servo board at 0x40
#   - a second two-wire bus for the screen, wired straight to the Pi: bus 6 on pins 15
#     (data) and 16 (clock), at 400 kHz so the eyes stay smooth (dtoverlay=i2c6).
#     The screen takes 3.3 V from pin 17 and ground from pin 20.
#   - GPIO4 (pin 7) switched on at boot as the touch sensor's 3.3 V supply (gpio=4=op,dh)
#   - SPI on, for the light ring's data wire on pin 19 (GPIO10), with a steady core
#     clock so the ring's timing holds
#   - the built-in headphone audio off, so the USB sound card is the only sound card
#     and aplay's "default" reaches the speaker
#   - your user in the gpio, i2c, spi and audio groups (touch pad GPIO17, radar GPIO27)
#   - for the older wiring only (driver = "pwm" under [motors]): udev permissions for PWM
#     sysfs files and a systemd drop-in for /sys/class/pwm. These do nothing on their own;
#     that wiring also needs dtoverlay=pwm-2chan,pin=12,func=4,pin2=13,func2=4 added by hand.
# The build needs no PWM or I2S overlay.
# Today's Buddy (no version 3 parts) doesn't need any of this.
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
    echo "Run this with sudo."
    exit 1
fi
HERE="$(cd "$(dirname "$0")" && pwd)"
USER_NAME="${SUDO_USER:-$(logname 2>/dev/null || echo pi)}"
BOOT_CONFIG="${DESK_BOOT_CONFIG:-}"
if [ -z "$BOOT_CONFIG" ]; then
    BOOT_CONFIG=/boot/firmware/config.txt
    [ -f "$BOOT_CONFIG" ] || BOOT_CONFIG=/boot/config.txt
fi
UDEV_DIR="${DESK_UDEV_DIR:-/etc/udev/rules.d}"
SYSTEMD_DIR="${DESK_SYSTEMD_DIR:-/etc/systemd/system}"

add_line() {
    # add_line <pattern to look for> <line to add>
    if grep -q "$1" "$BOOT_CONFIG"; then
        echo "Already set: $2"
    else
        printf '%s\n' "$2" >> "$BOOT_CONFIG"
        echo "Added: $2"
    fi
}

if [ ! -e "$BOOT_CONFIG.before-v3" ]; then
    cp "$BOOT_CONFIG" "$BOOT_CONFIG.before-v3"
fi
if ! grep -q '^# Camera Buddy version 3' "$BOOT_CONFIG"; then
    printf '\n[all]\n# Camera Buddy version 3 body\n' >> "$BOOT_CONFIG"
fi
add_line '^dtparam=i2c_arm=on' 'dtparam=i2c_arm=on'
add_line '^dtoverlay=i2c6' 'dtoverlay=i2c6,baudrate=400000'
add_line '^gpio=4=' 'gpio=4=op,dh'
add_line '^dtparam=spi=on' 'dtparam=spi=on'
add_line '^core_freq_min=' 'core_freq_min=500'
if grep -q '^dtparam=audio=on' "$BOOT_CONFIG"; then
    sed -i 's/^dtparam=audio=on/dtparam=audio=off/' "$BOOT_CONFIG"
    echo "Changed: dtparam=audio=off"
else
    add_line '^dtparam=audio=off' 'dtparam=audio=off'
fi
for group in gpio i2c spi audio; do
    getent group "$group" >/dev/null || groupadd --system "$group"
done
usermod -aG gpio,i2c,spi,audio "$USER_NAME"

mkdir -p "$UDEV_DIR"
cp "$HERE/99-desk-presence-v3.rules" "$UDEV_DIR/99-desk-presence-v3.rules"
chmod 644 "$UDEV_DIR/99-desk-presence-v3.rules"

DROPIN_DIR="$SYSTEMD_DIR/desk-presence.service.d"
mkdir -p "$DROPIN_DIR"
cp "$HERE/desk-presence-v3.conf" "$DROPIN_DIR/v3-hardware.conf"
chmod 644 "$DROPIN_DIR/v3-hardware.conf"

if [ -z "${DESK_SKIP_SYSTEMCTL:-}" ]; then
    if command -v udevadm >/dev/null 2>&1; then
        udevadm control --reload-rules >/dev/null 2>&1 || true
        udevadm trigger --subsystem-match=pwm >/dev/null 2>&1 || true
    fi
    if command -v systemctl >/dev/null 2>&1; then
        systemctl daemon-reload >/dev/null 2>&1 || true
    fi
fi

echo
echo "Done. The old settings are saved as $BOOT_CONFIG.before-v3."
echo "In ~/desk-presence/config.toml, set i2c_bus = 6 under [display] (the screen is now on pins 15 and 16)."
echo "Restart the Pi (sudo reboot), then type desk-body to try each part."
