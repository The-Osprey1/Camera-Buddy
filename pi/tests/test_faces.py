import math
import sys
import types

import numpy as np
import pytest

from desk_presence import config, faces
from desk_presence.config import UnlockSettings
from desk_presence.faces import Face, Faceprint
from fake_faces import H, IMAGE, SOMEONE_ELSE, W, YOU, FakeEngine, face_box
from helpers import person


def faceprint(width=0.12):
    return Faceprint(np.stack([YOU, YOU, YOU]), np.array([width] * 3, dtype=np.float32))


def make_face(
    box=(280.0, 160.0, 80.0, 100.0),
    yaw_shift=0.0,
    roll_deg=0.0,
    pitch_ratio=0.5,
    score=0.95,
    swap_eyes=False,
):
    """Builds a synthetic YuNet 15-float row with exact controllable yaw/roll/pitch."""
    x, y, w, h = box
    cx, cy = x + w / 2.0, y + h * 0.42
    eye_dist = w * 0.46
    eye_mouth = h * 0.40
    rad = math.radians(roll_deg)
    ux, uy = math.cos(rad), math.sin(rad)
    vx, vy = -uy, ux  # downward perpendicular
    re = (cx - (eye_dist / 2.0) * ux, cy - (eye_dist / 2.0) * uy)
    le = (cx + (eye_dist / 2.0) * ux, cy + (eye_dist / 2.0) * uy)
    if swap_eyes:
        re, le = le, re
    nose_x = cx + (yaw_shift * eye_dist) * ux + (pitch_ratio * eye_mouth) * vx
    nose_y = cy + (yaw_shift * eye_dist) * uy + (pitch_ratio * eye_mouth) * vy
    mouth_cx = cx + eye_mouth * vx
    mouth_cy = cy + eye_mouth * vy
    rm = (mouth_cx - (eye_dist * 0.36) * ux, mouth_cy - (eye_dist * 0.36) * uy)
    lm = (mouth_cx + (eye_dist * 0.36) * ux, mouth_cy + (eye_dist * 0.36) * uy)
    row = np.array(
        [x, y, w, h, re[0], re[1], le[0], le[1], nose_x, nose_y, rm[0], rm[1], lm[0], lm[1], score],
        dtype=np.float32,
    )
    return Face(box, score, row)


def unit_vec(dim, idx, angle=0.0, idx2=None):
    v = np.zeros(dim, dtype=np.float32)
    v[idx] = math.cos(angle)
    if angle != 0.0:
        other = (idx + 1) % dim if idx2 is None else idx2
        v[other] = math.sin(angle)
    return faces.normalized(v)


# --- Original baseline behavior ---


def test_similarity_is_one_for_you_and_low_for_someone_else():
    fp = faceprint()
    assert faces.similarity(YOU, fp) > 0.99
    assert faces.similarity(SOMEONE_ELSE, fp) < 0.01
    assert faces.similarity(YOU * 5, fp) > 0.99  # length doesn't matter


def test_faceprint_keeps_numbers_only_and_round_trips(tmp_path):
    path = tmp_path / "face.npz"
    faces.save_faceprint(path, faceprint())
    if sys.platform != "win32":
        assert oct(path.stat().st_mode & 0o777) == "0o600"
    with np.load(path, allow_pickle=False) as data:
        assert sorted(data.files) == ["vectors", "widths"]
    back = faces.load_faceprint(path)
    assert back.vectors.shape == (3, 128) and abs(back.usual_width - 0.12) < 1e-6
    assert not path.with_suffix(".tmp.npz").exists()
    assert faces.load_faceprint(tmp_path / "missing.npz") is None


def test_save_faceprint_cleans_up_temp_file_on_write_error(tmp_path, monkeypatch):
    path = tmp_path / "face.npz"

    def boom(*_args, **_kwargs):
        raise RuntimeError("disk full")

    monkeypatch.setattr(faces.np, "savez", boom)
    try:
        faces.save_faceprint(path, faceprint())
    except RuntimeError:
        pass
    assert not path.exists()
    assert not path.with_suffix(".tmp.npz").exists()


def test_load_faceprint_returns_none_for_damaged_file(tmp_path):
    bad = tmp_path / "face.npz"
    bad.write_bytes(b"not a zip file")
    assert faces.load_faceprint(bad) is None
    np.savez(bad, vectors=np.ones((2, 128), dtype=np.float32), widths=np.ones((1,), dtype=np.float32))
    assert faces.load_faceprint(bad) is None


def test_face_must_sit_on_the_body():
    body = person()  # nose at (0.5, 0.4), shoulders 0.3 apart
    assert faces.fits_body(face_box(), body, 0.3, None)
    assert not faces.fits_body(face_box(x=0.8), body, 0.3, None)  # beside the head


def test_face_must_be_the_right_size():
    body = person()
    assert not faces.fits_body(face_box(width=0.35), body, 0.3, None)  # photo held up close
    assert not faces.fits_body(face_box(width=0.04), body, 0.3, None)  # tiny, far away
    # Fine for the shoulders, but much bigger than when you enrolled.
    assert faces.fits_body(face_box(width=0.2), body, 0.3, None)
    assert not faces.fits_body(face_box(width=0.2), body, 0.3, usual_width=0.1)


def test_face_needs_both_shoulders():
    body = person()
    body.keypoints[5] = (0.0, 0.0, 0.0)
    assert not faces.fits_body(face_box(), body, 0.3, None)


def test_each_off_body_look_says_why():
    body = person()
    assert faces.body_fit(face_box(), body, 0.3, 0.12)[0] == ""
    assert faces.body_fit(face_box(x=0.8), body, 0.3, None)[0] == "off_head"
    why, to_shoulders, _ = faces.body_fit(face_box(width=0.35), body, 0.3, None)
    assert why == "big_for_shoulders" and to_shoulders == pytest.approx(0.35 / 0.3)
    assert faces.body_fit(face_box(width=0.04), body, 0.3, None)[0] == "small_for_shoulders"
    why, _, to_usual = faces.body_fit(face_box(width=0.2), body, 0.3, 0.1)
    assert why == "bigger_than_usual" and to_usual == pytest.approx(2.0)


def test_leaning_shoulders_are_measured_straight_across():
    body = person()
    # Leaning: the left shoulder drops, so side to side they're only 0.2 apart, 0.3 in a line.
    body.keypoints[5] = (0.4, 0.82, 0.9)
    body.keypoints[6] = (0.6, 0.6, 0.9)
    assert faces.fits_body(face_box(width=0.2), body, 0.3, None)


def test_a_shoulder_out_of_view_at_the_edge_is_allowed_once_your_size_is_known():
    body = person(x=0.12)  # at the picture's left edge: the left shoulder is out of view
    body.keypoints[5] = (0.0, 0.0, 0.0)
    box = face_box(x=0.12)
    assert faces.fits_body(box, body, 0.3, usual_width=0.12)
    # Not without your enrolled size, and a photo held up close is still too big.
    assert faces.body_fit(box, body, 0.3, None)[0] == "no_shoulders"
    assert faces.body_fit(face_box(x=0.12, width=0.25), body, 0.3, 0.12)[0] == "bigger_than_usual"


def test_a_missing_shoulder_in_the_middle_of_the_picture_still_refuses():
    body = person()
    body.keypoints[5] = (0.0, 0.0, 0.0)
    assert faces.body_fit(face_box(), body, 0.3, 0.12)[0] == "no_shoulders"


