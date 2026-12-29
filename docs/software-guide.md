# Camera Buddy software guide

This is the full guide to the software that runs on Buddy's Pi and the PC helper: setting it up, every feature and setting, and how to go from practice to real locking. For an overview of the whole project, start at the [main page](../README.md).

It locks your Windows PC when you walk away from your desk, and unlocks it when it recognizes your face as you sit back down, using a Raspberry Pi 4B and the Raspberry Pi AI Camera.

The camera runs a body pose model on its own chip (it finds your head and shoulders about 30 times a second), so the Pi only receives the results and no pictures are ever stored. The Pi plugs into the PC's USB port and acts as an ordinary keyboard: when you leave, it presses **Windows + L**. Locking keeps every program running; nothing closes.

Face unlock is newer, and starts in practice too: see [Face unlock](#face-unlock).

## What's in here

| Folder | What it is |
|---|---|
| `pi/desk_presence/` | The program that runs on the Pi (modular V2 architecture: pose pipeline, worker framework, OLED eyes and 12 modular screens, quiet hours, posture coaching, face unlock, habits, and V3 body control) |
| `pi/setup/` | Install script, USB keyboard setup, optional model downloaders (`get-face-models.sh`, `get-hands.sh`, `get-objects.sh`), optional `desk-presence-ble.conf`, and `desk-check`, `desk-face`, `desk-ready`, `desk-secure`, `desk-body` |
| `pi/config.example.toml` | All the settings, with explanations |
| `pc-helper/desk_helper.py` + `pc-helper/buddy_helper/` | A small modular program for the PC (pause hotkey, lock status, PC vitals, warnings, the PIN box for face unlock, sound synthesizer, habits and scorecard). Optional for locking, needed for unlocking |

## Safeguards against locking by mistake

- **You have to actually leave.** Standing up, stretching, leaning back or turning around never locks. Your body has to leave the camera's view and stay gone for 5 seconds (`away_seconds`).
- **No flicker locks.** A body has to be seen for half a second before it counts as back, and a single missed frame doesn't count as gone.
- **It has to have seen you first.** It only locks after it has seen you sitting there, so switching the Pi on in an empty room does nothing.
- **Never while you're typing.** With the PC helper running, the Pi knows how long ago the keyboard or mouse was used. If that was in the last 10 seconds (`typing_grace_seconds`), it doesn't lock, even if the camera lost you because you leaned in or slouched. The Pi ignores the keys it typed itself.
- **Dim, then lock.** 3 seconds after you leave (`dim_seconds`), the helper dims the screen as a warning. Any key press or mouse move, or the camera seeing you again, undims it. The lock follows 2 seconds later. Clicks pass straight through the dimming, and it lifts by itself after 30 seconds.
- **One lock per absence**, at least 15 seconds apart (`min_seconds_between_locks`), and nothing at all if the PC helper says the PC is already locked.
- **It checks that the PC really locked.** After pressing Windows+L, the Pi waits for the helper to say the PC is locked. If it isn't within 3 seconds, it presses again and the helper also asks Windows to lock itself. After three tries it sounds an alarm on the PC and writes `lock_failed` in the log, and it keeps trying every 30 seconds until you're back. This needs the PC helper from the same version or newer.
- **Too dark to judge means do nothing.** It won't lock you out while you're sitting in the dark.
- **A second person only causes a warning** (a beep on the PC) by default. You can change it to lock, or turn it off.
- **Pause switch:** **Ctrl + Alt + P** on the PC (with the helper running), or an optional button wired to the Pi, pauses everything for an hour. Press it again to resume. Unplugging the Pi also stops it instantly.
- **Practice mode is on by default.** It writes down what it *would* have done without pressing any keys. Run it like this for a week, read the log, tune the timings, then switch it off.

And if it does lock by mistake: it's just Windows + L. Type your PIN as usual.

## What you need

- Raspberry Pi 4B and the Raspberry Pi AI Camera
- A **USB-C power and data splitter** (best), so the Pi's own 5V/3A supply powers it and only the data line goes to the PC. Some PCs can power the Pi through a good USB-C cable instead, and `desk-check` tells you whether the power is steady. But if your mouse and keyboard stop working when you plug the Pi in, unplug it at once: that port or cable can't give it enough power. Powered by the PC, the Pi also switches off suddenly whenever the PC does, which now and then can damage what's on its SD card.
- A Windows PC. On the PC, set sleep to "Never" when plugged in (Settings, System, Power), because sleep pauses your programs and locking doesn't.

## Setting up the Pi

**Camera the right way up?** Camera Buddy's ribbon cable only fits with the camera upside down, so the software turns the picture over by default (`camera_rotate = 180`). If your camera is mounted the right way up, set `camera_rotate = 0` in `~/desk-presence/config.toml`. If it's wrong, `desk-check` won't see you sitting and says so.

1. Install Raspberry Pi OS (Bookworm or newer) and connect the AI Camera.
2. Copy this repository onto the Pi, then from the `pi` folder run:

   ```
   sudo ./setup/install.sh
   sudo reboot
   ```

   This installs the camera software, turns on keyboard mode for the USB-C port, puts your settings in `~/desk-presence/config.toml` and starts the program at every boot.
3. Plug the splitter's power side into the Pi's own supply and its data side into the PC (or plug the Pi straight into the PC, see "What you need"). Windows should find a new keyboard and a new "USB Serial Device".
4. Check everything with one command (it presses nothing):

   ```
   desk-check
   ```

   It tells you on screen when to sit, stand up, walk away and come back, and beeps when it's time for the next step. Then it gives OK or PROBLEM for the power, for how the camera saw each of those, and for keyboard mode, with what to change. The results are saved in `~/desk-presence/checks/`. The first start of the camera uploads the model to it, which can take a minute.

   While you're in practice mode and the Pi is online, `desk-check` first installs the newest version of this program from GitHub, so after a fix you just run it again. To update without checking, run `sudo /opt/desk-presence/setup/update.sh`. Once real locking is on (`practice_mode = false`), that command is the only way it updates: whatever it downloads runs as administrator on the Pi that locks your PC, so it shouldn't happen by itself.

   To watch the camera's raw results instead, once a second: `sudo systemctl stop desk-presence`, then `cd /opt/desk-presence && python3 -m desk_presence camera-test`. Start the program again afterwards with `sudo systemctl start desk-presence`.

### No screen or keyboard on the Pi?

The Pi can do steps 1 and 2 by itself from the SD card:

1. Write **Raspberry Pi OS Lite (64-bit)** to the card with Raspberry Pi Imager. In its settings, set the name to `deskcam`, pick a username and password, enter your Wi-Fi, and turn on SSH (remote login).
2. Put the card back into your computer. Copy the `pi` folder onto the card's boot drive and rename the copy `desk-presence`.
3. Open `user-data` on the boot drive in a text editor and add these two lines at the end, with your username in place of `yourname`. If the file already has a `runcmd:` line, add only the second line at the end of its list, indented like the lines above it.

   ```
   runcmd:
   - [bash, /boot/firmware/desk-presence/setup/firstboot.sh, yourname]
   ```

4. Put the card in the Pi and switch it on. It waits for the Wi-Fi, updates itself, installs everything and restarts, which can take half an hour. It writes its progress to `desk-presence-setup.log` on the boot drive.
5. From the PC, log in with `ssh yourname@deskcam.local` and carry on from step 3.

## Optional OLED beneath the camera

See the [wiring diagram and pin-by-pin guide](wiring.md) and the
[application flowchart and integration guide](system-flow.md).

Camera-Buddy supports a **0.96-inch, 128x64 SSD1306 OLED with four I2C pins**.
Mount it just beneath the camera, facing you, without covering the lens or putting
strain on the camera ribbon. Keep the back of the display insulated from exposed
contacts. It shows animated eyes, or a text status screen; it does not show or store
camera pictures, faceprints, or your Windows PIN.

### The eyes

![Buddy's eyes: looking at you, worried during the lock countdown, curious while you type, asleep while the PC is locked, happy when it recognizes you, surprised by someone behind you](oled-eyes.png)

By default (`style = "eyes"` under `[display]`) the screen shows a pair of eyes. They look
at you while you sit, lean in closer as you sit nearer (`person_area`), look up at you when you stand, glance about when nobody's there, turn
worried toward the door during the lock countdown, and sleep while the PC is locked. Moods
are made from eyelids (top lids that drop and slant, cheeks that push up from below) and
blend into each other with a little springy overshoot. The eyes breathe, glance about,
blink (sometimes twice), turn toward something before reacting to it, and add a small
extra when it fits: a sweat drop during the countdown or an early posture warning, a heart when it knows you, Z's while
asleep, a "?" or "!". In V2, RoboEyes adds a `curious` tilt (used for `SIT UP TALL`, `TYPING: LOCK HELD`, early wave hints, and raised-hand tracking) and a confused horizontal eye `shake` (used on `FACE NO MATCH`, `FACE OFF BODY`, and urgent `SIT UP NOW!` posture nudges). Buddy is cheerier and more wakeful for a while after you come back or wave, and
drowsier late at night (by the Pi's clock). When you are away for 60 seconds, the OLED automatically dims to `0.45x` brightness (`AWAY_DIM_SECONDS = 60.0`) and restores as soon as you return. A caption under them says what's happening when it matters: the
countdown, a lock held because you're typing, someone behind you, a face-unlock result or a
problem (on a lit bar). Starting up, camera problems and `desk-check` still use the text
screen. A small mouth under the eyes smiles, frowns, gapes and chatters with the mood (`mouth = false` hides it). The eyes run at 30 pictures a second (`fps`); setup switches the I2C bus to 400 kHz for that, since the Pi's default 100 kHz caps this screen at about 10 (it takes effect after a restart). If the eyes look away from you rather than at you, set `eyes_mirror = true`. For
the text status screen all the time, set `style = "status"`.

### 12 modular OLED screens (`oled-showcase` & thumbs down)

![All 12 modular OLED screens](oled-screens-showcase.png)

Beyond the animated eyes, Buddy includes **12 decluttered 1-bit modular OLED screens** designed to be readable at arm's length on a 0.96-inch SSD1306 display:

1. **`clock`** — large centered `HH:MM` clock and a single `DESK X/50M` stretch progress bar.
2. **`pomodoro`** — `FOCUS` or `BREAK` pill, round counter (`R1`), large `MM:SS` countdown, and progress bar.
3. **`week`** — `WEEK` header, total hours, and a 7-day (`M`–`S`) bar chart.
4. **`posture`** — bold `UPRIGHT`, `SLOUCH!`, `LEANING`, or `CALIB.` banner and a spirit-level tilt bubble tube (`-20°` to `+20°`).
5. **`breathe`** — 12-second 4-4-4 expanding/contracting breathing ring (`INHALE`, `HOLD`, `EXHALE`), or a 20-second `LOOK AWAY` countdown opened automatically when a `20-20-20` eye-rest reminder fires.
6. **`environment`** — room brightness (`LIGHT`), a `DIM`/`GOOD`/`GLARE` band pill, large `LUX` readout, and brightness bar.
7. **`hud`** — large live hand sign or finger count plus Pi CPU temperature (°C) and `OK`/`THROT` status (in the live loop, `hud` shows live Pi CPU temperature and `OK`; run `python3 -m desk_presence health [--json]` to inspect live hardware throttle and under-voltage flags).
8. **`on_call`** — doorway-readable inverted `ON CALL` banner with `MIC LIVE` or `MUTED`.
9. **`pc_vitals`** — chunky `CPU` and `GPU` percentage bars when linked to the PC helper, or `NO PC LINK` / `USB-C WAIT` when disconnected. (`PcVitalsSampler` streams Windows CPU% and RAM% over USB every 5 seconds; RAM% is stored on the Pi rather than drawn on the OLED, and the GPU bar stays at `0%` until a Windows GPU sensor is wired.)
10. **`pet`** — habit-powered Buddy pet face (`HAPPY`, `FOCUSED`, or `SLEEPY`), level starting at `LV 1` (`1 + streak_days`), and `HP %` averaged from focus, posture, and breaks.
11. **`screensaver`** — burn-in-safe sparse drifting stars with a slowly wandering `HH:MM` clock.
12. **`recent`** (`RecentCard`) — `RECENT` pill, bold latest moment with `HH:MM` timestamp, and a quiet `PREV` line.

While Buddy is watching, holding **thumbs down** (`thumbs_down = true` under `[gestures]`, held for `0.6` seconds) cycles live through the modular screens on the OLED and automatically returns to the eyes after `12` seconds. When a `20-20-20` eye-rest reminder triggers, Buddy also opens the `breathe` screen in `LOOK AWAY` mode for 20 seconds.

Switch the Pi off before wiring. Check the module's specifications confirm **3.3 V
power support**. Connect by the labels printed on the module: different boards put
the pins in different orders.

| OLED label | Raspberry Pi physical header pin | Function |
| --- | --- | --- |
| VCC / VDD | 1 | 3.3 V |
| GND | 6 | Ground |
| SDA | 3 | GPIO 2, I2C data |
| SCL / SCK | 5 | GPIO 3, I2C clock |

These are **physical pin numbers**, not BCM GPIO numbers. Reserve BCM 2 and 3 for
I2C; wire an optional pause button to another GPIO. Do not connect a module with
5 V signal pull-ups directly to the Pi's GPIO. See the
[Luma.OLED wiring reference](https://luma-oled.readthedocs.io/en/stable/hardware.html).

The installer/update installs the OLED software, enables I2C, and grants the
service account access. Reboot if requested. The display connects automatically,
including with an older configuration file that has no `[display]` section.
If it is absent or unplugged, the camera and locking continue; the display worker
retries every 30 seconds.

The fixed screen uses a large, left-aligned detection label, a quiet mode/PC
header, one message strip, aligned diagnostic columns, and a face-feedback footer.
Warnings and pause states use an inverted strip so they stand out without flashing.
The screen shows:

- A large **SEATED**, **STANDING**, **NO PERSON**, or **TOO DARK** label.
- **PRACTICE** or **LIVE**, and the PC helper's lock status (`?` means unknown).
- People counted after duplicate detections are merged, estimated lux (`?` if
  unavailable), and how many of the main person's seven head/shoulder points are
  visible. The compact columns are **P** (people), **L** (lux), and **KP** (visible
  keypoints out of seven). These are diagnostic measurements, not a recognition
  certainty score.
- Pause time, low-light/second-person warnings, or the remaining absence countdown
  when the lock policy is armed. Practice countdowns say **TEST LOCK IN**.
- Face-unlock checks, match progress, and results. The five-segment indicator
  shows progress through the required matching checks, not identity confidence.
  **TEST** / **WOULD UNLOCK** means
  face practice, even if presence locking is live. The minimum match duration
  still applies after the segment indicator fills. **FACE NOT READY** means no
  face is enrolled, models are missing, or a face check failed. **UNLOCK PC
  MANUALLY** means unlock Windows yourself before automatic unlock can resume.

![OLED layout: detection, lock countdown, low light, pause, second-person warning and manual unlock](oled-layout.png)

Pause and current warnings take priority over brief action messages, which last
three seconds. **STARTING** appears during camera/model startup. **CAMERA WAIT**
replaces old detections after 15 seconds without processed frames; **CAM ERROR**
means camera processing failed. The display never changes the lock/unlock rules.

To change the screen, add this section at the end of
`~/desk-presence/config.toml` (or edit the existing section), then restart the
service with `sudo systemctl restart desk-presence`:

```toml
[display]
enabled = true
i2c_bus = 1
address = 0x3c # Set 0x3d if that is your module's address.
rotate = 180  # Camera Buddy's screen sits upside down; set 0 if yours reads upside down.
```

Set `enabled = false` to disable display access. This does not disable the Pi's
I2C interface. The driver is for SSD1306; visually similar SH1106 modules are not
interchangeable with this configuration.

### Checking the OLED

`desk-check` shows the current detection, what to do next, and the step countdown
on the OLED as well as printing its usual report. `camera-test` also shows current
detections. These diagnostics press no keys; face recognition is not run during
these camera checks.

To check wiring, text, all four screen edges, and the configured rotation without
opening the camera or accessing the USB keyboard:

```sh
sudo systemctl stop desk-presence
cd /opt/desk-presence
python3 -m desk_presence --config ~/desk-presence/config.toml oled-test
sudo systemctl start desk-presence
```

The test runs for ten seconds and clears the screen. To preview all 12 modular HUD screens animated on the OLED instead (also without opening the camera or USB keyboard):

```sh
sudo systemctl stop desk-presence
cd /opt/desk-presence
python3 -m desk_presence --config ~/desk-presence/config.toml oled-showcase --seconds 3.5 --loops 1
sudo systemctl start desk-presence
```

`oled-showcase` accepts `--seconds` (default `3.5` seconds per screen), `--loops` (default `1` pass), and `--screens` (optional comma-separated list such as `--screens clock,pomodoro,pet,recent`; when omitted, it cycles all 11 modular screens plus `recent`). Restart the service even if you interrupt either test. Stopping the service first prevents two programs writing to the display simultaneously.

To check Pi runtime health (CPU temperature, load average, memory, disk space, USB gadget/I2C devices, installed model readiness, and live hardware throttle/under-voltage flags) without touching the camera or network:

```sh
cd /opt/desk-presence
python3 -m desk_presence --config ~/desk-presence/config.toml health        # or: health --json
```

If the screen stays blank, check its pin labels and 3.3 V compatibility, reboot
after installation, and run `i2cdetect -y 1` with the service stopped. A typical
module appears at `3c`; use `address = 0x3d` if it appears at `3d`. Check that
`/dev/i2c-1` exists and `groups` includes `i2c`; log out and back in after adding
group membership for an interactive test. Installation already restarts the
service with its updated groups. Check `journalctl -u desk-presence -n 50` for
OLED connection errors. No address usually means wiring/power or I2C setup;
scrambled or shifted output can mean a different controller such as SH1106.
Mounting readability, orientation, and operation after unplugging the module
must be verified on the physical Pi/display.

## Gestures

Buddy reads whole-arm gestures from the same body points it uses for locking, and with hand tracking (below) your hands and fingers too. Each one has to be held a moment, only the person nearest the camera counts, and after a gesture nothing else happens for 3 seconds.

| Gesture | What happens |
| --- | --- |
| **Wave** | Buddy waves back on its screen, then shows the list of gestures. Nothing else. |
| **Both hands up**, above your head, for 1 second | Pause or resume, like Ctrl + Alt + P. |
| **One hand at your ear** for 1 second, as when you take a call (off unless you set `phone = true`, because resting your head on your hand sets it off) | The PC helper presses the Play/Pause media key, so music or a video stops. |
| **One arm straight up**, still, for 2 seconds | Locks the PC now. Face unlock won't undo a lock you asked for. In practice mode it only writes it down. |

### Hand signs (hand tracking)

The AI Camera's chip is busy with the body pose model, which has no fingers. The Pi's own processor is mostly idle, so it runs Google's MediaPipe gesture recognizer on a shrunk copy of the camera's picture (`hand_input_size = 320`, up to `hand_fps = 15.0` times a second) only while someone is in view. It finds your hands and the sign each makes, so the gestures above work even when the camera can't see your wrists, and adds six more:

| Hand sign | What happens |
| --- | --- |
| **Thumbs up** for 1 second | Buddy is pleased, then shows your day so far (see Desk habits). |
| **Thumbs down** (`thumbs_down = true` under `[gestures]`) for 0.6 seconds | Cycles live through the 12 modular OLED screens (auto-returns to eyes after 12 seconds). |
| **I love you** (`love`, active whenever `gestures.enabled` and `hand_tracking` are true; no separate config toggle) for 0.6 seconds | Shows today's habit summary card. |
| **Open palm**, held still, for 1.5 seconds (a "stop" sign) | Pause or resume. A palm that waves is a wave instead. |
| **Index finger pointing up**, still, for 2 seconds | Locks the PC now, like the raised arm. |
| **Peace sign** for 1 second | Play/Pause, like the hand at your ear. |

A sign only counts with your hand raised (not resting on the desk) and when the recognizer is fairly sure of it (`min_sign_score`, default `0.50`). MediaPipe runs as a separate program in its own Python folder, `/opt/desk-presence/hands-venv`, so Raspberry Pi OS's own packages stay untouched and a problem there can't stop Buddy: gestures fall back to the body points, and the event log says `hand_tracking_off` with the reason. Install and updates set it up (`sudo /opt/desk-presence/setup/get-hands.sh` does it by hand; about 200 MB, needs 64-bit Raspberry Pi OS; it brings its own Python 3.12, because the MediaPipe version that runs on a Pi 4 needs it). Pictures go to it through a pipe in memory and are never saved. To see what it sees, stop the service and run `python3 -m desk_presence hands-test` from `/opt/desk-presence` (`sudo systemctl stop desk-presence` first, then start it again).

To keep Pi 4 CPU usage low and dim-light recognition reliable, V2 adds:

- **Low-light enhancement (`enhance_low_light`)**: brightens dim frames in memory using a bounded linear stretch and gamma lookup table before MediaPipe runs (`trigger_luma = 85.0`).
- **Pure-geometry landmark fallback**: when MediaPipe's canned classifier misses in dim or angled light, `classify_landmarks_sign` and `count_fingers` classify unambiguous signs from the 21 hand landmarks (leaving 3- and 4-finger poses unmapped so `[air_macros]` work cleanly).
- **Pose-gated probing & ROI cropping**: `hand_pose_gate = true` runs at full `hand_fps = 15.0` when a raised wrist is seen (plus `hand_gate_grace_seconds = 2.0` after a hand disappears), and `hand_missing_wrist_mode = "probe"` checks slowly at `hand_idle_fps = 6.0` when wrists are hidden. Between frames with a visible hand, `hand_roi_enabled = true` crops around the last hand box and refreshes full-frame every `hand_roi_refresh_frames = 10` frames (or immediately on a miss), while `hand_smooth_window = 3` smooths signs and finger counts across frames.
- **Adaptive `motion_wave` and flicker tolerance**: scales the pixel-change threshold (`MIN_CHANGE = 8` to `CHANGE = 20` plus frame noise floor) to room brightness, and keeps last valid shoulder/head geometry for `1.5` seconds (`MEASURE_GRACE_SECONDS`) during dim-light pose flickers so an active sign hold or wave doesn't drop out.

**Frame yourself so your raised hands are in view.** Gestures need the camera to see your wrists above your shoulders; if you sit so close that your shoulders are at the bottom edge of the picture, tilt Buddy's head down a little or sit back. On the desk robot the camera looks up at you and often can't make out wrists at all, so a hand moving back and forth beside your head also counts as a wave (`motion_wave`): Buddy compares each picture with the one before, in memory only, in two patches either side of your head. Brief dropouts are forgiven: a wrist or shoulder the camera loses for under 0.5 seconds (`grace_seconds`) counts as still there, and a missing shoulder is estimated from your ears.

While you hold a pose, the screen shows a bar filling up, so you can see it's been understood. Buddy also perks up on the first swing of a wave, cancels a dimming/lock countdown if you wave, and shows urgent alerts, countdowns, and hold bars right over the gesture guide. Hands resting on or behind your head don't count. Switch any of them off under `[gestures]` in `~/desk-presence/config.toml`. The Pi's event log notes each gesture (`gesture`), and `helper.log` notes waves and Play/Pause. To tune framing and motion thresholds live (pressing no keys): `sudo systemctl stop desk-presence`, then `cd /opt/desk-presence && python3 -m desk_presence --config ~/desk-presence/config.toml gesture-test`.

### Rock, paper, scissors

Hold up a fist for a moment (a bar fills under "HOLD TO PLAY"). Buddy counts **ROCK... PAPER... SCISSORS... SHOOT!** while pumping its own fist on the screen. On SHOOT, throw a fist (rock), an open palm (paper) or a peace sign (scissors); Buddy picks its throw at random before it looks at yours. It shows both throws, who won and the score, then plays the next round, until one of you has 3 wins (`first_to`). It stops early if it sees no hand in two rounds, or if you leave. While a game is on, your throws never pause Buddy, play music or lock the PC. The PC helper chirps for each round (`GAME YOU_WIN`, `GAME BUDDY_WINS`, `GAME DRAW`), and the event log notes each round (`game`). Settings are under `[games]`.

### Winks and smiles (look straight at Buddy)

Sit and look straight at Buddy for half a second and it smiles back at you with soft, happy eyes. While you look at it:

| You | Buddy |
| --- | --- |
| **Wink** (one eye shut for a moment) | Winks back, and the PC helper chirps. |
| **Smile** for about half a second | Grins and hops with a beating heart. |
| **Thumbs up** | Says thanks with a heart (see Hand signs). |

The body pose model knows where your head is but not your eyelids or mouth, so Buddy crops a small picture of your head (at most 192 pixels a side) up to 10 times a second (`fps = 10.0`) and hands it to MediaPipe's face landmarker (`face_worker.py`, using `enhance_low_light` for dim frames), running in the same Python folder as hand tracking. Only a few numbers come back: how shut each eye is, how much you smile, how wide the jaw opens, and which way your head faces. Pictures go through a pipe in memory and are never saved. It only runs while you sit facing Buddy (both eyes and your nose in view), never while paused (and never for reactions while the PC is locked, though optional blink liveness can run during face unlock). A blink shuts both eyes and is quicker, and wink thresholds are tightened (`WINK_SHUT = 0.62`, `WINK_OPEN = 0.24`, `WINK_DIFF = 0.42`) to reject dim-light asymmetric blink noise; facing another screen or looking down at the keyboard doesn't count as looking at Buddy.

Install and updates download the face model (`sudo /opt/desk-presence/setup/get-hands.sh` does it by hand). Tune or switch reactions off under `[expressions]` in `~/desk-presence/config.toml`: `max_turn`, `min_nod` and `max_nod` set how straight on you must face it, `fps` trades reaction speed for processor time, and `wink`, `smile` and `look_back` switch single reactions off. The event log notes each one (`expression`), and `expressions_off` with the reason if the face reader can't run.

## Setting up the PC helper (optional, recommended)

Locking works without it. In V2, the helper lives in the modular `pc-helper/buddy_helper/` package (`audio`, `cli`, `helper`, `hooks`, `protocol`, `records`, `ui`, `win32`) behind the `desk_helper.py` facade. It adds the Ctrl + Alt + P pause switch, **Ctrl + Alt + F** / **Ctrl + Alt + Shift + F** focus hotkeys, Buddy's synthesized acoustic sounds (`py desk_helper.py --sounds` plays them all and says what each means; `--sound-style <marimba|chime|soft>` picks the sound style), tells the Pi when the PC is already locked, on a call (`CALL ON` / `CALL OFF`), and when you last typed (so it never locks while you type), streams Windows CPU% and RAM% every 5 seconds via `PcVitalsSampler` (`VITALS <cpu> <ram> - -`; GPU and temperature fields remain `-` until hardware sensors are wired), dims the screen before a lock, and keeps the log and scorecard that show whether each practice "would have locked" was right.

Useful PC helper commands (run from the `pc-helper` folder):

- `py desk_helper.py --status` — read-only summary of background helper state, sound style, audio cues, USB port, latest habits, and 7-day scorecard
- `py desk_helper.py --sound-style <marimba|chime|soft>` — select the acoustic sound style (`marimba` by default)
- `py desk_helper.py --focus [MIN]` / `--focus-stop` — start (`1`–`240` minutes, or the Pi's `work_minutes` when omitted) or stop a Pomodoro focus timer on the Pi (via the running helper, or directly with `--port COMx`)
- `py desk_helper.py --sounds` — play Buddy's sounds with explanations
- `py desk_helper.py --scorecard [DAYS]` / `--habits [DAYS]` (`--summary`) — show the practice scorecard or habit history
- `py desk_helper.py --install` / `--uninstall` — add to or remove from Windows Startup apps

1. If the PC has no Python yet, install it from python.org (Anaconda works too).
2. Copy the `pc-helper` folder somewhere on the PC.
3. Double-click `start-helper.cmd` in that folder. It finds Python, installs pyserial the first time, adds the helper to your Startup apps (so it runs without a window every time you log in) and starts it. It should end with "All set: it hears the Pi". After an update, double-click it again to restart the helper.

Its log is `helper.log` in the same folder: every message from the Pi, when the PC was locked and unlocked, how long before each lock you last used the keyboard or mouse, and each time you came back after more than 2 minutes away from them. Those last lines also say what the Pi's camera saw at the time (sitting, standing, nobody or too dark), and the log notes when the camera stops reporting.

To run it in a window instead: `py desk_helper.py`. To stop it and take it out of your Startup apps: `py desk_helper.py --uninstall` (or turn it off in Task Manager, under Startup apps).

## The PC doesn't see the Pi

If the helper keeps waiting and no COM port appears, follow [the step-by-step check](pi-not-showing-up.md). It starts with the cable and the Pi's lights and ends with the card.

## Splitter day: `desk-ready`

Once the Pi runs from its own supply through the USB-C power and data splitter and the PC shows its COM port again, type `desk-ready` on the Pi. In about a minute it checks that the Pi is set up as a USB keyboard, that the PC helper is talking to it (lock status, keyboard use and the time), and that the PC really receives the Pi's keys: you keep your hands off for 5 seconds and the Pi taps Shift once, which types nothing. Only if you answer yes does it press Windows+L once and wait for you to unlock by hand. It changes no settings, stays in practice mode, and ends with what your settings say and the steps to go live.

## Practice week, then going live

Each day, check what it would have done. On the PC, `helper.log` lists each "would have locked now" with how long before it you last used the keyboard or mouse (a few seconds means you were still there) and what the camera saw in the minute before. On the Pi:

```
cd /opt/desk-presence && python3 -m desk_presence --config ~/desk-presence/config.toml log
```

The quickest check is the scorecard. On the PC, in the helper's folder:

```
py desk_helper.py --scorecard
```

It grades the last 7 days (`--scorecard 14` for two weeks): **wrong locks** (you used the keyboard or mouse within 3 seconds before it, or straight after it, or the camera had lost you and saw you again within 15 seconds, as when you sit still and read), **missed breaks** (2 minutes or more away from the keyboard, with the camera seeing nobody for 30 seconds, and nothing locked), **held locks** (the camera lost you while you were typing, so it didn't lock) and the average time from your last key to the lock. Microsoft's goal for its own presence locking is under 5% wrong and under 5% missed. Once both are under that over at least 20 locks, it says you're ready for real locking. The history behind it is `history.jsonl`, next to `helper.log`.

Every `would_lock` line should match a time you really walked away. If it locked too eagerly, raise `away_seconds`. If it missed you leaving, check `camera-test` and the camera angle. When you're happy, set `practice_mode = false` in `~/desk-presence/config.toml` and run `sudo systemctl restart desk-presence`. Live with real locking for a week before you turn on real unlocking.

## Face unlock

When it locked the PC because you walked away, and you come back and sit down, the Pi looks at the camera's picture, and if it's you, it types your Windows PIN at the lock screen.

The pose model keeps running on the camera's chip. Only while the PC is locked and someone is sitting in your chair does the Pi look at the picture itself, using small offline models (downloaded once and checked by `setup/get-models.sh`): a face finder (YuNet, tuned under `<150 ms` per check on Pi 4 by downscaling detection to `320x240`, cropping a `55%` head-centered region, and setting `cv2.setNumThreads(4)`), a face describer that turns a face into 128 numbers (SFace), and a fake-face check that looks for paper texture and screen glare (MiniFAS, from [face-antispoof-onnx](https://github.com/suriAI/face-antispoof-onnx)). In V2, `_OnnxRunner` uses `onnxruntime` (`CPUExecutionProvider`, 4 threads) when installed and falls back transparently to OpenCV DNN. You can also run `sudo /opt/desk-presence/setup/get-face-models.sh` (which `desk-face` runs automatically when online) to install optional stronger offline models: `w600k_mbf.onnx` (512-D ArcFace, selected by `face_model = "auto"` when compatible with your enrolled face) and multi-scale SilentFAS (`2.7_80x80_MiniFASNetV2.onnx` and `4_0_0_80x80_MiniFASNetV1SE.onnx`, with `anti_spoof_multicrop = true`). Test your Pi's check speed offline at any time with `desk-face bench` (no camera needed). No pictures are saved: enrolling keeps only numbers and numeric-only lighting/pose metadata in `~/desk-presence/face.npz`.

### Setting it up

1. Make sure your Windows sign-in uses a **PIN** (Settings, Accounts, Sign-in options), not just your Microsoft account password. A PIN only works on this one PC.
2. On the Pi, type `desk-face`. It walks you through looking at the screen, at the camera, turning your head and leaning back and in, then tests that it knows you. It presses nothing. Run `desk-face add` in other light (say in the evening), so it knows you then too (`max_enrolled_looks = 200` keeps a diverse bank across lighting and pose buckets).
3. Optional but worth it: `desk-face photo-test`, holding a photo of yourself up in front of your face. It should refuse it. Also run `desk-face bench` to confirm per-check timing (`detect_ms`, `describe_ms`, `real_score_ms`, `total_ms`, under `150 ms` target).
4. Update the PC helper (copy the new `pc-helper` folder over the old one and double-click `start-helper.cmd`). It needs Python's tkinter, which python.org's installer includes.

Face unlock then runs in practice: each time you come back after a "would have locked", the PC chirps and the log says whether it would have unlocked you, and how quickly (`would_unlock`), or that it didn't recognize you (`not_recognized`). It types nothing.

To switch it on for real, first type `desk-secure` on the Pi (see [Closing the Pi](#closing-the-pi-desk-secure)). Then set `practice_mode = false` and, under `[unlock]`, `mode = "on"` in `~/desk-presence/config.toml`, then `sudo systemctl restart desk-presence`. The PC helper then pops up a box asking for your Windows PIN, which it hands to the Pi. **The Pi keeps your PIN in memory only** (`SecurePin` zeroes every byte on failure, clear, or shutdown): not on its card, not in any log. When the Pi restarts or is unplugged, it's gone, and the helper asks again (or click "Not now", and it asks again in 8 hours).

### Closing the Pi: `desk-secure`

Whoever controls the Pi can type on your PC. So before it may unlock the PC for real, the Pi should ask for a password and be off every network. `desk-secure` shows what's still open, then asks about each thing, one at a time:

1. **Administrator password.** The Pi may be set up to let anyone who gets in do anything without a password. It has you choose a new password, switches that rule off, and has you type the password once more. If that doesn't work, it puts the rule back, so you can't lock yourself out.
2. **Raspberry Pi Connect**, which lets a web browser anywhere into the Pi. `rpi-connect on` turns it back on.
3. **Wi-Fi.** It stays off after a restart. To get back in, connect a network cable from the Pi to your router (or a screen and keyboard to the Pi) and type `desk-secure wifi-on`. When you're done, type `desk-secure wifi-off`.

`desk-secure status` only shows the list. While the Pi is on any network, Buddy keeps locking your PC but doesn't unlock it for real: it doesn't ask for your PIN, forgets the one it has, shows `TURN OFF PI WI-FI`, and writes `unlock_waits` in the log. (`require_offline = false` under `[unlock]` turns that rule off. Leave it on unless you accept that risk.)

### Safeguards & dim-light evening tuning

- **Only after the Pi itself locked the PC** because you walked away, and at most 4 hours ago (`max_hours`). After the Pi or the PC restarts, or the PC sleeps, you unlock by hand.
- **Only at the real Windows lock screen.** The helper tells the Pi when Windows says the session is locked, so the Pi never types into an admin ("allow changes?") prompt or a chat window. Without the helper, it never types.
- **Only while the Pi is off every network** (`require_offline = true`).
- **Only once you're seated**, and only when your face matches on 5 looks in a row, over at least 0.8 seconds and all within about 6 seconds (`match_top_k = 3` blends your closest look with the top 3 so sparse evening looks aren't drowned out by daytime ones). Never while a second person is in view.
- **The face has to fit your body:** it must be where the pose model puts your head, the right size for your shoulders, and about the size it was when you enrolled. A photo held up close fails this. In V2, `_steady_unlock_body` bridges brief dim-light shoulder dropouts (`<= 1.0 s`) while your head stays steady (`<= 0.15` shift), and `body_fit` allows low-angle bottom-cropped shoulder positions when your face size matches.
- **Square-on facing check (`facing_check = true`):** ignores faces turned away (`max_yaw_ratio = 0.45`, `max_roll_degrees = 25.0`, `min_pitch_ratio = 0.22`, `max_pitch_ratio = 0.78`), with foreshortened eye spacing relaxed to `eye_dist / w >= 0.13` for low-angle cameras.
- **Blur protection (`min_unlock_sharpness = 12.0`):** skips severely motion-blurred live frames (showing `HOLD STILL` on the OLED) so blurred evening frames do not burn `fake_frames` strikes.
- **The fake-face check:** a face it can't judge never counts as a match. `TemporalAntiSpoof` applies rolling-median score smoothing plus frozen-frame replay and sudden-jump detection, and `fuse_spoof_scores` lets strong wide-crop + SilentFAS consensus override mild dim-room or monitor-glare wobble on the tight crop while keeping strict negative vetoes. A matching face that looks like a photo or a screen 3 times turns auto-unlock off until you unlock by hand once, and the helper beeps a warning and logs it.
- **One PIN attempt per return.** If the PC is still locked afterwards (say you changed your PIN), the Pi clears what it typed, zeroes and forgets the PIN, and stops until you unlock by hand once. So it can never be what locks you out of Windows.
- It looks for 30 seconds after you sit down (`give_up_seconds`), then waits for you to leave and come back. Too dark to judge, or paused (Ctrl + Alt + P), means it does nothing.
- A digits-only PIN is typed without Enter (Windows signs in by itself after the last digit). A PIN with letters gets Enter straight after. Letters assume an English keyboard layout.

Honest limits: this stops printed photos, phone and tablet screens and anyone at home trying a trick, but it isn't as strong as a Windows Hello infrared camera, and it won't stop a determined attacker with a realistic mask. Not built yet from the plan: the LED ring challenge. The phone-nearby (Bluetooth) check is now an option, off by default: see [More features](#more-features).

Works on Raspberry Pi OS Bookworm (OpenCV 4.6, with the first YuNet face finder) and Trixie or newer (OpenCV 4.8+, with the newer one).

## Desk habits and daily summaries

Buddy keeps a running history of your desk time, breaks and posture, and shows it as a daily summary. It keeps **numbers only**: one small file a day in `~/desk-presence/habits/` on the Pi (90 days by default), never a picture or body points.

- **Desk time**: sitting or standing in view. Time in the dark isn't counted either way.
- **Breaks**: away from the desk for 3 minutes or more (`break_minutes`). A quicker trip doesn't end your stretch.
- **Longest stretch**: the longest time at the desk without a break. After 50 minutes without one (`remind_after_minutes`), Buddy looks sleepy and says "TIME FOR A BREAK?", and the helper chirps and shows a small note in the corner of the screen (it never takes the focus; click it to close it); again every 15 minutes while you stay. Not while paused.
- **Posture**, while you sit: how high your head sits above your shoulders (for your shoulder width) against your own upright height, which Buddy learns as you sit (or calibrates directly via `posture-calibrate`), and how far your shoulders tilt. Head sunk 20% lower is slouching (`slouch_drop`), a tilt of 12 degrees or more is leaning (`lean_degrees`). V2 uses **3-tier posture coaching**:
  1. **Quiet warning:** halfway to `posture_nudge_seconds` (at least `15` seconds of continuous slouching or leaning), Buddy's eyes show a small sweat drop without interrupting or sending `SIT_UP`.
  2. **First nudge:** at `posture_nudge_seconds` (`120` seconds by default), Buddy tilts curiously with `?`, shows `SIT UP TALL`, and sends `SIT_UP` to the PC helper (at most every `posture_nudge_again_minutes`, default `10`).
  3. **Urgent nudge:** repeated slouch nudges before upright recovery escalate to worried eyes, a sweat drop, a confused eye-shake, and an alert `SIT UP NOW!` banner.
  Sitting upright for `3` seconds clears the slouch and triggers a celebratory sparkle. This is a rough guide from the camera's head and shoulder points, so tune it, calibrate it, or set `posture = false`.

To calibrate posture directly from your own seated posture (keypoints only; never saves pictures):

```sh
sudo systemctl stop desk-presence
cd /opt/desk-presence
python3 -m desk_presence --config ~/desk-presence/config.toml posture-calibrate
sudo systemctl start desk-presence
```

`posture-calibrate` records keypoints for `20` seconds upright and `15` seconds comfortable slouch, computes your median `upright_height` and midpoint `slouch_drop` clamped to `[0.10, 0.35]` (when raw drop is at least `0.05`), and saves them atomically to `~/desk-presence/habits/posture.json`.

On the screen, a summary card shows time at the desk, breaks, longest stretch, the share of sitting time that looked upright, and a bar for each hour of the day (from 4 AM). It shows **yesterday's** when you first sit down each day, **today's so far** when you come back from a break, and today's whenever you give a thumbs up. Urgent things (a lock countdown, someone behind you) still take over the screen.

For more detail, on the Pi:

```
cd /opt/desk-presence && python3 -m desk_presence --config ~/desk-presence/config.toml habits     # or: habits 30
```

It lists each day (desk time, breaks, longest stretch, upright share, first and last time at the desk) and today hour by hour. On the PC, `py desk_helper.py --habits` (or `--habits 30`, or `--summary`) shows the same days from `habits.json` next to `helper.log`, which the helper fills from the Pi's totals every 5 minutes. At 5:30 PM, if you were at your desk at least half an hour that day, the helper also shows the day's summary as a note.

The Pi has no clock battery, so it takes the date and time from the PC helper, or from its own clock once that has been set from the internet. Until one of them says, it keeps the totals in memory; with neither for half an hour it uses its own clock anyway. The day starts at 4 AM (`day_starts_hour`), so a late night counts with the evening before. All settings are under `[habits]` in `config.example.toml`.

## More features

These came in with the V1 release candidate. Anything that acts (presses a key, blocks an unlock, sends video) starts **off or in practice mode**, writing what it would do to the event log, and only acts once both its own `practice_mode` and the top-level `practice_mode` are `false`. All of it runs on the Pi or the PC, with no network calls, and no pictures are saved. Every setting is explained in `pi/config.example.toml`.

| Feature | What it does | Settings | Starts as |
|---|---|---|---|
| **Eye health and drowsiness** | Counts blinks from the face reader, suggests a 20-second look away after 20 minutes of staring at the screen (20-20-20, opening the `breathe` OLED screen in `LOOK AWAY` mode), and notices yawns and drooping eyelids. Can also require a real two-eye blink before face unlock, so a still photo can't unlock | `[wellness]` | Practice; blink check for unlock off |
| **Desk objects** | Spots a phone, cup, bottle or book about 1.5 times a second. A phone held up during face unlock can block it, and an hour without a drink seen logs a reminder. Install the model once with `sudo /opt/desk-presence/setup/get-objects.sh` | `[objects]` | Practice |
| **Meeting guard and focus timer** | The PC helper checks whether an app is using your microphone or webcam (no camera picture is taken) and tells the Pi you're on a call, so a brief slouch out of view doesn't lock. **Ctrl + Alt + F** on the PC starts a 25-minute focus block shown on the OLED, **Ctrl + Alt + Shift + F** stops it | `[focus]` | Call guard in practice |
| **12 modular OLED screens & PC vitals** | Cycles 12 arm's-length OLED screens (`oled-showcase` or hold thumbs down live); the PC helper streams Windows CPU% and RAM% every 5 seconds via `VITALS` for `pc_vitals`, while `hud` reads live Pi CPU temperature | `[display]` | On (display only) |
| **Quiet hours** | Optional local schedule (`quiet_start = "23:00"`, `quiet_end = "07:00"`, `oled_contrast = 4`): locks OLED contrast low, switches eyes to `sleep` + `zzz`, skips non-essential CPU vision workers, and pauses break/posture nudges while keeping presence lock safety active | `[schedule]` | Off |
| **Media keys** | The Pi also appears to the PC as a media-key device, so it can press Play/Pause by itself, and can pause your music when you walk away | `[media]` | Practice |
| **Air macros** | Hold up a hand with a set number of fingers for about a second to mute the microphone (3 fingers) or skip a track (4 fingers). Other counts can be set to other media and volume keys | `[air_macros]` | Practice |
| **Desk cards** | Printable cards (make a sheet with `python docs/make_desk_cards.py`). Hold one up for 2 seconds to pause, resume, start a real 25/45-minute Pomodoro focus block, or pop up today's habit summary card. Only Buddy's own card codes are read | `[cards]` | Off |
| **Phone nearby** | An optional second check for face unlock: your phone must be near the desk over Bluetooth. Pair it once with `desk-ble-pair`. If raw BlueZ HCI access is needed under systemd, install the optional drop-in `pi/setup/desk-presence-ble.conf` | `[ble]` | Off |
| **Buddy's inner life** | Small touches behind the OLED eyes: greetings scaled by how long you were away (including early/late arrival notices from habit history), dozing while away, glancing at newly spotted desk objects, slow-blinking when you gaze at Buddy, daydreams and non-repeating idle quirks. Display-only: never presses keys or changes locks | `[mind]` | On (eyes only) |
| **Sharper face unlock picture & low-light ISP** | Keeps the fast 640 × 480 stream for pose and hands, optionally grabs a sharper 2028 × 1520 picture only while face unlock is checking (`dual_stream = false`), and applies low-light ISP tuning (`low_light_isp = true`, `low_light_ev_boost = 0.75`) in dim rooms | `[camera]` | `dual_stream` off; `low_light_isp` on |
| **Screen brightness from room light** | Dims or brightens the OLED from the camera's light reading (plus away-dimming after 60 s), and logs gentle hints about desk lighting | `[lighting]` | On (display only) |
| **AI webcam** | Buddy can act as a USB webcam that keeps you framed. It shows ON AIR on the OLED while streaming and a privacy picture when you step away. Enable the webcam USB setup with `sudo /opt/desk-presence/setup/usb-gadget-webcam.sh enable` | `[webcam]` | Off |
| **Runtime health check** | Prints Pi CPU temp, load average, memory, disk, USB gadget/I2C devices, model readiness, and live hardware throttle/under-voltage flags (`python3 -m desk_presence health [--json]`) without opening the camera or using the network | `health` CLI | Read-only command |

## Version 3 body: motors, light ring, touch pad, speaker and radar

> The body itself is in [hardware/v3](../hardware/v3/README.md).

The version 3 body adds pan and tilt servos, a 16-light ring, a touch pad, a speaker and a radar presence sensor. The software for them is ready and **off by default**, so a Buddy without them is unchanged. How they connect in the final build:

| Part | Connection |
|---|---|
| PCA9685 servo board | two-wire bus 1: four jumpers from Pi pins 1 (3.3 V), 3 (data), 5 (clock) and 6 (ground) to the board's side pins, address 0x40. Pan servo on channel 0, tilt on channel 1 |
| Light ring | 16-light WS2812B ring. Data wire straight on GPIO10 (pin 19), power from the 5 V motor supply, ground joined to the Pi's. Always at half brightness or less |
| Screen (SSD1306) | its own two-wire bus 6, straight to the Pi: 3.3 V pin 17, data pin 15, clock pin 16, ground pin 20, address 0x3C. Set `i2c_bus = 6` under `[display]` |
| Touch pad (TTP223) | signal GPIO17 (pin 11), power from GPIO4 (pin 7, switched on at boot), ground pin 9 |
| Radar (LD2410C) | presence output GPIO27 (pin 13), 5 V pin 4, ground pin 14 |
| Speaker and microphones | Waveshare USB sound card on the lower USB 2 port |

The servos and ring share their own 5 V supply; the Pi has its own supply through the USB-C splitter. Once the body is built:

1. `sudo /opt/desk-presence/setup/enable-v3-hardware.sh`, then `sudo reboot`. It makes sure the two-wire bus and SPI (for the ring) are on, adds the screen's own bus 6 on pins 15 and 16 (`dtoverlay=i2c6,baudrate=400000`), switches on pin 7 as the touch pad's power at boot (`gpio=4=op,dh`), fixes the core clock so the ring's timing holds, and turns off the Pi's own headphone audio, so the USB sound card is the only one. It keeps a copy of the old `config.txt`. No PWM or I2S overlay is needed.
2. `desk-body ring` lights only the ring (red, green, blue, then white for 5 seconds at the brightest Buddy uses) and asks whether it was steady. Do this before closing the robot: with no level shifter, the Pi's 3.3 V data can be too weak for a 5 V ring. If it flickers, keep the data wire short, join the grounds, add a 330 ohm resistor in the data wire, and if needed a 74AHCT125 level shifter or one 1N4001 diode in the ring's 5 V (so the ring runs at about 4.3 V).
3. `desk-body` tries each part in turn (turns the head left and right, lights the ring red, green and blue, plays a chirp, waits for a touch, asks you to sit and then step away for the radar) and says what to switch on.
4. Set `i2c_bus = 6` under `[display]` and switch on the parts that worked in `~/desk-presence/config.toml` (`[motors]`, `[light_ring]`, `[touch]`, `[speaker]`, `[radar]`, see `config.example.toml`) and `sudo systemctl restart desk-presence`.
5. The camera now sits flush with the face, so check the picture is still the right way up (`camera_rotate`) once it's built.

Other wiring still works: servos on GPIO12 and 13 with `driver = "pwm"` under `[motors]`, and a ring on an Adafruit NeoDriver with `driver = "neodriver"` under `[light_ring]`.

What they do:

- **Motors** turn the head left and right to keep you in the middle of the picture, which also helps the face check. They only follow you while you're seated: once you stand up the head holds still, so walking away still takes you out of view and locks the PC, even if you stay in the room. They never search the room, and go back to rest 20 seconds after you leave. Tilting to follow you is off by default, because Buddy tells sitting from standing by how high your head is in the picture. While the head turns, motion-based waving is ignored.
- **The light ring** shows what Buddy is doing: teal while you sit, amber when you stand, red filling up as a lock gets close, purple for a practice lock, green when it recognizes you, blue while paused, and dark when nobody is there.
- **The touch pad**: a tap says hello and shows today's summary; holding it pauses or resumes Buddy.
- **The speaker** plays Buddy's chirps (made on the Pi, nothing recorded). The microphones are wired but not used yet.
- **The radar** senses someone sitting still, which the camera can miss. For now it only watches: each lock in the log (`would_lock` or `locked`) notes `radar_present`, so you can see whether it would have caught a wrong lock. It never stops a lock yet.

A part that can't start (no overlay, a loose wire) is noted in the log as `body_part_off` and left off; the rest of Buddy keeps running.

## Messages on the cable

The Pi and the helper only ever send these lines, and ignore anything else:

- PC to Pi: `LOCKED`, `LOCK_SCREEN` (the real lock screen), or `UNLOCKED` (every 2 seconds), `INPUT <seconds>` (whole seconds since the keyboard or mouse was used, every 2 seconds), `TIME <YYYYMMDD HHMMSS>` (the PC's local date and time, every minute, for the habit history and quiet hours), `VITALS <cpu> <ram> <gpu|-> <temp|->` (PC CPU%, RAM%, optional GPU%, and optional °C temperature every 5 seconds; `PcVitalsSampler` sends `VITALS <cpu> <ram> - -`), `PAUSE` (toggle), `CALL ON`, `CALL OFF`, `FOCUS START [minutes]` (`1` to `240`, or the Pi's `work_minutes` when omitted), `FOCUS STOP`, and `PIN <pin>` (4 to 20 letters and digits, only after the Pi asks, and only what you typed into the PIN box)
- Pi to PC: `PAUSED`, `RESUMED`, `WARN SECOND_PERSON`, `LOCKING`, `LOCK_NOW` (the PC is still open, so the helper asks Windows to lock), `LOCK_FAILED`, `WOULD_LOCK`, `UNLOCKING`, `WOULD_UNLOCK`, `UNLOCK_FAILED`, `FACE_REFUSED`, `NOT_RECOGNIZED`, `NEED_PIN`, `PIN_OK`, `DIM`, `UNDIM`, `LOCK_HELD TYPING`, `LOCK_HELD CALL`, `GESTURE WAVE`, `MEDIA PLAY_PAUSE`, `FACE WINK`, `FACE SMILE`, `GAME YOU_WIN`, `GAME BUDDY_WINS`, `GAME DRAW`, `BREAK_DUE`, `SIT_UP`, `DAY <YYYYMMDD> <desk_min> <breaks> <upright|-> <longest_min>` (today's habit totals, every 5 minutes), and what the camera sees when it changes and once a minute: `CAMERA SEATED`, `CAMERA STOOD_UP`, `CAMERA AWAY`, `CAMERA TOO_DARK`

## Running the tests

```
pip install pytest numpy pillow pyserial
python -m pytest pi/tests pc-helper/tests
```

The suite has about 1,400 tests, and none of them need a Pi or a camera.

## Not done yet

- The LED ring challenge for face unlock
- Real locking: waits for the USB-C power and data splitter and a good practice scorecard
- Version 3 body: designed, not built (see [hardware/v3](../hardware/v3/README.md))
