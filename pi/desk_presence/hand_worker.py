"""The hand tracking program, run by hands.HandTracker in its own Python folder.

    /opt/desk-presence/hands-venv/bin/python -m desk_presence.hand_worker MODEL

Reads pictures (BGR) from its input, runs MediaPipe's gesture recognizer in video
mode (it follows a hand from picture to picture, which is quicker than finding it
afresh), and writes one line of JSON per picture. Its first line says it's ready, or
what went wrong. Pictures stay in memory and are dropped as soon as they're read.
"""

from __future__ import annotations

import json
import math
import os
import sys

from desk_presence.hands import (
    SIGNS,
    Hand,
    classify_landmarks_sign,
    count_fingers,
    encode_hands,
    read_frame,
)
from desk_presence.worker import enhance_low_light, isolate_protocol_stdout

# The recognizer's own thresholds: how sure it must be that there's a hand, that it's
# still the same hand in the next picture, and of the sign. Lowered for dim-light recall;
# temporal smoothing and hold timers guard against false triggers.
MIN_HAND = 0.35
MIN_TRACK = 0.35
MIN_SIGN = 0.40


def _clamp01(value: float) -> float:
    if not math.isfinite(value):
        return 0.0
    return 0.0 if value < 0.0 else 1.0 if value > 1.0 else value


def hands_from(result) -> list[Hand]:
    out = []
    gestures_list = getattr(result, "gestures", None) or []
    handedness_list = getattr(result, "handedness", None) or []
    for i, points in enumerate(result.hand_landmarks):
        if len(points) < 10:
            continue
        if any(not (math.isfinite(float(p.x)) and math.isfinite(float(p.y))) for p in points):
            continue
        wrist, knuckle = points[0], points[9]
        xs = [_clamp01(float(p.x)) for p in points]
        ys = [_clamp01(float(p.y)) for p in points]
        sign, score = None, 0.0
        if i < len(gestures_list) and gestures_list[i]:
            best = gestures_list[i][0]
            sign = SIGNS.get(best.category_name)
            raw_score = float(best.score) if sign else 0.0
            score = _clamp01(raw_score) if sign else 0.0
        handedness = None
        if i < len(handedness_list) and handedness_list[i]:
            raw_side = getattr(handedness_list[i][0], "category_name", "")
            if isinstance(raw_side, str) and raw_side.lower() in ("left", "right"):
                handedness = raw_side.lower()
        if sign is None or score < 0.45:
            fb_sign, fb_score = classify_landmarks_sign(points, handedness=handedness)
            if fb_sign is not None:
                sign, score = fb_sign, fb_score
        fingers = count_fingers(points, handedness=handedness)
        x0, x1 = min(xs), max(xs)
        y0, y1 = min(ys), max(ys)
        out.append(Hand(
            x=(x0 + x1) / 2, y=(y0 + y1) / 2,
            wrist_x=_clamp01(float(wrist.x)), wrist_y=_clamp01(float(wrist.y)),
            size=((knuckle.x - wrist.x) ** 2 + (knuckle.y - wrist.y) ** 2) ** 0.5,
            sign=sign, score=score,
            fingers=fingers,
            box=(x0, y0, x1, y1),
            handedness=handedness,
        ))
    return out


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("usage: python -m desk_presence.hand_worker MODEL", file=sys.stderr)
        return 2
    # Keep the JSON protocol pipe isolated from stray Python/C++ stdout chatter.
    out = isolate_protocol_stdout()
    try:
        try:
            import mediapipe as mp
            from mediapipe.tasks.python import BaseOptions, vision
            from mediapipe.tasks.python.components.processors import ClassifierOptions

            recognizer = vision.GestureRecognizer.create_from_options(vision.GestureRecognizerOptions(
                base_options=BaseOptions(model_asset_path=argv[0]),
                running_mode=vision.RunningMode.VIDEO,
                num_hands=2,
                min_hand_detection_confidence=MIN_HAND,
                min_hand_presence_confidence=MIN_HAND,
                min_tracking_confidence=MIN_TRACK,
                canned_gesture_classifier_options=ClassifierOptions(score_threshold=MIN_SIGN),
            ))
        except Exception as e:  # missing packages or model: say so, and stop
            out.write(json.dumps({"error": f"{type(e).__name__}: {e}"}) + "\n")
            out.flush()
            return 1
        out.write(json.dumps({"ready": True}) + "\n")
        out.flush()

        inp = sys.stdin.buffer
        last = -1
        while True:
            got = read_frame(inp)
            if got is None:
                return 0
            image, millis = got
            millis = max(millis, last + 1)
            last = millis
            lit = enhance_low_light(image)
            rgb = lit[:, :, ::-1].copy() if lit.ndim == 3 else lit[:, :, None].repeat(3, axis=2)  # BGR to RGB
            try:
                result = recognizer.recognize_for_video(
                    mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb), millis)
                hands = hands_from(result)
            except Exception as e:
                out.write(json.dumps({"warning": f"{type(e).__name__}: {e}"}) + "\n")
                hands = []
            out.write(encode_hands(millis, hands) + "\n")
            out.flush()
    finally:
        out.close()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
