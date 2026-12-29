#!/bin/bash
# Installs desk presence on Raspberry Pi OS (Bookworm or newer).
# Run from the pi/ folder:  sudo ./setup/install.sh
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
    echo "Please run with sudo: sudo ./setup/install.sh"
    exit 1
fi
# The account the program runs as: whoever ran sudo, or else the Pi's first
# user account (setup/firstboot.sh runs this without sudo).
USER_NAME="${SUDO_USER:-$(getent passwd | awk -F: '$3 >= 1000 && $3 < 60000 {print $1; exit}')}"
USER_HOME="$(getent passwd "$USER_NAME" | cut -d: -f6)" || {
    echo "Could not find the user account '$USER_NAME'."
    exit 1
}
HERE="$(cd "$(dirname "$0")/.." && pwd)"

# libegl1 and libgles2: hand tracking (MediaPipe) loads them even on the processor.
# python3-opencv and python3-munkres are needed by picamera2's decoder for the pose model's results.
PACKAGES=(imx500-all python3-picamera2 python3-opencv python3-munkres python3-serial python3-gpiozero python3-numpy python3-luma.oled python3-pil i2c-tools python3-venv libegl1 libgles2)
MISSING=no
for p in "${PACKAGES[@]}"; do
    dpkg-query -W -f='${Status}' "$p" 2>/dev/null | grep -q "ok installed" || MISSING=yes
done
# Skipped when everything is already there, so updates (setup/update.sh) are quick.
if [ "$MISSING" = yes ]; then
    echo "Installing camera and helper software..."
    apt-get update
    apt-get install -y "${PACKAGES[@]}"
fi

echo "Copying the program to /opt/desk-presence..."
mkdir -p /opt/desk-presence
# Copy each folder next to the old one, write it to the card, then swap it in.
# If the power goes during an update, the Pi keeps a complete old or new copy
# (the USB keyboard script lives in setup/, so a half copy would leave the PC
# with no keyboard).
for part in desk_presence setup; do
    rm -rf "/opt/desk-presence/$part.new" "/opt/desk-presence/$part.old"
    cp -r "$HERE/$part" "/opt/desk-presence/$part.new"
done
sync
for part in desk_presence setup; do
    [ -e "/opt/desk-presence/$part" ] && mv "/opt/desk-presence/$part" "/opt/desk-presence/$part.old"
    mv "/opt/desk-presence/$part.new" "/opt/desk-presence/$part"
