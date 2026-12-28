"""The wave seen as movement beside the head, on made-up pictures."""

import math

import numpy as np

from desk_presence import config
from desk_presence.config import GestureSettings
from desk_presence.gestures import GestureDetector
from desk_presence.motion import MotionWave
from test_gestures import body, dropped, frames, sent
from desk_presence import protocol

H, W = 480, 640
NOSE_X, NOSE_Y = 0.5, 0.4  # where body() puts the head
rng = np.random.default_rng(1)


def picture(hand_x=None, head_dx=0.0, light=0):
    """A dim room, a face, and maybe a hand at (hand_x, head height), in picture fractions."""
    img = np.full((H, W, 3), 40 + light, np.int16)
    yy, xx = np.ogrid[:H, :W]
    cx, cy = (NOSE_X + head_dx) * W, NOSE_Y * H
    img[(xx - cx) ** 2 + (yy - cy) ** 2 < 55 ** 2] = 150 + light
    if hand_x is not None:
        hx = int(hand_x * W)
        img[int(cy) - 35:int(cy) + 25, hx - 20:hx + 20] = 200 + light
    img += rng.integers(-6, 7, img.shape, dtype=np.int16)  # sensor noise
    return np.clip(img, 0, 255).astype(np.uint8)


def armless(p):
    return dropped(p, 7, 8, 9, 10)  # the camera reports no elbows or wrists at all


def run(images, step=0.1, settings=None):
    d = GestureDetector(settings or GestureSettings())
    person = armless(body())
    return [(round(i * step, 2), g) for i, img in enumerate(images) if (g := d.update(person, i * step, img))]


def waving(side=1, seconds=2.5, hz=1.5, step=0.1):
    middle = NOSE_X + side * 0.95 * 0.3  # beside the head
    return [picture(middle + 0.06 * math.sin(2 * math.pi * hz * i * step)) for i in range(int(seconds / step))]


def test_a_hand_waving_beside_the_head_is_a_wave():
    for side in (-1, 1):
        found = run(waving(side))
        assert [g for _, g in found] == ["wave"], side
        assert found[0][0] <= 2.0


def test_stillness_lights_and_swaying_are_not_waves():
    still = [picture(NOSE_X + 0.28)] * 30
    flicker = [picture(light=40 if i % 2 else 0) for i in range(30)]
    sway = [picture(head_dx=0.04 * math.sin(2 * math.pi * 1.5 * i * 0.1)) for i in range(30)]
    reach = [picture(None if i < 10 else NOSE_X + 0.28) for i in range(30)]  # a hand comes up once and stays
    assert run(still + flicker + sway + reach) == []


def test_waves_by_movement_can_be_switched_off():
    assert run(waving(), settings=GestureSettings(motion_wave=False)) == []


def test_no_picture_no_motion_wave():
    d = GestureDetector(GestureSettings())
    assert all(d.update(armless(body()), i * 0.1, None) is None for i in range(30))


def test_wrists_in_view_take_over():
    # With a wrist reported (resting on the desk, below the shoulder) nothing is raised, so
    # movement still counts; with a raised wrist, the wrist-based wave decides.
    d = GestureDetector(GestureSettings())
    raised_still = body(right=(0.75, 0.35))
    found = [d.update(raised_still, i * 0.1, img) for i, img in enumerate(waving())]
    assert "wave" not in found


def test_buddy_asks_for_pictures_while_you_are_here(tmp_path):
    from test_gestures import buddy

    app, helper, _ = buddy(tmp_path)
    assert app.wants_images
    app.settings.gestures.motion_wave = False
    assert not app.wants_images


def test_buddy_waves_back_at_movement(tmp_path):
    from desk_presence.pose import Frame
    from test_gestures import buddy

    app, helper, _ = buddy(tmp_path)
    for i, img in enumerate(waving()):
        app.handle(Frame(1.0 + i * 0.1, [armless(body())], 100.0, img))
    assert protocol.GESTURE_WAVE in sent(helper)


