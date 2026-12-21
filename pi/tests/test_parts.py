import json

import pytest

from desk_presence import config, protocol
from desk_presence.app import DeskPresence
from desk_presence.events import EventLog, summarize
from desk_presence.helper_link import HelperLink
from desk_presence.keyboard import LEFT_GUI, KEY_L, PracticeKeyboard, UsbKeyboard
from desk_presence.pause import PauseSwitch
from desk_presence.presence import State
from helpers import frame, person


def test_windows_l_report(tmp_path):
    dev = tmp_path / "hidg0"
    dev.write_bytes(b"")
    UsbKeyboard(str(dev)).lock_pc()
    assert dev.read_bytes() == bytes([LEFT_GUI, 0, KEY_L, 0, 0, 0, 0, 0]) + bytes(8)


def test_protocol_ignores_anything_unexpected():
    assert protocol.parse(b"LOCKED\n", protocol.FROM_PC) == "LOCKED"
    assert protocol.parse(b"rm -rf /\n", protocol.FROM_PC) is None
    assert protocol.parse(b"\xff\xfe", protocol.FROM_PC) is None
    assert protocol.parse(b"LOCKED" * 20, protocol.FROM_PC) is None


def test_helper_status_goes_stale():
    now = [0.0]
    link = HelperLink("unused", on_pause=lambda: None, clock=lambda: now[0])
    assert link.pc_locked is None
    link.handle(b"LOCKED\n")
    assert link.pc_locked is True
    link.handle(b"UNLOCKED\n")
    assert link.pc_locked is False
    now[0] = 11
    assert link.pc_locked is None


def test_pause_toggles_and_runs_out():
    p = PauseSwitch(3600)
    assert p.toggle(0) is True
    assert p.is_paused(100)
    assert p.toggle(200) is False
    assert not p.is_paused(201)
    p.toggle(300)
    assert not p.is_paused(3900)


def test_config_loads_and_rejects_typos(tmp_path):
    f = tmp_path / "c.toml"
    f.write_text("practice_mode = false\n[presence]\naway_seconds = 8\n")
    s = config.load(f)
    assert s.practice_mode is False and s.presence.away_seconds == 8.0
    f.write_text("[presence]\naway_secs = 8\n")
    with pytest.raises(ValueError):
        config.load(f)


def test_camera_rotation_defaults_to_upside_down(tmp_path):
    assert config.Settings().camera_rotate == 180
    f = tmp_path / "c.toml"
    f.write_text("camera_rotate = 0\n")
    assert config.load(f).camera_rotate == 0
    f.write_text("camera_rotate = 90\n")
    with pytest.raises(ValueError):
        config.load(f)


def test_example_config_is_valid():
    from pathlib import Path

    config.load(Path(__file__).resolve().parents[1] / "config.example.toml")


class FakeHelper:
    def __init__(self):
        self.status = None
        self.silent_for = None
        self.input_age = None
        self.sent = []

    @property
    def pc_locked(self):
        return None if self.status is None else self.status != protocol.UNLOCKED

    @pc_locked.setter
    def pc_locked(self, locked):
        self.status = None if locked is None else protocol.LOCKED if locked else protocol.UNLOCKED

    def send(self, m):
        self.sent.append(m)


def test_practice_mode_presses_nothing_and_logs(tmp_path):
    settings = config.Settings(event_log=str(tmp_path / "events.jsonl"))
    kb, helper = PracticeKeyboard(), FakeHelper()
    app = DeskPresence(settings, kb, helper, EventLog(settings.event_log), clock=lambda: 0)
    for i in range(4):
        app.handle(frame(i * 0.5, [person()]))
    for i in range(4, 20):
        app.handle(frame(i * 0.5))
    events = [json.loads(l)["event"] for l in (tmp_path / "events.jsonl").read_text().splitlines()]
    assert events.count("would_lock") == 1 and "locked" not in events
    assert kb.would_have_pressed == ["Windows+L"]
    assert helper.sent == [protocol.WOULD_LOCK]
    assert "would_lock" in summarize(settings.event_log)


def test_pause_from_helper_stops_locking(tmp_path):
    settings = config.Settings(event_log=str(tmp_path / "events.jsonl"))
    kb, helper = PracticeKeyboard(), FakeHelper()
    app = DeskPresence(settings, kb, helper, EventLog(settings.event_log), clock=lambda: 0)
    app.toggle_pause()
    for i in range(4):
        app.handle(frame(i * 0.5, [person()]))
    for i in range(4, 20):
        app.handle(frame(i * 0.5))
    assert kb.would_have_pressed == []
    assert helper.sent == [protocol.PAUSED]


def test_every_camera_state_has_a_message():
    assert set(protocol.CAMERA) == {s.value for s in State}
    assert all(len(m) <= protocol.MAX_LINE for m in protocol.CAMERA.values())


