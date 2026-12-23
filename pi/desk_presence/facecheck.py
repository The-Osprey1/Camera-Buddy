"""Enrolling your face and testing face unlock, run by `desk-face`.

Like desk-check, it says on screen what to do and beeps when it's time for the next
step. It presses nothing.

    desk-face             enrolls you if you aren't yet, then tests that it knows you
    desk-face add         adds more looks at you, say in evening light, then tests
    desk-face enroll      starts your enrolled face over
    desk-face test        only the test
    desk-face photo-test  hold a photo of yourself up: it should refuse it
    desk-face bench       times the offline face models on a synthetic frame (no camera)
    desk-face forget      deletes your enrolled face, which turns face unlock off

Enrolling keeps numbers only in ~/desk-presence/face.npz, never a picture.
"""

from __future__ import annotations

import functools
import math
import statistics
import sys
import textwrap
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterator, TextIO

import numpy as np

from . import faces
from .check import CAMERA_STALL_SECONDS, CAMERA_START_SECONDS, OK, PROBLEM, WARNING, CameraFeed, CameraProblem, Result, show
from .config import Settings
from .pose import Frame
from .presence import Observation, PresenceTracker, State
from .unlock import UnlockPolicy

# One look per this many seconds while enrolling, so the looks differ a little.
ENROLL_EVERY = 0.25
ENOUGH_LOOKS = 20
MOST_LOOKS = 400

_FACING_ADVICE = {
    "turned_left": "turned to the left",
    "turned_right": "turned to the right",
    "tilted": "head tilted sideways",
    "looking_up": "looking too far up",
    "looking_down": "looking too far down",
    "landmarks_invalid": "face features weren't clear",
}


@dataclass
class Step:
    say: str
    seconds: float
    ready: float = 4.0


ENROLL_STEPS = [
    Step("SIT AT YOUR DESK AND LOOK AT YOUR SCREEN the way you normally do.", 8),
    Step("LOOK STRAIGHT AT THE CAMERA.", 6),
    Step("TURN YOUR HEAD SLOWLY a little to the left, then a little to the right.", 8),
    Step("LEAN BACK in your chair, still facing the screen.", 6),
    Step("LEAN IN towards the screen.", 6),
]
TEST_STEP = Step("SIT NORMALLY AND LOOK AT YOUR SCREEN, as if you'd just come back.", 15)
PHOTO_STEP = Step(
    "SIT DOWN AND HOLD A PHOTO OF YOUR FACE in front of your own face, on your phone or printed. "
    "Keep it there until the beep.",
    15,
    ready=8,
)


@dataclass
class Tally:
    """What happened on each look at the picture."""

    looks: int = 0
    nobody: int = 0
    someone_else_too: int = 0
    no_face: int = 0
    not_on_body: int = 0
    too_dark: int = 0
    not_facing: int = 0
    too_blurry: int = 0
    model_mismatch: bool = False
    facing_reasons: list[str] = field(default_factory=list)
    fit_reasons: list[str] = field(default_factory=list)
    checks: list[faces.FaceCheck] = field(default_factory=list)  # the usable ones
    vectors: list[np.ndarray] = field(default_factory=list)
    qualities: list[float] = field(default_factory=list)
    poses: list[tuple[float, float, float]] = field(default_factory=list)
    unlock_after: float | None = None  # practice unlock rules: seconds until it would have unlocked
    refused_as_fake: bool = False

    def _off_body_note(self) -> str:
        return _off_body_note_for(self.fit_reasons)

    def main_trouble(self) -> str:
        """The likeliest reason it didn't get good looks at you."""
        if self.model_mismatch:
            return "your enrolled face used a different model. Type desk-face enroll to enroll again."
        facing_note = "you weren't facing the screen squarely. Look towards your screen."
        if self.facing_reasons:
            top_reason = Counter(self.facing_reasons).most_common(1)[0][0]
            hint = _FACING_ADVICE.get(top_reason)
            if hint:
                facing_note = f"you weren't facing the screen ({hint}). Look towards your screen."
        troubles = [
            (self.nobody, "it couldn't see anyone in the chair. Point the camera at your chair."),
            (self.someone_else_too, "someone else was in view. Try again on your own."),
            (self.no_face, "it saw your body but not your face. Face the screen, and check your face isn't at the edge of the picture."),
            (self.not_on_body, self._off_body_note()),
            (self.too_dark, "your face was too dark. Turn on a lamp or the room light."),
            (self.not_facing, facing_note),
            (self.too_blurry, "your face was blurred. Hold steady for a moment while it looks."),
        ]
        count, text = max(troubles, key=lambda t: t[0])
        return text if count else "it didn't get enough good looks at you."