def test_only_a_small_grey_copy_is_kept():
    m = MotionWave()
    m.update(picture(), armless(body()), 0.3, 0.0)
    assert m.previous.shape == (H // 4, W // 4)


def test_thirty_fps_wave_and_compact_high_wave_are_detected():
    # At 30 FPS adjacent frames are only 33 ms apart; time-paced diffing keeps waves visible.
    middle = NOSE_X + 0.95 * 0.3
    fps30 = [
        picture(middle + 0.06 * math.sin(2 * math.pi * 1.2 * (i / 30.0)))
        for i in range(75)
    ]
    found = run(fps30, step=1 / 30.0)
    assert [g for _, g in found] == ["wave"]
    # Smaller wrist-sized wave (0.045 width amplitude) still triggers cleanly.
    compact = [
        picture(middle + 0.045 * math.sin(2 * math.pi * 1.3 * i * 0.1))
        for i in range(30)
    ]
    assert [g for _, g in run(compact)] == ["wave"]


def test_head_clipped_off_frame_does_not_bypass_face_calm_guard():
    # Put nose right on the top edge so the face box is clipped out of view.
    m = MotionWave()
    clipped = body()
    pts = list(clipped.keypoints)
    pts[0] = (0.5, 0.01, 0.9)
    pts[3] = (0.44, 0.01, 0.9)
    pts[4] = (0.56, 0.01, 0.9)
    person = armless(type(clipped)(pts))
    assert not any(m.update(img, person, 0.3, i * 0.1) for i, img in enumerate(waving()))


def test_turning_reports_progress_after_first_swing():
    m = MotionWave()
    person = armless(body())
    saw_turning_before_fire = False
    for i, img in enumerate(waving()):
        t = i * 0.1
        fired = m.update(img, person, 0.3, t)
        if fired:
            break
        if m.turning(t):
            saw_turning_before_fire = True
    assert saw_turning_before_fire


def test_shrink_matches_float_mean_for_bgr_and_grey():
    from desk_presence.motion import STEP, shrink

    bgr = rng.integers(0, 256, (120, 160, 3), dtype=np.uint8)
    expected = bgr[::STEP, ::STEP].mean(axis=2).astype(np.int16)
    assert np.array_equal(shrink(bgr), expected)
    grey = bgr[:, :, 0]
    assert np.array_equal(shrink(grey), grey[::STEP, ::STEP].astype(np.int16))


def _low_light_frame(bg=20, hand_x=None, hand_level=36, noise=2):
    img = np.full((H, W, 3), bg, np.int16)
    yy, xx = np.ogrid[:H, :W]
    cx, cy = NOSE_X * W, NOSE_Y * H
    img[(xx - cx) ** 2 + (yy - cy) ** 2 < 55 ** 2] = bg + 28
    if hand_x is not None:
        hx = int(hand_x * W)
        img[int(cy) - 35:int(cy) + 25, hx - 20:hx + 20] = hand_level
    if noise > 0:
        img += rng.integers(-noise, noise + 1, img.shape, dtype=np.int16)
    return np.clip(img, 0, 255).astype(np.uint8)


def test_low_light_wave_uses_lower_adaptive_threshold():
    from desk_presence.motion import CHANGE

    middle = NOSE_X + 0.95 * 0.3
    dim_wave = [
        _low_light_frame(bg=20, hand_x=middle + 0.06 * math.sin(2 * math.pi * 1.5 * i * 0.1), hand_level=36, noise=2)
        for i in range(25)
    ]
    m = MotionWave()
    person = armless(body())
    fired = False
    for i, img in enumerate(dim_wave):
        if m.update(img, person, 0.3, i * 0.1):
            fired = True
            break
    assert fired
    assert m.last_threshold < CHANGE


def test_high_iso_dark_noise_raises_threshold_and_never_false_waves():
    noisy_dark = [_low_light_frame(bg=20, hand_x=None, noise=10) for _ in range(30)]
    m = MotionWave()
    person = armless(body())
    assert not any(m.update(img, person, 0.3, i * 0.1) for i, img in enumerate(noisy_dark))
    assert m.last_threshold >= 12


def test_bright_room_keeps_default_threshold_floor():
    from desk_presence.motion import CHANGE

    bright = [picture(light=80) for _ in range(3)]
    m = MotionWave()
    person = armless(body())
    for i, img in enumerate(bright):
        m.update(img, person, 0.3, i * 0.1)
    assert m.last_threshold >= CHANGE
