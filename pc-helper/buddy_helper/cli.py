"""Command-line interface and Startup installer for the Windows PC helper."""

from __future__ import annotations

import argparse
import logging
import os
import platform
import subprocess
import sys
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

from . import audio, win32
from .helper import WRITE_TIMEOUT, Helper
from .hooks import get_hook
from .protocol import (
    FOCUS_MAX_MINUTES,
    FOCUS_MIN_MINUTES,
    FOCUS_MINUTES_PATTERN,
    format_focus_start,
    validate_focus_command,
)
from .records import habits_report, hours_minutes, read_habits, read_history, scorecard

log = logging.getLogger("desk_helper")

LOG_NAME = "helper.log"
HISTORY_NAME = "history.jsonl"
HABITS_NAME = "habits.json"
FOCUS_CMD_NAME = "focus.cmd"
_DEFAULT_FOCUS = object()


def _script_path() -> Path:
    facade = sys.modules.get("desk_helper")
    if facade is not None and getattr(facade, "__file__", None):
        return Path(facade.__file__).resolve()
    return Path(__file__).resolve().parent.parent / "desk_helper.py"


def log_file() -> Path:
    here = _script_path().with_name(LOG_NAME)
    try:
        with open(here, "a", encoding="utf-8"):
            return here
    except OSError:
        folder = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "DeskPresence"
        folder.mkdir(parents=True, exist_ok=True)
        return folder / LOG_NAME


_DEFAULT_LOG_FILE = log_file


def _status_base_path() -> Path:
    """Return the helper.log path (existing or preferred) without creating files or directories."""
    if log_file is not _DEFAULT_LOG_FILE:
        return Path(log_file())
    hook = get_hook("log_file", log_file)
    if hook is not _DEFAULT_LOG_FILE:
        return Path(hook())
    here = _script_path().with_name(LOG_NAME)
    try:
        if here.exists() or here.with_name(HABITS_NAME).exists() or here.with_name(HISTORY_NAME).exists():
            return here
        fallback = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "DeskPresence" / LOG_NAME
        if (
            fallback.exists()
            or fallback.with_name(HABITS_NAME).exists()
            or fallback.with_name(HISTORY_NAME).exists()
        ):
            return fallback
    except OSError:
        pass
    return here


def _non_neg_int(entry: dict, key: str) -> int:
    value = entry.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def status_report(
    base_path: Path | None = None,
    port_name: str | None = None,
    sound_style: str | None = None,
    now: float | None = None,
) -> str:
    """Return a concise, read-only plain-English status summary without mutating disk or processes."""
    base = Path(base_path) if base_path is not None else _status_base_path()
    running = bool(get_hook("helper_is_running", win32.helper_is_running)())
    style = audio.resolve_sound_style(sound_style)
    style_desc = audio.SOUND_STYLES[style]["description"]

    if sys.platform == "win32":
        try:
            on_call = bool(get_hook("call_in_progress", win32.call_in_progress)())
        except OSError:
            on_call = False
        cues_status = "enabled (routine cues quiet on call; critical alerts active)" if on_call else "enabled"
    else:
        cues_status = "unavailable on this OS (Windows only)"

    if port_name is not None:
        port_status = f"{port_name} (from --port)"
    else:
        try:
            detected_port = get_hook("find_pi_port", win32.find_pi_port)()
        except ImportError:
            port_status = "not connected (waiting for USB data link; pyserial not installed)"
        except OSError:
            port_status = "not connected (waiting for USB data link)"
        else:
            port_status = detected_port if detected_port else "not connected (waiting for USB data link)"

    days = read_habits(base.with_name(HABITS_NAME))
    if days:
        latest_day = max(days)
        entry = days[latest_day]
        desk = _non_neg_int(entry, "desk_minutes")
        breaks = _non_neg_int(entry, "breaks")
        longest = _non_neg_int(entry, "longest_minutes")
        parts = [
            f"{hours_minutes(desk)} at desk",
            f"{breaks} break{'' if breaks == 1 else 's'}",
            f"longest {hours_minutes(longest)}",
        ]
        upright = entry.get("upright")
        if isinstance(upright, int) and not isinstance(upright, bool) and 0 <= upright <= 100:
            parts.append(f"{upright}% upright")
        habits_status = f"{latest_day} ({', '.join(parts)})"
    else:
        habits_status = "none yet"

    try:
        log_exists = base.exists()
    except OSError:
        log_exists = False

    if not log_exists:
        scorecard_status = "no log yet"
    else:
        entries = read_history(base.with_name(HISTORY_NAME))
        card = scorecard(entries, time.time() if now is None else now, days=7)
        if "Nothing yet:" in card:
            scorecard_status = "no history entries yet (last 7 days)"
        else:
            picked = [
                " ".join(line.split())
                for line in card.splitlines()
                if line.startswith(("Wrong locks", "Missed breaks", "Ready for real locking:"))
            ]
            scorecard_status = " | ".join(picked) if picked else card.splitlines()[0]

    lines = [
        "Camera Buddy PC helper status",
        f"  Background helper: {'running' if running else 'not running'}",
        f"  Sound style: {style} ({style_desc})",
        f"  Audio cues: {cues_status}",
        f"  Camera Buddy USB: {port_status}",
        f"  Latest habits: {habits_status}",
        f"  Scorecard (7d): {scorecard_status}",
    ]
    return "\n".join(lines)