def test_bottom_edge_cropped_shoulders_allowed_when_enrolled_and_guarded():
    # Low-angle desk camera: face sits low enough that predicted shoulders pass 1 - EDGE_MARGIN.
    def low_body(shoulders=(), head_count=5, nose_y=0.75):
        b = person(shoulder_y=nose_y + 0.2)
        b.keypoints[5] = (0.0, 0.0, 0.0)
        b.keypoints[6] = (0.0, 0.0, 0.0)
        for idx, val in shoulders:
            b.keypoints[idx] = val
        for idx in range(head_count, 5):
            b.keypoints[idx] = (0.0, 0.0, 0.0)
        return b

    box = face_box(nose_y=0.75, width=0.14)  # pred_shoulder_y ~= 1.01 >= 0.96

    # 1. Both shoulders cropped below bottom edge: accepted with enrolled width and >= 3 head pts.
    body_zero = low_body(head_count=3)
    assert faces.body_fit(box, body_zero, 0.3, 0.14) == ("", None, pytest.approx(1.0))

    # 2. One shoulder visible and mirrored hidden shoulder sits in the middle of the frame.
    body_one_mid = low_body(shoulders=[(6, (0.65, 0.95, 0.9))], head_count=3)
    assert faces.body_fit(box, body_one_mid, 0.3, 0.14) == ("", None, pytest.approx(1.0))

    # 3. Never relaxed during enrollment (usual_width=None).
    assert faces.body_fit(box, body_zero, 0.3, None)[0] == "no_shoulders"
    assert faces.body_fit(box, body_one_mid, 0.3, None)[0] == "no_shoulders"

    # 4. Photo too big or too small is still rejected against enrolled width.
    big_box = face_box(nose_y=0.75, width=0.25)
    assert faces.body_fit(big_box, body_zero, 0.3, 0.14)[0] == "bigger_than_usual"
    small_body = low_body(head_count=3, nose_y=0.84)
    small_box = face_box(nose_y=0.84, width=0.07)  # pred_shoulder_y ~= 0.97 >= 0.96, ratio 0.5
    assert faces.body_fit(small_box, small_body, 0.3, 0.14)[0] == "smaller_than_usual"

    # 5. Rejected when head is in top/middle of frame (shoulders should be visible).
    mid_body = person(shoulder_y=0.6)
    mid_body.keypoints[5] = (0.0, 0.0, 0.0)
    mid_body.keypoints[6] = (0.0, 0.0, 0.0)
    assert faces.body_fit(face_box(nose_y=0.4, width=0.12), mid_body, 0.3, 0.12)[0] == "no_shoulders"

    top_body = person(shoulder_y=0.35)
    top_body.keypoints[5] = (0.0, 0.0, 0.0)
    top_body.keypoints[6] = (0.0, 0.0, 0.0)
    assert faces.body_fit(face_box(nose_y=0.15, width=0.12), top_body, 0.3, 0.12)[0] == "no_shoulders"

    # 6. Rejected with fewer than 3 visible head landmarks.
    two_pts_zero = low_body(head_count=2)
    two_pts_one = low_body(shoulders=[(6, (0.65, 0.95, 0.9))], head_count=2)
    assert faces.body_fit(box, two_pts_zero, 0.3, 0.14)[0] == "no_shoulders"
    assert faces.body_fit(box, two_pts_one, 0.3, 0.14)[0] == "no_shoulders"


def test_look_finds_you():
    engine = FakeEngine()
    check, vector = faces.look(engine, IMAGE, person(), 0.3, faceprint())
    assert check.usable and check.similarity > 0.99 and check.real_score == 3.0
    assert vector is not None


def test_look_ignores_a_face_off_your_body():
    engine = FakeEngine()
    engine.faces = [(face_box(x=0.85), YOU, 3.0)]
    check, vector = faces.look(engine, IMAGE, person(), 0.3, faceprint())
    assert not check.found and vector is None


def test_look_in_the_dark_judges_nothing():
    engine = FakeEngine()
    engine.bright = 10.0
    check, vector = faces.look(engine, IMAGE, person(), 0.3, faceprint())
    assert check.found and check.too_dark and not check.usable and vector is None


def test_older_opencv_gets_the_older_face_finder():
    assert faces.opencv_version("4.6.0") == (4, 6, 0)
    assert faces.opencv_version("4.10.0-dev") == (4, 10, 0)
    assert faces.detector_for((4, 6, 0)) == faces.OLD_DETECTOR
    assert faces.detector_for((4, 10, 0)) == faces.DETECTOR


# --- Multi-faceprint v2, diversity filtering, best/top-K scoring & backward compat ---


def test_v1_faceprint_loads_cleanly_and_merges_with_v2(tmp_path):
    path = tmp_path / "face.npz"
    v_morning = unit_vec(128, 0, 0.0)
    np.savez(path, vectors=np.stack([v_morning, v_morning]), widths=np.array([0.12, 0.13], dtype=np.float32))
    v1, err = faces.load_faceprint_status(path)
    assert err is None and v1 is not None
    assert v1.model_name == "sface" and v1.embedding_dim == 128
    assert v1.brightnesses is None and v1.poses is None

    v_evening = unit_vec(128, 0, 0.55)
    v2_new = Faceprint(
        vectors=np.stack([v_evening]),
        widths=np.array([0.12], dtype=np.float32),
        brightnesses=np.array([62.0], dtype=np.float32),
        qualities=np.array([0.85], dtype=np.float32),
        poses=np.array([[0.15, 1.0, 0.48]], dtype=np.float32),
        model_id=faces.MODEL_ID_SFACE,
    )
    merged = faces.merge_faceprints(v1, v2_new, max_looks=50)
    assert len(merged.vectors) == 2
    assert faces.similarity(v_morning, merged, top_k=1) > 0.99
    assert faces.similarity(v_evening, merged, top_k=1) > 0.99

    faces.save_faceprint(path, merged)
    with np.load(path, allow_pickle=False) as data:
        assert "format_version" in data.files and "model_id" in data.files
        for key in data.files:
            arr = data[key]
            assert np.issubdtype(arr.dtype, np.number) and arr.dtype != np.bool_
            assert arr.ndim <= 2  # numbers only, never an HxWx3 image
    back, err = faces.load_faceprint_status(path)
    assert err is None and back is not None
    assert back.model_id == faces.MODEL_ID_SFACE
    assert back.brightnesses is not None and back.poses is not None and back.qualities is not None


def test_load_faceprint_status_rejects_corrupt_and_non_numeric_files(tmp_path):
    bad = tmp_path / "face.npz"
    # NaN in vectors
    vecs = np.stack([YOU, YOU]).copy()
    vecs[1, 0] = np.nan
    np.savez(bad, vectors=vecs, widths=np.array([0.12, 0.12], dtype=np.float32))
    fp, err = faces.load_faceprint_status(bad)
    assert fp is None and err is not None

    # Zero-norm vector
    np.savez(bad, vectors=np.zeros((2, 128), dtype=np.float32), widths=np.array([0.12, 0.12], dtype=np.float32))
    assert faces.load_faceprint_status(bad)[0] is None

    # Non-positive width
    np.savez(bad, vectors=np.stack([YOU]), widths=np.array([0.0], dtype=np.float32))
    assert faces.load_faceprint_status(bad)[0] is None

    # String data
    np.savez(bad, vectors=np.array([["a", "b"]]), widths=np.array([0.12], dtype=np.float32))
    assert faces.load_faceprint_status(bad)[0] is None

    # Mismatched model_id vs vector dimension (says w600k_mbf 512-D, has 128-D)
    np.savez(
        bad,
        vectors=np.stack([YOU]),
        widths=np.array([0.12], dtype=np.float32),
        model_id=np.array([faces.MODEL_ID_W600K_MBF], dtype=np.int32),
    )
    fp, err = faces.load_faceprint_status(bad)
    assert fp is None and "doesn't match" in err

    # Unknown model_id
    np.savez(
        bad,
        vectors=np.stack([YOU]),
        widths=np.array([0.12], dtype=np.float32),
        model_id=np.array([99], dtype=np.int32),
    )
    assert faces.load_faceprint_status(bad)[0] is None


