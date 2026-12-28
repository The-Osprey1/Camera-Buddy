"""Command line: `python3 -m desk_presence run|camera-test|gesture-test|hands-test|webcam-test|cards-test|macro-test|objects-test|wellness-test|ble-test|check|oled-test|face|log|health|habits|posture-calibrate|body-test|ready`."""

from __future__ import annotations

import argparse
import io
import json
import logging
import os
import signal
import sys
import time

from . import config, events
from .cli import (
    cards_test,
    cards_test_image,
    format_card_status,
    format_gesture_status,
    format_hands_status,
    format_macro_status,
    format_object_status,
    format_wellness_status,
    hands_test,
    macro_test,
    objects_test,
    webcam_camera_test,
    wellness_test,
)


class GracefulStop(KeyboardInterrupt):
    """Raised on SIGTERM in run mode so finally blocks release keys, stop workers, and clear the OLED."""


def _make_sigterm_handler():
    stopping = False

    def _handler(signum, frame) -> None:
        nonlocal stopping
        if stopping:
            return
        stopping = True
        raise GracefulStop(f"SIGTERM ({signum})")

    return _handler


def _on_exit_signal(signum, frame) -> None:
    raise SystemExit(0)


def _on_sighup(signum, frame) -> None:
    msg = b"Received SIGHUP; continuing (restart desk-presence to reload config)\n"
    try:
        os.write(sys.stderr.fileno(), msg)
    except (AttributeError, io.UnsupportedOperation, OSError, ValueError):
        pass


def install_signal_handlers(command: str) -> None:
    if hasattr(signal, "SIGTERM"):
        handler = _make_sigterm_handler() if command == "run" else _on_exit_signal
        signal.signal(signal.SIGTERM, handler)
    if command == "run" and hasattr(signal, "SIGHUP"):
        signal.signal(signal.SIGHUP, _on_sighup)


def main() -> None:
    parser = argparse.ArgumentParser(prog="desk_presence")
    parser.add_argument("--config", help="path to your settings file (TOML)")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("run", help="watch the desk and lock the PC when you leave")
    sub.add_parser("camera-test", help="print what the camera sees, press nothing")
    sub.add_parser("hands-test", help="print the hands and hand signs the Pi sees, press nothing")
    sub.add_parser("macro-test", help="test steady finger-count air macros live, press nothing")
    sub.add_parser("objects-test", help="print the desk objects, latency and FPS the Pi sees, press nothing")
    sub.add_parser("wellness-test", help="print blink rate, 20-20-20 timer, yawns and drowsiness live, press nothing")
    sub.add_parser("gesture-test", help="print wrist scores, motion and gestures live, press nothing")
    wt = sub.add_parser("webcam-test", help="dry-run AI auto-framing crop math without opening /dev/video*")
    wt.add_argument(
        "--camera", action="store_true",
        help="read live poses from the Pi camera in dry-run mode (still opens no /dev/video*)",
    )
    cards_p = sub.add_parser("cards-test", help="scan desk action cards live (or from an image file), press nothing")
    cards_p.add_argument("--image", help="optional path to a PNG/JPG card image to test offline without a camera")
    sub.add_parser("oled-test", help="test OLED text and borders without camera or keyboard access")
    os_p = sub.add_parser("oled-showcase", help="cycle through all modular OLED HUD screens on the display")
    os_p.add_argument("--seconds", type=float, default=3.5, help="seconds to show each screen (default 3.5)")
    os_p.add_argument("--loops", type=int, default=1, help="number of full passes (default 1)")
    os_p.add_argument("--screens", help="optional comma-separated list of screen names")
    ble = sub.add_parser("ble-test", help="check offline Bluetooth phone proximity, press nothing")
    ble.add_argument("--mac", help="phone Bluetooth MAC address (defaults to [ble] device_mac in config)")
    ble.add_argument("--once", action="store_true", help="run one Bluetooth check and exit")
    sub.add_parser("check", help="guided check of the power, keyboard mode and camera (desk-check runs this)")
    body_test = sub.add_parser("body-test", help="try the version 3 motors, light ring, speaker and touch pad (desk-body runs this)")
    body_test.add_argument("part", nargs="?", choices=["ring"], help="try only this part (desk-body ring)")
    sub.add_parser("ready", help="splitter-day check: the PC hears the Pi and gets its keys (desk-ready runs this)")
    face = sub.add_parser("face", help="enroll your face and test face unlock (desk-face runs this)")
    face.add_argument(
        "action", nargs="?", default="auto", choices=["auto", "enroll", "add", "test", "photo-test", "bench", "forget"],
        help="auto (the default) enrolls you if you aren't yet, then tests",
    )
    sub.add_parser("log", help="summarize the event log")
    health = sub.add_parser("health", help="show Pi runtime health and readiness without camera or network access")
    health.add_argument("--json", action="store_true", help="print health telemetry as JSON")
    habits = sub.add_parser("habits", help="your desk time, breaks and posture, day by day")
    habits.add_argument("days", nargs="?", type=int, default=7, help="how many days (7 if not given)")
    sub.add_parser(
        "posture-calibrate",
        help="guided offline posture calibration using keypoints only (no images saved)",
    )
    args = parser.parse_args()

    level = logging.WARNING if args.command in ("check", "face", "ready", "body-test") else logging.INFO
    logging.basicConfig(level=level, format="%(asctime)s %(message)s")
    settings = config.load(args.config)

    if args.command == "log":
        print(events.summarize(settings.event_log))
        return
    if args.command == "health":
        from . import linux_runtime

        data = linux_runtime.collect_health(settings)
        print(json.dumps(data, indent=2) if args.json else linux_runtime.format_health(data))
        return
    if args.command == "body-test":
        from . import body

        raise SystemExit(body.try_parts(settings, only=args.part))
    if args.command == "ready":
        from . import ready

        raise SystemExit(ready.main(settings))
    if args.command == "habits":
        from .habits import report

        print(report(settings.habits, max(1, args.days)))
        return
    if args.command == "oled-test":
        from .display import oled_test

        raise SystemExit(oled_test(settings.display))
    if args.command == "oled-showcase":
        from .display import oled_showcase

        picked = args.screens.split(",") if args.screens else None
        raise SystemExit(oled_showcase(settings.display, screens=picked, seconds_per_screen=args.seconds, loops=args.loops))
    if args.command == "webcam-test" and not args.camera:
        from .webcam import webcam_test

        raise SystemExit(webcam_test(settings.webcam))
    if args.command == "cards-test" and args.image:
        raise SystemExit(cards_test_image(args.image))
    if args.command == "ble-test":
        from .ble_presence import ble_test

        raise SystemExit(ble_test(settings.ble, mac=args.mac, once=args.once))
    if args.command == "face":
        from . import facecheck

        code = facecheck.main(settings, args.action)
        sys.stdout.flush()
        os._exit(code)

    from .display import Display

    install_signal_handlers(args.command)
    # Keep 2 positional args for Display so test monkeypatches (`lambda *args: screen`) pass cleanly.
    display = Display(settings.display, settings.practice_mode)
    if hasattr(display, "configure_mind"):
        display.configure_mind(settings.mind)
    display = display.start()
    failed = False
    try:
        if args.command == "check":
            from . import check

            code = check.main(settings, display=display)
        else:
            run_camera(settings, args.command, display)
    except GracefulStop:
        logging.info("Received SIGTERM; shutting down cleanly.")
    except Exception:
        failed = True
        display.camera_error()
        raise
    finally:
        display.close(clear=not failed)
    if args.command == "check":
        sys.stdout.flush()
        os._exit(code)


