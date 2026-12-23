"""Unit and end-to-end offline tests for physical desk QR / ArUco action cards."""

from __future__ import annotations

import ast
import importlib.util
import json
import sys
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from desk_presence import config, protocol
from desk_presence.__main__ import cards_test_image, format_card_status
from desk_presence.app import DeskPresence
from desk_presence.cards import (
    ALLOWED_TOKENS,
    CARDS,
    CARDS_BY_TOKEN,
    CardDecoder,
    CardDetection,
    CardScanner,
    decode_all_fiducials,
    decode_fiducial,
    marker_bits,
    marker_grid,
    normalize_token,
    parse_card_token,
)
from desk_presence.config import CardSettings, Settings
from desk_presence.events import EventLog
from desk_presence.keyboard import PracticeKeyboard
from desk_presence.pose import Frame
from desk_presence.presence import State
from helpers import person
from test_parts import FakeHelper

REPO_ROOT = Path(__file__).resolve().parents[2]
MAKE_CARDS_PATH = REPO_ROOT / "docs" / "make_desk_cards.py"


def _load_card_generator():
    spec = importlib.util.spec_from_file_location("make_desk_cards", MAKE_CARDS_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["make_desk_cards"] = mod
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------------------
# 1. Strict allowlist & security parsing
# ---------------------------------------------------------------------------


def test_allowlist_contains_exact_eight_actions():
    assert ALLOWED_TOKENS == {
        "BUDDY:PAUSE",
        "BUDDY:PAUSE_2H",
        "BUDDY:RESUME",
        "BUDDY:FOCUS_25",
        "BUDDY:FOCUS_45",
        "BUDDY:ON_CALL",
        "BUDDY:BEDTIME",
        "BUDDY:SUMMARY",
    }
    assert len(CARDS) == 8


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("BUDDY:PAUSE", "BUDDY:PAUSE"),
        ("buddy:pause_2h", "BUDDY:PAUSE_2H"),
        ("  Buddy:Resume \r\n", "BUDDY:RESUME"),
        ("\tbuddy:focus_25\n", "BUDDY:FOCUS_25"),
        (b"BUDDY:FOCUS_45\n", "BUDDY:FOCUS_45"),
        (b"  buddy:on_call  ", "BUDDY:ON_CALL"),
        ("BUDDY:BEDTIME", "BUDDY:BEDTIME"),
        ("buddy:summary", "BUDDY:SUMMARY"),
    ],
)
def test_parse_card_token_accepts_valid_allowlisted_payloads(raw, expected):
    spec = parse_card_token(raw)
    assert spec is not None
    assert spec.token == expected
    assert normalize_token(raw) == expected


@pytest.mark.parametrize(
    "bad",
    [
        None,
        "",
        "   ",
        12345,
        ["BUDDY:PAUSE"],
        "https://example.com/BUDDY:PAUSE",
        "http://127.0.0.1:8080/cmd",
        "file:///etc/passwd",
        "javascript:alert(1)",
        "BUDDY:PAUSE; rm -rf /",
        "BUDDY:PAUSE|whoami",
        "BUDDY:PAUSE&&calc",
        "BUDDY:PAUSE`id`",
        "$(BUDDY:PAUSE)",
        "BUDDY:UNLOCK",
        "BUDDY:LOCK",
        "BUDDY:EXEC",
        "BUDDY:PIN_1234",
        "BUDDY:",
        "PAUSE",
        "BUDDY:PAUSE\x00",
        "BUDDY:PAUSE\nBUDDY:RESUME",
        "\x1b[31mBUDDY:PAUSE",
        "BUDDY:PAUS\u00c9",
        "BUDDY:PAUSE\U0001f525",
        "\u00a0BUDDY:PAUSE",
        b"\xff\xfeBUDDY:PAUSE",
        " " * 25 + "BUDDY:PAUSE",  # > 32 chars
        "BUDDY:PAUSE" + " " * 25,  # > 32 chars
        b"A" * 40,
    ],
)
def test_parse_card_token_silently_rejects_untrusted_payloads(bad):
    assert parse_card_token(bad) is None
    assert normalize_token(bad) is None


