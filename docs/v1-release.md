# V1 release runbook

Step-by-step checklist for cutting Camera Buddy `v1.0` safely: fresh-card install, real-Pi and PC checks, staged go-live, rollback, and tagging.

Defaults in `pi/config.example.toml` keep Camera Buddy safe out of the box: `practice_mode = true`, `camera_rotate = 180`, `[display] rotate = 180`, `style = "eyes"`, `[unlock] mode = "practice"`, `[gestures] enabled = true`, and `motion_wave = true`.

## 1. Pre-flight gates (before cutting V1)

- [ ] **Hardware ready:** USB-C power and data splitter wired (5V/3A supply into power, data line into PC). Do not rely on a power-only cable.
- [ ] **Open pull requests resolved:** every pull request meant for V1 is merged into `main`, and its checks pass.
- [ ] **Local tests clean:**
  ```sh
  python -m pytest -q pi/tests pc-helper/tests
  ```
- [ ] **No unexpected changes in `~/desk-presence/config.toml`** before beginning verification.

## 2. Fresh-card install test

Test a clean microSD card from scratch so `firstboot.sh` and `install.sh` are proven on real hardware before tagging `v1.0`.

1. Flash **Raspberry Pi OS Lite (64-bit)** (Bookworm or Trixie) with Raspberry Pi Imager.
   - Hostname: `deskcam`
   - Set username/password, Wi-Fi credentials, and enable SSH.
2. Copy the repository's `pi/` folder onto the card's boot partition as `desk-presence/`.
3. Open `user-data` on the boot partition and add (or append under an existing `runcmd:` list, replacing `yourname`):
   ```yaml
   runcmd:
   - [bash, /boot/firmware/desk-presence/setup/firstboot.sh, yourname]
   ```
4. Boot the Pi and wait for first-boot setup to finish and reboot automatically (typically 15–30 minutes; progress is written to `desk-presence-setup.log` on the boot partition).
5. Connect over SSH (`ssh yourname@deskcam.local`) and confirm:
   - `/var/lib/desk-presence/firstboot-done` exists and `desk-presence-setup.log` ends with `All done.`
   - Both services are enabled and running:
     ```sh
     systemctl is-enabled desk-presence-gadget desk-presence
     systemctl is-active desk-presence-gadget desk-presence
     ```
   - `/opt/desk-presence/branch` and `/opt/desk-presence/version` exist (stamped by `update.sh` once run).
   - If the Pi was built on a minimal image before PR #17 merged, rerun `sudo /opt/desk-presence/setup/install.sh` after merging so `python3-venv`, `libegl1`, and `libgles2` are installed for hand tracking.
   - Windows detects a USB keyboard and a `USB Serial Device` (if not, follow [pi-not-showing-up.md](pi-not-showing-up.md)).

## 3. Real-Pi verification (practice mode, presses nothing)

Run the guided checks first (`desk-check` and `desk-face` stop `desk-presence`, update from GitHub when online (in practice mode only), and restart the service automatically on exit):

1. **Power, keyboard mode, camera, and orientation:**
   ```sh
   desk-check
   ```
   Confirm `OK` for power, keyboard mode, sitting, standing, walking away, and coming back. Results save under `~/desk-presence/checks/`.
2. **OLED display (wiring, borders, orientation):**
   ```sh
   sudo systemctl stop desk-presence
   cd /opt/desk-presence && python3 -m desk_presence --config ~/desk-presence/config.toml oled-test
   sudo systemctl start desk-presence
   ```
   Confirm eyes/text read right-side up (`[display] rotate = 180`; set `0` if inverted, `eyes_mirror = true` if eyes look away).
3. **Arm gestures & `motion_wave`:**
   ```sh
   sudo systemctl stop desk-presence
   cd /opt/desk-presence && python3 -m desk_presence --config ~/desk-presence/config.toml gesture-test
   sudo systemctl start desk-presence
   ```
   Check waving (`HELLO` + `curious` eye hint), both hands up (pause/resume), hand at ear (Play/Pause), and one arm straight up (would lock).
4. **Hand tracking:**
   ```sh
   sudo /opt/desk-presence/setup/get-hands.sh
   sudo systemctl stop desk-presence
   cd /opt/desk-presence && python3 -m desk_presence --config ~/desk-presence/config.toml hands-test
   sudo systemctl start desk-presence
   ```
   Confirm hands and signs are detected without stalling the main camera loop (press `Ctrl+C`, then confirm `desk-presence` restarted).
5. **Face enrollment & spoof check:**
   ```sh
   desk-face
   desk-face photo-test
   ```
   - Confirm `desk-face` recognizes you reliably. Run `desk-face add` in evening/different lighting if needed.
   - Confirm `desk-face photo-test` rejects a printed photo or phone screen. If it accepts a photo, raise `real_face_threshold` under `[unlock]` (for example `1.0`) and retest.
