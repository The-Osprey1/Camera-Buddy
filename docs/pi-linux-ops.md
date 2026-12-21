# Raspberry Pi 4B Linux operations guide (V1)

Practical guide for running Camera Buddy's Raspberry Pi 4B (Raspberry Pi OS Bookworm or Trixie, 64-bit) as a clean, reliable, low-wear, offline Linux appliance.

All paths and service names below match `origin/main` (`4090aa1`). For first-time flashing and staged go-live, see [v1-release.md](v1-release.md). For USB link failures, see [pi-not-showing-up.md](pi-not-showing-up.md).

## 1. Service and log management (systemd / journald)

`pi/setup/install.sh` installs two systemd units into `/etc/systemd/system/` (replacing `__USER__` and `__HOME__` with the installing account):

| Unit | Role | Key settings |
| --- | --- | --- |
| `desk-presence-gadget.service` | Creates the USB-C composite keyboard (`/dev/hidg0`) and helper serial port (`/dev/ttyGS0`) via `/opt/desk-presence/setup/usb-gadget.sh`. | `Type=oneshot`, `RemainAfterExit=yes`, `After=systemd-modules-load.service sys-kernel-config.mount`, `StartLimitIntervalSec=0`, `Restart=on-failure`, `RestartSec=10` |
| `desk-presence.service` | Runs `/usr/bin/python3 -m desk_presence --config ~/desk-presence/config.toml run` from `/opt/desk-presence`. | `After=desk-presence-gadget.service`, `Wants=desk-presence-gadget.service`, `RuntimeDirectory=desk-presence`, `Nice=-5`, `OMP_NUM_THREADS=4`, `OPENCV_LOG_LEVEL=ERROR`, `PYTHONUNBUFFERED=1`, `Restart=on-failure`, `RestartSec=5` |

### Common commands (reversible)

```sh
# Current state of both units
systemctl status desk-presence-gadget desk-presence --no-pager

# List any failed systemd units on the Pi
systemctl --failed

# Inspect the exact installed unit files (including substituted user/home paths)
systemctl cat desk-presence-gadget desk-presence

# Restart the main program after editing ~/desk-presence/config.toml
sudo systemctl restart desk-presence

# Live logs for the current boot
journalctl -u desk-presence -f -b

# USB gadget logs for the current boot
journalctl -u desk-presence-gadget -b --no-pager

# Logs from the previous boot (useful after a crash or power cut)
journalctl -b -1 -n 100 --no-pager

# Boot timing breakdown and unit syntax verification
systemd-analyze blame | head -n 20
systemd-analyze verify /etc/systemd/system/desk-presence.service /etc/systemd/system/desk-presence-gadget.service
```

- `desk-check` and `desk-face` stop `desk-presence` while using the camera and restart it automatically on exit (including `Ctrl+C`). Stop it manually only around `oled-test`, `gesture-test`, `hands-test`, or `camera-test`.
- For Camera Buddy's own lock/unlock event summary (from `~/desk-presence/events.jsonl`):
  ```sh
  cd /opt/desk-presence && python3 -m desk_presence --config ~/desk-presence/config.toml log
  ```

## 2. SD-card longevity and power-cut safety

The single best hardware protection against card corruption is a **USB-C power and data splitter** powered from its own 5 V / 3 A supply, so shutting down the PC does not cut power to the Pi mid-write.

### Journald: capped persistent vs. volatile

`pi/setup/install.sh` copies `pi/setup/journald-desk-presence.conf` to `/etc/systemd/journald.conf.d/desk-presence.conf`:

```ini
[Journal]
Storage=persistent
SystemMaxUse=50M
```