def test_camera_reports_reach_the_helper_while_it_listens(tmp_path):
    settings = config.Settings(event_log=str(tmp_path / "events.jsonl"))
    helper = FakeHelper()
    app = DeskPresence(settings, PracticeKeyboard(), helper, EventLog(settings.event_log), clock=lambda: 0)
    app.handle(frame(0, [person()]))  # no helper yet: nobody to tell
    helper.pc_locked = False
    app.handle(frame(0.5, [person()]))
    app.handle(frame(1.0, [person()]))
    for i in range(3, 14):
        app.handle(frame(i * 0.5))
    app.handle(frame(62.0))  # still nobody, a minute on: said again
    helper.pc_locked = None
    app.handle(frame(63.0))
    helper.pc_locked = False
    app.handle(frame(64.0))  # the helper is back: said straight away
    assert helper.sent == [
        protocol.CAMERA["seated"],
        protocol.CAMERA["away"],
        protocol.DIM,
        protocol.WOULD_LOCK,
        protocol.CAMERA["away"],
        protocol.CAMERA["away"],
    ]


def test_helper_reports_keyboard_use():
    now = [0.0]
    link = HelperLink("unused", on_pause=lambda: None, clock=lambda: now[0])
    assert link.input_age is None  # an older helper never says
    link.handle(b"INPUT 3\n")
    now[0] = 1.5
    assert link.input_age == 4.5  # it keeps counting between reports
    link.handle(b"INPUT 1234567\n")  # too long: ignored
    link.handle(b"INPUT -1\n")
    assert link.input_age == 4.5
    now[0] = 12
    assert link.input_age is None  # the helper went quiet
    assert protocol.parse_input("INPUT 12") == 12.0
    assert protocol.parse_input("INPUT x") is None


def test_typing_holds_a_practice_lock_and_tells_the_helper(tmp_path):
    settings = config.Settings(event_log=str(tmp_path / "events.jsonl"))
    helper = FakeHelper()
    helper.pc_locked = False
    helper.input_age = 0.3  # you keep typing while the camera loses you
    kb = PracticeKeyboard()
    app = DeskPresence(settings, kb, helper, EventLog(settings.event_log), clock=lambda: 100.0)
    for i in range(4):
        app.handle(frame(i * 0.5, [person()]))
    for i in range(4, 20):
        app.handle(frame(i * 0.5))
    sent = [m for m in helper.sent if m not in protocol.CAMERA.values()]
    assert sent == [protocol.LOCK_HELD]
    assert kb.would_have_pressed == []
    assert "lock_held" in summarize(settings.event_log)


def test_the_pis_own_keys_dont_count_as_typing(tmp_path):
    settings = config.Settings(event_log=str(tmp_path / "events.jsonl"))
    now = [100.0]
    helper = FakeHelper()
    app = DeskPresence(settings, PracticeKeyboard(), helper, EventLog(settings.event_log), clock=lambda: now[0])
    helper.input_age = 0.5
    assert app.input_age() == 0.5
    app.typed_at = 99.8  # the Pi just pressed Windows+L or typed your PIN
    assert app.input_age() is None
    now[0] = 110.0
    helper.input_age = 1.0  # you typed after that
    assert app.input_age() == 1.0


def test_helper_link_send_ignores_closed_port():
    class ClosingPort:
        def write(self, _data):
            raise ValueError("I/O operation on closed file")

    link = HelperLink("unused", on_pause=lambda: None, clock=lambda: 0.0)
    link._port = ClosingPort()
    link.send(protocol.PAUSED)  # must not crash the caller thread