_FIT_ADVICE = {
    "no_head": "it couldn't place your head. Sit so your head and shoulders are in view",
    "off_head": "the face it found wasn't on your head. Sit so you're nearer the middle of the picture",
    "no_shoulders": "it couldn't see both your shoulders. Sit so both shoulders are in view, or turn Buddy towards you",
    "big_for_shoulders": "your face looked big for your shoulders, as if turned side-on to the camera. Turn Buddy so it faces you",
    "small_for_shoulders": "your face looked small for your shoulders. Lean in a little",
    "bigger_than_usual": "you were much closer than when you enrolled. Sit back, or type desk-face add from here",
    "smaller_than_usual": "you were much further away than when you enrolled. Sit closer, or type desk-face add from here",
}


def _off_body_note_for(reasons: list[str]) -> str:
    base = "the face it found didn't line up with your body"
    if not reasons:
        return base + ". Sit square to the camera."
    top = Counter(reasons).most_common(1)[0][0]
    hint = _FIT_ADVICE.get(top)
    return f"{base}: {hint}." if hint else base + ". Sit square to the camera."


def _image_has_variation(image: np.ndarray) -> bool:
    """Distinguishes real textured pictures from blank all-constant test images."""
    if image is None or image.size == 0:
        return False
    return bool(np.any(image != image.flat[0]))


def watch(
    frames: Iterator[Frame | None],
    tracker: PresenceTracker,
    engine,
    faceprint: faces.Faceprint | None,
    settings: Settings,
    step: Step,
    clock: Callable[[], float],
    out: TextIO,
    label: str,
    every: float = 0.15,
) -> Tally:
    """Counts down, beeps, then looks at the picture for the step's length."""
    out.write(f"\n{label}  {step.say}\n")
    start = clock()
    last_frame = start
    while (left := step.ready - (clock() - start)) > 0:
        frame = next(frames)
        if frame is not None:
            last_frame = clock()
            tracker.update(frame)
        elif clock() - last_frame > CAMERA_STALL_SECONDS:
            raise CameraProblem("it stopped sending results partway through.")
        show(out, f"Starting in {math.ceil(left)}...")
    out.write("\a")
    tally = Tally()
    policy = UnlockPolicy(settings.unlock, enrolled=faceprint is not None, live=False)
    policy.note_lock(0.0)
    temporal_spoof = faces.TemporalAntiSpoof() if faceprint is not None else None
    score = settings.presence.min_keypoint_score
    start = clock()
    last_frame = start
    last = float("-inf")
    while (left := step.seconds - (clock() - start)) > 0:
        frame = next(frames)
        if frame is None:
            if clock() - last_frame > CAMERA_STALL_SECONDS:
                raise CameraProblem("it stopped sending results partway through.")
            continue
        last_frame = clock()
        if frame.image is None:
            continue
        obs = tracker.update(frame)
        check = None
        if frame.time - last >= every:
            last = frame.time
            check = look(
                engine, frame, obs, tracker, score, faceprint, tally,
                unlock=settings.unlock, temporal_spoof=temporal_spoof,
            )
        for decision in policy.step(Observation(obs.time, obs.state, obs.second_person), check, None, False):
            if decision.action == "would_unlock" and tally.unlock_after is None:
                tally.unlock_after = clock() - start
            elif decision.action == "fake_face":
                tally.refused_as_fake = True
        show(out, f"Watching... {math.ceil(left)} s left   (good looks so far: {len(tally.checks)})")
    show(out, "Done.")
    out.write("\n")
    return tally