- **Default (capped persistent, recommended during setup/testing):** keeps `journalctl -b -1` across restarts while capping disk usage at 50 MB.
- **Volatile (optional after V1 is stable, reversible):** keeps logs in RAM only so journald makes zero SD writes, at the cost of losing previous-boot logs after a power cut. Because `update.sh` / `install.sh` overwrites `desk-presence.conf`, use a higher-precedence drop-in instead:
  ```sh
  sudo tee /etc/systemd/journald.conf.d/99-volatile.conf >/dev/null <<'EOF'
  [Journal]
  Storage=volatile
  RuntimeMaxUse=20M
  EOF
  sudo systemctl restart systemd-journald
  ```
  Revert by deleting `99-volatile.conf` and restarting `systemd-journald`.

Camera Buddy's own event log (`~/desk-presence/events.jsonl`) is rotated automatically in `pi/desk_presence/events.py` (`MAX_BYTES = 2_000_000`, `BACKUP_COUNT = 2`), bounding it to roughly 6 MB across `events.jsonl`, `.1`, and `.2`.

### Check disk usage and write activity

```sh
# Free space on root and boot partitions
df -h

# Space used by logs, user data, and installed program
sudo du -sh /var/log/journal ~/desk-presence /opt/desk-presence 2>/dev/null

# Mount types and options
findmnt -t ext4,vfat,tmpfs

# Cumulative SD-card sector writes since boot (col 7 = sectors written)
awk '$3 == "mmcblk0" {print $3, "sectors_written=" $7}' /proc/diskstats
```

### Mount `/tmp` on `tmpfs` (if not already)

Check first:

```sh
findmnt /tmp
```

If `/tmp` is already `tmpfs`, nothing is needed. If it lives on the SD card (`ext4`), add a `tmpfs` entry to `/etc/fstab` (reversible — remove the line to undo). `tmpfs` only uses RAM for what is actually stored; `size=512M` gives `get-hands.sh` (`pip` wheel unpacking for MediaPipe, OpenCV, and matplotlib) headroom during updates on an 8 GB Pi 4B:

```sh
echo 'tmpfs /tmp tmpfs defaults,nosuid,nodev,size=512M 0 0' | sudo tee -a /etc/fstab
sudo systemctl daemon-reload && sudo mount -a
findmnt /tmp
```

### Optional read-only root filesystem (`overlayfs`)

> **Warning — high impact. Enable only *after* V1 setup, `desk-check`, `desk-face` enrollment, practice week, and all updates are completely finished.**

Raspberry Pi OS provides a read-only rootFS overlay via `sudo raspi-config` → **Performance Options → Overlay File System** (reboot required to activate or deactivate).

With `overlayfs` enabled, writes to the root filesystem go to RAM and **disappear on reboot**, including:

- `~/desk-presence/events.jsonl` (and rotated `.1` / `.2` logs)
- `~/desk-presence/checks/` (`desk-check` reports)
- `~/desk-presence/face.npz` changes (`desk-face`, `desk-face add`, `desk-face forget`)
- `~/desk-presence/config.toml` edits
- `/var/log/journal` persistent logs
- Code/package updates (`apt`, `update.sh`, `/opt/desk-presence`, and `/opt/desk-presence/{branch,version}`)

The Windows PIN stays in Pi RAM only, so PIN handling is unchanged.

To update software, change `config.toml`, or re-enroll your face while using `overlayfs`, either:

1. Disable `overlayfs` in `sudo raspi-config`, reboot, make changes, then re-enable it and reboot; **or**
2. Place `~/desk-presence` on a separate writable partition (outside the overlay) and point `event_log` and `[unlock] face_file` in `config.toml` there.

`overlayfs` protects the Linux root partition, not edits made to the FAT boot partition (`/boot/firmware`). Still shut down cleanly after changing boot files.

### Safe shutdown

Before unplugging the Pi or pulling the microSD card:

```sh
sudo shutdown now
```

Wait until the green ACT LED stops blinking before removing power.

## 3. Hardening the Pi as an offline appliance

Do this **only after** updates, `get-models.sh`, `get-hands.sh`, `desk-check`, and `desk-face` are complete. Camera Buddy makes no runtime network calls; once verified, the Pi does not need Wi-Fi or Bluetooth.

Edit boot overlays in `/boot/firmware/config.txt` (on older images, `/boot/config.txt`). **Keep these untouched:**

