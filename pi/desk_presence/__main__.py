"""Command line: `python3 -m desk_presence run|camera-test|hands-test|macro-test|gesture-test|check|oled-test|face|log`."""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import time

from . import config, events


def main() -> None:
    parser = argparse.ArgumentParser(prog="desk_presence")
    parser.add_argument("--config", help="path to your settings file (TOML)")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("run", help="watch the desk and lock the PC when you leave")
    sub.add_parser("camera-test", help="print what the camera sees, press nothing")
    sub.add_parser("hands-test", help="print the hands and hand signs the Pi sees, press nothing")
    sub.add_parser("macro-test", help="test steady finger-count air macros live, press nothing")
    sub.add_parser("gesture-test", help="print wrist scores, motion and gestures live, press nothing")
    sub.add_parser("oled-test", help="test OLED text and borders without camera or keyboard access")
    sub.add_parser("check", help="guided check of the power, keyboard mode and camera (desk-check runs this)")
    face = sub.add_parser("face", help="enroll your face and test face unlock (desk-face runs this)")
    face.add_argument(
        "action", nargs="?", default="auto", choices=["auto", "enroll", "add", "test", "photo-test", "forget"],
        help="auto (the default) enrolls you if you aren't yet, then tests",
    )
    sub.add_parser("log", help="summarize the event log")
    args = parser.parse_args()

    # The check talks to you on screen, so it keeps the camera's own messages quiet.
    level = logging.WARNING if args.command in ("check", "face") else logging.INFO
    logging.basicConfig(level=level, format="%(asctime)s %(message)s")
    settings = config.load(args.config)

    if args.command == "log":
        print(events.summarize(settings.event_log))
        return

    if args.command == "oled-test":
        from .display import oled_test

        raise SystemExit(oled_test(settings.display))

    if args.command == "face":
        from . import facecheck

        code = facecheck.main(settings, args.action)
        sys.stdout.flush()
        # Don't wait for the camera's background threads to wind down.
        os._exit(code)

    from .display import Display

    def stop(signum, frame):
        raise SystemExit(0)  # let finally clear the OLED on systemctl stop

    signal.signal(signal.SIGTERM, stop)
    display = Display(settings.display, settings.practice_mode).start()
    failed = False
    try:
        if args.command == "check":
            from . import check

            code = check.main(settings, display=display)
        else:
            run_camera(settings, args.command, display)
    except Exception:
        failed = True
        display.camera_error()
        raise
    finally:
        display.close(clear=not failed)
    if args.command == "check":
        sys.stdout.flush()
        os._exit(code)


def format_gesture_status(person, detector, now: float, fired: str | None = None) -> str:
    """One compact diagnostic line for `gesture-test` (no images or secrets)."""
    if person is None:
        wrists = "L- R-"
    else:
        wrists = f"L{person.keypoints[9][2]:.2f} R{person.keypoints[10][2]:.2f}"
    m = detector.motion
    motion = f"L{m.last_moving[0]*100:.1f}% R{m.last_moving[1]*100:.1f}% F{m.last_face_share*100:.1f}%"
    holding = detector.progress(now)
    hold = f"{holding[0]}:{holding[1]*100:.0f}%" if holding else "-"
    turns = len(detector.turns[0]) + len(detector.turns[1]) + len(m.turns[0]) + len(m.turns[1])
    tag = f"  FIRED={fired}" if fired else ""
    return (
        f"{time.strftime('%H:%M:%S')}  wrists=({wrists}) motion=({motion}) "
        f"pose={detector.pose or '-'} hold={hold} turns={turns}{tag}"
    )


def run_camera(settings, command, display) -> None:
    # Called only after the display worker starts, including during model upload.
    from .camera import PoseCamera

    camera = PoseCamera(settings.camera_model, rotate=settings.camera_rotate)
    if command == "hands-test":
        hands_test(settings, camera)
        return
    if command == "macro-test":
        macro_test(settings, camera)
        return
    if command == "gesture-test":
        from .display import observed
        from .gestures import GestureDetector
        from .pose import merged, same_person
        from .presence import PresenceTracker, State

        tracker = PresenceTracker(settings.presence, settings.second_person)
        detector = GestureDetector(settings.gestures, settings.presence.min_keypoint_score)
        last = 0.0
        for frame in camera.frames(wants_images=lambda: settings.gestures.enabled and settings.gestures.motion_wave):
            obs = tracker.update(frame)
            bodies = tracker.bodies(frame) if obs.state is not State.TOO_DARK else []
            person = None
            if bodies:
                score = settings.presence.min_keypoint_score
                copies = [p for p in frame.people if p is not bodies[0] and same_person(p, bodies[0], score)]
                person = merged(bodies[0], copies)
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
    app.run(camera.frames(wants_images=lambda: app.wants_images))


def format_hands_status(reading, *, macro_progress=None, macro_fired=None) -> str:
    """One compact diagnostic line for `hands-test` (no images or secrets)."""
    parts = []
    for h in reading.hands:
        fingers = f" fingers={h.fingers}" if h.fingers is not None else ""
        parts.append(f"{h.sign or 'hand'} ({h.score:.2f}){fingers} at x={h.x:.2f} y={h.y:.2f}")
    text = ", ".join(parts) or "no hands"
    roi = f"{reading.roi_hit_rate * 100:.0f}%({reading.roi_hits}/{reading.roi_attempts})"
    skip = f"{reading.gate_skip_rate * 100:.0f}%({reading.gate_skips}/{reading.gate_checks})"
    extra = ""
    if macro_fired is not None:
        extra = f"  WOULD_MACRO={macro_fired.fingers}f:{macro_fired.action}"
    elif macro_progress is not None:
        extra = f"  macro={macro_progress.fingers}f:{macro_progress.action}({round(macro_progress.progress * 100)}%)"
    return f"{time.strftime('%H:%M:%S')}  {text}  [fps={reading.fps:.1f} roi={roi} skip={skip}]{extra}"


