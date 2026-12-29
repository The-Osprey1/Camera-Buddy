"""`desk-ready`: the splitter-day check. Run it once the Pi is powered through the
USB-C power and data splitter and the PC sees it again.

It proves the two things locking and unlocking need, in order:
  1. the PC helper is talking to the Pi over the cable (lock status, keyboard use, time);
  2. the PC receives the Pi's keys. With your hands off the keyboard and mouse, the Pi
     taps Shift on its own (types nothing) and the helper should see fresh keyboard use.
Then, only if you say yes, it presses Windows+L once and waits for you to unlock by hand.

It needs no camera, changes no settings and stores nothing. It ends with what the
settings say now and the steps to turn on real locking.
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Callable

from . import linux_runtime, protocol
from .config import Settings
from .keyboard import LEFT_SHIFT, NO_KEY

OK, WARNING, PROBLEM, SKIPPED = "OK", "WARNING", "PROBLEM", "SKIPPED"

HEAR_HELPER_SECONDS = 20.0
HANDS_OFF_SECONDS = 5.0
# The helper reports keyboard use every 2 seconds, so allow a few reports.
SEE_SHIFT_SECONDS = 8.0
LOCK_SCREEN_SECONDS = 10.0
UNLOCK_BY_HAND_SECONDS = 180.0

NO_GADGET = (
    "The Pi isn't set up as a USB keyboard. Run: sudo systemctl restart desk-presence-gadget, "
    "then desk-ready again. If it still fails, see docs/pi-not-showing-up.md."
)
NO_HELPER = (
    "The PC helper isn't answering. On the PC, check that start-helper.cmd has run (it starts at "
    "every login) and that Device Manager shows a new COM port when the Pi is plugged in. The "
    "cable from the splitter to the PC must carry data, not just power."
)


class Check:
    def __init__(self, name: str):
        self.name = name
        self.result = SKIPPED
        self.detail = ""

    def set(self, result: str, detail: str = "") -> "Check":
        self.result, self.detail = result, detail
        return self


def wait_for(condition: Callable[[], bool], seconds: float, clock, sleep, step: float = 0.25) -> bool:
    deadline = clock() + seconds
    while True:
        if condition():
            return True
        if clock() >= deadline:
            return False
        sleep(step)


def check_devices(settings: Settings, exists=os.path.exists) -> Check:
    c = Check("USB keyboard and data line on the Pi")
    missing = [d for d in (settings.keyboard_device, settings.helper_device) if not exists(d)]
    if missing:
        return c.set(PROBLEM, "Missing " + " and ".join(missing) + ". " + NO_GADGET)
    return c.set(OK, f"{settings.keyboard_device} and {settings.helper_device} are there")


def check_helper(link, clock, sleep) -> Check:
    c = Check("PC helper talking to the Pi")
    if not wait_for(lambda: link.status is not None, HEAR_HELPER_SECONDS, clock, sleep):
        return c.set(PROBLEM, NO_HELPER)
    # Keyboard use and the time follow the status within a couple of seconds.
    wait_for(lambda: link.input_age is not None and link.local_time() is not None, 5.0, clock, sleep)
    notes = [f"PC says {link.status.lower().replace('_', ' ')}"]
    if link.input_age is None:
        return c.set(WARNING, notes[0] + ", but sends no keyboard use. Update desk_helper.py on the PC "
                     "to the version on this branch, or locks can't wait while you type.")
    notes.append(f"last keyboard or mouse use {link.input_age:.0f} s ago")
    pc_time = link.local_time()
    if pc_time is None:
        return c.set(WARNING, ", ".join(notes) + ", but no time. Update desk_helper.py on the PC.")
    notes.append(f"PC time {pc_time:%H:%M}")
    return c.set(OK, ", ".join(notes))


def check_keys(link, keyboard, clock, sleep, say) -> Check:
    c = Check("The PC receives the Pi's keys")
    say(f"Take your hands off the PC's keyboard and mouse for {HANDS_OFF_SECONDS:.0f} seconds...")
    quiet = wait_for(
        lambda: (link.input_age or 0) >= HANDS_OFF_SECONDS, HANDS_OFF_SECONDS + 20, clock, sleep
    )
    if not quiet:
        return c.set(WARNING, "The PC kept seeing keyboard or mouse use, so this couldn't be tested. "
                     "Run desk-ready again and keep your hands off for a few seconds.")
    say("Tapping Shift from the Pi (it types nothing)...")
    try:
        keyboard.press(LEFT_SHIFT, NO_KEY)
    except OSError as e:
        return c.set(PROBLEM, f"The Pi couldn't press a key: {e}. " + NO_GADGET)
    seen = wait_for(lambda: (link.input_age if link.input_age is not None else 99) < 3, SEE_SHIFT_SECONDS,
                    clock, sleep)
    if not seen:
        return c.set(PROBLEM, "The Pi pressed Shift but the PC didn't notice it. The data line works "
                     "but the keyboard doesn't: unplug and replug the cable to the PC, then try again.")
    return c.set(OK, "Shift from the Pi showed up on the PC")


def check_lock(link, keyboard, clock, sleep, say, ask) -> Check:
    c = Check("Windows+L locks the PC, and the PC reports it")
    if link.status != protocol.UNLOCKED:
        return c.set(SKIPPED, "The PC isn't unlocked right now")
    answer = ask("Lock the PC now to test it? Save your work first. [y/N] ").strip().lower()
    if answer not in ("y", "yes"):
        return c.set(SKIPPED, "You chose not to")
    keyboard.lock_pc()
    if not wait_for(lambda: link.status == protocol.LOCK_SCREEN, LOCK_SCREEN_SECONDS, clock, sleep):
        if link.status == protocol.LOCKED:
            return c.set(WARNING, "The PC locked, but the helper says LOCKED, not LOCK_SCREEN, so face "
                         "unlock won't type. Update desk_helper.py on the PC.")
        return c.set(PROBLEM, "Windows+L didn't lock the PC. Check that nothing blocks Windows+L "
                     "(some work computers turn it off).")
    say("Locked. Now unlock the PC by hand, as you normally do.")
    if not wait_for(lambda: link.status == protocol.UNLOCKED, UNLOCK_BY_HAND_SECONDS, clock, sleep):
        return c.set(WARNING, "Locked fine, but the PC didn't report being unlocked within 3 minutes.")
    return c.set(OK, "Locked, saw the lock screen, and saw you unlock")


def settings_summary(settings: Settings) -> list[str]:
    face = Path(settings.unlock.face_file).expanduser()
    networks = linux_runtime.networks_up()
    lines = [
        f"practice_mode = {str(settings.practice_mode).lower()}"
        + ("  (beeps only, presses nothing)" if settings.practice_mode else "  (locks for real)"),
        f'[unlock] mode = "{settings.unlock.mode}"',
        "Face enrolled: " + ("yes" if face.exists() else "no (run desk-face)"),
        "On a network: " + (f"yes ({', '.join(networks)}). Unlocking for real waits until it's off all of them: "
                            "desk-secure" if networks else "no"),
    ]
    return lines


GO_LIVE = """
To turn on real locking (only once you're happy with the practice log):
  1. On the PC: py desk_helper.py --scorecard  should say ready (fewer than 5% wrong
     or missed locks over at least 20 locks).
  2. On the Pi, edit ~/desk-presence/config.toml: practice_mode = false
  3. sudo systemctl restart desk-presence
Live with real locking for a week before you turn on real unlocking. Then:
  1. desk-face photo-test  should refuse a photo of you, on paper and on a phone.
  2. desk-secure  closes the ways into the Pi, one question at a time, and ends with
     Wi-Fi off. Buddy doesn't ask for your PIN while the Pi is on a network.
  3. In config.toml, under [unlock]: mode = "on"  and restart as above. The PC helper
     asks for your PIN once; it is kept in the Pi's memory only.
To go back at any time: set practice_mode = true and restart, or press Ctrl+Alt+P on the
PC to pause for an hour.
"""


def run(settings: Settings, link, keyboard, *, say=print, ask=input, clock=time.monotonic,
        sleep=time.sleep, exists=os.path.exists) -> int:
    say("DESK READY: checks the cable to the PC for locking and unlocking (about a minute).\n")
    checks = [check_devices(settings, exists)]
    say(f"{checks[-1].result}: {checks[-1].name}. {checks[-1].detail}")
    if checks[-1].result == OK:
        link.start()
        checks.append(check_helper(link, clock, sleep))
        say(f"{checks[-1].result}: {checks[-1].name}. {checks[-1].detail}")
        if checks[-1].result != PROBLEM:
            checks.append(check_keys(link, keyboard, clock, sleep, say))
            say(f"{checks[-1].result}: {checks[-1].name}. {checks[-1].detail}")
            if checks[-1].result == OK:
                checks.append(check_lock(link, keyboard, clock, sleep, say, ask))
                say(f"{checks[-1].result}: {checks[-1].name}. {checks[-1].detail}")
    say("\nSUMMARY")
    for c in checks:
        say(f"  {c.result:8} {c.name}")
    say("\nSettings now:")
    for line in settings_summary(settings):
        say("  " + line)
    failed = any(c.result == PROBLEM for c in checks)
    if failed:
        say("\nFix the PROBLEM above, then run desk-ready again.")
    else:
        say(GO_LIVE)
    return 1 if failed else 0


def main(settings: Settings) -> int:
    from .helper_link import HelperLink
    from .keyboard import UsbKeyboard

    link = HelperLink(settings.helper_device, on_pause=lambda: None)
    # The real keyboard even in practice mode: you asked for these two presses by running this.
    keyboard = UsbKeyboard(settings.keyboard_device)
    return run(settings, link, keyboard)