def test_select_diverse_faceprints_dedups_keeps_best_quality_and_preserves_buckets():
    # 5 identical morning vectors with varying quality -> keeps single highest quality.
    vecs = [YOU.copy() for _ in range(5)]
    widths = [0.12] * 5
    bright = [180.0] * 5
    quals = [0.4, 0.95, 0.6, 0.5, 0.7]
    poses = [(0.0, 0.0, 0.5)] * 5
    # Plus identical vector in dim evening light and turned slightly left -> different buckets, both kept!
    vecs += [YOU.copy(), YOU.copy()]
    widths += [0.12, 0.12]
    bright += [60.0, 120.0]
    quals += [0.8, 0.85]
    poses += [(0.0, 0.0, 0.5), (-0.2, 0.0, 0.5)]

    fp = faces.select_diverse_faceprints(vecs, widths, bright, quals, poses, model_id=faces.MODEL_ID_SFACE, max_looks=50)
    assert len(fp.vectors) == 3
    cov = fp.coverage_summary()
    assert set(cov["lighting"]) == {"dim", "normal", "bright"}
    assert "left" in cov["angles"] and "center" in cov["angles"]
    # The bright center prototype should be the 0.95 quality sample.
    bright_idx = int(np.argmax(fp.brightnesses))
    assert abs(float(fp.qualities[bright_idx]) - 0.95) < 1e-5


def test_select_diverse_faceprints_respects_budget_without_evicting_old_lighting():
    # 30 diverse bright vectors + 10 diverse dim vectors, pruned down to max_looks=12.
    vecs, widths, bright, quals, poses = [], [], [], [], []
    for i in range(30):
        vecs.append(unit_vec(128, 0, i * 0.08, idx2=1 + (i % 10)))
        widths.append(0.12)
        bright.append(185.0)
        quals.append(0.8)
        poses.append((0.0, 0.0, 0.5))
    for i in range(10):
        vecs.append(unit_vec(128, 20, i * 0.12, idx2=21 + (i % 5)))
        widths.append(0.12)
        bright.append(62.0)
        quals.append(0.8)
        poses.append((0.0, 0.0, 0.5))

    fp = faces.select_diverse_faceprints(vecs, widths, bright, quals, poses, max_looks=12, dedup_similarity=0.999)
    assert len(fp.vectors) == 12
    cov = fp.coverage_summary()
    assert cov["lighting"]["dim"] >= 5 and cov["lighting"]["bright"] >= 5


def test_similarity_blended_top_k_helps_sparse_lighting_while_blocking_stranger():
    # 20 bright prototypes (orthogonal to evening) + 1 evening prototype.
    bright_vec = unit_vec(128, 0)
    evening_vec = unit_vec(128, 1)
    # Slightly shifted evening query (cosine ~0.68 to evening_vec, 0.30 to bright_vec).
    query = faces.normalized(0.68 * evening_vec + 0.30 * bright_vec + 0.67 * unit_vec(128, 2))
    fp = Faceprint(
        vectors=np.stack([bright_vec] * 20 + [evening_vec]),
        widths=np.full(21, 0.12, dtype=np.float32),
    )
    blended, best = faces.similarity_details(query, fp, top_k=3)
    assert best > 0.65
    # Blended score stays comfortably above 0.45 threshold even with only 1 evening prototype!
    assert blended > 0.52
    assert faces.similarity(query, fp, top_k=1) == pytest.approx(best, abs=1e-5)

    # Stranger with a single noisy 0.46 hit against one prototype and 0.0 against the rest stays below 0.45.
    stranger = faces.normalized(0.46 * evening_vec + 0.888 * unit_vec(128, 3))
    stranger_score = faces.similarity(stranger, fp, top_k=3)
    assert stranger_score < 0.40


def test_incompatible_model_dim_never_crashes_look_or_merge():
    fp_512 = Faceprint(np.stack([unit_vec(512, 0)]), np.array([0.12], dtype=np.float32), model_id=faces.MODEL_ID_W600K_MBF)
    fp_128 = Faceprint(np.stack([YOU]), np.array([0.12], dtype=np.float32), model_id=faces.MODEL_ID_SFACE)
    with pytest.raises(faces.FaceprintIncompatible):
        faces.similarity(YOU, fp_512)
    with pytest.raises(faces.FaceprintIncompatible):
        faces.merge_faceprints(fp_512, fp_128)

    engine = FakeEngine()  # returns 128-D YOU
    check, vec = faces.look(engine, IMAGE, person(), 0.3, fp_512)
    assert check.found and check.model_mismatch and not check.usable and check.similarity is None
    assert vec is None


# --- Facing-the-screen landmark checks ---


def test_assess_facing_accepts_frontal_slight_turn_and_rotated_level_pose():
    straight = make_face(yaw_shift=0.0, roll_deg=0.0, pitch_ratio=0.50)
    a = faces.assess_facing(straight)
    assert a.facing and a.available and a.reason == ""
    assert abs(a.yaw_ratio) < 0.02 and abs(a.roll_deg) < 0.5 and abs(a.pitch_ratio - 0.5) < 0.02

    # Mild turn & upward desk camera view stay within default tolerances.
    desk = make_face(yaw_shift=0.20, roll_deg=12.0, pitch_ratio=0.35)
    a_desk = faces.assess_facing(desk)
    assert a_desk.facing and abs(a_desk.yaw_ratio - 0.20) < 0.02 and abs(a_desk.roll_deg - 12.0) < 0.5

    # Desk-offset yaw (0.40) accepted with new 0.45 default; side profile (0.50) rejected.
    offset = make_face(yaw_shift=0.40, roll_deg=0.0, pitch_ratio=0.50)
    a_offset = faces.assess_facing(offset)
    assert a_offset.facing and abs(a_offset.yaw_ratio - 0.40) < 0.02
    assert faces.assess_facing(make_face(yaw_shift=-0.40)).facing

    # Swapped eye order (mirrored) still evaluates cleanly.
    swapped = make_face(yaw_shift=0.0, roll_deg=5.0, pitch_ratio=0.5, swap_eyes=True)
    assert faces.assess_facing(swapped).facing