done
rm -rf /opt/desk-presence/desk_presence.old /opt/desk-presence/setup.old
cp "$HERE/config.example.toml" /opt/desk-presence/config.example.toml.new
chmod 644 /opt/desk-presence/config.example.toml.new
mv /opt/desk-presence/config.example.toml.new /opt/desk-presence/config.example.toml
sync
chmod +x /opt/desk-presence/setup/*.sh /opt/desk-presence/setup/desk-check /opt/desk-presence/setup/desk-face /opt/desk-presence/setup/desk-ready /opt/desk-presence/setup/desk-secure /opt/desk-presence/setup/desk-body /opt/desk-presence/setup/desk-ble-pair
# desk-check or desk-face may be the one running this (through update.sh), so swap
# them in one step instead of writing over them.
for tool in desk-check desk-face desk-ready desk-secure desk-body desk-ble-pair; do
    cp "/opt/desk-presence/setup/$tool" "/usr/local/bin/$tool.new"
    mv "/usr/local/bin/$tool.new" "/usr/local/bin/$tool"
done

echo "Downloading the face unlock models..."
bash /opt/desk-presence/setup/get-models.sh || echo "Face unlock will work once they're downloaded: type desk-face when the Pi is online."

echo "Setting up hand tracking..."
bash /opt/desk-presence/setup/get-hands.sh || echo "Gestures will use the body points only until hand tracking installs (it tries again at the next update)."

echo "Setting up desk object detection..."
bash /opt/desk-presence/setup/get-objects.sh || echo "Desk objects (phone, cup) stay off until the model downloads (it tries again at the next update)."

echo "Turning on USB keyboard mode on the USB-C port..."
BOOT_CONFIG=/boot/firmware/config.txt
[ -f "$BOOT_CONFIG" ] || BOOT_CONFIG=/boot/config.txt
# Match this exact line: newer config.txt files already have a different dwc2 line
# for the Compute Module 5. The [all] stops it landing inside a [cm4] or [cm5] section.
RESTART_NEEDED=no
if ! grep -q '^dtoverlay=dwc2,dr_mode=peripheral' "$BOOT_CONFIG"; then
    printf '\n[all]\n# Desk presence: USB keyboard mode on the USB-C port\ndtoverlay=dwc2,dr_mode=peripheral\n' >> "$BOOT_CONFIG"
    RESTART_NEEDED=yes
fi
printf 'dwc2\nlibcomposite\n' > /etc/modules-load.d/desk-presence.conf
echo "Enabling I2C for the optional OLED display..."
# Always enable the header bus, including for older configs with no [display]
# section. raspi-config handles the active boot-file sections idempotently.
raspi-config nonint do_i2c 0
printf 'i2c-dev\n' > /etc/modules-load.d/desk-presence-i2c.conf
modprobe i2c-dev || true
[ -e /dev/i2c-1 ] || RESTART_NEEDED=yes
# The Pi runs this bus at 100 kHz unless told otherwise, which caps the OLED at about
# 10 pictures a second. The SSD1306 is made for 400 kHz ("fast mode"): about 35 a second.
if ! grep -q '^dtparam=i2c_arm_baudrate=' "$BOOT_CONFIG"; then
    printf '\n[all]\n# Desk presence: faster OLED updates (I2C fast mode)\ndtparam=i2c_arm_baudrate=400000\n' >> "$BOOT_CONFIG"
    RESTART_NEEDED=yes
fi
cp "$HERE/setup/99-desk-presence.rules" /etc/udev/rules.d/
usermod -aG plugdev,dialout,video,i2c "$USER_NAME"

echo "Setting up your settings file..."
mkdir -p "$USER_HOME/desk-presence"
if [ ! -f "$USER_HOME/desk-presence/config.toml" ]; then
    cp "$HERE/config.example.toml" "$USER_HOME/desk-presence/config.toml"
fi
chown -R "$USER_NAME:" "$USER_HOME/desk-presence"

echo "Keeping logs across restarts..."
mkdir -p /etc/systemd/journald.conf.d /var/log/journal
cp "$HERE/setup/journald-desk-presence.conf" /etc/systemd/journald.conf.d/desk-presence.conf
systemd-tmpfiles --create --prefix /var/log/journal >/dev/null 2>&1 || true
systemctl restart systemd-journald || true

echo "Installing start-at-boot services..."
cp "$HERE/setup/desk-presence-gadget.service" /etc/systemd/system/
sed -e "s|__USER__|$USER_NAME|" -e "s|__HOME__|$USER_HOME|" \
    "$HERE/setup/desk-presence.service" > /etc/systemd/system/desk-presence.service
chmod 644 /etc/systemd/system/desk-presence-gadget.service /etc/systemd/system/desk-presence.service
systemctl daemon-reload
systemctl enable desk-presence-gadget.service desk-presence.service
# If it's already running, switch it over to the new copy.
systemctl try-restart desk-presence.service
# Advisory checks only: flag broken unit edits or a failed service without failing the install.
if command -v systemd-analyze >/dev/null 2>&1; then
    systemd-analyze verify /etc/systemd/system/desk-presence.service /etc/systemd/system/desk-presence-gadget.service ||
        echo "Warning: systemd-analyze reported issues with the service files (see above)."
fi
for unit in desk-presence-gadget.service desk-presence.service; do
    if systemctl is-failed --quiet "$unit" 2>/dev/null; then
        echo "Warning: $unit is in a failed state. Check: journalctl -u $unit -b"
    fi
done
# Reconnect the USB link now if it isn't up (does nothing to a working link).
if [ -d /sys/class/udc ] && [ -n "$(ls /sys/class/udc 2>/dev/null)" ]; then
    /opt/desk-presence/setup/usb-gadget.sh >/dev/null 2>&1 || true
fi
sync

echo
if [ "$RESTART_NEEDED" = yes ]; then
    echo "Done. Restart the Pi (sudo reboot) to switch on keyboard mode and I2C."
    echo "It starts in practice mode: it only writes down what it would do."
else
    echo "Done."
fi
echo "Settings: $USER_HOME/desk-presence/config.toml"
echo "To check everything works, type: desk-check"