def test_helper_link_send_is_serialized_across_threads():
    import threading
    import time

    active = 0
    max_active = 0
    seen = []
    guard = threading.Lock()

    class RecordingPort:
        def write(self, data):
            nonlocal active, max_active
            with guard:
                active += 1
                max_active = max(max_active, active)
            time.sleep(0.005)
            with guard:
                seen.append(data)
                active -= 1

    link = HelperLink("unused", on_pause=lambda: None, clock=lambda: 0.0)
    link._port = RecordingPort()
    threads = [threading.Thread(target=link.send, args=(protocol.PAUSED,)) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert max_active == 1
    assert len(seen) == 6


def test_event_log_rotates_and_summarize_handles_backups_and_corrupt_lines(tmp_path):
    log_path = tmp_path / "events.jsonl"
    log = EventLog(str(log_path), max_bytes=120, backup_count=2)
    for i in range(6):
        log.write("would_lock", step=i)
    assert log_path.exists()
    assert log_path.with_name("events.jsonl.1").exists()
    assert not log_path.with_name("events.jsonl.3").exists()
    with open(log_path, "a", encoding="utf-8") as f:
        f.write("{truncated\nnull\n{}\n")
    text = summarize(str(log_path))
    assert "would_lock: 6" in text


def test_config_rejects_bool_for_int_and_float(tmp_path):
    f = tmp_path / "c.toml"
    for bad in (
        "[presence]\naway_seconds = true\n",
        "[presence]\naway_seconds = false\n",
        "camera_rotate = true\n",
        "[unlock]\nmatch_frames = true\n",
    ):
        f.write_text(bad)
        with pytest.raises(ValueError):
            config.load(f)


def test_practice_would_lock_does_not_suppress_typing(tmp_path):
    settings = config.Settings(event_log=str(tmp_path / "events.jsonl"))
    now = [100.0]
    helper = FakeHelper()
    helper.pc_locked = False
    helper.input_age = 0.2
    app = DeskPresence(settings, PracticeKeyboard(), helper, EventLog(settings.event_log), clock=lambda: now[0])
    app.press_lock("walked away", 100.0, False, face_unlock=True)
    assert app.typed_at == float("-inf")
    assert app.input_age() == 0.2


def test_toggle_pause_and_display_publish_are_serialized(tmp_path):
    import threading
    import time

    active = 0
    max_active = 0
    guard = threading.Lock()

    class RecordingDisplay:
        def publish(self, _snapshot):
            nonlocal active, max_active
            with guard:
                active += 1
                max_active = max(max_active, active)
            time.sleep(0.004)
            with guard:
                active -= 1

    settings = config.Settings(event_log=str(tmp_path / "events.jsonl"))
    app = DeskPresence(
        settings, PracticeKeyboard(), FakeHelper(), EventLog(settings.event_log),
        clock=lambda: 0.0, display=RecordingDisplay(),
    )
    app.handle(frame(0.0, [person()]))
    threads = [
        threading.Thread(target=lambda: [app.toggle_pause() for _ in range(5)]),
        threading.Thread(target=lambda: [app.handle(frame(i * 0.1, [person()])) for i in range(1, 6)]),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert max_active == 1


@pytest.mark.parametrize("snippet", [
    "pause_seconds = -1\n",
    "pause_button_pin = -1\n",
    "[presence]\naway_seconds = 0\n",
    "[presence]\naway_seconds = nan\n",
    "[presence]\naway_seconds = inf\n",
    "[presence]\ndim_seconds = 5.0\n",
    "[presence]\ndim_seconds = 6.0\n",
    "[presence]\ndim_seconds = -0.1\n",
    "[presence]\nmin_keypoint_score = 1.1\n",
    "[presence]\nmin_upper_body_points = 0\n",
    "[presence]\nmin_upper_body_points = 8\n",
    "[presence]\nstand_rise = 0.0\n",
    "[presence]\nstand_rise = 1.0\n",
    "[presence]\nmin_lux = -1.0\n",
    "[presence]\ntyping_grace_seconds = -1.0\n",
    "[second_person]\nmin_size_ratio = 0.0\n",
    "[second_person]\nseconds = -1.0\n",
    "[unlock]\nmatch_threshold = 0.0\n",
    "[unlock]\nmatch_threshold = 1.2\n",
    "[unlock]\nmatch_frames = 0\n",
    "[unlock]\ngive_up_seconds = 0.0\n",
    "[unlock]\nmax_hours = 0.0\n",
    "[unlock]\nfake_frames = 0\n",
    "[unlock]\nreal_face_threshold = nan\n",
    "[gestures]\nhold_seconds = 0.0\n",
    "[gestures]\nlock_hold_seconds = 0.0\n",
    "[gestures]\npalm_hold_seconds = -1.0\n",
    "[gestures]\ncooldown_seconds = -0.1\n",
    "[gestures]\ngrace_seconds = -0.1\n",
    "[gestures]\nmin_arm_score = 1.5\n",
    "[gestures]\nmin_sign_score = -0.1\n",
    "[gestures]\nhand_fps = inf\n",
])
def test_config_rejects_out_of_range_and_nonfinite_values(tmp_path, snippet):
    f = tmp_path / "bad.toml"
    f.write_text(snippet)
    with pytest.raises(ValueError):
        config.load(f)


def test_config_accepts_valid_boundary_values(tmp_path):
    f = tmp_path / "ok.toml"
    f.write_text(
        "[presence]\ndim_seconds = 0\nmin_lux = 0\nmin_upper_body_points = 7\n"
        "[unlock]\nreal_face_threshold = -0.5\n"
    )
    s = config.load(f)
    assert s.presence.dim_seconds == 0.0 and s.presence.min_lux == 0.0
    assert s.presence.min_upper_body_points == 7 and s.unlock.real_face_threshold == -0.5


def test_setup_turns_on_fast_i2c_for_the_oled():
    from pathlib import Path

    install = (Path(__file__).resolve().parents[1] / "setup" / "install.sh").read_text()
    assert "dtparam=i2c_arm_baudrate=400000" in install