# ---------------------------------------------------------------------------
# 2. Fiducial dictionary properties & pure-NumPy end-to-end pipeline (no cv2)
# ---------------------------------------------------------------------------


def test_dict_4x4_50_patterns_have_strong_rotational_separation():
    mats = [marker_bits(spec.marker_id) for spec in CARDS]
    min_dist = 16
    for i, m_i in enumerate(mats):
        grid = marker_grid(i)
        assert grid.shape == (6, 6)
        assert int(grid[0, :].sum()) == 0 and int(grid[5, :].sum()) == 0
        assert int(grid[:, 0].sum()) == 0 and int(grid[:, 5].sum()) == 0
        for j, m_j in enumerate(mats):
            for k in range(4):
                if i == j and k == 0:
                    continue
                dist = int(np.sum(m_i != np.rot90(m_j, k)))
                min_dist = min(min_dist, dist)
    assert min_dist >= 6


def test_end_to_end_generate_render_rotate_decode_without_cv2(tmp_path):
    gen = _load_card_generator()
    written = gen.generate_cards(tmp_path)
    assert len(written) == 9  # 1 sheet + 8 individual cards

    decoder = CardDecoder(use_cv2=False)
    for spec in CARDS:
        card_path = tmp_path / f"card-{spec.action}.png"
        assert card_path.exists()
        with Image.open(card_path) as img:
            rgb = img.convert("RGB")
            for angle in (0, 90, 180, 270):
                rotated = rgb.rotate(angle, expand=True, fillcolor=(255, 255, 255))
                det = decoder.decode(np.asarray(rotated))
                assert det is not None, f"Failed to decode {spec.token} at {angle} deg"
                assert det.token == spec.token
                assert det.action == spec.action
                assert det.marker_id == spec.marker_id
                assert det.source == "fiducial"


def test_end_to_end_card_tilted_and_embedded_in_camera_frame_180_rotated():
    gen = _load_card_generator()
    decoder = CardDecoder(use_cv2=False)
    rng = np.random.default_rng(42)

    for spec, tilt in ((CARDS_BY_TOKEN["BUDDY:PAUSE"], 0), (CARDS_BY_TOKEN["BUDDY:FOCUS_25"], 15), (CARDS_BY_TOKEN["BUDDY:ON_CALL"], -25)):
        card = gen.render_card(spec).resize((150, 190), Image.Resampling.BILINEAR)
        if tilt:
            card = card.rotate(tilt, expand=True, fillcolor=(220, 220, 220))
        # Build a realistic 640x480 BGR camera frame with uneven lighting + mild noise.
        ys = np.linspace(110, 180, 480, dtype=np.float32)[:, None]
        xs = np.linspace(-25, 25, 640, dtype=np.float32)[None, :]
        bg = np.clip(ys + xs, 40, 230).astype(np.uint8)
        frame_bgr = np.stack([bg, bg, bg], axis=2)

        card_arr = np.asarray(card)[:, :, ::-1]  # RGB -> BGR
        ch, cw = card_arr.shape[:2]
        y0, x0 = 120, 340
        frame_bgr[y0 : y0 + ch, x0 : x0 + cw] = card_arr

        # Add gentle sensor noise and rotate entire camera frame 180 deg (Camera Buddy mount).
        noisy = np.clip(frame_bgr.astype(np.int16) + rng.integers(-6, 7, size=frame_bgr.shape), 0, 255).astype(np.uint8)
        upside_down = np.ascontiguousarray(noisy[::-1, ::-1])

        det = decoder.decode(upside_down)
        assert det is not None, f"Failed to decode embedded {spec.token} tilt={tilt}"
        assert det.token == spec.token
        assert det.source == "fiducial"


