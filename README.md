# Camera Buddy

A friendly desk robot built on a Raspberry Pi 4B and the Raspberry Pi AI Camera. Buddy locks your Windows PC when you walk away, recognizes your face when you sit back down, and keeps you company in between: animated eyes, hand signs and gestures, break and posture reminders, and a game of rock, paper, scissors.

![Camera Buddy version 3, front three-quarter view](hardware/v3/images/front-three-quarter.png)

> **Where it stands (December 29, 2026)**
> - **Software:** the V2 clean-architecture rewrite runs on Buddy every day, in **practice mode**: it writes down when it would lock or unlock, and presses no keys. Real locking waits for a USB-C power and data splitter and a good practice scorecard. The Windows PC helper is organized into the modular `buddy_helper/` package behind `desk_helper.py`.
> - **Body:** an earlier printed body holds the Pi today. The [version 3 body](hardware/v3/README.md) (pan and tilt motors, light ring, touch pad, sound, radar) is designed and its parts have arrived, and printing has started, but it **isn't built yet**: the body is now a frame and a slide-on cover, and the frame waits for the splitter and power socket to be measured.
>
> The full story is in the [project history](docs/history.md).

## What Buddy does

- **Locks the PC when you leave.** The camera's own chip tracks your body about 30 times a second. When you get up and walk out of view, the Pi, plugged into the PC as an ordinary USB keyboard, presses Windows + L. It never locks while you're typing, dims the screen first as a warning, and ignores standing, stretching and leaning back.
- **Unlocks it when it sees you.** When you come back and sit down, it checks your face (with fake-photo and screen checks, dim-light/evening tuning, and optional stronger offline models) and types your Windows PIN, which it keeps in memory only.
- **Has a face.** A small OLED shows eyes that follow you, blink, get sleepy, react to waves, winks and smiles (including curious tilts and confused eye-shakes), dim while you're away, and have a small inner life (`[mind]`): greeting you differently depending on how long you were away, dozing while you're gone, glancing at new objects on the desk, slow-blinking back when you look at it, daydreaming and doing small idle quirks. It also includes **12 modular OLED screens** (`oled-showcase`, or hold thumbs down to cycle live).
- **Understands gestures and hand signs.** Wave hello, raise both hands to pause, thumbs up or "I love you" for today's summary, thumbs down to cycle OLED screens, point up to lock, and play rock, paper, scissors.
- **Looks after you.** Desk time, breaks and **3-tier posture coaching** (with guided `posture-calibrate`) plus daily summaries, break and sit-up reminders, 20-20-20 eye rests, a focus timer, a meeting guard, optional **quiet hours** (`[schedule]`), and **PC vitals** streamed over USB to the OLED.
- **Version 3 adds a body that moves:** it turns to keep you in view, nods, glows, chirps and reacts to a pat on the head.

## Privacy and safety by design

