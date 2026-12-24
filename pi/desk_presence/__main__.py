"""Command line: `python3 -m desk_presence run|camera-test|gesture-test|hands-test|webcam-test|cards-test|macro-test|objects-test|wellness-test|ble-test|check|oled-test|face|log|health|habits`."""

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
    raise SystemExit(0)  # let finally clear the OLED on systemctl stop


def _on_sighup(signum, frame) -> None:
    # Write directly to stderr fd to stay async-signal-safe (avoids logging._lock).
    msg = b"Received SIGHUP; continuing (restart desk-presence to reload config)\n"
    try:
        os.write(sys.stderr.fileno(), msg)
    except (AttributeError, io.UnsupportedOperation, OSError, ValueError):
        pass


def install_signal_handlers(command: str) -> None:
    """Register SIGTERM (and SIGHUP in run mode) when supported by the OS."""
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
    args = parser.parse_args()

    # The check talks to you on screen, so it keeps the camera's own messages quiet.
    level = logging.WARNING if args.command in ("check", "face", "ready", "body-test") else logging.INFO
    logging.basicConfig(level=level, format="%(asctime)s %(message)s")
    settings = config.load(args.config)

    if args.command == "log":
        print(events.summarize(settings.event_log))
        return

    if args.command == "health":
        from . import linux_runtime

        data = linux_runtime.collect_health(settings)
        if args.json:
            print(json.dumps(data, indent=2))
        else:
            print(linux_runtime.format_health(data))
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
        # Don't wait for the camera's background threads to wind down.
        os._exit(code)

    from .display import Display

    install_signal_handlers(args.command)
    display = Display(settings.display, settings.practice_mode).start()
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

    cam_kwargs: dict[str, object] = {"rotate": settings.camera_rotate}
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
    if settings.camera.dual_stream:
        app.run(camera.frames(wants_images=lambda: app.wants_images, wants_highres=lambda: app.wants_highres))
    else:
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


def format_object_status(detections, confirmed, stats, now_str: str | None = None) -> str:
    """One compact diagnostic line for `objects-test` (no images or secrets)."""
    stamp = time.strftime("%H:%M:%S") if now_str is None else now_str
    raw = ", ".join(
        f"{d.label} ({d.score:.2f} @ {d.center[0]:.2f},{d.center[1]:.2f})" for d in detections
    ) or "none"
    conf = ", ".join(sorted(confirmed)) or "none"
    last_ms = "-" if stats.last_ms is None else f"{stats.last_ms:.1f}ms"
    avg_ms = "-" if stats.avg_ms is None else f"{stats.avg_ms:.1f}ms"
    return (
        f"{stamp}  objects=[{raw}] confirmed=[{conf}] "
        f"latency={last_ms} avg={avg_ms} fps={stats.fps:.2f} frames={stats.frames}"
    )


def objects_test(settings, camera) -> None:
    """Prints detected desk objects, latency and FPS. Ctrl+C stops it."""
    from .objects import DeskObjectMonitor, build

    tracker = build(settings.objects)
    if tracker is None:
        print("Desk object detection is switched off in the settings ([objects] enabled).")
        return
    monitor = DeskObjectMonitor(settings.objects)
    print("Show a cell phone, cup, bottle or book to the camera. Ctrl+C stops. Nothing is pressed or saved.")
    last = float("-inf")
    try:
        for frame in camera.frames(wants_images=lambda: True):
            tracker.show(frame.image)
            seq, seen = tracker.latest()
            if seen is None:
                if frame.time - last >= 0.5:
                    last = frame.time
                    print(
                        f"{time.strftime('%H:%M:%S')}  desk objects not ready: "
                        f"{tracker.why_not or 'loading the model'}"
                    )
                if not tracker.running and tracker.why_not:
                    return
                continue
            confirmed = monitor.ingest(seen, frame.time, seq=seq)
            if frame.time - last < 0.5:
                continue
            last = frame.time
            print(format_object_status(seen, confirmed, tracker.stats()))
    finally:
        stats = tracker.stats()
        tracker.stop()
        if stats.frames > 0:
            avg = "-" if stats.avg_ms is None else f"{stats.avg_ms:.1f}ms"
            print(f"Summary: frames={stats.frames} avg_latency={avg} effective_fps={stats.fps:.2f}")