def test_assess_facing_rejects_turned_tilted_looking_up_down_and_corrupt():
    assert faces.assess_facing(make_face(yaw_shift=-0.50)).reason == "turned_left"
    assert faces.assess_facing(make_face(yaw_shift=0.50)).reason == "turned_right"
    assert faces.assess_facing(make_face(roll_deg=35.0)).reason == "tilted"
    assert faces.assess_facing(make_face(pitch_ratio=0.10)).reason == "looking_up"
    assert faces.assess_facing(make_face(pitch_ratio=0.90)).reason == "looking_down"

    # Degenerate / corrupted landmarks (eyes collapsed or mouth above eyes) -> no ZeroDivisionError.
    collapsed = Face((100.0, 100.0, 80.0, 100.0), 0.9, np.array([100, 100, 80, 100, 140, 140, 140, 140, 140, 150, 130, 170, 150, 170, 0.9], dtype=np.float32))
    assert not faces.assess_facing(collapsed).facing and faces.assess_facing(collapsed).reason == "landmarks_invalid"

    # All-zero or short mock row -> available=False, facing=True.
    mock_face = Face((100.0, 100.0, 80.0, 100.0), 0.9, np.array([0.0], dtype=np.float32))
    a_mock = faces.assess_facing(mock_face)
    assert a_mock.facing and not a_mock.available


def test_look_skips_turned_away_face_unless_facing_check_disabled():
    box = face_box()
    px_box = (box[0] * W, box[1] * H, box[2] * W, box[3] * H)
    turned = make_face(box=px_box, yaw_shift=0.55)

    class TurnedEngine:
        def __init__(self):
            self.described = 0

        def find(self, _image):
            return [turned]

        def describe(self, _image, _face):
            self.described += 1
            return YOU

        def real_score(self, _image, _face):
            return 3.0

        def brightness(self, _image, _face):
            return 120.0

    eng = TurnedEngine()
    check, vec = faces.look(eng, IMAGE, person(), 0.3, faceprint(), unlock=UnlockSettings(facing_check=True))
    assert check.found and check.fits_body and not check.facing_screen and check.facing_reason == "turned_right"
    assert not check.usable and vec is None and eng.described == 0

    check2, vec2 = faces.look(eng, IMAGE, person(), 0.3, faceprint(), unlock=UnlockSettings(facing_check=False))
    assert check2.usable and check2.facing_screen and vec2 is not None and eng.described == 1


# --- Anti-spoof, sharpness, and temporal checks ---


def test_face_sharpness_distinguishes_crisp_from_blurry_and_empty():
    # Crisp checkerboard-like face texture vs flat/smooth gradient.
    crisp = np.zeros((120, 120, 3), dtype=np.uint8)
    crisp[::2, ::2] = 220
    crisp[1::2, 1::2] = 220
    flat = np.full((120, 120, 3), 128, dtype=np.uint8)
    assert faces.face_sharpness(crisp, (10, 10, 80, 80)) > 1000.0
    assert faces.face_sharpness(flat, (10, 10, 80, 80)) == 0.0
    assert faces.face_sharpness(crisp, (0, 0, 2, 2)) == 0.0


def test_silent_fas_box_margin_and_fusion():
    x1, y1, x2, y2 = faces.silent_fas_box(640, 480, (10, 10, 80, 100), 4.0)
    assert 0 <= x1 <= x2 < 640 and 0 <= y1 <= y2 < 480

    # [paper, real, screen]
    assert faces.silent_fas_margin([np.array([-3.0, 4.0, -3.0])]) > 3.0
    assert faces.silent_fas_margin([np.array([4.0, -2.0, -1.0])]) < -3.0
    assert faces.silent_fas_margin([np.array([-1.0, -2.0, 4.0])]) < -3.0
    # Numerically stable on huge logits
    val = faces.silent_fas_margin([np.array([0.0, 1000.0, 0.0])])
    assert math.isfinite(val) and val == pytest.approx(8.0)

    # Conservative fusion catches spoof detected by wider crop or SilentFAS even if tight crop was fooled.
    assert faces.fuse_spoof_scores([0.8, -3.0]) < 0.0
    assert faces.fuse_spoof_scores([2.0, 1.8], silent_score=-2.5) == pytest.approx(-2.5)
    assert faces.fuse_spoof_scores([3.0, 3.0], silent_score=2.0) == pytest.approx(2.5)
    # Mild indoor tight-crop wobble is overridden by strong wide-crop + SilentFAS consensus.
    assert faces.fuse_spoof_scores([-0.8, 7.3], silent_score=8.0) > 5.0
    assert faces.fuse_spoof_scores([-0.3, 2.7], silent_score=5.9) > 3.5
    # Strong 3-model evening-light consensus overrides moderate legacy tight-crop wobble.
    assert faces.fuse_spoof_scores([-1.9, 0.9], silent_score=7.1) > 0.0
    assert faces.fuse_spoof_scores([-2.2, 3.3], silent_score=7.9) > 0.0
    # High-confidence SilentFAS monitor-glare consensus (exact 7.2 lux live frame).
    assert faces.fuse_spoof_scores([-1.8, -0.2], silent_score=7.0) > 0.0
    # Strict spoof rejection: severe tight spoof, negative wide crop, negative or weak SilentFAS veto.
    assert faces.fuse_spoof_scores([-2.2, -0.3], silent_score=7.1) < 0.0
    assert faces.fuse_spoof_scores([-1.8, -0.6], silent_score=7.0) < 0.0
    assert faces.fuse_spoof_scores([-1.8, -0.2], silent_score=5.0) < 0.0
    assert faces.fuse_spoof_scores([-1.9, 2.0], silent_score=-0.5) < 0.0
    assert faces.fuse_spoof_scores([-3.5, 2.0], silent_score=7.1) < 0.0
    assert faces.fuse_spoof_scores([-2.2, 0.2], silent_score=2.5) < 0.0
    assert faces.fuse_spoof_scores([-3.5, 7.0], silent_score=8.0) < 0.0
    assert faces.fuse_spoof_scores([-0.5, -1.0], silent_score=8.0) < 0.0
    assert faces.fuse_spoof_scores([-0.5, 5.0], silent_score=1.5) < 0.0


def test_landmark_geometry_allows_foreshortened_desk_angle_and_rejects_collapsed():
    def with_eye_ratio(ratio: float) -> Face:
        x, y, w, h = 100.0, 100.0, 100.0, 120.0
        cx, ey = x + w / 2.0, y + 40.0
        ed = w * ratio
        row = np.array(
            [x, y, w, h, cx - ed / 2.0, ey, cx + ed / 2.0, ey, cx, ey + 25.0, cx - 12.0, ey + 55.0, cx + 12.0, ey + 55.0, 0.95],
            dtype=np.float32,
        )
        return Face((x, y, w, h), 0.95, row)

    assert faces.landmark_geometry_ok(with_eye_ratio(0.15)) == (True, "")
    assert faces.landmark_geometry_ok(with_eye_ratio(0.08)) == (False, "landmarks_invalid")
    assert faces.landmark_geometry_ok(with_eye_ratio(0.0)) == (False, "landmarks_invalid")


