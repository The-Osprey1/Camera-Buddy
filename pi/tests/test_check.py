import builtins
import io
from pathlib import Path

import pytest

from desk_presence import check
from desk_presence.check import NOT_YET, OK, PROBLEM, WARNING
from desk_presence.config import DisplaySettings, GestureSettings, Settings, UnlockSettings
from desk_presence.pose import Frame
from desk_presence.presence import PresenceTracker
from helpers import person

# When each step watches, with the default settings: sit 5-20 s, stand 25-40 s,
# walk away 45-65 s, come back 65-80 s.
SITTING, STANDING = person(shoulder_y=0.6), person(shoulder_y=0.38)


def you_do_it_all(t):
    if t < 26:
        return [SITTING]
    if t < 48:
        return [STANDING]
    if t < 68:
        return []
    return [SITTING]


def standing_looks_like_leaving(t):
    return [] if 26 <= t < 40 else you_do_it_all(t)


class FakeCamera:
    """Plays a scene at 10 results a second, on a pretend clock."""

    def __init__(self, scene, stop_at=None):
        self.scene = scene
        self.stop_at = stop_at
        self.now = 0.0

    def clock(self):
        return self.now

    def frames(self):
        while True:
            self.now = round(self.now + 0.1, 3)
            if self.stop_at is not None and self.now >= self.stop_at:
                yield None
            else:
                yield Frame(self.now, self.scene(self.now), 100.0)


def watch(scene, settings=None):
    settings = settings or Settings()
    cam = FakeCamera(scene)
    tracker = PresenceTracker(settings.presence, settings.second_person)
    return check.run_steps(cam.frames(), tracker, check.steps(settings), cam.clock, io.StringIO())


def test_everything_done_right_passes():
    seen = watch(you_do_it_all)
    s = Settings()
    assert check.judge_sitting(seen["sit"], s).status == OK
    standing = check.judge_standing(seen["stand"], s)
    assert standing.status == OK and standing.detail.startswith("no lock (standing 9")
    leaving = check.judge_leaving(seen["leave"], s)
    assert leaving.status == OK and "locked 8 s after you set off" in leaving.detail
    assert check.judge_back(seen["back"]).detail == "it saw you again 3 s after the beep."
    assert check.judge_second_person(seen["sit"] + seen["stand"]).status == OK


def test_standing_that_would_lock_is_a_problem():
    seen = watch(standing_looks_like_leaving)
    result = check.judge_standing(seen["stand"], Settings())
    assert result.status == PROBLEM and "Tilt the camera up" in result.detail


def test_brief_loss_while_standing_is_a_warning():
    seen = watch(lambda t: [] if 30 <= t < 33 else you_do_it_all(t))
    assert check.judge_standing(seen["stand"], Settings()).status == WARNING


def test_camera_that_cant_see_your_chair():
    seen = watch(lambda t: [person(x=0.9)] if t < 26 else you_do_it_all(t))
    result = check.judge_sitting(seen["sit"], Settings())
    assert result.status == OK and "edge of the picture" in result.detail
    seen = watch(lambda t: [] if t < 26 else you_do_it_all(t))
    assert check.judge_sitting(seen["sit"], Settings()).status == PROBLEM


def test_something_that_looks_like_a_person_stops_the_lock():
    seen = watch(lambda t: [STANDING] if 45 <= t < 65 else you_do_it_all(t))
    result = check.judge_leaving(seen["leave"], Settings())
    assert result.status == PROBLEM and "coat on the chair" in result.detail


def test_camera_that_stops_is_reported():
    settings = Settings()
    cam = FakeCamera(you_do_it_all, stop_at=30)
    tracker = PresenceTracker(settings.presence, settings.second_person)
    with pytest.raises(check.CameraProblem):
        check.run_steps(cam.frames(), tracker, check.steps(settings), cam.clock, io.StringIO())


def test_power_readings():
    assert check.parse_throttled("throttled=0x50005\n") == 0x50005
    assert check.parse_throttled("error") is None
    assert check.judge_power(0).status == OK
    assert check.judge_power(0x50005).status == PROBLEM
    assert check.judge_power(0x50000).status == WARNING
    assert check.judge_power(0x80000).status == WARNING
    assert check.judge_power(None).status == WARNING


def test_keyboard_readings():
    assert check.judge_keyboard("configured", True).status == OK
    assert check.judge_keyboard("not attached", True).status == NOT_YET
    assert check.judge_keyboard(None, False).status == PROBLEM
    assert check.judge_keyboard("configured", False).status == PROBLEM
    assert check.judge_keyboard("suspended", True).status == WARNING


def test_next_step_points_at_the_first_problem():
    results = [
        check.Result(OK, "Power", "steady."),
        check.Result(NOT_YET, "Keyboard mode", "ready"),
        check.Result(PROBLEM, "Standing up", "it lost sight of you"),
    ]
    assert check.next_step(results) == "Next: sort out the standing up problem, then type desk-check again."
    assert check.next_step(results[:2]).startswith("Next: connect the Pi to your PC through a USB-C power")
    assert check.next_step(results[:1]) == "Everything works."