def look(
    engine,
    frame,
    obs,
    tracker,
    score,
    faceprint,
    tally: Tally,
    unlock=None,
    temporal_spoof: faces.TemporalAntiSpoof | None = None,
) -> faces.FaceCheck | None:
    tally.looks += 1
    bodies = tracker.bodies(frame)
    if not bodies or obs.state is State.AWAY:
        tally.nobody += 1
        return None
    if obs.second_person:
        tally.someone_else_too += 1
        return None
    check, vector = faces.look(
        engine, frame.image, bodies[0], score, faceprint,
        unlock=unlock, temporal_spoof=temporal_spoof, now=frame.time,
        check_real_on_mismatch=True,
    )
    if not check.found:
        tally.no_face += 1
    elif not check.fits_body:
        tally.not_on_body += 1
        if check.fit_reason:
            tally.fit_reasons.append(check.fit_reason)
    elif check.too_dark:
        tally.too_dark += 1
    elif not check.facing_screen:
        tally.not_facing += 1
        if check.facing_reason:
            tally.facing_reasons.append(check.facing_reason)
    elif check.model_mismatch:
        tally.model_mismatch = True
    elif vector is not None:
        min_sharp = float(getattr(unlock, "min_enroll_sharpness", 0.0)) if unlock is not None else 0.0
        if (
            faceprint is None
            and min_sharp > 0.0
            and check.sharpness is not None
            and _image_has_variation(frame.image)
            and check.sharpness < min_sharp
        ):
            tally.too_blurry += 1
            return check
        tally.vectors.append(vector)
        facing = faces.FacingAssessment(
            facing=check.facing_screen,
            available=(check.yaw_ratio is not None),
            yaw_ratio=check.yaw_ratio,
            roll_deg=check.roll_deg,
            pitch_ratio=check.pitch_ratio,
            reason=check.facing_reason,
        )
        tally.qualities.append(
            faces.sample_quality(
                check.face_score if check.face_score is not None else 0.9,
                check.brightness,
                facing,
                check.sharpness if _image_has_variation(frame.image) else None,
            )
        )
        tally.poses.append(
            (
                check.yaw_ratio if check.yaw_ratio is not None else 0.0,
                check.roll_deg if check.roll_deg is not None else 0.0,
                check.pitch_ratio if check.pitch_ratio is not None else 0.5,
            )
        )
        if faceprint is None or check.similarity is not None:
            tally.checks.append(check)
    return check if check.found else None


def percent(x: float) -> str:
    return f"{round(100 * x)}%"


def judge_enroll(tallies: list[Tally], saved_looks: int | None = None) -> Result:
    got = sum(len(t.vectors) for t in tallies)
    if got >= ENOUGH_LOOKS:
        if saved_looks is not None and saved_looks != got:
            return Result(OK, "Enrolling", f"kept {saved_looks} diverse looks (from {got} good looks).")
        return Result(OK, "Enrolling", f"kept {got} looks at you.")
    worst = max(tallies, key=lambda t: t.looks - len(t.vectors))
    return Result(PROBLEM, "Enrolling", f"it only got {got} good looks at you, because {worst.main_trouble()}")


def judge_recognition(tally: Tally, settings: Settings) -> Result:
    name = "Recognizing you"
    sims = [c.similarity for c in tally.checks if c.similarity is not None]
    if not sims:
        return Result(PROBLEM, name, f"no good looks at you, because {tally.main_trouble()}")
    threshold = settings.unlock.match_threshold
    matched = sum(s >= threshold for s in sims) / len(sims)
    middle = statistics.median(sims)
    detail = f"matched on {percent(matched)} of {len(sims)} looks (typical match {middle:.2f}, needs {threshold:.2f})"
    if tally.unlock_after is not None:
        return Result(OK, name, f"{detail}; it would have unlocked {tally.unlock_after:.1f} s after the beep.")
    if tally.refused_as_fake:
        return Result(PROBLEM, name, f"{detail}, but the fake-face check took you for a photo. See below.")
    return Result(
        PROBLEM,
        name,
        f"{detail}, so it wouldn't have unlocked. Type desk-face add to give it more looks at you, "
        "in the light you have now.",
    )