6. **Optional raw pose check:** `camera-test` (stop/start `desk-presence` around it).

## 4. PC helper verification

In the `pc-helper` folder on Windows:

1. Copy the latest `pc-helper/` files from `main` and double-click `start-helper.cmd`.
   - Confirm it ends with `"All set: it hears the Pi"`.
2. Verify robot chirps:
   ```cmd
   py desk_helper.py --sounds
   ```
3. Verify live events in `helper.log`:
   - `Ctrl+Alt+P` pauses and resumes (`PAUSED` / `RESUMED`).
   - Waving sends `GESTURE WAVE`; hand-at-ear sends `MEDIA PLAY_PAUSE`.
   - Screen dims before `would_lock` and undims on key/mouse input or wave.
4. Review the practice-week scorecard (requires at least 20 locks, aiming for under 5% wrong locks and under 5% missed breaks):
   ```cmd
   py desk_helper.py --scorecard
   ```
   Use `py desk_helper.py --scorecard 14` for a two-week window, and inspect Pi logs with:
   ```sh
   cd /opt/desk-presence && python3 -m desk_presence --config ~/desk-presence/config.toml log
   ```
   If it locks too eagerly, raise `away_seconds` under `[presence]`.

## 5. Going live (staged flip)

Flip locking first, then face unlock once live locking has proved reliable.

### Stage A — Enable real locking
1. In `~/desk-presence/config.toml`, set:
   ```toml
   practice_mode = false
   ```
   Keep `[unlock] mode = "practice"`.
2. Restart the service:
   ```sh
   sudo systemctl restart desk-presence
   ```
3. Verify:
   - Typing keeps the PC unlocked (`LOCK_HELD TYPING`).
   - Walking away dims at `dim_seconds` (3 s) and locks at `away_seconds` (5 s).
   - The Pi's log says `locked` and then `lock_confirmed` for each lock, and never `lock_failed`. If you see `lock_unconfirmed`, the PC helper isn't running.
   - With the head's motors on: stand up and walk about the room out of the chair's view. The head holds still and the PC locks.
   - `Ctrl+Alt+P` pauses for an hour.
   - Arm-up lock gesture locks immediately and does **not** allow face unlock afterward.

### Stage B — Enable real face unlock

Only after a full week of real locking without a wrong or missed lock that bothers you.

1. Close the ways into the Pi, and end with Wi-Fi off:
   ```sh
   desk-secure
   ```
   Buddy doesn't ask for your PIN or unlock the PC while the Pi is on any network. In your repository settings on GitHub, also protect the `main` branch, because `update.sh` runs that branch as administrator on the Pi.
2. Run `desk-face photo-test` with a photo on paper and one on a phone. Both must be refused.
3. In `~/desk-presence/config.toml`, confirm `practice_mode = false` and set:
   ```toml
   [unlock]
   mode = "on"
   ```
4. Restart the service:
   ```sh
   sudo systemctl restart desk-presence
   ```
5. Enter your Windows PIN in the PC helper popup (`NEED_PIN` → `PIN_OK`). The PIN stays in Pi RAM only and is cleared on reboot or unplug.
6. Verify:
   - After a Pi-initiated walk-away lock, sitting back down unlocks Windows once.
   - A manual lock or UAC prompt does **not** trigger face unlock.
   - Holding a photo triggers `FACE_REFUSED` (3 times disables auto-unlock until you unlock manually).
7. Keep the Pi offline. To update it later: `desk-secure wifi-on` (over a network cable), `sudo /opt/desk-presence/setup/update.sh`, then `desk-secure wifi-off`. Buddy asks for your PIN again afterwards.

## 6. Rollback steps

- **Instant pause:** Press `Ctrl+Alt+P` on the PC, or unplug the USB data line from the PC.
- **Return to practice mode (no key presses):**
  Edit `~/desk-presence/config.toml` and set:
  ```toml
  practice_mode = true

  [unlock]
  mode = "practice"
  ```
  Then run:
  ```sh
  sudo systemctl restart desk-presence
  ```
- **Disable face unlock completely and remove face data:**
  Set `[unlock] mode = "off"`, restart `desk-presence`, and run `desk-face forget` (deletes `~/desk-presence/face.npz`).
- **Roll back Pi code:** Run `sudo /opt/desk-presence/setup/update.sh main` (or deploy a previous commit/branch from a checkout by running `sudo ./setup/install.sh` from its `pi/` folder), then `sudo systemctl restart desk-presence`.
- **Stop and remove PC helper from Startup:**
  ```cmd
  py desk_helper.py --uninstall
  ```

## 7. Tagging `v1.0`

Only the repository owner tags/releases once sections 1–5 pass on real hardware:

```sh
git checkout main
git pull origin main
git tag -a v1.0 -m "Camera Buddy v1.0"
git push origin v1.0
```

Then update `STATUS.md` to record the `v1.0` release date and note any remaining follow-ups for V1.1.