def test_steady_unlock_body_bridges_brief_shoulder_dropout_and_resets_on_shift(tmp_path):
    from desk_presence.app import DeskPresence
    from desk_presence.events import EventLog
    from desk_presence.keyboard import PracticeKeyboard
    from test_parts import FakeHelper

    settings = config.Settings(event_log=str(tmp_path / "events.jsonl"))
    app = DeskPresence(settings, PracticeKeyboard(), FakeHelper(), EventLog(settings.event_log), clock=lambda: 0.0)
    full = person(x=0.5)
    # Seed valid shoulders at t=1.0
    out0 = app._steady_unlock_body(full, 1.0, 0.3)
    assert out0.visible(5, 0.3) and out0.visible(6, 0.3)

    # Drop both shoulders 0.6s later (head steady): cached shoulders fill in cleanly.
    dropped = person(x=0.5)
    dropped.keypoints[5] = (0.0, 0.0, 0.0)
    dropped.keypoints[6] = (0.0, 0.0, 0.0)
    bridged = app._steady_unlock_body(dropped, 1.6, 0.3)
    assert bridged.visible(5, 0.3) and bridged.visible(6, 0.3)

    # Past 1.0s expiry: shoulders are no longer substituted.
    expired = app._steady_unlock_body(dropped, 2.2, 0.3)
    assert not expired.visible(5, 0.3) and not expired.visible(6, 0.3)

    # Head jump > 0.15 clears cached shoulders immediately.
    app._steady_unlock_body(full, 3.0, 0.3)
    shifted = person(x=0.75)
    shifted.keypoints[5] = (0.0, 0.0, 0.0)
    shifted.keypoints[6] = (0.0, 0.0, 0.0)
    cleared = app._steady_unlock_body(shifted, 3.2, 0.3)
    assert not cleared.visible(5, 0.3) and not cleared.visible(6, 0.3)


def test_temporal_anti_spoof_frozen_frames_attacks_and_recovery():
    rng = np.random.default_rng(7)
    base_img = rng.integers(30, 220, size=(200, 200, 3), dtype=np.uint8)
    box_px = (40.0, 40.0, 80.0, 90.0)
    box_n = (0.2, 0.2, 0.4, 0.45)

    # 1. Identical textured frames (frozen replay) flagged by 3rd frame.
    t = faces.TemporalAntiSpoof()
    s1, r1 = t.update(1.0, base_img, box_px, box_n, 2.5)
    s2, r2 = t.update(1.2, base_img, box_px, box_n, 2.5)
    s3, r3 = t.update(1.4, base_img, box_px, box_n, 2.5)
    assert s1 > 0 and s2 > 0 and s3 <= -2.0 and r3 == "frozen_frame"

    # 2. Natural camera noise across frames passes cleanly.
    t.reset()
    for i in range(4):
        noisy = np.clip(base_img.astype(np.int16) + rng.integers(-6, 7, size=base_img.shape), 0, 255).astype(np.uint8)
        s, r = t.update(1.0 + i * 0.2, noisy, box_px, box_n, 2.8)
        assert s > 2.0 and r == ""

    # 3. Real frames followed by sudden photo attack caught immediately on attack frame!
    t.reset()
    for i, raw in enumerate([3.0, 3.0, -3.0]):
        noisy = np.clip(base_img.astype(np.int16) + rng.integers(-6, 7, size=base_img.shape), 0, 255).astype(np.uint8)
        s, _ = t.update(1.0 + i * 0.2, noisy, box_px, box_n, raw)
    assert s == pytest.approx(-3.0)

    # 4. Photo with one lucky positive glitch stays rejected.
    t.reset()
    for i, raw in enumerate([-2.5, -2.0, 0.3]):
        noisy = np.clip(base_img.astype(np.int16) + rng.integers(-6, 7, size=base_img.shape), 0, 255).astype(np.uint8)
        s, _ = t.update(1.0 + i * 0.2, noisy, box_px, box_n, raw)
    assert s == pytest.approx(-2.0)

    # 5. Single real-face glitch followed by 2 real frames recovers.
    t.reset()
    for i, raw in enumerate([-0.5, 3.0, 3.0]):
        noisy = np.clip(base_img.astype(np.int16) + rng.integers(-6, 7, size=base_img.shape), 0, 255).astype(np.uint8)
        s, _ = t.update(1.0 + i * 0.2, noisy, box_px, box_n, raw)
    assert s == pytest.approx(3.0)

    # 6. Blank synthetic test image is never falsely flagged as frozen.
    t.reset()
    for i in range(4):
        s, r = t.update(1.0 + i * 0.2, IMAGE, box_px, box_n, 3.0)
        assert s > 2.0 and r != "frozen_frame"

    # 7. Stale expected_generation does not mutate state after reset.
    gen = t.generation
    t.reset()
    s, r = t.update(10.0, base_img, box_px, box_n, -3.0, expected_generation=gen)
    assert s == pytest.approx(-3.0) and r == "" and t._last_time is None


# --- FaceEngine optional v2 model loading & graceful fallback (fake cv2, no hardware) ---


def _install_fake_cv2(monkeypatch, *, strong_fails=False, strong_dim=512, silent_logits=(0.0, 3.0, 0.0)):
    class FakeCv2Error(Exception):
        pass

    class FakeDetector:
        def setInputSize(self, _sz):
            pass

        def detect(self, _img):
            return 0, None

    class FakeSFace:
        def alignCrop(self, img, _row):
            return np.zeros((112, 112, 3), dtype=np.uint8)

        def feature(self, _aligned):
            return unit_vec(128, 0).reshape(1, 128)

    class FakeNet:
        def __init__(self, path):
            self.path = path

        def setInput(self, _blob):
            pass

        def forward(self):
            if faces.STRONG_RECOGNIZER in self.path:
                return unit_vec(strong_dim, 0).reshape(1, strong_dim)
            if faces.SILENT_FAS_V2 in self.path or faces.SILENT_FAS_V1SE in self.path:
                return np.array([silent_logits], dtype=np.float32)
            return np.array([[2.5, -1.0]], dtype=np.float32)

    class FakeDNN:
        @staticmethod
        def readNetFromONNX(path):
            if strong_fails and faces.STRONG_RECOGNIZER in path:
                raise FakeCv2Error("unsupported op")
            return FakeNet(path)

        @staticmethod
        def blobFromImage(img, scalefactor=1.0, size=(112, 112), mean=(0, 0, 0), swapRB=False):
            return np.zeros((1, 3, size[1], size[0]), dtype=np.float32)

    mod = types.ModuleType("cv2")
    mod.__version__ = "4.8.0"
    mod.error = FakeCv2Error
    mod.BORDER_REFLECT_101 = 0
    mod.COLOR_BGR2RGB = 0
    mod.INTER_AREA = 0
    mod.INTER_LINEAR = 0
    mod.LMEDS = 0
    mod.FaceDetectorYN = types.SimpleNamespace(create=lambda *a, **k: FakeDetector())
    mod.FaceRecognizerSF = types.SimpleNamespace(create=lambda *a, **k: FakeSFace())
    mod.dnn = FakeDNN
    mod.setNumThreads = lambda _n: None
    mod.setUseOptimized = lambda _b: None
    mod.copyMakeBorder = lambda part, *_a: np.zeros((max(part.shape[0], 128), max(part.shape[1], 128), 3), dtype=np.uint8)
    mod.cvtColor = lambda img, _c: img
    mod.resize = lambda img, sz, **_k: np.zeros((sz[1], sz[0], 3), dtype=np.uint8)
    mod.estimateAffinePartial2D = lambda *_a, **_k: (np.eye(2, 3, dtype=np.float32), None)
    mod.warpAffine = lambda _img, _m, sz, **_k: np.zeros((sz[1], sz[0], 3), dtype=np.uint8)
    monkeypatch.setitem(sys.modules, "cv2", mod)


def _seed_base_models(models_dir):
    models_dir.mkdir(parents=True, exist_ok=True)
    for name in (faces.DETECTOR, faces.RECOGNIZER, faces.REAL_FACE):
        (models_dir / name).write_bytes(b"fake-onnx")


