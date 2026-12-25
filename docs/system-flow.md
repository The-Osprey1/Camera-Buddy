# Camera-Buddy system flow

The OLED observes the existing application. It does not decide when to lock or
unlock Windows. The camera stays on CSI, the OLED uses header I2C bus 1, and the
Windows helper continues using the existing USB serial protocol.

![Camera-Buddy control flow and independent OLED worker](system-flow.png)

[Scalable flowchart](system-flow.svg) · [Wiring diagram](wiring.md)

## Control and display paths

```mermaid
flowchart TD
    config["Load existing TOML settings and safe defaults"] --> start["Start optional OLED worker"]
    start --> camera["Initialize AI Camera and load pose model"]
    camera --> frame["Read pose frame and available brightness"]
    frame --> presence["Classify seated, standing, absent or too dark"]
    presence --> policies["Run existing lock and face-unlock policies"]
    helper["PC helper status and pause input"] --> policies
    policies --> actions["Practice logs actions; live mode performs eligible USB actions"]
    actions --> snapshot["Publish metadata-only status snapshot"]
    snapshot --> frame
    snapshot -. latest value only .-> mailbox["OLED worker mailbox"]
    start -. independent worker .-> mailbox
    mailbox --> render["Render at most four times per second"]
    render --> available{"OLED available?"}
    available -- Yes --> show["Display detection, alerts, diagnostics and face feedback"]
    show --> mailbox
    available -- No or write error --> retry["Retry after 30 seconds; main loop continues"]
    retry --> mailbox
    camera -- Exception --> error["Show CAM ERROR and let service restart"]
    frame -- Exception --> error
```

The overview combines two existing policies; their actual conditions are:

- **Presence locking:** the policy must first become armed after a confirmed
  seated presence. Continued absence for `presence.away_seconds` (default 5 s)
  allows one lock per absence. Standing stays present. Pause and low light
  suppress actions; a PC already known to be locked is not locked again.
- **Second person:** a sufficiently large second body must remain for the
  configured duration (default 2 s). The default is a warning, with an optional
  lock action and a cooldown. A second person blocks face unlock.
- **Face unlock:** the policy needs an eligible previous Pi lock (or practice
  lock), a seated return, enrolled face/models, and successful face/body and
  anti-spoof checks. The default is five matching checks over at least 0.8 s.
  Live unlock additionally requires a fresh helper report of the real Windows
  lock screen and a PIN in memory. Face practice can simulate a return without
  that live lock-screen/PIN gate. Global practice mode always prevents typing.
- **Failure handling:** timeout/non-recognition waits for another return. Live
  refusal or an unsuccessful PIN attempt requires a manual unlock. The existing
  policy also expires old lock eligibility and handles helper silence.

## V2 architecture notes

- **Single-pass frame context (`pi/desk_presence/pipeline.py`):** deduplication and duplicate-copy merging run once per frame into a `FrameContext` shared by body, gestures, expressions, habits, webcam, and face unlock.
- **Shared subprocess worker framework (`pi/desk_presence/worker.py`):** hand tracking, facial expressions, and desk objects share one binary pipe codec (`FrameCodec`), `downscale`, `isolate_protocol_stdout`, `RollingFps`, and `SubprocessWorker` lifecycle/backoff manager.
- **Thread-safe UI state (`pi/desk_presence/ui_state.py`) and personality (`pi/desk_presence/mind.py`):** ephemeral OLED banners, face hints, and summary cards share one lock; Buddy's inner life (`Mind`) adjusts only display-side mood/gaze/quirks from numbers and labels.
- **In-memory PIN zeroization (`pi/desk_presence/unlock.py`):** `SecurePin` holds PIN bytes in a mutable `bytearray`, redacts `repr`/`str`, and overwrites every byte with `0` on failure or shutdown.
- **Modular Windows PC helper (`pc-helper/buddy_helper/`):** `protocol`, `audio`, `win32`, `ui`, `records`, `helper`, and `cli` live in focused modules behind the drop-in `pc-helper/desk_helper.py` facade.

## What crosses into the OLED worker

Only an immutable status snapshot crosses the display mailbox: observation,
people/keypoint counts, available lux, practice mode, PC status, policy countdowns,
pause time, and short action/face-result labels. Images, faceprints and PINs are
not included. Camera images are still requested only by the existing face flow.

The worker keeps the latest snapshot, not a backlog. It renders startup before
camera initialization, replaces detections with `CAMERA WAIT` after 15 seconds
without a processed frame, and marks stale PC status unknown. A missing library,
missing OLED, permission problem or I2C write error affects only that worker.
Orderly shutdown clears the display; a camera exception leaves its error visible
until the service restarts.

## Updating an existing Pi

The OLED support is merged into `main` (PR #4). To update an installed Pi, run:

```sh
sudo /opt/desk-presence/setup/update.sh
sudo reboot
```

The installer preserves `~/desk-presence/config.toml`; older files without a
`[display]` section use the new display defaults. It installs the distribution
packages, enables header I2C, grants the service account I2C access, and restarts
the service. Rebooting applies any boot-interface changes.

After reconnecting, run `desk-check`, then use the standalone `oled-test` described
in the [wiring guide](wiring.md#check-the-wiring). Verify the screen is readable in
its final position and test both configured rotations as needed.

To test an unmerged feature branch, pass its name explicitly (and switch back
to `main` once merged):

```sh
sudo /opt/desk-presence/setup/update.sh <branch>
sudo /opt/desk-presence/setup/update.sh main
```

Physical Pi/OLED operation has not been verified in this development environment.