- `dtoverlay=dwc2,dr_mode=peripheral` (USB keyboard and helper serial link)
- `dtparam=i2c_arm=on` (SSD1306 OLED on GPIO 2/3)
- `camera_auto_detect` (Sony IMX500 AI Camera)

### Disable Wi-Fi and Bluetooth

> **Warning — lockout risk.** Disabling Wi-Fi immediately cuts off SSH over Wi-Fi (after reboot for `config.txt`, or immediately for `rfkill`). Make sure you have either wired Ethernet or physical access to edit the microSD card on another computer before proceeding.

**Quick reversible test (soft-block):**

```sh
sudo rfkill block all
rfkill list
# To undo (over Ethernet or local console):
sudo rfkill unblock all
```

`systemd-rfkill` may preserve soft-block state across reboots, so unblock explicitly before rebooting if you only meant to test.

**Permanent low-power disable (recommended for final offline V1):**

Append under `[all]` in `/boot/firmware/config.txt` (reversible by removing the lines and rebooting):

```ini
[all]
dtoverlay=disable-wifi
dtoverlay=disable-bt
```

Reboot (`sudo reboot`) to apply.

### Optional power and heat savings (audio, HDMI, LEDs)

All of these are optional and reversible via `/boot/firmware/config.txt` or `/boot/firmware/cmdline.txt`:

- **Audio off** (safe on Camera Buddy): add `dtparam=audio=off` under `[all]` in `/boot/firmware/config.txt` (and comment out `dtparam=audio=on` if present).
- **HDMI off (Bookworm/Trixie KMS):** leaving no monitor plugged in already avoids initializing a display on KMS. To explicitly disable both connectors, do **not** remove `dtoverlay=vc4-kms-v3d` (MediaPipe loads `libegl1` / `libgles2`); instead append `video=HDMI-A-1:d video=HDMI-A-2:d` (lowercase `d`) to the **single line** in `/boot/firmware/cmdline.txt` (do not insert a newline). Only do this if you will not attach an HDMI monitor for recovery, and re-run `hands-test` and `desk-check` afterward.
- **Status LEDs off:** add under `[all]` in `/boot/firmware/config.txt`:
  ```ini
  dtparam=act_led_trigger=none
  dtparam=act_led_activelow=off
  dtparam=pwr_led_trigger=none
  dtparam=pwr_led_activelow=off
  ```
  Verify after reboot — on some Pi 4B kernel revisions the red PWR LED needs `dtparam=pwr_led_trigger=default-on` with `dtparam=pwr_led_activelow=off` to stay off.
  > **Trade-off:** turning off the red PWR LED hides under-voltage blinking, and turning off the green ACT LED hides SD-card error blink patterns and safe-shutdown completion. Leave them on unless light bleed inside the enclosure bothers you.

### Verify zero unexpected listening ports

```sh
ss -tulnp
```

- `desk_presence` and `hand_worker.py` should **never** appear in `ss -tulnp`.
- On a standard Pi OS setup you may still see `sshd` (TCP 22, for SSH over Ethernet/Wi-Fi) and `avahi-daemon` (UDP 5353, for `deskcam.local` mDNS).
- Only if you want maximum lockdown and have local/SD recovery ready, you can disable them with `sudo systemctl disable --now avahi-daemon` and `sudo systemctl disable --now ssh` (**warning:** disabling `ssh` removes remote Ethernet login too).

## 4. Live Linux health monitoring