def judge_real(tally: Tally, settings: Settings) -> Result:
    name = "Fake-face check"
    threshold = settings.unlock.match_threshold
    scores = [c.real_score for c in tally.checks if c.real_score is not None and (c.similarity or 0) >= threshold]
    if not scores:
        return Result(WARNING, name, "no matching looks to judge.")
    real = sum(s >= settings.unlock.real_face_threshold for s in scores) / len(scores)
    detail = f"took you for a real face on {percent(real)} of looks (typical score {statistics.median(scores):.1f})"
    if real >= 0.9:
        return Result(OK, name, detail + ".")
    advice = (
        "More light on your face, from the front, helps most. "
        "If that doesn't do it, lower real_face_threshold in config.toml a little."
    )
    status = WARNING if real >= 0.6 else PROBLEM
    return Result(status, name, f"{detail}. {advice}")


def judge_photo(tally: Tally) -> Result:
    name = "Photo test"
    if tally.unlock_after is not None:
        return Result(
            PROBLEM,
            name,
            "the photo fooled it: it would have unlocked. Raise real_face_threshold in config.toml "
            "(try 1.0), then type desk-face photo-test again.",
        )
    if tally.refused_as_fake:
        return Result(OK, name, "it spotted the photo as fake and would have turned auto-unlock off.")
    if not tally.checks:
        return Result(OK, name, f"it wouldn't have unlocked: {tally.main_trouble()}")
    return Result(OK, name, "it wouldn't have unlocked: the photo never matched well enough.")


def judge_light(tally: Tally) -> Result | None:
    levels = [c.brightness for c in tally.checks if c.brightness is not None]
    if not levels:
        return None
    middle = statistics.median(levels)
    if middle < 70:
        return Result(WARNING, "Light", f"your face is dim ({middle:.0f} of 255). A lamp facing you will make it surer.")
    return Result(OK, "Light", f"your face is lit well enough ({middle:.0f} of 255).")


def combine(
    old: faces.Faceprint | None,
    vectors: list[np.ndarray],
    widths: list[float],
    brightnesses: list[float] | None = None,
    qualities: list[float] | None = None,
    poses: list[tuple[float, float, float]] | None = None,
    model_id: int | None = None,
    max_looks: int = MOST_LOOKS,
) -> faces.Faceprint:
    new_fp = faces.Faceprint(
        vectors=np.stack(vectors).astype(np.float32),
        widths=np.asarray(widths, dtype=np.float32),
        brightnesses=None if brightnesses is None else np.asarray(brightnesses, dtype=np.float32),
        qualities=None if qualities is None else np.asarray(qualities, dtype=np.float32),
        poses=None if poses is None else np.asarray(poses, dtype=np.float32),
        model_id=model_id,
    )
    return faces.merge_faceprints(old, new_fp, max_looks=max_looks)


def mode_note(settings: Settings) -> str:
    mode = settings.unlock.mode
    if mode == "off":
        return "Face unlock is off (unlock.mode in config.toml)."
    if mode == "on" and not settings.practice_mode:
        return "Face unlock is on: it types your PIN when it recognizes you."
    return (
        "Face unlock is in practice: when you come back after it would have locked, it beeps "
        "and writes down whether it would have unlocked. It types nothing."
    )


def report(results: list[Result], settings: Settings) -> str:
    width = len(PROBLEM)
    lines = ["", "RESULTS", ""]
    for r in results:
        lines += textwrap.wrap(
            f"{r.status:<{width}}  {r.name}: {r.detail}", width=78, subsequent_indent=" " * (width + 2)
        )
    lines.append("")
    lines += textwrap.wrap(mode_note(settings), width=78)
    problem = next((r for r in results if r.status == PROBLEM), None)
    if problem:
        lines += textwrap.wrap(f"Next: sort out the {problem.name.lower()} problem, then type desk-face again.", width=78)
    return "\n".join(lines) + "\n"


