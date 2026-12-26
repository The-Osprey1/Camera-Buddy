"""The face expression program, run by expressions.ExpressionTracker in the hand
tracking Python folder (it uses the same MediaPipe install).

    /opt/desk-presence/hands-venv/bin/python -m desk_presence.face_worker MODEL

Reads pictures of your head (BGR, cropped and shrunk by the main program), runs
MediaPipe's face landmarker in video mode, and writes one line of JSON per picture
with a handful of numbers: how closed each eye is, how much you smile, and which way
your head faces. Its first line says it's ready, or what went wrong. Pictures stay in
memory and are dropped as soon as they're read; no face points leave this program.
"""

from __future__ import annotations

import json
import math
import os
import sys

from desk_presence.hands import read_frame
from desk_presence.worker import enhance_low_light, isolate_protocol_stdout

# Face points (MediaPipe's 478-point face mesh) used to judge where the head faces.
NOSE_TIP, CHIN, FOREHEAD = 1, 152, 10
CHEEK_A, CHEEK_B = 234, 454  # the outer edges of the face, left and right in the picture


def _clamp01(value: float) -> float:
    if not math.isfinite(value):
        return 0.0
    return 0.0 if value < 0.0 else 1.0 if value > 1.0 else value


def reading_from(result) -> dict | None:
    """The numbers for the first face found, or None for no face."""
    faces = getattr(result, "face_landmarks", None) or []
    shapes = getattr(result, "face_blendshapes", None) or []
    if not faces or not shapes:
        return None
    points = faces[0]
    if len(points) < 455:
        return None
    scores = {c.category_name: float(c.score) for c in shapes[0]}

    def pt(i):
        return float(points[i].x), float(points[i].y)

    nose, chin, top = pt(NOSE_TIP), pt(CHIN), pt(FOREHEAD)
    a, b = pt(CHEEK_A), pt(CHEEK_B)
    width = b[0] - a[0]
    height = chin[1] - top[1]
    if not (abs(width) > 1e-3 and height > 1e-3):
        return None
    # 0.5 when the nose sits midway between the cheeks (facing the camera), toward 0
    # or 1 as the head turns; the same up and down between forehead and chin.
    turn = (nose[0] - a[0]) / width
    nod = (nose[1] - top[1]) / height
    look_away = max(scores.get(k, 0.0) for k in (
        "eyeLookOutLeft", "eyeLookOutRight", "eyeLookInLeft", "eyeLookInRight",
        "eyeLookUpLeft", "eyeLookUpRight", "eyeLookDownLeft", "eyeLookDownRight"))
    blink_left = round(_clamp01(scores.get("eyeBlinkLeft", 0.0)), 3)
    blink_right = round(_clamp01(scores.get("eyeBlinkRight", 0.0)), 3)
    jaw_open = round(_clamp01(scores.get("jawOpen", 0.0)), 3)
    eye_closed = round(_clamp01(min(blink_left, blink_right)), 3)
    return {
        "blink_a": blink_left,
        "blink_b": blink_right,
        "blink_left": blink_left,
        "blink_right": blink_right,
        "jaw_open": jaw_open,
        "eye_closed": eye_closed,
        "smile": round(_clamp01((scores.get("mouthSmileLeft", 0.0) + scores.get("mouthSmileRight", 0.0)) / 2), 3),
        "turn": round(turn, 3) if math.isfinite(turn) else 0.5,
        "nod": round(nod, 3) if math.isfinite(nod) else 0.5,
        "gaze_away": round(_clamp01(look_away), 3),
    }


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("usage: python -m desk_presence.face_worker MODEL", file=sys.stderr)
        return 2
    # Keep the JSON pipe clear of anything MediaPipe prints.
    out = isolate_protocol_stdout()
    try:
        try:
            import mediapipe as mp
            from mediapipe.tasks.python import BaseOptions, vision

            landmarker = vision.FaceLandmarker.create_from_options(vision.FaceLandmarkerOptions(
                base_options=BaseOptions(model_asset_path=argv[0]),
                running_mode=vision.RunningMode.VIDEO,
                num_faces=1,
                min_face_detection_confidence=0.4,
                min_face_presence_confidence=0.4,
                min_tracking_confidence=0.4,
                output_face_blendshapes=True,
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
            rgb = lit[:, :, ::-1].copy() if lit.ndim == 3 else lit[:, :, None].repeat(3, axis=2)
            try:
                result = landmarker.detect_for_video(mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb), millis)
                face = reading_from(result)
            except Exception as e:
                out.write(json.dumps({"warning": f"{type(e).__name__}: {e}"}) + "\n")
                face = None
            out.write(json.dumps({"t": millis, "face": face}) + "\n")
            out.flush()
    finally:
        out.close()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