def follow(path: Path, start: int, timeout: float) -> str:
    outcomes = ("Connected to the Pi", "Waiting for the Pi", "Lost the Pi", "stopped because of an error")
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        time.sleep(0.5)
        try:
            with open(path, "rb") as f:
                f.seek(start)
                chunk = f.read()
        except OSError:
            continue
        chunk = chunk[: chunk.rfind(b"\n") + 1]
        start += len(chunk)
        for line in chunk.decode("utf-8", "replace").splitlines():
            print("    " + line)
            for outcome in outcomes:
                if outcome in line:
                    return outcome
    return ""


def install(startup: Path | None = None) -> int:
    if sys.platform != "win32":
        print("The helper only runs on Windows.")
        return 1
    try:
        import serial  # noqa: F401
    except ImportError:
        print("Error: 'pyserial' is not installed. Please install it with: pip install pyserial")
        return 1
    script = _script_path()
    program = win32.windowless_python()
    try:
        win32.make_shortcut((startup or win32.startup_folder()) / win32.SHORTCUT_NAME, program, f'"{script}"', script.parent)
        print("Added the helper to your Startup apps, so it starts by itself (without a window) when you log in.")
    except (OSError, subprocess.SubprocessError) as e:
        print(f"Couldn't add the helper to your Startup apps ({e}).")
        print("After you next log in, double-click start-helper.cmd again.")
    stopped = win32.stop_running_helper()
    if stopped is False:
        print("The helper that was already running didn't stop. Restart the PC, and it starts by itself.")
        return 1
    if stopped:
        print("Stopped the copy that was already running.")
    path = log_file()
    start = path.stat().st_size
    win32.start_in_background(program, script)
    print("Started it. It says:")
    said = follow(path, start, timeout=20)
    if said == "Connected to the Pi":
        print("All set: it hears the Pi. You can close this window.")
        print("It chirps when the Pi would have locked the PC, and keeps a log in helper.log in this folder.")
    elif said == "Waiting for the Pi":
        print("It's running, and it connects by itself once the Pi is plugged in. You can close this window.")
    elif said == "Lost the Pi":
        print("It's running but can't talk to the Pi yet (see the line above). It keeps trying.")
    else:
        print("It didn't start properly, so here it is in this window instead, to show why:")
        return 1
    return 0


def uninstall(startup: Path | None = None) -> int:
    if sys.platform != "win32":
        print("The helper only runs on Windows.")
        return 1
    link = (startup or win32.startup_folder()) / win32.SHORTCUT_NAME
    stopped = win32.stop_running_helper()
    if link.exists():
        link.unlink()
        print("Took the helper out of your Startup apps.")
    if stopped is False:
        print("It didn't stop. Restarting the PC will stop it.")
        return 1
    print("Stopped it." if stopped else "It wasn't running.")
    return 0