```sh
# Power / thermal throttle bitmask (0x0 = healthy)
vcgencmd get_throttled

# CPU temperature (both forms should match)
vcgencmd measure_temp
awk '{printf "%.1f C\n", $1/1000}' /sys/class/thermal/thermal_zone0/temp

# Memory, load averages, and uptime
free -h
uptime

# USB-C gadget connection state (expect: configured)
cat /sys/class/udc/*/state

# Expected hardware device nodes and permissions
# hidg0: plugdev 0660, ttyGS0: dialout 0660 (from 99-desk-presence.rules), i2c-1: i2c group
ls -l /dev/hidg0 /dev/ttyGS0 /dev/i2c-1

# Confirm the SSD1306 OLED responds on I2C bus 1 (expect 3c, or 3d on some modules)
i2cdetect -y 1

# Inspect desk_presence and its hand_worker.py subprocess (CPU, RAM, nice value)
ps -eo pid,ppid,ni,pcpu,pmem,comm,args | grep -E 'desk_presence|hand_worker'

# Live per-process CPU view (press 1 in top to see all 4 cores)
pids="$(pgrep -d, -f 'desk_presence|hand_worker')" && top -p "$pids"
```

### Decoding `vcgencmd get_throttled`

Combine all set bits (hex). For example, `throttled=0x50005` means under-voltage (`0x1` + `0x10000`) and throttling (`0x4` + `0x40000`) happened both earlier and right now.

| Bit | Hex | Meaning |
| --- | --- | --- |
| 0 | `0x1` | Under-voltage detected **now** |
| 1 | `0x2` | ARM frequency capped **now** |
| 2 | `0x4` | Currently throttled **now** |
| 3 | `0x8` | Soft temperature limit active **now** |
| 16 | `0x10000` | Under-voltage occurred **since boot** |
| 17 | `0x20000` | ARM frequency capping occurred **since boot** |
| 18 | `0x40000` | Throttling occurred **since boot** |
| 19 | `0x80000` | Soft temperature limit occurred **since boot** |

`desk-check` reads this command automatically and warns/fails on bits `0x1`, `0x10000`, `0x4`, `0x8`, `0x40000`, and `0x80000`.

### Built-in CLI health check *(added by the runtime PR)*

> **Note:** Not yet on `origin/main` (`4090aa1`). Once the companion runtime PR (`pi-linux-runtime-and-health`) is merged and updated onto the Pi, you can run a single read-only snapshot (no camera photos, no `face.npz` reads, no network calls):

```sh
cd /opt/desk-presence && python3 -m desk_presence --config ~/desk-presence/config.toml health
cd /opt/desk-presence && python3 -m desk_presence --config ~/desk-presence/config.toml health --json
```

## 5. CPU headroom and thermals on Pi 4B

The IMX500 camera chip runs body pose inference off-CPU, while the Pi 4B CPU runs `desk_presence`, the OLED display loop, and (when enabled) MediaPipe hand tracking in `hand_worker.py` (`/opt/desk-presence/hands-venv/bin/python`, fed over in-memory stdin/stdout pipes).

- **Thermal headroom:** the Pi 4B begins throttling around 80 °C (hard cap near 85 °C). Aim for sustained temperatures comfortably below 70–75 °C and `vcgencmd get_throttled` reporting `0x0`.
- **Enclosure cooling:** fit a low-profile passive heatsink on the BCM2711 SoC (clear of the camera ribbon and GPIO 2/3 OLED leads), keep vent slots open so warm air rises out of the 3D-printed body, and keep the robot out of direct sunlight or monitor exhaust.
- **Tune `[gestures] hand_fps` first:** default in `pi/config.example.toml` is `10.0` (must be `> 0`). If `hand_worker.py` drives CPU or temperatures high inside the enclosure, lower it in `~/desk-presence/config.toml` and restart:
  ```toml
  [gestures]
  hand_fps = 5.0
  ```
  ```sh
  sudo systemctl restart desk-presence
  ```
- **Fallback without MediaPipe:** if you want minimal CPU usage, set `hand_tracking = false` under `[gestures]` and restart. Arm gestures and `motion_wave` still run using the IMX500 body points.

## 6. Backup and restore

Only two user files matter across SD-card rebuilds:

| File | Contents | Privacy / permissions |
| --- | --- | --- |
| `~/desk-presence/config.toml` | All Camera Buddy settings | Non-secret settings |
| `~/desk-presence/face.npz` | Numeric SFace faceprints (128-float vectors + face widths). **No photos are ever stored.** | Treat as sensitive biometric data; keep mode `0600` (`save_faceprint()` enforces `0600` automatically). |

