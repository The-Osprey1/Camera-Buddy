import io
import json
import math

import numpy as np

from desk_presence import app as app_mod
from desk_presence import facecheck, faces
from desk_presence.config import Settings, UnlockSettings
from desk_presence.events import EventLog
from desk_presence.keyboard import PracticeKeyboard
from desk_presence.pose import Frame
from fake_faces import H, IMAGE, SOMEONE_ELSE, W, YOU, FakeEngine, face_box
from helpers import frame, person


class FakeCamera:
    """You, sitting, at 10 pictures a second on a pretend clock."""

    def __init__(self, people=lambda t: [person()], image=IMAGE):
        self.people = people
        self.image = image
        self.now = 0.0

    def __call__(self, model_path, images=False):
        assert images
        return self

    def clock(self):
        return self.now

    def frames(self):
        while True:
            self.now = round(self.now + 0.1, 3)
            yield Frame(self.now, self.people(self.now), 100.0, self.image)


class DiverseFakeEngine(FakeEngine):
    """Produces realistic slightly varying vectors across angles/lighting for multi-faceprint tests."""

    def __init__(self, base_dim=0, secondary_dim=1, bright=130.0, step_rad=0.07):
        super().__init__()
        self.base_dim = base_dim
        self.secondary_dim = secondary_dim
        self.bright = bright
        self.step_rad = step_rad
        self.calls = 0

    def describe(self, image, face):
        angle = (self.calls % 15) * self.step_rad
        self.calls += 1
        v = np.zeros(128, dtype=np.float32)
        v[self.base_dim] = math.cos(angle)
        v[self.secondary_dim] = math.sin(angle)
        return faces.normalized(v)


def settings(tmp_path):
    return Settings(
        event_log=str(tmp_path / "events.jsonl"),
        unlock=UnlockSettings(face_file=str(tmp_path / "face.npz")),
    )


def run(s, action, engine, camera=None):
    camera = camera or FakeCamera()
    out = io.StringIO()
    code = facecheck.main(s, action, out, camera, lambda _: engine, camera.clock)
    return code, out.getvalue()


def test_enroll_then_test(tmp_path):
    s = settings(tmp_path)
    code, text = run(s, "auto", DiverseFakeEngine())
    assert code == 0, text
    assert "OK       Enrolling: kept" in text
    assert "OK       Recognizing you" in text and "would have unlocked" in text
    assert "OK       Fake-face check" in text
    fp = faces.load_faceprint(tmp_path / "face.npz")
    assert len(fp.vectors) >= 5
    assert list((tmp_path / "checks").glob("face_*.txt"))


def test_enroll_deduplicates_identical_frames_and_still_recognizes(tmp_path):
    s = settings(tmp_path)
    code, text = run(s, "auto", FakeEngine())
    assert code == 0, text
    assert "OK       Enrolling: kept" in text
    assert "OK       Recognizing you" in text and "would have unlocked" in text
    fp = faces.load_faceprint(tmp_path / "face.npz")
    assert len(fp.vectors) == 1


def test_add_keeps_the_old_looks_across_lighting(tmp_path):
    s = settings(tmp_path)
    morning = DiverseFakeEngine(base_dim=0, secondary_dim=1, bright=180.0, step_rad=0.10)
    evening = DiverseFakeEngine(base_dim=0, secondary_dim=2, bright=65.0, step_rad=0.10)
    assert run(s, "enroll", morning)[0] == 0
    before = len(faces.load_faceprint(tmp_path / "face.npz").vectors)
    assert run(s, "add", evening)[0] == 0
    fp = faces.load_faceprint(tmp_path / "face.npz")
    assert len(fp.vectors) > before
    cov = fp.coverage_summary()
    assert "bright" in cov["lighting"] and "dim" in cov["lighting"]


def test_enroll_in_the_dark_says_why(tmp_path):
    engine = FakeEngine()
    engine.bright = 10.0
    code, text = run(settings(tmp_path), "auto", engine)
    assert code == 1 and "PROBLEM  Enrolling" in text and "face was too\n" in text
    assert not (tmp_path / "face.npz").exists()