def run_check(monkeypatch, tmp_path, scene, usb=("configured", True)):
    monkeypatch.setattr(check, "read_throttled", lambda: 0)
    monkeypatch.setattr(check, "read_usb", lambda settings: usb)
    settings = Settings(event_log=str(tmp_path / "events.jsonl"))
    cam = FakeCamera(scene)
    out = io.StringIO()
    assert check.main(settings, out, camera=lambda model: cam, clock=cam.clock) == 0
    return out.getvalue(), list((tmp_path / "checks").iterdir())


def test_whole_check(monkeypatch, tmp_path):
    text, saved = run_check(monkeypatch, tmp_path, you_do_it_all)
    assert "1/4  SIT AT YOUR DESK" in text and "4/4  COME BACK AND SIT DOWN." in text
    assert "OK       Walking away: it would have locked 8 s after you set off." in text
    assert "Everything works." in text
    assert "Practice mode is on" in text
    assert len(saved) == 1 and "TIMELINE" in saved[0].read_text()


def test_whole_check_with_a_problem(monkeypatch, tmp_path):
    text, _ = run_check(monkeypatch, tmp_path, standing_looks_like_leaving, usb=("not attached", True))
    assert "PROBLEM  Standing up: it lost sight of you" in text
    assert "NOT YET  Keyboard mode" in text
    assert "Next: sort out the standing up problem" in text


def test_camera_missing_still_reports_power_and_keyboard(monkeypatch, tmp_path):
    monkeypatch.setattr(check, "read_throttled", lambda: 0)
    monkeypatch.setattr(check, "read_usb", lambda settings: ("configured", True))

    def no_camera(model):
        raise check.CameraProblem("the Pi can't find the camera.")

    out = io.StringIO()
    settings = Settings(event_log=str(tmp_path / "events.jsonl"))
    assert check.main(settings, out, camera=no_camera) == 0
    text = out.getvalue()
    assert "OK       Power: steady." in text
    assert "PROBLEM  Camera: the Pi can't find the camera." in text
    assert "Next: sort out the camera problem" in text
    assert text.index("Camera:") < text.index("Keyboard mode:")


def test_installed_version_and_report_line(tmp_path):
    assert check.installed_version(tmp_path) == ""
    (tmp_path / "version").write_text("abc1234\n", encoding="utf-8")
    (tmp_path / "branch").write_text("main\n", encoding="utf-8")
    assert check.installed_version(tmp_path) == "abc1234 (main)"
    text = check.report([check.Result(OK, "Power", "steady.")], {}, True, version="abc1234 (main)")
    assert "Installed version: abc1234 (main)" in text


def test_read_usb_handles_unreadable_udc_state(monkeypatch):
    class BadState:
        def read_text(self):
            raise OSError("device vanished")

    class FakePath:
        def __init__(self, p):
            self.p = p

        def glob(self, _pattern):
            return [BadState()]

        def exists(self):
            return False

    monkeypatch.setattr(check, "Path", FakePath)
    state, devices = check.read_usb(Settings())
    assert state is None and devices is False


def test_read_system_stats_parses_and_handles_missing(monkeypatch, tmp_path):
    temp = tmp_path / "temp"
    meminfo = tmp_path / "meminfo"
    loadavg = tmp_path / "loadavg"
    temp.write_text("54321\n", encoding="utf-8")
    meminfo.write_text("MemTotal:        8000000 kB\nMemAvailable:    2048000 kB\n", encoding="utf-8")
    loadavg.write_text("0.42 0.35 0.28 1/200 1234\n", encoding="utf-8")

    settings = Settings(event_log=str(tmp_path / "missing-sub" / "events.jsonl"))
    stats = check.read_system_stats(settings, temp_path=temp, meminfo_path=meminfo, loadavg_path=loadavg)
    assert stats.temp_c == pytest.approx(54.321)
    assert stats.avail_mb == 2000
    assert stats.load_1m == pytest.approx(0.42)
    assert isinstance(stats.free_disk_mb, int) and stats.free_disk_mb >= 0

    default_stats = check.read_system_stats()
    assert isinstance(default_stats, check.SystemStats)

    temp.write_text("oops\n", encoding="utf-8")
    meminfo.write_text("MemTotal: 8000000 kB\n", encoding="utf-8")
    loadavg.write_text("nan 0.1 0.1\n", encoding="utf-8")

    def boom(_path):
        raise OSError("disk gone")

    monkeypatch.setattr(check.shutil, "disk_usage", boom)
    bad = check.read_system_stats(settings, temp_path=temp, meminfo_path=meminfo, loadavg_path=loadavg)
    assert bad == check.SystemStats(temp_c=None, avail_mb=None, load_1m=None, free_disk_mb=None)