def test_sheet_decodes_all_eight_cards_and_single_decode_rejects_ambiguity():
    gen = _load_card_generator()
    sheet = gen.render_sheet()
    arr = np.asarray(sheet)

    all_found = decode_all_fiducials(arr)
    assert {d.token for d in all_found} == ALLOWED_TOKENS
    # Single-card camera decode must refuse an ambiguous multi-card frame.
    assert decode_fiducial(arr) is None


def test_pure_numpy_decoder_rejects_non_cards_and_corrupt_inputs():
    decoder = CardDecoder(use_cv2=False)
    rng = np.random.default_rng(7)

    assert decoder.decode(None) is None
    assert decoder.decode(np.empty((0, 0), dtype=np.uint8)) is None
    assert decoder.decode(np.zeros((10, 10), dtype=np.uint8)) is None
    assert decoder.decode(np.zeros((240, 320, 3), dtype=np.uint8)) is None
    assert decoder.decode(np.full((240, 320, 3), 255, dtype=np.uint8)) is None
    assert decoder.decode(np.full((240, 320), 128, dtype=np.uint8)) is None
    assert decoder.decode(rng.integers(0, 256, size=(240, 320), dtype=np.uint8)) is None
    assert decoder.decode(np.full((100, 100), np.nan, dtype=np.float32)) is None

    # A dark square with an invalid 4x4 bit pattern (all-white interior) must not match.
    fake = np.full((200, 200), 255, dtype=np.uint8)
    fake[40:160, 40:160] = 0
    fake[60:140, 60:140] = 255
    assert decoder.decode(fake) is None


# ---------------------------------------------------------------------------
# 3. OpenCV QR & ArUco backends (mocked cleanly for CI without cv2)
# ---------------------------------------------------------------------------


def test_cv2_qr_detector_enforces_strict_allowlist():
    class FakeQR:
        def __init__(self, payloads):
            self.payloads = payloads

        def detectAndDecodeMulti(self, _img):
            return True, self.payloads, None, None

    class FakeCV2:
        def __init__(self, payloads):
            self._payloads = payloads

        def QRCodeDetector(self):
            return FakeQR(self._payloads)

    blank = np.full((120, 120, 3), 200, dtype=np.uint8)

    # Valid allowlisted QR code
    d_ok = CardDecoder(cv2_module=FakeCV2(["  buddy:focus_45\r\n"]))
    det = d_ok.decode(blank)
    assert det == CardDetection("BUDDY:FOCUS_45", "focus_45", "qr", 4)

    # Malicious URLs / shell commands / unknown BUDDY tokens are silently rejected
    d_bad = CardDecoder(cv2_module=FakeCV2(["https://evil.example", "BUDDY:PAUSE; rm -rf /", "BUDDY:UNLOCK"]))
    assert d_bad.decode(blank) is None

    # One malicious QR alongside one valid card -> ignores malicious, accepts valid
    d_mix = CardDecoder(cv2_module=FakeCV2(["https://coffee-shop.example", "BUDDY:SUMMARY"]))
    det_mix = d_mix.decode(blank)
    assert det_mix == CardDetection("BUDDY:SUMMARY", "summary", "qr", 7)

    # Raw bytes QR payload is decoded cleanly without str(bytes) mangling
    d_bytes = CardDecoder(cv2_module=FakeCV2([b"BUDDY:PAUSE\n"]))
    assert d_bytes.decode(blank) == CardDetection("BUDDY:PAUSE", "pause", "qr", 0)

    # Two distinct valid cards in one frame -> ambiguous -> ignored
    d_ambig = CardDecoder(cv2_module=FakeCV2(["BUDDY:PAUSE", "BUDDY:RESUME"]))
    assert d_ambig.decode(blank) is None