def format_wellness_status(reading, snapshot, decisions=(), now_str: str | None = None) -> str:
    """One compact diagnostic line for `wellness-test` (numbers only, no images or secrets)."""
    stamp = time.strftime("%H:%M:%S") if now_str is None else now_str
    if reading is None:
        face_str = "no face"
    else:
        face_str = (
            f"blink=({reading.blink_left:.2f},{reading.blink_right:.2f}) "
            f"jaw={reading.jaw_open:.2f} smile={reading.smile:.2f}"
        )
    bpm = "-" if snapshot.blinks_per_minute is None else f"{snapshot.blinks_per_minute:.1f}"
    perclos = "-" if snapshot.perclos is None else f"{snapshot.perclos * 100:.0f}%"
    stare = f"{snapshot.screen_stare_seconds:.0f}s"
    tags = f"  events=[{', '.join(d.action for d in decisions)}]" if decisions else ""
    return (
        f"{stamp}  {face_str}  "
        f"[blinks={snapshot.total_blinks} bpm={bpm} stare={stare} "
        f"perclos={perclos} yawns={snapshot.yawns_in_window}]{tags}"
    )


def wellness_test(settings, camera) -> None:
    """Prints live blink, eye-rest, yawn and drowsiness numbers. Ctrl+C stops it."""
    from . import expressions
    from .expressions import head_box
    from .presence import PresenceTracker, State
    from .wellness import WellnessMonitor

    tracker = expressions.build(settings.expressions, settings.gestures.hand_python)
    if tracker is None:
        print("Face expressions are switched off in the settings ([expressions] enabled).")
        return
    if not settings.wellness.enabled:
        print("Wellness tracking is switched off in the settings ([wellness] enabled).")
        return
    presence = PresenceTracker(settings.presence, settings.second_person)
    monitor = WellnessMonitor(settings.wellness)
    print("Blink, yawn, or look away from the screen to check wellness numbers. Ctrl+C stops. Nothing is pressed or saved.")
    last = float("-inf")
    try:
        for frame in camera.frames(wants_images=lambda: True):
            obs = presence.update(frame)
            reading = None
            if obs.state is State.SEATED and frame.image is not None:
                bodies = presence.bodies(frame)
                if bodies:
                    height, width = frame.image.shape[:2]
                    box = head_box(bodies[0], width, height, settings.presence.min_keypoint_score)
                    tracker.show(frame.image, box, frame.time)
                reading = tracker.reading(frame.time)
            if not tracker.running and tracker.why_not:
                print(f"{time.strftime('%H:%M:%S')}  face reader not ready: {tracker.why_not}")
                return
            _, decisions = monitor.step(
                obs,
                reading,
                want_faces=False,
                paused=False,
                pc_locked=False,
                global_practice=True,
                sensor_available=tracker.active,
            )
            if decisions or frame.time - last >= 0.5:
                last = frame.time
                print(format_wellness_status(reading, monitor.snapshot(frame.time), decisions))
    finally:
        tracker.stop()