def send_focus_cli(
    command: str,
    port_name: str | None = None,
    command_file: Path | None = None,
) -> int:
    validated = validate_focus_command(command)
    if validated is None:
        print(f"Invalid focus command: {command!r} (minutes must be 1 to {FOCUS_MAX_MINUTES}).")
        return 2
    if port_name is None and get_hook("helper_is_running", win32.helper_is_running)():
        target_file = command_file or log_file().with_name(FOCUS_CMD_NAME)
        tmp_file = target_file.with_name(target_file.name + ".tmp")
        try:
            tmp_file.write_text(validated + "\n", encoding="ascii")
            os.replace(tmp_file, target_file)
        except OSError as e:
            try:
                tmp_file.unlink(missing_ok=True)
            except OSError:
                pass
            print(f"Could not pass the focus command to the running helper: {e}")
            return 1
        print(f"Sent to the running helper: {validated}")
        return 0
    try:
        import serial
    except ImportError:
        print("Error: 'pyserial' is not installed. Please install it with: pip install pyserial")
        return 1
    target_port = port_name or get_hook("find_pi_port", win32.find_pi_port)()
    if target_port is None:
        print("Could not find the Pi's USB port (use --port COMx if it uses another port).")
        return 1
    try:
        with serial.Serial(target_port, timeout=0.5, write_timeout=WRITE_TIMEOUT) as port:
            port.write((validated + "\n").encode("ascii"))
    except (OSError, serial.SerialException) as e:
        print(f"Could not send focus command on {target_port}: {e}")
        return 1
    print(f"Sent to the Pi on {target_port}: {validated}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Desk presence PC helper")
    parser.add_argument("--port", help="COM port of the Pi, for example COM5 (found automatically if left out)")
    parser.add_argument("--status", action="store_true", help="show helper, audio, USB port, habits, and scorecard status")
    parser.add_argument("--install", action="store_true", help="start it in the background now and at every login")
    parser.add_argument("--uninstall", action="store_true", help="stop it, and stop it starting at login")
    parser.add_argument(
        "--sounds", nargs="?", const="all", metavar="NAME",
        help="play all of Buddy's sounds (or one named sound), with what each means",
    )
    parser.add_argument(
        "--sound-style", choices=tuple(audio.SOUND_STYLES), default=None,
        help=f"sound style ({', '.join(audio.SOUND_STYLES)}; default: {audio.SOUND_DEFAULT_STYLE}, or {audio.SOUND_STYLE_ENV})",
    )
    parser.add_argument("--scorecard", nargs="?", type=int, const=7, metavar="DAYS",
                        help="grade the locks and breaks of the last few days (7 if not given)")
    focus_group = parser.add_mutually_exclusive_group()
    focus_group.add_argument(
        "--focus", nargs="?", const=_DEFAULT_FOCUS, default=None, metavar="MIN",
        help=f"start a Pomodoro focus timer on the Pi ({FOCUS_MIN_MINUTES}-{FOCUS_MAX_MINUTES} minutes, or Pi default)",
    )
    focus_group.add_argument("--focus-stop", action="store_true", help="stop the Pomodoro focus timer on the Pi")
    parser.add_argument("--habits", "--summary", nargs="?", type=int, const=7, metavar="DAYS",
                        help="your desk time, breaks and posture over the last few days (7 if not given)")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.status:
        print(status_report(port_name=args.port, sound_style=args.sound_style))
        return 0
    if args.sounds is not None:
        if args.sounds != "all" and args.sounds not in audio.SOUNDS:
            parser.error(f"unknown sound {args.sounds!r}; choose from: {', '.join(audio.SOUNDS)}")
        audio.play_all_sounds(name=None if args.sounds == "all" else args.sounds, style=args.sound_style)
        return 0
    if args.sound_style is not None:
        audio.set_sound_style(args.sound_style)
    if args.scorecard is not None:
        if args.scorecard < 1:
            parser.error("--scorecard DAYS must be at least 1")
        print(scorecard(read_history(log_file().with_name(HISTORY_NAME)), time.time(), args.scorecard))
        return 0
    if args.focus is not None:
        if args.focus is _DEFAULT_FOCUS:
            command = "FOCUS START"
        else:
            if not FOCUS_MINUTES_PATTERN.fullmatch(args.focus):
                print(f"Focus minutes must be a whole number from {FOCUS_MIN_MINUTES} to {FOCUS_MAX_MINUTES}.")
                return 2
            command = format_focus_start(int(args.focus))
            if command is None:
                print(f"Focus minutes must be a whole number from {FOCUS_MIN_MINUTES} to {FOCUS_MAX_MINUTES}.")
                return 2
        return send_focus_cli(command, port_name=args.port)
    if args.focus_stop:
        return send_focus_cli("FOCUS STOP", port_name=args.port)
    if args.habits is not None:
        days = read_habits(log_file().with_name(HABITS_NAME))
        print(habits_report(days, time.strftime("%Y-%m-%d"), max(1, args.habits)))
        return 0
    if args.install:
        return install()
    if args.uninstall:
        return uninstall()

    handlers: list[logging.Handler] = [
        RotatingFileHandler(log_file(), maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    ]
    if sys.stdout is not None:
        handlers.append(logging.StreamHandler(sys.stdout))
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=handlers,
    )

    stop = win32.StopSignal()
    if stop.other_copy_running:
        log.info("The helper is already running, so this copy is closing")
        return 0
    log.info("Helper started (Python %s at %s)", platform.python_version(), sys.executable)
    try:
        base = log_file()
        Helper(
            args.port,
            stop,
            history=base.with_name(HISTORY_NAME),
            habits=base.with_name(HABITS_NAME),
            command_file=base.with_name(FOCUS_CMD_NAME),
        ).run()
    except KeyboardInterrupt:
        log.info("Stopped")
    except Exception:
        log.exception("The helper stopped because of an error")
        return 1
    return 0