def test_enroll_turned_away_reports_facing_reason(tmp_path):
    box = face_box()
    px = (box[0] * W, box[1] * H, box[2] * W, box[3] * H)
    cx, cy = px[0] + px[2] / 2.0, px[1] + px[3] * 0.42
    eye_dist = px[2] * 0.46
    eye_mouth = px[3] * 0.40
    # Turned far right: nose shifted +0.55 * eye_dist
    row = np.array(
        [
            px[0], px[1], px[2], px[3],
            cx - eye_dist / 2, cy,
            cx + eye_dist / 2, cy,
            cx + 0.55 * eye_dist, cy + 0.5 * eye_mouth,
            cx - eye_dist * 0.35, cy + eye_mouth,
            cx + eye_dist * 0.35, cy + eye_mouth,
            0.95,
        ],
        dtype=np.float32,
    )

    class TurnedEngine(FakeEngine):
        def find(self, _image):
            return [faces.Face(px, 0.95, row)]

        def describe(self, _image, _face):
            return YOU

        def real_score(self, _image, _face):
            return 3.0

    code, text = run(settings(tmp_path), "enroll", TurnedEngine())
    assert code == 1
    assert "facing the screen" in text and "turned to the right" in text
    assert not (tmp_path / "face.npz").exists()


def test_enroll_skips_blurry_real_frames(tmp_path):
    # Smooth gradient has variation (real image) but near-zero Laplacian variance (blurry).
    blurry = np.tile(np.linspace(80, 160, W, dtype=np.uint8)[None, :, None], (H, 1, 3))
    s = settings(tmp_path)
    code, text = run(s, "enroll", FakeEngine(), camera=FakeCamera(image=blurry))
    assert code == 1
    assert "blurred" in text
    assert not (tmp_path / "face.npz").exists()


def test_someone_else_is_not_recognized(tmp_path):
    s = settings(tmp_path)
    run(s, "enroll", FakeEngine())
    stranger = FakeEngine()
    stranger.faces = [(face_box(), SOMEONE_ELSE, 3.0)]
    code, text = run(s, "test", stranger)
    assert code == 1 and "PROBLEM  Recognizing you" in text and "wouldn't have unlocked" in text


def test_photo_test(tmp_path):
    s = settings(tmp_path)
    run(s, "enroll", FakeEngine())
    photo = FakeEngine()
    photo.faces = [(face_box(), YOU, -4.0)]
    code, text = run(s, "photo-test", photo)
    assert code == 0 and "OK       Photo test: it spotted the photo" in text
    fooled = FakeEngine()
    code, text = run(s, "photo-test", fooled)
    assert code == 1 and "PROBLEM  Photo test: the photo fooled it" in text


def test_missing_models_are_explained(tmp_path):
    def no_models(_):
        raise faces.FaceModelsMissing("the face models aren't downloaded yet")

    out = io.StringIO()
    code = facecheck.main(settings(tmp_path), "auto", out, FakeCamera(), no_models)
    assert code == 1 and "aren't downloaded yet" in out.getvalue()


def test_damaged_face_file_reports_cleanly_and_auto_recovers(tmp_path):
    s = settings(tmp_path)
    (tmp_path / "face.npz").write_bytes(b"corrupt-bytes")
    code, text = run(s, "test", FakeEngine())
    assert code == 1 and "damaged" in text and "desk-face enroll" in text

    # auto re-enrolls cleanly instead of crashing.
    code_auto, text_auto = run(s, "auto", FakeEngine())
    assert code_auto == 0 and "OK       Enrolling" in text_auto


def test_model_mismatch_reports_re_enroll_cleanly(tmp_path):
    s = settings(tmp_path)
    v512 = np.eye(512, dtype=np.float32)[0]
    fp512 = faces.Faceprint(np.stack([v512]), np.array([0.12], dtype=np.float32), model_id=faces.MODEL_ID_W600K_MBF)
    faces.save_faceprint(tmp_path / "face.npz", fp512)

    eng128 = FakeEngine()
    eng128.embedding_dim = 128
    eng128.model_name = "sface"
    code, text = run(s, "test", eng128)
    assert code == 1 and "desk-face enroll" in text

    # Plain `desk-face` (action="auto") must also fail fast without opening the camera.
    def no_camera(*_a, **_k):
        raise AssertionError("auto with mismatched faceprint must not open the camera")

    out = io.StringIO()
    code_auto = facecheck.main(s, "auto", out, no_camera, lambda _: eng128)
    assert code_auto == 1 and "desk-face enroll" in out.getvalue()


def test_bench_runs_offline_without_camera(tmp_path):
    s = settings(tmp_path)
    out = io.StringIO()

    def no_camera(*_a, **_k):
        raise AssertionError("bench must not open the camera")

    code = facecheck.main(s, "bench", out, no_camera, lambda _: FakeEngine())
    text = out.getvalue()
    assert code == 0
    assert "DESK FACE BENCHMARK" in text
    assert "OK       Face model" in text
    assert "ms per check" in text