def format_macro_status(reading, progress=None, fired=None) -> str:
    """One compact diagnostic line for `macro-test` (no images or secrets)."""
    from .air_macros import format_progress_bar

    if reading is None:
        hand_text = "hand tracker warming up"
    elif not reading.hands:
        hand_text = "no hands"
    else:
        hand_text = ", ".join(
            f"{h.fingers if h.fingers is not None else '?'}f"
            f"{'(' + h.sign + ')' if h.sign else ''}@y={h.y:.2f}"
            for h in reading.hands
        )
    if fired is not None:
        status = f"WOULD_MACRO {fired.fingers}f -> {fired.action} ({fired.held_seconds:.2f}s)"
    elif progress is not None:
        status = f"hold {format_progress_bar(progress)}"
    else:
        status = "idle"
    fps = reading.fps if reading is not None else 0.0
    return f"{time.strftime('%H:%M:%S')}  hands=({hand_text})  {status}  [fps={fps:.1f}]"


def hands_test(settings, camera) -> None:
    """Prints what hand tracking sees, twice a second. Ctrl+C stops it."""
    from .air_macros import AirMacroDetector
    from .hands import build
    from .pose import merged, same_person
    from .presence import PresenceTracker, State

    g = settings.gestures
    tracker = build(g, min_pose_score=settings.presence.min_keypoint_score) if g.hand_tracking else None
    if tracker is None:
        print("Hand tracking is switched off in the settings ([gestures] hand_tracking).")
        return
    presence = PresenceTracker(settings.presence, settings.second_person)
    blocked_signs = frozenset(
        sign for sign in ("thumbs_up", "palm", "point", "victory")
        if g.enabled and getattr(g, sign, False)
    )
    macros = AirMacroDetector(
        settings.air_macros,
        global_practice_mode=True,
        min_sign_score=g.min_sign_score,
        blocked_signs=blocked_signs,
    )
    print("Hold a hand up to the camera: open palm, fist, thumbs up or down, a finger")
    print("pointing up, a peace sign, or 0-5 fingers. Ctrl+C stops. Nothing is pressed or saved.")
    last = 0.0
    try:
        for frame in camera.frames(wants_images=lambda: True):
            obs = presence.update(frame)
            bodies = presence.bodies(frame) if obs.state is not State.TOO_DARK else []
            person = None
            if bodies:
                score = settings.presence.min_keypoint_score
                copies = [p for p in frame.people if p is not bodies[0] and same_person(p, bodies[0], score)]
                person = merged(bodies[0], copies)
            tracker.show(frame.image, person=person)
            reading = tracker.reading()
            fired = None
            if obs.state is State.TOO_DARK:
                macros.reset()
            elif reading is not None:
                fired = macros.update(reading if person is not None else None, frame.time)
            if fired is None and frame.time - last < 0.5:
                continue
            last = frame.time
            if reading is None:
                print(f"{time.strftime('%H:%M:%S')}  hand tracking not ready: {tracker.why_not or 'loading the model'}")
                if not tracker.running and tracker.why_not:
                    return
                continue
            print(format_hands_status(reading, macro_progress=macros.progress(frame.time), macro_fired=fired))
    finally:
        tracker.stop()


def macro_test(settings, camera) -> None:
    """Prints live air-macro finger holds and progress bars. Always practice-only."""
    from .air_macros import AirMacroDetector
    from .hands import build
    from .pose import merged, same_person
    from .presence import PresenceTracker, State

    g = settings.gestures
    tracker = build(g, min_pose_score=settings.presence.min_keypoint_score) if g.hand_tracking else None
    if tracker is None:
        print("Hand tracking is switched off in the settings ([gestures] hand_tracking).")
        return
    presence = PresenceTracker(settings.presence, settings.second_person)
    blocked_signs = frozenset(
        sign for sign in ("thumbs_up", "palm", "point", "victory")
        if g.enabled and getattr(g, sign, False)
    )
    macros = AirMacroDetector(
        settings.air_macros,
        global_practice_mode=True,
        min_sign_score=g.min_sign_score,
        blocked_signs=blocked_signs,
    )
    mapped = ", ".join(f"{k}f={v}" for k, v in sorted(macros.action_map.items())) or "none"
    print(f"Air macro test (practice only; nothing is pressed or saved). Mapped: {mapped}")
    print("Raise one hand above the desk and hold a mapped finger count still. Ctrl+C stops.")
    last = 0.0
    try:
        for frame in camera.frames(wants_images=lambda: True):
            obs = presence.update(frame)
            bodies = presence.bodies(frame) if obs.state is not State.TOO_DARK else []
            person = None
            if bodies:
                score = settings.presence.min_keypoint_score
                copies = [p for p in frame.people if p is not bodies[0] and same_person(p, bodies[0], score)]
                person = merged(bodies[0], copies)
            tracker.show(frame.image, person=person)
            reading = tracker.reading()
            fired = None
            if obs.state is State.TOO_DARK:
                macros.reset()
            elif reading is not None:
                fired = macros.update(reading if person is not None else None, frame.time)
            if fired is None and frame.time - last < 0.2:
                continue
            last = frame.time
            if reading is None:
                print(f"{time.strftime('%H:%M:%S')}  hand tracking not ready: {tracker.why_not or 'loading the model'}")
                if not tracker.running and tracker.why_not:
                    return
                continue
            print(format_macro_status(reading, macros.progress(frame.time), fired))
    finally:
        tracker.stop()

if __name__ == "__main__":
    main()