def test_cv2_aruco_supports_new_and_legacy_apis_and_filters_ids():
    blank = np.full((120, 120, 3), 200, dtype=np.uint8)

    # OpenCV 4.7+ API: getPredefinedDictionary + ArucoDetector
    class FakeArucoNew:
        DICT_4X4_50 = 0

        def __init__(self, ids):
            self._ids = ids

        def getPredefinedDictionary(self, _d):
            return object()

        def DetectorParameters(self):
            return object()

        def ArucoDetector(self, _dict, _params):
            ids = self._ids

            class Det:
                def detectMarkers(self, _img):
                    return [], np.array(ids) if ids is not None else None, []

            return Det()

    class FakeCV2New:
        def __init__(self, ids):
            self.aruco = FakeArucoNew(ids)

    det = CardDecoder(cv2_module=FakeCV2New([[5]])).decode(blank)
    assert det == CardDetection("BUDDY:ON_CALL", "on_call", "aruco", 5)

    # Unknown ArUco IDs (8..49) are silently ignored
    assert CardDecoder(cv2_module=FakeCV2New([[12], [49]])).decode(blank) is None
    # Boolean and float IDs must never coerce to allowlisted marker IDs
    assert CardDecoder(cv2_module=FakeCV2New([[True]])).decode(blank) is None
    assert CardDecoder(cv2_module=FakeCV2New([[0.9]])).decode(blank) is None
    # Two different valid IDs -> ambiguous -> None
    assert CardDecoder(cv2_module=FakeCV2New([[0], [2]])).decode(blank) is None

    # OpenCV 4.6 (Pi Bookworm) legacy API: Dictionary_get + detectMarkers
    class FakeArucoLegacy:
        DICT_4X4_50 = 0

        def Dictionary_get(self, _d):
            return object()

        def detectMarkers(self, _img, _d):
            return [], np.array([[6]]), []

    class FakeCV2Legacy:
        aruco = FakeArucoLegacy()

    det_legacy = CardDecoder(cv2_module=FakeCV2Legacy()).decode(blank)
    assert det_legacy == CardDetection("BUDDY:BEDTIME", "bedtime", "aruco", 6)


def test_cv2_error_falls_back_cleanly_to_pure_numpy_fiducial():
    gen = _load_card_generator()
    card_img = np.asarray(gen.render_card(CARDS_BY_TOKEN["BUDDY:RESUME"]))

    class BrokenQR:
        def detectAndDecodeMulti(self, _img):
            raise RuntimeError("broken cv2")

    class BrokenCV2:
        def QRCodeDetector(self):
            return BrokenQR()

    det = CardDecoder(cv2_module=BrokenCV2()).decode(card_img)
    assert det is not None
    assert det.token == "BUDDY:RESUME"
    assert det.source == "fiducial"


# ---------------------------------------------------------------------------
# 4. Rate limiter, multi-frame debounce, and per-card cooldown
# ---------------------------------------------------------------------------


class StubDecoder:
    def __init__(self, seq):
        self.seq = list(seq)
        self.calls = 0

    def decode(self, _image):
        idx = self.calls
        self.calls += 1
        token = self.seq[idx] if idx < len(self.seq) else self.seq[-1]
        if token is None:
            return None
        spec = CARDS_BY_TOKEN[token]
        return CardDetection(spec.token, spec.action, "fiducial", spec.marker_id)


def test_scanner_rate_limits_to_scan_fps():
    stub = StubDecoder(["BUDDY:PAUSE"])
    scanner = CardScanner(CardSettings(enabled=True, scan_fps=1.0, confirm_frames=2, cooldown_seconds=10.0), decoder=stub)
    dummy = np.zeros((32, 32), dtype=np.uint8)

    # 5 calls within 0.8s -> decoder runs only once (at t=0.0)
    for t in (0.0, 0.2, 0.4, 0.6, 0.8):
        assert scanner.scan(dummy, t) is None
    assert stub.calls == 1

    # Next call at t=1.0 runs 2nd scan -> confirms and triggers!
    det = scanner.scan(dummy, 1.0)
    assert stub.calls == 2
    assert det is not None and det.token == "BUDDY:PAUSE"