**No Windows PIN is ever stored on disk** — it lives in Pi RAM only and clears on reboot or unplug. You do **not** need to back up `/opt/desk-presence` or `/opt/desk-presence/models`; `install.sh`, `get-models.sh`, and `get-hands.sh` recreate them from GitHub.

### Back up (from your PC over SSH, while online)

Store the backup privately (never commit `face.npz` or `config.toml` to a public repository):

```sh
mkdir -p ./cb-backup
scp yourname@deskcam.local:~/desk-presence/config.toml yourname@deskcam.local:~/desk-presence/face.npz ./cb-backup/
```

(Omit `face.npz` if you have not enrolled your face yet.)

### Restore on a freshly flashed SD card

After fresh-card setup finishes per [v1-release.md](v1-release.md) §2:

1. Stop the service on the Pi so files are not read mid-copy:
   ```sh
   sudo systemctl stop desk-presence
   ```
2. Copy the backed-up files from your PC to the Pi:
   ```sh
   scp ./cb-backup/config.toml ./cb-backup/face.npz yourname@deskcam.local:~/desk-presence/
   ```
3. On the Pi, confirm ownership and `0600` permissions on `face.npz`, then start the service:
   ```sh
   chown "$USER":"$USER" ~/desk-presence/config.toml ~/desk-presence/face.npz
   chmod 600 ~/desk-presence/face.npz
   sudo systemctl start desk-presence
   ```
   (Skip `face.npz` lines if you did not restore it; run `desk-face` instead.)
4. Verify with `desk-check` (and `desk-face test` if `face.npz` was restored). Keep `practice_mode = true` until verified.

## 7. Rollback and recovery checklist

- **Locked out after `dtoverlay=disable-wifi`:**
  1. Shut down cleanly (or power off), insert the microSD card into another computer.
  2. If Windows asks to format the card, click **Cancel** (see [pi-not-showing-up.md](pi-not-showing-up.md) §6).
  3. Open `config.txt` on the **bootfs** partition (`/boot/firmware/config.txt` on the Pi).
  4. Remove or comment out `dtoverlay=disable-wifi` (and `dtoverlay=disable-bt` if desired). Do **not** remove `dtoverlay=dwc2,dr_mode=peripheral` or `dtparam=i2c_arm=on`.
  5. Safely eject, reinsert the card, boot, and reconnect over SSH.
- **Locked out by `rfkill` soft-block (via Ethernet or local console):** `sudo rfkill unblock all`.
- **Changes vanish on reboot:** disable `overlayfs` in `sudo raspi-config` → **Performance Options → Overlay File System**, then reboot before updating or editing files.
- **First-boot install failed or never finished:**
  - On the Pi: `tail -n 60 /boot/firmware/desk-presence-setup.log` and check `[ -f /var/lib/desk-presence/firstboot-done ] && echo done`.
  - On another computer: open `desk-presence-setup.log` on **bootfs**. A healthy first boot ends with `All done.`
- **Verify installed branch and commit stamp** (written by `pi/setup/update.sh`; absent until `update.sh` runs at least once):
  ```sh
  cat /opt/desk-presence/branch /opt/desk-presence/version
  ```
- **Check services and previous boot after a crash:**
  ```sh
  systemctl status desk-presence-gadget desk-presence --no-pager
  journalctl -b -1 -n 100 --no-pager
  ```
- **Roll back code (requires network and `overlayfs` disabled):**
  ```sh
  sudo /opt/desk-presence/setup/update.sh main && sudo systemctl restart desk-presence
  ```
- **Immediate stop / return to practice mode:** press `Ctrl+Alt+P` on the PC, unplug the USB data line, or set `practice_mode = true` and `[unlock] mode = "practice"` in `~/desk-presence/config.toml` and restart `desk-presence` (see [v1-release.md](v1-release.md) §6).