def test_judge_system_thresholds():
    healthy = check.judge_system(52.0, 2048, 4000, load_1m=0.42)
    assert healthy.status == OK
    assert "CPU 52°C" in healthy.detail
    assert "RAM 2048 MB free" in healthy.detail
    assert "disk 4000 MB free" in healthy.detail
    assert "load 0.42" in healthy.detail

    assert check.judge_system(75.0, 256, 500).status == WARNING
    assert check.judge_system(82.0, 256, 500).status == PROBLEM
    assert check.judge_system(50.0, 255, 500).status == WARNING
    assert check.judge_system(50.0, 256, 500).status == OK
    assert check.judge_system(50.0, 256, 499).status == WARNING
    assert check.judge_system(50.0, 256, 149).status == PROBLEM

    missing = check.judge_system(None, None, None)
    assert missing.status == WARNING and "couldn't read" in missing.detail

    combined = check.judge_system(85.0, 128, 100)
    assert combined.status == PROBLEM
    assert "CPU very hot" in combined.detail
    assert "low free memory" in combined.detail
    assert "very low disk space" in combined.detail


def test_judge_features_never_reads_face_npz_and_reports_states(monkeypatch, tmp_path):
    face_file = tmp_path / "face.npz"
    face_file.write_bytes(b"secret-biometric-placeholder")
    models_dir = tmp_path / "models"
    models_dir.mkdir()
    (models_dir / "sface.onnx").write_bytes(b"model")
    hand_py = tmp_path / "python"
    hand_py.write_bytes(b"")
    hand_model = tmp_path / "gesture_recognizer.task"
    hand_model.write_bytes(b"")

    def forbid(*_args, **_kwargs):
        raise AssertionError("judge_features must never open or read file contents")

    monkeypatch.setattr(builtins, "open", forbid)
    monkeypatch.setattr(Path, "open", forbid)
    monkeypatch.setattr(Path, "read_bytes", forbid)
    monkeypatch.setattr(Path, "read_text", forbid)

    ready = Settings(
        display=DisplaySettings(enabled=False, i2c_bus=99),
        unlock=UnlockSettings(mode="practice", face_file=str(face_file), models_dir=str(models_dir)),
        gestures=GestureSettings(hand_tracking=True, hand_python=str(hand_py), hand_model=str(hand_model)),
    )
    by_name = {r.name: r for r in check.judge_features(ready)}
    assert by_name["OLED"].status == OK and "turned off" in by_name["OLED"].detail
    assert by_name["Face unlock"].status == OK and "1 model file" in by_name["Face unlock"].detail
    assert by_name["Hand tracking"].status == OK and by_name["Hand tracking"].detail == "ready."

    missing = Settings(
        display=DisplaySettings(enabled=True, i2c_bus=99),
        unlock=UnlockSettings(mode="practice", face_file=str(tmp_path / "none.npz"), models_dir=str(tmp_path / "nomodels")),
        gestures=GestureSettings(hand_tracking=True, hand_python=str(tmp_path / "nopy"), hand_model=str(tmp_path / "nomodel")),
    )
    by_name = {r.name: r for r in check.judge_features(missing)}
    assert by_name["OLED"].status == WARNING and "/dev/i2c-99 missing" in by_name["OLED"].detail
    assert by_name["Face unlock"].status == NOT_YET
    assert by_name["Hand tracking"].status == NOT_YET

    partial = Settings(
        display=DisplaySettings(enabled=False, i2c_bus=99),
        unlock=UnlockSettings(mode="practice", face_file=str(face_file), models_dir=str(tmp_path / "nomodels")),
        gestures=GestureSettings(hand_tracking=True, hand_python=str(hand_py), hand_model=str(tmp_path / "nomodel")),
    )
    by_name = {r.name: r for r in check.judge_features(partial)}
    assert by_name["Face unlock"].status == WARNING and "no .onnx models" in by_name["Face unlock"].detail
    assert by_name["Hand tracking"].status == WARNING and "model file missing" in by_name["Hand tracking"].detail

    off = Settings(
        display=DisplaySettings(enabled=False, i2c_bus=99),
        unlock=UnlockSettings(mode="off"),
        gestures=GestureSettings(hand_tracking=False),
    )
    by_name = {r.name: r for r in check.judge_features(off)}
    assert all(r.status == OK and "turned off" in r.detail for r in by_name.values())


def test_report_extra_results_do_not_derail_next_step():
    core = [check.Result(OK, "Power", "steady."), check.Result(OK, "Keyboard mode", "ready.")]
    extras = [
        check.Result(WARNING, "System", "couldn't read system status."),
        check.Result(WARNING, "OLED", "/dev/i2c-1 missing (optional)."),
        check.Result(NOT_YET, "Face unlock", "no face enrolled yet (run desk-face)."),
        check.Result(NOT_YET, "Hand tracking", "not installed (optional; run setup/get-hands.sh)."),
    ]
    text = check.report(core, {}, True, extra_results=extras)
    assert "SYSTEM AND OPTIONAL FEATURES" in text
    assert "OLED: /dev/i2c-1 missing (optional)." in text
    assert "Face unlock: no face enrolled yet" in text
    assert "Hand tracking: not installed" in text
    assert "Everything works." in text