def test_face_engine_uses_optional_v2_models_and_falls_back_cleanly(tmp_path, monkeypatch):
    _seed_base_models(tmp_path)
    _install_fake_cv2(monkeypatch)

    # Base models only -> SFace 128-D, no SilentFAS.
    eng_base = faces.FaceEngine(str(tmp_path), unlock=UnlockSettings(face_model="auto"))
    assert eng_base.model_name == "sface" and eng_base.embedding_dim == 128
    assert eng_base.silent_fas_nets == []
    assert eng_base.describe(IMAGE, make_face()).shape == (128,)

    # Add optional v2 models -> "auto" picks w600k_mbf (512-D) for fresh enrollment and loads SilentFAS!
    for name in faces.OPTIONAL_MODEL_FILES:
        (tmp_path / name).write_bytes(b"fake-onnx")
    eng_v2 = faces.FaceEngine(str(tmp_path), unlock=UnlockSettings(face_model="auto"))
    assert eng_v2.model_name == "w600k_mbf" and eng_v2.embedding_dim == 512
    assert len(eng_v2.silent_fas_nets) == 2
    assert eng_v2.describe(IMAGE, make_face()).shape == (512,)
    assert eng_v2.real_score(IMAGE, make_face()) > 2.0

    # Existing v1 sface faceprint -> "auto" respects preferred_model="sface" so upgrades never break!
    eng_compat = faces.FaceEngine(str(tmp_path), unlock=UnlockSettings(face_model="auto"), preferred_model="sface")
    assert eng_compat.model_name == "sface" and eng_compat.embedding_dim == 128

    # If optional model fails to load on an older OpenCV -> graceful fallback to SFace.
    _install_fake_cv2(monkeypatch, strong_fails=True)
    eng_fallback = faces.FaceEngine(str(tmp_path), unlock=UnlockSettings(face_model="w600k_mbf"))
    assert eng_fallback.model_name == "sface" and eng_fallback.embedding_dim == 128

    # Benchmark runs offline cleanly.
    stats = eng_v2.benchmark(runs=3)
    assert stats["recognizer"] == "w600k_mbf" and stats["embedding_dim"] == 512
    assert stats["total_ms"] >= 0.0 and "under_150ms" in stats


# --- Config backward compatibility & strict validation ---


def test_unlock_config_backward_compat_and_validation(tmp_path):
    f = tmp_path / "c.toml"
    # Older config without any new [unlock] keys loads cleanly with safe defaults.
    f.write_text("[unlock]\nmode = 'practice'\nmatch_threshold = 0.5\n")
    s = config.load(f)
    assert s.unlock.face_model == "auto"
    assert s.unlock.match_top_k == 3
    assert s.unlock.facing_check is True
    assert s.unlock.anti_spoof_multicrop is True
    assert s.unlock.max_yaw_ratio == pytest.approx(0.45)
    assert s.unlock.min_unlock_sharpness == pytest.approx(12.0)

    # Invalid values, bools, nan/inf, and out-of-range settings must be rejected.
    bad_configs = [
        "[unlock]\nface_model = 'unknown'\n",
        "[unlock]\nmatch_top_k = 0\n",
        "[unlock]\nmatch_top_k = true\n",
        "[unlock]\nmax_enrolled_looks = 5\n",
        "[unlock]\nmax_enrolled_looks = 5000\n",
        "[unlock]\nmax_yaw_ratio = 0.0\n",
        "[unlock]\nmax_yaw_ratio = 1.5\n",
        "[unlock]\nmax_yaw_ratio = nan\n",
        "[unlock]\nmax_yaw_ratio = false\n",
        "[unlock]\nmax_roll_degrees = 0\n",
        "[unlock]\nmax_roll_degrees = 95\n",
        "[unlock]\nmin_pitch_ratio = 0.8\nmax_pitch_ratio = 0.5\n",
        "[unlock]\nmin_enroll_sharpness = -1.0\n",
        "[unlock]\nmin_enroll_sharpness = inf\n",
        "[unlock]\nmin_unlock_sharpness = -1.0\n",
        "[unlock]\nmin_unlock_sharpness = 1000.1\n",
        "[unlock]\nmin_unlock_sharpness = nan\n",
        "[unlock]\nmin_unlock_sharpness = inf\n",
        "[unlock]\nmin_unlock_sharpness = true\n",
        "[unlock]\nreal_face_threshold = nan\n",
        "[unlock]\nmatch_threshold = 0.0\n",
        "[unlock]\nmatch_threshold = 1.5\n",
        "[unlock]\nmatch_frames = 0\n",
        "[unlock]\nfake_frames = 0\n",
        "[unlock]\ngive_up_seconds = 0\n",
        "[unlock]\nmax_hours = -1\n",
    ]
    for bad in bad_configs:
        f.write_text(bad)
        with pytest.raises(ValueError, match="."):
            config.load(f)


def test_look_skips_real_score_on_mismatch_unless_requested():
    class CountingEngine(FakeEngine):
        def __init__(self):
            super().__init__()
            self.real_calls = 0

        def real_score(self, _image, _face):
            self.real_calls += 1
            return 2.5

    class CountingSpoof(faces.TemporalAntiSpoof):
        def __init__(self):
            super().__init__()
            self.updates = 0

        def update(self, *args, **kwargs):
            self.updates += 1
            return super().update(*args, **kwargs)

    eng = CountingEngine()
    eng.faces = [(face_box(), SOMEONE_ELSE, 2.5)]
    spoof = CountingSpoof()
    unlock = UnlockSettings(match_threshold=0.5)

    check, _ = faces.look(eng, IMAGE, person(), 0.3, faceprint(), unlock=unlock, temporal_spoof=spoof, now=1.0)
    assert check.usable and check.similarity < 0.5
    assert check.real_score is None
    assert eng.real_calls == 0 and spoof.updates == 0

    check2, _ = faces.look(
        eng, IMAGE, person(), 0.3, faceprint(), unlock=unlock,
        temporal_spoof=spoof, now=1.2, check_real_on_mismatch=True,
    )
    assert check2.real_score == pytest.approx(2.5)
    assert eng.real_calls == 1 and spoof.updates == 1


def test_look_head_crop_hit_offsets_box_and_landmarks():
    # person() nose is at (0.5, 0.4) -> crop on 640x480 is 352x264 at (x1=144, y1=60).
    full_box = face_box()
    full_px = (full_box[0] * W, full_box[1] * H, full_box[2] * W, full_box[3] * H)
    full_face = make_face(box=full_px, yaw_shift=0.0, roll_deg=0.0, pitch_ratio=0.5)
    x1, y1 = 144, 60
    crop_row = full_face.row.copy()
    crop_row[0] -= x1
    crop_row[1] -= y1
    crop_row[4:14:2] -= x1
    crop_row[5:14:2] -= y1
    crop_face = Face((full_px[0] - x1, full_px[1] - y1, full_px[2], full_px[3]), 0.95, crop_row)

    class CropEngine:
        supports_crop = True

        def __init__(self):
            self.shapes = []
            self.seen_face = None

        def find(self, image):
            self.shapes.append(image.shape[:2])
            if image.shape[:2] == (264, 352):
                return [crop_face]
            raise AssertionError("full-frame find should not run after a crop hit")

        def describe(self, _image, face):
            self.seen_face = face
            return YOU

        def real_score(self, _image, _face):
            return 3.0

        def brightness(self, _image, _face):
            return 120.0

    eng = CropEngine()
    check, vec = faces.look(eng, IMAGE, person(), 0.3, faceprint())
    assert eng.shapes == [(264, 352)]
    assert check.usable and vec is not None
    assert eng.seen_face.box == pytest.approx(full_px)
    assert np.allclose(eng.seen_face.row[:14], full_face.row[:14])