def test_scanner_debounce_and_per_card_cooldown():
    # Hold PAUSE continuously for 12s -> fires once at t=1.0, silent during cooldown, fires again at t=12.0
    stub = StubDecoder(["BUDDY:PAUSE"])
    scanner = CardScanner(CardSettings(enabled=True, scan_fps=1.0, confirm_frames=2, cooldown_seconds=10.0), decoder=stub)
    dummy = np.zeros((32, 32), dtype=np.uint8)

    fired = []
    for t in range(13):
        det = scanner.scan(dummy, float(t))
        if det is not None:
            fired.append((t, det.token))
    assert fired == [(1, "BUDDY:PAUSE"), (11, "BUDDY:PAUSE")]


def test_scanner_single_glitch_never_triggers_and_other_card_ignores_first_cooldown():
    stub = StubDecoder([
        "BUDDY:PAUSE", None, "BUDDY:PAUSE",  # glitch, blank, glitch -> never confirms
        "BUDDY:PAUSE",                       # 2nd in a row -> confirms at t=3
        "BUDDY:RESUME", "BUDDY:RESUME",      # different card triggers immediately during PAUSE cooldown
    ])
    scanner = CardScanner(CardSettings(enabled=True, scan_fps=1.0, confirm_frames=2, cooldown_seconds=10.0), decoder=stub)
    dummy = np.zeros((32, 32), dtype=np.uint8)

    results = [(t, scanner.scan(dummy, float(t))) for t in range(6)]
    fired = [(t, d.token) for t, d in results if d is not None]
    assert fired == [(3, "BUDDY:PAUSE"), (5, "BUDDY:RESUME")]


def test_scanner_stale_streak_does_not_confirm_after_long_gap():
    stub = StubDecoder(["BUDDY:BEDTIME"])
    scanner = CardScanner(CardSettings(enabled=True, scan_fps=1.0, confirm_frames=2, cooldown_seconds=10.0), decoder=stub)
    dummy = np.zeros((32, 32), dtype=np.uint8)

    assert scanner.scan(dummy, 0.0) is None
    # 20 seconds later, a single flash must start a fresh streak rather than pairing with t=0
    assert scanner.scan(dummy, 20.0) is None
    det = scanner.scan(dummy, 21.0)
    assert det is not None and det.token == "BUDDY:BEDTIME"


# ---------------------------------------------------------------------------
# 5. Config [cards] defaults, backward compatibility, and strict validation
# ---------------------------------------------------------------------------


def test_cards_config_defaults_and_backward_compatibility(tmp_path):
    s = Settings()
    assert s.cards.enabled is False
    assert s.cards.practice_mode is True
    assert s.cards.scan_fps == 1.0
    assert s.cards.confirm_frames == 2
    assert s.cards.cooldown_seconds == 10.0

    # Older config without [cards] still loads with safe defaults
    old = tmp_path / "old.toml"
    old.write_text("practice_mode = false\n[presence]\naway_seconds = 6.0\n", encoding="utf-8")
    loaded = config.load(old)
    assert loaded.cards == CardSettings()

    # Example config parses cleanly
    example = config.load(REPO_ROOT / "pi" / "config.example.toml")
    assert example.cards.enabled is False
    assert example.cards.practice_mode is True