def run_camera(settings, command, display) -> None:
    from .camera import PoseCamera

    cam_kwargs: dict[str, object] = {
        "rotate": settings.camera_rotate,
        "low_light_isp": settings.camera.low_light_isp,
        "low_light_ev_boost": settings.camera.low_light_ev_boost,
    }
    if settings.camera.dual_stream:
        cam_kwargs["dual_stream"] = True
        cam_kwargs["highres_size"] = tuple(settings.camera.highres_size)
    camera = PoseCamera(settings.camera_model, **cam_kwargs)
    if command == "hands-test":
        hands_test(settings, camera)
        return
    if command == "webcam-test":
        webcam_camera_test(settings, camera, display)
        return
    if command == "cards-test":
        cards_test(settings, camera, display)
        return
    if command == "macro-test":
        macro_test(settings, camera)
        return
    if command == "objects-test":
        objects_test(settings, camera)
        return
    if command == "wellness-test":
        wellness_test(settings, camera)
        return
    if command == "posture-calibrate":
        from . import habits

        raise SystemExit(habits.run_posture_calibration(
            settings.habits, camera, min_score=settings.presence.min_keypoint_score
        ))
    if command == "gesture-test":
        from .cli import _merged_person
        from .display import observed
        from .gestures import GestureDetector
        from .presence import PresenceTracker

        tracker = PresenceTracker(settings.presence, settings.second_person)
        detector = GestureDetector(settings.gestures, settings.presence.min_keypoint_score)
        last = 0.0
        for frame in camera.frames(wants_images=lambda: settings.gestures.enabled and settings.gestures.motion_wave):
            obs = tracker.update(frame)
            person = _merged_person(tracker, frame, obs, settings.presence.min_keypoint_score)
            fired = detector.update(person, frame.time, frame.image)
            holding = detector.progress(frame.time)
            display.publish(observed(
                frame, obs, tracker, practice=settings.practice_mode,
                instruction="GESTURE TEST: NO KEYS", face="FACE NOT CHECKED",
                holding=holding[0] if holding else "", hold=holding[1] if holding else 0.0,
                wave_hint=detector.wave_started(frame.time),
            ))
            if fired or frame.time - last >= 0.25:
                last = frame.time
                print(format_gesture_status(person, detector, frame.time, fired))
        return
    if command == "camera-test":
        from .display import observed
        from .presence import PresenceTracker

        tracker = PresenceTracker(settings.presence, settings.second_person)
        last = 0.0
        for frame in camera.frames():
            obs = tracker.update(frame)
            display.publish(observed(
                frame, obs, tracker, practice=settings.practice_mode,
                instruction="CAMERA TEST: NO KEYS", face="FACE NOT CHECKED",
            ))
            if frame.time - last >= 1:
                last = frame.time
                score = settings.presence.min_keypoint_score
                bodies = tracker.bodies(frame)
                sizes = [round(b.area(score), 3) for b in bodies]
                at = [tuple(round(v, 2) for v in b.middle(score)) for b in bodies]
                brightness = "?" if frame.lux is None else round(frame.lux)
                print(
                    f"{time.strftime('%H:%M:%S')}  {obs.state.value:<9} people={len(bodies)} "
                    f"(model saw {len(frame.people)}) sizes={sizes} at={at} "
                    f"brightness={brightness} second_person={obs.second_person}"
                )
        return

    from .app import build

    app = build(settings, display=display)
    if settings.practice_mode:
        logging.info("Practice mode: no keys will be pressed. See the log with `log`.")
    if settings.camera.dual_stream:
        app.run(camera.frames(wants_images=lambda: app.wants_images, wants_highres=lambda: app.wants_highres))
    else:
        app.run(camera.frames(wants_images=lambda: app.wants_images))


if __name__ == "__main__":
    main()