def test_app_load_faces_handles_damaged_and_incompatible_without_crashing(tmp_path, monkeypatch):
    s = settings(tmp_path)
    events = EventLog(s.event_log)
    (tmp_path / "face.npz").write_bytes(b"broken")
    assert app_mod.load_faces(s, events) == (None, None)
    logged = [json.loads(line) for line in (tmp_path / "events.jsonl").read_text().splitlines()]
    assert logged[-1]["event"] == "face_unlock_off"

    # Incompatible dim between enrolled 512-D and active 128-D engine.
    v512 = np.eye(512, dtype=np.float32)[0]
    faces.save_faceprint(
        tmp_path / "face.npz",
        faces.Faceprint(np.stack([v512]), np.array([0.12], dtype=np.float32), model_id=faces.MODEL_ID_W600K_MBF),
    )

    class StubEngine:
        model_name = "sface"
        embedding_dim = 128

        def __init__(self, *_a, **_k):
            pass

    monkeypatch.setattr(faces, "FaceEngine", StubEngine)
    assert app_mod.load_faces(s, events) == (None, None)
    logged = [json.loads(line) for line in (tmp_path / "events.jsonl").read_text().splitlines()]
    assert logged[-1]["event"] == "face_unlock_off" and "desk-face enroll" in logged[-1]["reason"]


def test_app_sets_face_screen_hint_when_turned_away(tmp_path):
    box = face_box()
    px = (box[0] * W, box[1] * H, box[2] * W, box[3] * H)
    cx, cy = px[0] + px[2] / 2.0, px[1] + px[3] * 0.42
    eye_dist = px[2] * 0.46
    eye_mouth = px[3] * 0.40
    row = np.array(
        [
            px[0], px[1], px[2], px[3],
            cx - eye_dist / 2, cy,
            cx + eye_dist / 2, cy,
            cx - 0.55 * eye_dist, cy + 0.5 * eye_mouth,
            cx - eye_dist * 0.35, cy + eye_mouth,
            cx + eye_dist * 0.35, cy + eye_mouth,
            0.95,
        ],
        dtype=np.float32,
    )

    class TurnedEngine(FakeEngine):
        def find(self, _image):
            return [faces.Face(px, 0.95, row)]

    class StubHelper:
        status = "UNLOCKED"
        silent_for = 0.0
        pc_locked = False

        def send(self, _m):
            pass

    s = settings(tmp_path)
    fp = faces.Faceprint(np.stack([YOU]), np.array([0.12], dtype=np.float32))
    desk = app_mod.DeskPresence(s, PracticeKeyboard(), StubHelper(), EventLog(s.event_log), face_engine=TurnedEngine(), faceprint=fp)
    desk.unlock.note_lock(0.0)
    for t in (1.0, 1.4, 1.8):
        f = frame(t, [person()])
        f.image = IMAGE
        desk.handle(f)
    assert desk._face_hint[0] == "FACE SCREEN"
    assert desk.unlock.fakes == 0


def test_forget(tmp_path):
    s = settings(tmp_path)
    run(s, "enroll", FakeEngine())
    code, text = run(s, "forget", FakeEngine())
    assert code == 0 and not (tmp_path / "face.npz").exists()


def test_watch_reports_camera_stall(tmp_path):
    import pytest

    from desk_presence.check import CameraProblem
    from desk_presence.presence import PresenceTracker

    now = [0.0]

    def stalled():
        while True:
            now[0] += 1.0
            yield None

    s = settings(tmp_path)
    tracker = PresenceTracker(s.presence, s.second_person)
    with pytest.raises(CameraProblem, match="stopped sending results"):
        facecheck.watch(
            stalled(), tracker, FakeEngine(), None, s,
            facecheck.Step("SIT.", seconds=15, ready=0), lambda: now[0], io.StringIO(), "1/1",
        )


def test_watch_reports_camera_stall_during_countdown(tmp_path):
    import pytest

    from desk_presence.check import CameraProblem
    from desk_presence.presence import PresenceTracker

    now = [0.0]

    def stalled():
        while True:
            now[0] += 1.0
            yield None

    s = settings(tmp_path)
    tracker = PresenceTracker(s.presence, s.second_person)
    with pytest.raises(CameraProblem, match="stopped sending results"):
        facecheck.watch(
            stalled(), tracker, FakeEngine(), None, s,
            facecheck.Step("SIT.", seconds=15, ready=15), lambda: now[0], io.StringIO(), "1/1",
        )