@pytest.mark.parametrize(
    "bad_toml",
    [
        "[cards]\nenabled = 1\n",
        "[cards]\npractice_mode = 'yes'\n",
        "[cards]\nscan_fps = true\n",
        "[cards]\nscan_fps = 0\n",
        "[cards]\nscan_fps = -1.0\n",
        "[cards]\nscan_fps = 31.0\n",
        "[cards]\nscan_fps = nan\n",
        "[cards]\nscan_fps = inf\n",
        "[cards]\nscan_fps = -inf\n",
        "[cards]\nconfirm_frames = true\n",
        "[cards]\nconfirm_frames = 0\n",
        "[cards]\nconfirm_frames = 21\n",
        "[cards]\nconfirm_frames = 1.5\n",
        "[cards]\ncooldown_seconds = false\n",
        "[cards]\ncooldown_seconds = -0.1\n",
        "[cards]\ncooldown_seconds = 3601.0\n",
        "[cards]\ncooldown_seconds = nan\n",
        "[cards]\ncooldown_seconds = inf\n",
        "[cards]\nunknown_key = 1\n",
    ],
)
def test_cards_config_rejects_invalid_values(tmp_path, bad_toml):
    f = tmp_path / "bad.toml"
    f.write_text(bad_toml, encoding="utf-8")
    with pytest.raises(ValueError):
        config.load(f)


# ---------------------------------------------------------------------------
# 6. DeskPresence integration (practice mode first, presence gate, live actions)
# ---------------------------------------------------------------------------


def _make_app(tmp_path, *, practice_mode=True, cards_enabled=True, cards_practice=True, decoder=None):
    settings = Settings(
        practice_mode=practice_mode,
        event_log=str(tmp_path / "events.jsonl"),
        cards=CardSettings(
            enabled=cards_enabled,
            practice_mode=cards_practice,
            scan_fps=1.0,
            confirm_frames=2,
            cooldown_seconds=10.0,
        ),
    )
    now = [0.0]
    helper = FakeHelper()
    helper.pc_locked = False
    kb = PracticeKeyboard()
    scanner = CardScanner(settings.cards, decoder=decoder) if decoder is not None else None
    app = DeskPresence(settings, kb, helper, EventLog(settings.event_log), clock=lambda: now[0], card_scanner=scanner)
    return app, helper, kb, now


def _read_events(tmp_path):
    p = tmp_path / "events.jsonl"
    if not p.exists():
        return []
    return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines()]


@pytest.mark.parametrize(
    "global_practice,card_practice",
    [
        (True, True),
        (True, False),
        (False, True),
    ],
)
def test_app_cards_practice_mode_double_lock_logs_would_card_action_only(tmp_path, global_practice, card_practice):
    gen = _load_card_generator()
    card_img = np.asarray(gen.render_card(CARDS_BY_TOKEN["BUDDY:PAUSE"]))
    decoder = CardDecoder(use_cv2=False)
    app, helper, kb, now = _make_app(
        tmp_path,
        practice_mode=global_practice,
        cards_enabled=True,
        cards_practice=card_practice,
        decoder=decoder,
    )
    # Settle into SEATED, then show the PAUSE card at t=1.0 and t=2.0
    for t in (0.0, 0.5, 1.0, 2.0):
        now[0] = t
        img = card_img if t >= 1.0 else None
        app.handle(Frame(t, [person()], 100.0, img))

    evts = _read_events(tmp_path)
    would = [e for e in evts if e["event"] == "would_card_action"]
    assert len(would) == 1
    assert would[0]["token"] == "BUDDY:PAUSE"
    assert would[0]["action"] == "pause"
    assert not any(e["event"] == "card_action" for e in evts)
    assert app.pause.until is None
    assert protocol.PAUSED not in helper.sent
    assert kb.would_have_pressed == []
    assert app._display_action[0] == "WOULD PAUSE"


