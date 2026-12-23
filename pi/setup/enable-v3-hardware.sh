#!/bin/bash
# Turns on the Pi features the version 3 body needs. Run it once, after building the body:
#   sudo /opt/desk-presence/setup/enable-v3-hardware.sh
# then restart the Pi, run desk-body to try each part, and switch the parts on in
# ~/desk-presence/config.toml ([motors], [light_ring], [touch], [speaker]).
#
# What it changes (each line only once, so running it again is harmless):
#   - two hardware PWM channels on GPIO12 and GPIO13, for the pan and tilt servos
#   - SPI on, for the light ring's data on GPIO10, with a steady core clock so its timing holds
#   - the I2S sound card for the MAX98357A amplifier and ICS-43434 microphone
#   - the built-in headphone audio off (it shares the PWM the servos use)
#   - your user in the gpio, spi and audio groups
# Today's Buddy (no version 3 parts) doesn't need any of this.
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
    echo "Run this with sudo."
    exit 1
fi
USER_NAME="${SUDO_USER:-$(logname 2>/dev/null || echo pi)}"
BOOT_CONFIG=/boot/firmware/config.txt
[ -f "$BOOT_CONFIG" ] || BOOT_CONFIG=/boot/config.txt

add_line() {
    # add_line <pattern to look for> <line to add>
    if grep -q "$1" "$BOOT_CONFIG"; then
        echo "Already set: $2"
    else
        printf '%s\n' "$2" >> "$BOOT_CONFIG"
        echo "Added: $2"
    fi
}

cp "$BOOT_CONFIG" "$BOOT_CONFIG.before-v3"
if ! grep -q '^# Camera Buddy version 3' "$BOOT_CONFIG"; then
    printf '\n[all]\n# Camera Buddy version 3 body\n' >> "$BOOT_CONFIG"
fi
add_line '^dtoverlay=pwm-2chan' 'dtoverlay=pwm-2chan,pin=12,func=4,pin2=13,func2=4'
add_line '^dtparam=spi=on' 'dtparam=spi=on'
add_line '^core_freq_min=' 'core_freq_min=500'
add_line '^dtoverlay=googlevoicehat-soundcard' 'dtoverlay=googlevoicehat-soundcard'
if grep -q '^dtparam=audio=on' "$BOOT_CONFIG"; then
    sed -i 's/^dtparam=audio=on/dtparam=audio=off/' "$BOOT_CONFIG"
    echo "Changed: dtparam=audio=off"
else
    add_line '^dtparam=audio=off' 'dtparam=audio=off'
fi
for group in gpio spi audio; do
    getent group "$group" >/dev/null || groupadd --system "$group"
done
usermod -aG gpio,spi,audio "$USER_NAME"
echo
echo "Done. The old settings are saved as $BOOT_CONFIG.before-v3."
echo "Restart the Pi (sudo reboot), then type desk-body to try each part."