def _build_engine(engine_factory: Callable[..., object], settings: Settings, preferred_model: str | None) -> object:
    if engine_factory is faces.FaceEngine:
        return faces.FaceEngine(settings.unlock.models_dir, unlock=settings.unlock, preferred_model=preferred_model)
    return engine_factory(settings.unlock.models_dir)


def run_benchmark(
    settings: Settings,
    out: TextIO,
    engine_factory: Callable[..., object] = faces.FaceEngine,
    runs: int = 10,
) -> int:
    """Offline synthetic speed check for installed face models (no camera, no saved images)."""
    out.write("\nDESK FACE BENCHMARK\n\nTimes the offline face models on a synthetic picture (no camera used).\n\n")
    try:
        engine = _build_engine(engine_factory, settings, preferred_model=None)
    except faces.FaceModelsMissing as e:
        out.write(report([Result(PROBLEM, "Face models", str(e))], settings))
        return 1
    stats = faces.benchmark_engine(engine, runs=runs)
    extras = stats["silent_fas_models"]
    spoof_desc = f"MiniFAS + {len(extras)} SilentFAS" if extras else (
        "MiniFAS (2 crops)" if stats["anti_spoof_multicrop"] else "MiniFAS"
    )
    speed_status = OK if stats["under_150ms"] else WARNING
    speed_note = "under 150 ms target." if stats["under_150ms"] else "over 150 ms target; consider face_model = \"sface\" or anti_spoof_multicrop = false."
    results = [
        Result(OK, "Face model", f"{stats['recognizer']} ({stats['embedding_dim']} numbers), fake-face: {spoof_desc}."),
        Result(
            speed_status,
            "Speed",
            f"median {stats['total_ms']:.1f} ms per check (detect {stats['detect_ms']:.1f} ms, "
            f"recognize {stats['describe_ms']:.1f} ms, fake-face {stats['real_score_ms']:.1f} ms; "
            f"95th percentile {stats['p95_total_ms']:.1f} ms) - {speed_note}",
        ),
    ]
    out.write(report(results, settings))
    return 0