def test_app_cards_only_scan_when_enabled_and_seated_or_standing(tmp_path):
    stub = StubDecoder(["BUDDY:PAUSE"])
    dummy = np.zeros((40, 40, 3), dtype=np.uint8)

    # Disabled -> never scans, wants_images ignores cards
    app_off, _, _, now = _make_app(tmp_path / "off", practice_mode=False, cards_enabled=False, cards_practice=False, decoder=stub)
    app_off.settings.gestures.enabled = False
    for t in (0.0, 1.0, 2.0):
        now[0] = t
        app_off.handle(Frame(t, [person()], 100.0, dummy))
    assert stub.calls == 0
    assert not app_off.wants_images

    # Enabled -> does NOT scan while AWAY or TOO_DARK; scans while SEATED
    app_on, _, _, now = _make_app(tmp_path / "on", practice_mode=False, cards_enabled=True, cards_practice=False, decoder=stub)
    app_on.settings.gestures.enabled = False
    # AWAY frames
    for t in (0.0, 1.0):
        now[0] = t
        app_on.handle(Frame(t, [], 100.0, dummy))
    assert stub.calls == 0
    assert not app_on.wants_images

    # TOO_DARK frame
    now[0] = 2.0
    app_on.handle(Frame(2.0, [person()], 0.5, dummy))
    assert stub.calls == 0
    assert not app_on.wants_images

    # Settle into SEATED -> wants_images becomes True and scanner runs
    for t in (3.0, 3.6, 4.6, 5.6):
        now[0] = t
        app_on.handle(Frame(t, [person()], 100.0, dummy))
    assert app_on.wants_images
    assert stub.calls >= 2
    assert app_on.pause.until is not None


def test_app_live_card_actions_pause_2h_resume_focus_on_call_bedtime_summary(tmp_path):
    gen = _load_card_generator()
    decoder = CardDecoder(use_cv2=False)
    app, helper, kb, now = _make_app(
        tmp_path,
        practice_mode=False,
        cards_enabled=True,
        cards_practice=False,
        decoder=decoder,
    )
    app.unlock.set_pin("1234")  # verify PIN stays untouched and never logged

    def show_card(token: str, t0: float):
        img = np.asarray(gen.render_card(CARDS_BY_TOKEN[token]))
        for dt in (0.0, 1.0):
            now[0] = t0 + dt
            app.handle(Frame(now[0], [person()], 100.0, img))

    # Settle into SEATED first
    for t in (0.0, 0.5):
        now[0] = t
        app.handle(Frame(t, [person()], 100.0))

    # PAUSE_2H -> paused for 7200s
    show_card("BUDDY:PAUSE_2H", 2.0)
    assert app.pause.until == pytest.approx(3.0 + 7200.0)
    assert protocol.PAUSED in helper.sent

    # RESUME works even while paused
    show_card("BUDDY:RESUME", 5.0)
    assert app.pause.until is None
    assert protocol.RESUMED in helper.sent

    # FOCUS_25, FOCUS_45, ON_CALL, BEDTIME, SUMMARY
    show_card("BUDDY:FOCUS_25", 8.0)
    assert app.active_mode == "focus_25"
    assert app._display_action[0] == "FOCUS 25M"

    show_card("BUDDY:FOCUS_45", 11.0)
    assert app.active_mode == "focus_45"
    assert app._display_action[0] == "FOCUS 45M"

    show_card("BUDDY:ON_CALL", 14.0)
    assert app.active_mode == "on_call"
    assert app.pause.until is not None
    assert app._display_action[0] == "ON CALL"

    show_card("BUDDY:BEDTIME", 17.0)
    assert app.active_mode == "bedtime"
    assert app._display_action[0] == "BEDTIME"

    show_card("BUDDY:SUMMARY", 20.0)
    assert app._display_action[0] == "SUMMARY"

    # Cards never press keys and never leak/touch the PIN
    assert kb.would_have_pressed == []
    assert app.unlock.pin == "1234"
    raw_log = (tmp_path / "events.jsonl").read_text(encoding="utf-8")
    assert "1234" not in raw_log