def test_look_head_crop_falls_back_to_full_frame_on_miss():
    full_box = face_box()
    full_px = (full_box[0] * W, full_box[1] * H, full_box[2] * W, full_box[3] * H)
    full_face = make_face(box=full_px)

    class FallbackEngine:
        supports_crop = True

        def __init__(self):
            self.shapes = []

        def find(self, image):
            self.shapes.append(image.shape[:2])
            if image.shape[:2] == (264, 352):
                return []
            return [full_face]

        def describe(self, _image, _face):
            return YOU

        def real_score(self, _image, _face):
            return 3.0

        def brightness(self, _image, _face):
            return 120.0

    eng = FallbackEngine()
    check, vec = faces.look(eng, IMAGE, person(), 0.3, faceprint())
    assert eng.shapes == [(264, 352), (480, 640)]
    assert check.usable and vec is not None


def test_look_skips_crop_for_small_image():
    small_img = np.zeros((200, 300, 3), dtype=np.uint8)
    small_face = make_face(box=(132.0, 58.0, 36.0, 47.0))

    class SmallEngine:
        supports_crop = True

        def __init__(self):
            self.shapes = []

        def find(self, image):
            self.shapes.append(image.shape[:2])
            return [small_face]

        def describe(self, _image, _face):
            return YOU

        def real_score(self, _image, _face):
            return 3.0

        def brightness(self, _image, _face):
            return 120.0

    eng = SmallEngine()
    check, vec = faces.look(eng, small_img, person(), 0.3, faceprint())
    assert eng.shapes == [(200, 300)]
    assert check.usable and vec is not None


def test_look_skips_blurred_textured_frame_without_burning_fake_strikes():
    from desk_presence.presence import Observation, State
    from desk_presence.unlock import UnlockPolicy

    # Smooth gradient face region: real pixel variation (std >> 1) but near-zero sharpness.
    blurred = np.zeros((H, W, 3), dtype=np.uint8)
    ramp = np.linspace(40, 200, W, dtype=np.uint8)
    blurred[:, :, :] = ramp[None, :, None]

    # High-frequency checkerboard face region: sharp (sharpness >> 12).
    sharp = np.zeros((H, W, 3), dtype=np.uint8)
    sharp[::2, ::2] = 220
    sharp[1::2, 1::2] = 40

    class CountingSpoofEngine(FakeEngine):
        def __init__(self):
            super().__init__()
            self.real_calls = 0

        def real_score(self, _image, _face):
            self.real_calls += 1
            return -2.5  # would burn a fake strike if reached

    eng = CountingSpoofEngine()
    spoof = faces.TemporalAntiSpoof()
    unlock = UnlockSettings(min_unlock_sharpness=12.0, fake_frames=2)
    policy = UnlockPolicy(unlock, enrolled=True, live=False)
    policy.note_lock(0.0)

    # 1. Blurred textured frame is skipped as too_blurry BEFORE anti-spoof and burns 0 strikes.
    check_blur, vec_blur = faces.look(eng, blurred, person(), 0.3, faceprint(), unlock=unlock, temporal_spoof=spoof, now=1.0)
    assert check_blur.found and check_blur.too_blurry and not check_blur.usable
    assert check_blur.spoof_reason == "too_blurry" and check_blur.real_score is None
    assert vec_blur is None and eng.real_calls == 0

    obs = Observation(time=1.0, state=State.SEATED, second_person=False)
    decisions = policy.step(obs, check_blur, None, paused=False)
    assert decisions == [] and policy.fakes == 0 and policy.streak == []

    # 2. Sharp textured frame passes blur gate and reaches anti-spoof normally.
    check_sharp, vec_sharp = faces.look(eng, sharp, person(), 0.3, faceprint(), unlock=unlock, temporal_spoof=spoof, now=1.2)
    assert check_sharp.usable and not check_sharp.too_blurry
    assert check_sharp.real_score == pytest.approx(-2.5) and eng.real_calls == 1 and vec_sharp is not None

    # 3. Blank flat synthetic image (std == 0) remains safe and reaches anti-spoof.
    check_flat, _ = faces.look(eng, IMAGE, person(), 0.3, faceprint(), unlock=unlock, temporal_spoof=spoof, now=1.4)
    assert check_flat.usable and not check_flat.too_blurry
    assert eng.real_calls == 2

    # 4. Setting min_unlock_sharpness=0 disables the blur gate on textured frames too.
    check_off, _ = faces.look(
        eng, blurred, person(), 0.3, faceprint(),
        unlock=UnlockSettings(min_unlock_sharpness=0.0), temporal_spoof=spoof, now=1.6,
    )
    assert check_off.usable and eng.real_calls == 3


def test_real_score_silent_early_exit_and_multicrop_fast_path(tmp_path, monkeypatch):
    _seed_base_models(tmp_path)
    for name in faces.OPTIONAL_MODEL_FILES:
        (tmp_path / name).write_bytes(b"fake-onnx")
    _install_fake_cv2(monkeypatch)

    eng = faces.FaceEngine(str(tmp_path), unlock=UnlockSettings(face_model="auto", anti_spoof_multicrop=True))
    assert eng.anti_spoof_multicrop and len(eng.silent_fas_nets) == 2
    sample = make_face()

    primary_calls: list[float] = []
    silent_value: list[float | None] = [-2.5]
    primary_map = {1.5: 2.0, 2.0: 1.8}

    def fake_primary(_image, _face, scale):
        primary_calls.append(scale)
        return primary_map[scale]

    def fake_silent(_image, _face):
        return silent_value[0]

    monkeypatch.setattr(eng, "_real_score_primary", fake_primary)
    monkeypatch.setattr(eng, "_real_score_silent_fas", fake_silent)

    # a) Negative SilentFAS early-exits with 0 MiniFAS primary calls.
    score = eng.real_score(IMAGE, sample)
    assert score == pytest.approx(-2.5)
    assert primary_calls == []
    assert eng.last_real_parts == {"silent": -2.5}

    # b) Strong real consensus (silent >= 3.0 and tight >= 1.5) skips crop_2.0.
    primary_calls.clear()
    silent_value[0] = 4.0
    primary_map[1.5] = 2.0
    score = eng.real_score(IMAGE, sample)
    assert primary_calls == [1.5]
    assert eng.last_real_parts == {"crop_1.5": 2.0, "silent": 4.0}
    assert score == pytest.approx(faces.fuse_spoof_scores([2.0], 4.0))

    # c) Borderline / negative tight crop runs full multi-crop (both 1.5 and 2.0).
    primary_calls.clear()
    silent_value[0] = 5.0
    primary_map[1.5] = -0.3
    primary_map[2.0] = 2.7
    score = eng.real_score(IMAGE, sample)
    assert primary_calls == [1.5, 2.0]
    assert eng.last_real_parts == {"crop_1.5": -0.3, "crop_2.0": 2.7, "silent": 5.0}
    assert score == pytest.approx(faces.fuse_spoof_scores([-0.3, 2.7], 5.0))

    # d) Mild positive SilentFAS (< 3.0) also runs full multi-crop.
    primary_calls.clear()
    silent_value[0] = 2.2
    primary_map[1.5] = 2.5
    primary_map[2.0] = 2.0
    score = eng.real_score(IMAGE, sample)
    assert primary_calls == [1.5, 2.0]
    assert eng.last_real_parts == {"crop_1.5": 2.5, "crop_2.0": 2.0, "silent": 2.2}
    assert score == pytest.approx(faces.fuse_spoof_scores([2.5, 2.0], 2.2))

    # e) When silent returns None, runs both crops without a "silent" key.
    primary_calls.clear()
    silent_value[0] = None
    score = eng.real_score(IMAGE, sample)
    assert primary_calls == [1.5, 2.0]
    assert eng.last_real_parts == {"crop_1.5": 2.5, "crop_2.0": 2.0}
    assert score == pytest.approx(faces.fuse_spoof_scores([2.5, 2.0], None))

    # f) When anti_spoof_multicrop is False, only runs crop_1.5 and never SilentFAS.
    eng.anti_spoof_multicrop = False
    primary_calls.clear()
    silent_called = False

    def fail_silent(_image, _face):
        nonlocal silent_called
        silent_called = True
        return -5.0

    monkeypatch.setattr(eng, "_real_score_silent_fas", fail_silent)
    primary_map[1.5] = 1.9
    score = eng.real_score(IMAGE, sample)
    assert not silent_called and primary_calls == [1.5]
    assert eng.last_real_parts == {"crop_1.5": 1.9}
    assert score == pytest.approx(1.9)