def main(
    settings: Settings,
    action: str = "auto",
    out: TextIO = sys.stdout,
    camera: Callable[..., CameraFeed] = CameraFeed,
    engine_factory: Callable[..., object] = faces.FaceEngine,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    face_file = Path(settings.unlock.face_file).expanduser()
    if action == "forget":
        if face_file.exists():
            face_file.unlink()
            out.write("Deleted your enrolled face. Face unlock is off until you type desk-face again.\n")
        else:
            out.write("No face was enrolled.\n")
        return 0

    if action == "bench":
        return run_benchmark(settings, out, engine_factory=engine_factory)

    faceprint, load_error = faces.load_faceprint_status(face_file)
    if load_error is not None:
        out.write(f"Note: your saved face file looks damaged ({load_error}).\n")
        if action in ("test", "photo-test"):
            out.write("Type desk-face enroll to enroll your face again.\n")
            return 1
    if action in ("test", "photo-test") and faceprint is None:
        out.write("No face enrolled yet. Type desk-face to enroll.\n")
        return 1
    enrolling = action in ("enroll", "add") or (action == "auto" and faceprint is None)
    testing = action in ("auto", "add", "enroll", "test")

    out.write("\nDESK FACE\n\nDo what the words in CAPITALS say; a beep means it's time for the next step.\n")
    out.write("It presses nothing, and keeps no pictures. Ctrl+C stops it.\n\n")
    preferred_model = None if action == "enroll" else (faceprint.model_name if faceprint is not None else None)
    try:
        engine = _build_engine(engine_factory, settings, preferred_model=preferred_model)
    except faces.FaceModelsMissing as e:
        out.write(report([Result(PROBLEM, "Face models", str(e))], settings))
        return 1

    engine_dim = getattr(engine, "embedding_dim", None)
    engine_model = getattr(engine, "model_name", None)
    if faceprint is not None and engine_dim is not None and faceprint.embedding_dim != engine_dim:
        if action in ("auto", "test", "photo-test", "add"):
            out.write(
                report(
                    [
                        Result(
                            PROBLEM,
                            "Face model",
                            f"your enrolled face uses {faceprint.model_name} ({faceprint.embedding_dim} numbers), "
                            f"but the active model is {engine_model} ({engine_dim} numbers). "
                            "Type desk-face enroll to re-enroll with the active model.",
                        )
                    ],
                    settings,
                )
            )
            return 1

    results: list[Result] = []
    try:
        out.write("Starting the camera. The first start after switching on can take a minute...\n")
        if camera is CameraFeed:
            camera = functools.partial(CameraFeed, rotate=settings.camera_rotate)
        frames = camera(settings.camera_model, images=True).frames()
        start = clock()
        while next(frames) is None:
            if clock() - start > CAMERA_START_SECONDS:
                raise CameraProblem("it didn't start.")
        out.write("Camera ready.\n")
        tracker = PresenceTracker(settings.presence, settings.second_person)

        if enrolling:
            tallies = []
            steps = len(ENROLL_STEPS) + (1 if testing else 0)
            for n, step in enumerate(ENROLL_STEPS, 1):
                tallies.append(
                    watch(frames, tracker, engine, None, settings, step, clock, out, f"{n}/{steps}", ENROLL_EVERY)
                )
            result = judge_enroll(tallies)
            if result.status == OK:
                vectors = [v for t in tallies for v in t.vectors]
                widths = [c.width for t in tallies for c in t.checks]
                brightnesses = [
                    c.brightness if c.brightness is not None else 120.0
                    for t in tallies for c in t.checks
                ]
                qualities = [q for t in tallies for q in t.qualities]
                poses = [p for t in tallies for p in t.poses]
                model_id = getattr(engine, "model_id", None)
                faceprint = combine(
                    faceprint if action == "add" else None,
                    vectors,
                    widths,
                    brightnesses=brightnesses,
                    qualities=qualities,
                    poses=poses,
                    model_id=model_id,
                    max_looks=settings.unlock.max_enrolled_looks,
                )
                faces.save_faceprint(face_file, faceprint)
                result = judge_enroll(tallies, saved_looks=len(faceprint.vectors))
                cov = faceprint.coverage_summary()
                light_parts = ", ".join(f"{k}: {v}" for k, v in sorted(cov["lighting"].items()))
                angle_parts = ", ".join(f"{k}: {v}" for k, v in sorted(cov["angles"].items()))
                out.write(
                    f"Saved your face ({len(faceprint.vectors)} diverse looks, numbers only, model {faceprint.model_name}) "
                    f"to {face_file}\n"
                )
                out.write(f"Coverage - light ({light_parts}); head angles ({angle_parts}).\n")
            else:
                testing = False
            results.append(result)
            label = f"{steps}/{steps}"
        else:
            label = "1/1"

        if testing and faceprint is not None:
            tally = watch(frames, tracker, engine, faceprint, settings, TEST_STEP, clock, out, label)
            results.append(judge_recognition(tally, settings))
            results.append(judge_real(tally, settings))
            if light := judge_light(tally):
                results.append(light)
        if action == "photo-test":
            tally = watch(frames, tracker, engine, faceprint, settings, PHOTO_STEP, clock, out, "1/1")
            results.append(judge_photo(tally))
    except CameraProblem as e:
        results.append(Result(PROBLEM, "Camera", str(e)))
    except KeyboardInterrupt:
        out.write("\nStopped.\n")
        return 130

    text = report(results, settings)
    folder = Path(settings.event_log).expanduser().parent / "checks"
    folder.mkdir(parents=True, exist_ok=True)
    saved = folder / time.strftime("face_%Y-%m-%d_%H%M%S.txt")
    saved.write_text(text, encoding="utf-8")
    out.write(text + f"Saved to {saved}\n")
    if any(r.status == PROBLEM for r in results):
        return 1
    if faceprint is not None and enrolling:
        out.write("The background program picks up your face when desk-face finishes.\n")
    return 0