def test_scanner_lazy_decoder_and_active_mode_expiry_and_event_summary(tmp_path):
    from desk_presence import events

    # Lazy decoder init: constructing DeskPresence with cards disabled does not initialize CardDecoder
    app_off, _, _, _ = _make_app(tmp_path / "off", cards_enabled=False)
    assert app_off.cards._decoder is None

    # Active mode expires cleanly when active_mode_until passes
    stub = StubDecoder(["BUDDY:FOCUS_25"])
    app, _, _, now = _make_app(
        tmp_path / "mode",
        practice_mode=False,
        cards_enabled=True,
        cards_practice=False,
        decoder=stub,
    )
    dummy = np.zeros((40, 40, 3), dtype=np.uint8)
    for t in (0.0, 0.5, 1.5):
        now[0] = t
        app.handle(Frame(t, [person()], 100.0, dummy))
    assert app.active_mode == "focus_25"
    now[0] = 1600.0
    app.handle(Frame(1600.0, [person()], 100.0))
    assert app.active_mode is None
    assert app.active_mode_until is None

    # `events.summarize` includes card_action and would_card_action
    log_path = tmp_path / "mode" / "events.jsonl"
    log = EventLog(str(log_path))
    log.write("would_card_action", token="BUDDY:PAUSE", action="pause", source="fiducial")
    summary = events.summarize(str(log_path))
    assert "card_action" in summary
    assert "would_card_action" in summary


# ---------------------------------------------------------------------------
# 7. CLI helpers (`cards-test --image`, `format_card_status`, generator CLI)
# ---------------------------------------------------------------------------


def test_cards_test_image_and_formatter_and_generator_cli(tmp_path, capsys):
    gen = _load_card_generator()
    assert gen.main(["--out", str(tmp_path)]) == 0
    capsys.readouterr()

    assert cards_test_image(str(tmp_path / "card-focus_25.png")) == 0
    out = capsys.readouterr().out
    assert "BUDDY:FOCUS_25" in out

    assert cards_test_image(str(tmp_path / "desk-cards-sheet.png")) == 0
    out_sheet = capsys.readouterr().out
    assert "8 cards" in out_sheet

    blank_path = tmp_path / "blank.png"
    Image.new("RGB", (200, 200), (255, 255, 255)).save(blank_path)
    assert cards_test_image(str(blank_path)) == 1
    assert cards_test_image(str(tmp_path / "missing.png")) == 1

    stub = StubDecoder(["BUDDY:PAUSE"])
    scanner = CardScanner(CardSettings(enabled=True), decoder=stub)
    dummy = np.zeros((32, 32), dtype=np.uint8)
    scanner.scan(dummy, 0.0)
    det = scanner.scan(dummy, 1.0)
    line = format_card_status(scanner, 1.0, triggered=det)
    assert "BUDDY:PAUSE" in line and "TRIGGERED=BUDDY:PAUSE" in line


# ---------------------------------------------------------------------------
# 8. Static privacy & Python 3.11 compatibility checks
# ---------------------------------------------------------------------------


def test_cards_modules_are_python_311_clean_and_strictly_offline():
    forbidden_imports = {"urllib", "http", "socket", "requests", "subprocess", "webbrowser", "ftplib"}
    files_to_check = [
        REPO_ROOT / "pi" / "desk_presence" / "cards.py",
        MAKE_CARDS_PATH,
        REPO_ROOT / "pi" / "desk_presence" / "config.py",
        REPO_ROOT / "pi" / "desk_presence" / "app.py",
        REPO_ROOT / "pi" / "desk_presence" / "__main__.py",
    ]
    for path in files_to_check:
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path), feature_version=(3, 11))
        if path in (REPO_ROOT / "pi" / "desk_presence" / "cards.py", MAKE_CARDS_PATH):
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        assert alias.name.split(".")[0] not in forbidden_imports, f"Forbidden import {alias.name} in {path}"
                elif isinstance(node, ast.ImportFrom) and node.module:
                    assert node.module.split(".")[0] not in forbidden_imports, f"Forbidden import {node.module} in {path}"