def webcam_camera_test(settings, camera, display) -> None:
    """Live camera dry-run of Center-Stage framing (opens no /dev/video*, saves no frames)."""
    from dataclasses import replace

    from .display import observed
    from .presence import PresenceTracker, State
    from .webcam import WebcamController, format_webcam_status

    tracker = PresenceTracker(settings.presence, settings.second_person)
    dry = replace(settings.webcam, enabled=True, practice_mode=True)
    controller = WebcamController(
        dry, global_practice_mode=True, min_keypoint_score=settings.presence.min_keypoint_score,
    )
    print("Webcam dry-run with live poses (no /dev/video* opened, no frames saved). Ctrl+C stops.")
    last = 0.0
    try:
        for frame in camera.frames():
            obs = tracker.update(frame)
            bodies = tracker.bodies(frame) if obs.state is not State.TOO_DARK else []
            step = controller.step(frame, obs, bodies, paused=False)
            display.publish(observed(
                frame, obs, tracker, practice=settings.practice_mode,
                instruction="WEBCAM DRY RUN", face="FACE NOT CHECKED",
                webcam_live=False,
            ))
            if frame.time - last >= 0.5:
                last = frame.time
                print(f"{time.strftime('%H:%M:%S')}  {format_webcam_status(step, len(bodies))}")
    finally:
        controller.close()


def format_card_status(scanner, now: float, triggered=None) -> str:
    """One compact diagnostic line for `cards-test` (no images or secrets)."""
    seen = scanner.last_detection
    seen_text = f"{seen.token}({seen.source})" if seen is not None else "-"
    cand, count = scanner.streak
    streak_text = f"{cand}:{count}/{scanner.settings.confirm_frames}" if cand else "-"
    cd = f" cooldown={scanner.cooldown_remaining(seen.token, now):.1f}s" if seen is not None and scanner.cooldown_remaining(seen.token, now) > 0 else ""
    tag = f"  TRIGGERED={triggered.token}" if triggered is not None else ""
    return f"{time.strftime('%H:%M:%S')}  seen={seen_text} streak={streak_text}{cd}{tag}"


def cards_test_image(image_path: str) -> int:
    """Offline single-image check for `cards-test --image <file>` (no camera or network)."""
    import numpy as np
    from PIL import Image

    from .cards import CARDS_BY_TOKEN, CardDecoder, decode_all_fiducials

    try:
        with Image.open(image_path) as img:
            arr = np.asarray(img.convert("RGB"))
    except (OSError, ValueError) as e:
        print(f"Could not open image {image_path}: {e}")
        return 1

    decoder = CardDecoder()
    det = decoder.decode(arr)
    if det is not None:
        spec = CARDS_BY_TOKEN[det.token]
        print(f"Detected card: {det.token} ({spec.title}) via {det.source}")
        return 0

    all_found = decode_all_fiducials(arr)
    if all_found:
        print(f"Detected {len(all_found)} cards in sheet/image:")
        for item in all_found:
            spec = CARDS_BY_TOKEN[item.token]
            print(f"  {item.token:<16} {spec.title} (ID {item.marker_id})")
        return 0

    print("No allowlisted BUDDY desk action card detected.")
    return 1


def cards_test(settings, camera, display) -> None:
    """Live offline desk card scanner test. Ctrl+C stops. Never triggers actions or presses keys."""
    from .cards import CardScanner
    from .display import observed
    from .presence import PresenceTracker

    tracker = PresenceTracker(settings.presence, settings.second_person)
    scanner = CardScanner(settings.cards)
    print("Hold a printable Camera Buddy desk card steadily in view for ~2 seconds.")
    print("Ctrl+C stops. Practice/read-only test: nothing is executed, pressed, or saved.")
    last_print = float("-inf")
    last_action = ("", 0.0)
    for frame in camera.frames(wants_images=lambda: True):
        obs = tracker.update(frame)
        triggered = scanner.scan(frame.image, frame.time)
        if triggered is not None:
            last_action = (f"CARD {triggered.action.upper()}", frame.time + 3.0)
        display.publish(observed(
            frame, obs, tracker, practice=True,
            instruction="CARDS TEST: NO KEYS", face="FACE NOT CHECKED",
            action=last_action[0], action_until=last_action[1],
        ))
        if triggered is not None or frame.time - last_print >= 1.0:
            last_print = frame.time
            print(format_card_status(scanner, frame.time, triggered))

if __name__ == "__main__":
    main()