def test_face_engine_find_downscales_full_frame_and_rescales_box_and_landmarks():
    seen = {}

    class FakeDetector:
        def setInputSize(self, size):
            seen["input_size"] = size

        def detect(self, img):
            seen["img_shape"] = img.shape[:2]
            # Box + 5 landmarks in 320x240 space
            row = np.array([
                100.0, 60.0, 40.0, 50.0,
                112.0, 78.0, 128.0, 78.0, 120.0, 90.0, 114.0, 100.0, 126.0, 100.0,
                0.95,
            ], dtype=np.float32)
            return 1, row.reshape(1, 15)

    class FakeCV2:
        INTER_AREA = 3

        @staticmethod
        def resize(img, size, interpolation=None):
            seen["resize"] = size
            return np.zeros((size[1], size[0], 3), dtype=img.dtype)

    eng = object.__new__(faces.FaceEngine)
    eng.cv2 = FakeCV2()
    eng.detector = FakeDetector()

    found = eng.find(np.zeros((480, 640, 3), dtype=np.uint8))
    assert seen["resize"] == (320, 240)
    assert seen["input_size"] == (320, 240)
    assert seen["img_shape"] == (240, 320)
    assert len(found) == 1
    assert found[0].box == pytest.approx((200.0, 120.0, 80.0, 100.0))
    assert found[0].row[4:14:2] == pytest.approx([224.0, 256.0, 240.0, 228.0, 252.0])
    assert found[0].row[5:14:2] == pytest.approx([156.0, 156.0, 180.0, 200.0, 200.0])


def _install_fake_onnxruntime(monkeypatch, *, fail_load=False, calls=None):
    recorded = calls if calls is not None else {}

    class FakeSessionOptions:
        def __init__(self):
            self.intra_op_num_threads = None
            self.inter_op_num_threads = None
            self.graph_optimization_level = None

    class FakeGraphOpt:
        ORT_ENABLE_ALL = 99

    class FakeInput:
        name = "input"

    class FakeSession:
        def __init__(self, path, sess_options=None, providers=None):
            if fail_load:
                raise RuntimeError("ort load failed")
            recorded.setdefault("sessions", []).append((path, sess_options, providers))
            self.path = path

        def get_inputs(self):
            return [FakeInput()]

        def run(self, _outputs, inputs):
            arr = next(iter(inputs.values()))
            recorded.setdefault("runs", []).append((self.path, arr.shape, arr.dtype))
            if faces.STRONG_RECOGNIZER in self.path:
                return [unit_vec(512, 0).reshape(1, 512)]
            if faces.SILENT_FAS_V2 in self.path or faces.SILENT_FAS_V1SE in self.path:
                return [np.array([[0.0, 3.0, 0.0]], dtype=np.float32)]
            return [np.array([[2.5, -1.0]], dtype=np.float32)]

    ort = types.ModuleType("onnxruntime")
    ort.SessionOptions = FakeSessionOptions
    ort.GraphOptimizationLevel = FakeGraphOpt
    ort.InferenceSession = FakeSession
    monkeypatch.setitem(sys.modules, "onnxruntime", ort)
    return recorded


def test_onnx_runner_opencv_fallback_when_ort_missing_or_fails(tmp_path, monkeypatch):
    _install_fake_cv2(monkeypatch)
    import cv2

    model_path = tmp_path / faces.REAL_FACE
    model_path.write_bytes(b"fake-onnx")
    blob = np.zeros((1, 3, 128, 128), dtype=np.float32)

    # Absent onnxruntime -> transparent OpenCV fallback.
    monkeypatch.setitem(sys.modules, "onnxruntime", None)
    runner_missing = faces._OnnxRunner(model_path, cv2)
    assert runner_missing.backend == "opencv"
    out_missing = runner_missing.forward(blob)
    assert out_missing.shape == (1, 2) and out_missing.dtype == np.float32

    # Failing onnxruntime load -> transparent OpenCV fallback.
    _install_fake_onnxruntime(monkeypatch, fail_load=True)
    runner_fail = faces._OnnxRunner(model_path, cv2)
    assert runner_fail.backend == "opencv"
    out_fail = runner_fail.forward(blob)
    assert out_fail.shape == (1, 2) and out_fail.dtype == np.float32


def test_face_engine_uses_onnxruntime_and_reports_backend(tmp_path, monkeypatch):
    _seed_base_models(tmp_path)
    for name in faces.OPTIONAL_MODEL_FILES:
        (tmp_path / name).write_bytes(b"fake-onnx")
    _install_fake_cv2(monkeypatch)

    # Without onnxruntime -> backend is "opencv".
    monkeypatch.setitem(sys.modules, "onnxruntime", None)
    eng_cv = faces.FaceEngine(str(tmp_path), unlock=UnlockSettings(face_model="auto"))
    assert eng_cv.loaded_models["backend"] == "opencv"
    assert eng_cv.benchmark(runs=2)["backend"] == "opencv"

    # With onnxruntime -> backend is "onnxruntime" and session options match Pi 4B tuning.
    recorded = _install_fake_onnxruntime(monkeypatch)
    eng_ort = faces.FaceEngine(str(tmp_path), unlock=UnlockSettings(face_model="auto"))
    assert eng_ort.loaded_models["backend"] == "onnxruntime"
    assert eng_ort.benchmark(runs=2)["backend"] == "onnxruntime"
    assert eng_ort.real_net.backend == "onnxruntime"
    assert eng_ort.strong_net.backend == "onnxruntime"
    assert all(net.backend == "onnxruntime" for _, _, net in eng_ort.silent_fas_nets)
    assert len(recorded["sessions"]) == 4
    for _path, opts, providers in recorded["sessions"]:
        assert opts.intra_op_num_threads == 4
        assert opts.inter_op_num_threads == 1
        assert opts.graph_optimization_level == 99
        assert providers == ["CPUExecutionProvider"]
    assert eng_ort.describe(IMAGE, make_face()).shape == (512,)
    assert eng_ort.real_score(IMAGE, make_face()) > 2.0