- **No pictures are ever saved.** The camera's chip returns body points. Face checks, hand tracking and object spotting run on the Pi in memory. Enrolling your face keeps only 128 numbers.
- **Offline features.** Buddy talks to the PC over the USB cable only, with a short list of fixed messages ([the list](docs/software-guide.md#messages-on-the-cable)). Every feature runs on the Pi or the PC; the Pi only goes online to download its own updates and models.
- **Practice first.** Every feature that presses a key, blocks an unlock or sends video starts in practice mode or off, and writes down what it would have done.
- **Easy to stop.** Ctrl + Alt + P on the PC, both hands up, or unplugging the Pi pauses everything.

## How it works

![How the Pi, camera and PC helper fit together](docs/system-flow.png)

| Part | Runs on | Does |
|---|---|---|
| AI Camera (Sony IMX500) | The camera's own chip | Body pose: head, shoulders, arms |
| Desk presence program (`pi/`) | Raspberry Pi 4B | Decides when you've left or come back, face unlock, hand tracking, gestures, the OLED face, habits, and the version 3 motors and lights |
| PC helper (`pc-helper/`) | Windows PC | Pause hotkey, lock status, when you last typed, dimming, sounds, the PIN box, the practice log and scorecard |

More detail: [system flow](docs/system-flow.md) and [wiring](docs/wiring.md).

## Get started

1. **Build or print a body**, or start with just the Pi and camera on your desk. See [hardware](hardware/README.md).
2. **Set up the Pi:** install Raspberry Pi OS, then run `sudo ./setup/install.sh` from the `pi` folder and check everything with `desk-check`. Full steps: [Setting up the Pi](docs/software-guide.md#setting-up-the-pi).
3. **Set up the PC helper:** copy `pc-helper` to the PC and double-click `start-helper.cmd`. See [Setting up the PC helper](docs/software-guide.md#setting-up-the-pc-helper-optional-recommended).
4. **Run a practice week**, read the scorecard, then turn on real locking. See [Practice week, then going live](docs/software-guide.md#practice-week-then-going-live).
5. **Enroll your face** with `desk-face` for face unlock. See [Face unlock](docs/software-guide.md#face-unlock).

## The bodies

| Version | What it is | Status |
|---|---|---|
| [**3**](hardware/v3/README.md) | Turning, nodding robot: pan and tilt servos, light ring, touch pad, speaker and microphones, radar. 12 printed parts, a frame with a slide-on cover, no soldering. [Build guide](hardware/v3/BUILD.md) · [parts list](hardware/v3/parts-list.md) | Current design, checked in the model, not built |
| [**2**](hardware/v2/README.md) | Seven-part body with a hand-tilted head | Nut fit test printed and passed; superseded |
| [**1**](hardware/v1/README.md) | Two-part body with an upright head | Superseded |

## Repository map

| Folder | What's in it |
|---|---|
| `pi/desk_presence/` | The program that runs on the Pi (including `oled-showcase`, `health`, `posture-calibrate` and `desk-face bench`) |
| `pi/setup/` | Install and update scripts, USB keyboard setup, optional model downloaders, and the `desk-check`, `desk-face`, `desk-ready` and `desk-body` checks |
| `pi/config.example.toml` | Every setting, with explanations |
| `pi/tests/`, `pc-helper/tests/` | About 1,300 tests; none need a Pi or camera |
| `pc-helper/` | The Windows helper (`desk_helper.py` facade + modular `buddy_helper/` package) |
| `hardware/` | The three body versions: print files, CAD, pictures, build guides |
| `docs/` | Guides, reviews and history (below) |

## Documentation

| Guide | For |
|---|---|
| [Software guide](docs/software-guide.md) | Setting up and using every V2 feature (12 OLED screens, quiet hours, posture calibration, PC vitals, dim-light face tuning), all settings, practice and going live |
| [Hardware overview](hardware/README.md) | The three bodies and what they have in common |
| [Version 3 build guide](hardware/v3/BUILD.md) | Supplies, tools and 42 assembly steps |
| [Wiring](docs/wiring.md) | The OLED's pins |
| [USB-C splitter notes](docs/usb-c-power-data-splitter.md) | Why Buddy needs one and which to buy |
| [The PC doesn't see the Pi](docs/pi-not-showing-up.md) | Step-by-step troubleshooting |
| [Pi operations guide](docs/pi-linux-ops.md) | Keeping the Pi healthy: logs, updates, SD card care |
| [V1 software release runbook](docs/v1-release.md) | Checklist for tagging the first software release |
| [Design reviews](docs/reviews/) | Engineering reviews of the version 1 head and version 2 body, and the version 3 servo check |
| [Project history](docs/history.md) | How Buddy got here, with links to every pull request |

## Running the tests

```
pip install pytest numpy pillow pyserial
python -m pytest pi/tests pc-helper/tests
```

GitHub runs them on Linux and Windows for every push.

## How it was made

Designed and built by the repository owner with AI help: Claude (Anthropic), OpenAI Codex and Google Gemini each wrote parts of the software, the CAD models and the reviews. Every design has been checked in software only until it's built. Have someone qualified check a design before you build or use it.
