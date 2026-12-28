import json
from datetime import datetime, timedelta

import pytest

from desk_presence import config, protocol
from desk_presence.app import DeskPresence
from desk_presence.display import Snapshot, card_showing, render_card
from desk_presence.events import EventLog
from desk_presence.habits import (
    PI_CLOCK_AFTER,
    Card,
    DayStats,
    HabitTracker,
    PostureCalibrator,
    PostureJudge,
    day_line,
    minutes_text,
    posture_reading,
    report,
    run_posture_calibration,
    save_calibrated_baseline,
)
from desk_presence.helper_link import HelperLink
from desk_presence.keyboard import PracticeKeyboard
from desk_presence.pose import Person
from desk_presence.presence import State
from helpers import frame, person

SEATED, STOOD_UP, AWAY, DARK = State.SEATED, State.STOOD_UP, State.AWAY, State.TOO_DARK
NOON = datetime(2026, 12, 21, 12, 0, 0)


class Clock:
    """The PC's time as the helper tells it, moving with the frames."""

    def __init__(self, start=NOON):
        self.start = start
        self.t = 0.0

    def __call__(self):
        return self.start + timedelta(seconds=self.t)


def run(tracker, clock, state, seconds, step=1.0, person=None, paused=False):
    """Feed `seconds` of one state, a frame every `step` seconds. Returns everything noticed."""
    noticed = []
    end = clock.t + seconds
    while clock.t < end - 1e-9:
        clock.t += step
        noticed += tracker.update(state, clock.t, person, paused)
    return noticed


def tracker_for(tmp_path, clock=None, **settings):
    clock = clock or Clock()
    s = config.HabitSettings(folder=str(tmp_path / "habits"), **settings)
    return HabitTracker(s, wall=clock), clock


def test_desk_time_breaks_and_longest_stretch(tmp_path):
    t, clock = tracker_for(tmp_path)
    run(t, clock, SEATED, 1800)
    run(t, clock, AWAY, 60)  # a quick trip: not a break
    run(t, clock, STOOD_UP, 600)
    assert run(t, clock, AWAY, 300) == []
    assert run(t, clock, SEATED, 10) == ["back_from_break"]
    day = t.today
    assert day.date == "2026-12-21"
    assert day.breaks == 1 and day.break_seconds == pytest.approx(301, abs=1)
    assert day.seated_seconds == pytest.approx(1810, abs=2)
    assert day.standing_seconds == pytest.approx(600, abs=1)
    assert day.desk_seconds == pytest.approx(2410, abs=2)
    # The quick trip didn't end the first stretch: 30 + 1 + 10 minutes.
    assert day.longest_stretch_seconds == pytest.approx(2460, abs=2)
    assert day.first_at == "12:00" and day.last_at == "12:46"
    assert day.hours[12] == pytest.approx(day.desk_seconds / 60, abs=0.1)


def test_darkness_counts_nothing_and_changes_nothing(tmp_path):
    t, clock = tracker_for(tmp_path)
    run(t, clock, SEATED, 60)
    run(t, clock, DARK, 600)
    assert t.today.desk_seconds == pytest.approx(60, abs=1)
    assert run(t, clock, SEATED, 5) == []  # not "back from a break"


def test_an_evening_in_the_dark_is_not_a_long_stretch_at_the_desk(tmp_path):
    t, clock = tracker_for(tmp_path, remind_after_minutes=60)
    run(t, clock, SEATED, 1800)
    run(t, clock, DARK, 4300)  # lights off for over an hour, as really happened
    assert "break_due" not in run(t, clock, SEATED, 60)
    assert t.today.longest_stretch_seconds == pytest.approx(1860, abs=2)
    # The stretch goes on from where it was: due after an hour in the light.
    assert "break_due" in run(t, clock, SEATED, 1800)


def test_camera_stalls_dont_count_as_desk_time(tmp_path):
    t, clock = tracker_for(tmp_path)
    run(t, clock, SEATED, 10)
    clock.t += 3600  # an hour with no frames
    t.update(SEATED, clock.t)
    assert t.today.desk_seconds <= 12


def test_break_reminder_after_a_long_stretch_then_every_so_often(tmp_path):
    t, clock = tracker_for(tmp_path, remind_after_minutes=50, remind_again_minutes=15)
    noticed = run(t, clock, SEATED, 50 * 60 + 5, step=2)
    assert noticed.count("break_due") == 1
    noticed = run(t, clock, SEATED, 31 * 60, step=2)
    assert noticed.count("break_due") == 2
    assert t.today.reminders == 3 and t.today.long_stretches == 1
    assert t.stretch_minutes(clock.t) == 81
    # A real break starts a new stretch, with no reminder for another 50 minutes.
    run(t, clock, AWAY, 600, step=2)
    assert run(t, clock, SEATED, 40 * 60, step=2) == ["back_from_break"]


def test_no_reminder_while_paused(tmp_path):
    t, clock = tracker_for(tmp_path, remind_after_minutes=1)
    assert "break_due" not in run(t, clock, SEATED, 300, paused=True)


def test_late_night_counts_with_the_evening_before(tmp_path):
    t, clock = tracker_for(tmp_path, clock=Clock(datetime(2026, 12, 22, 1, 30)))
    run(t, clock, SEATED, 60)
    assert t.today.date == "2026-12-21"
    assert t.today.hours[1] > 0


def test_a_new_day_starts_a_new_file_and_greets_once(tmp_path):
    t, clock = tracker_for(tmp_path, clock=Clock(datetime(2026, 12, 21, 23, 0)))
    assert run(t, clock, SEATED, 120) == ["new_day"]  # nothing saved for the day before
    run(t, clock, AWAY, 8 * 3600, step=60)  # overnight: not a break
    noticed = run(t, clock, SEATED, 60)
    assert noticed == ["new_day"]
    assert t.today.date == "2026-12-22" and t.today.breaks == 0
    t.save()
    yesterday = t.yesterday()
    assert yesterday.date == "2026-12-21" and yesterday.desk_seconds == pytest.approx(120, abs=2)
    assert sorted(t.days()) == ["2026-12-21", "2026-12-22"]


def test_restart_keeps_the_days_totals(tmp_path):
    t, clock = tracker_for(tmp_path)
    run(t, clock, SEATED, 600)
    t.save()
    again, clock2 = tracker_for(tmp_path, clock=Clock(NOON + timedelta(minutes=20)))
    assert run(again, clock2, SEATED, 60) == []  # not a new day: no "yesterday" card
    assert again.today.desk_seconds == pytest.approx(660, abs=2)


def test_time_waits_in_memory_until_the_pc_says(tmp_path):
    told = {"time": None}
    s = config.HabitSettings(folder=str(tmp_path / "habits"))
    t = HabitTracker(s, wall=lambda: told["time"], pi_clock=lambda: datetime(2020, 1, 1), clock_synced=lambda: False)
    for i in range(1, 121):
        t.update(SEATED, float(i))
    assert t.today is None and t.pending.desk_seconds == pytest.approx(119)
    told["time"] = NOON
    t.update(SEATED, 121.0)
    assert t.today.date == "2026-12-21" and t.today.desk_seconds == pytest.approx(120)
    assert t.pending.desk_seconds == 0


def test_no_helper_falls_back_to_the_pis_clock(tmp_path):
    s = config.HabitSettings(folder=str(tmp_path / "habits"))
    t = HabitTracker(s, pi_clock=lambda: NOON, clock_synced=lambda: False)
    t.update(SEATED, 0.0)
    t.update(SEATED, 1.0)
    assert t.today is None
    t.update(SEATED, PI_CLOCK_AFTER + 1)
    assert t.today.date == "2026-12-21"
    # A Pi that set its clock from the internet is trusted straight away.
    synced = HabitTracker(s, pi_clock=lambda: NOON, clock_synced=lambda: True)
    synced.update(SEATED, 0.0)
    assert synced.today.date == "2026-12-21"


def test_files_hold_numbers_only_and_old_days_go(tmp_path):
    folder = tmp_path / "habits"
    folder.mkdir()
    (folder / "2026-01-01.json").write_text("{}")
    (folder / "notes.txt").write_text("keep me")
    t, clock = tracker_for(tmp_path, keep_days=90)
    run(t, clock, SEATED, 120, person=person())
    t.save()
    assert not (folder / "2026-01-01.json").exists()
    assert (folder / "notes.txt").exists()
    data = json.loads((folder / "2026-12-21.json").read_text())
    for key, value in data.items():
        assert isinstance(value, (int, float, list)) or (isinstance(value, str) and len(value) <= 10), key
    assert not list(folder.glob("*.tmp"))


def test_a_damaged_file_starts_the_day_afresh(tmp_path):
    folder = tmp_path / "habits"
    folder.mkdir()
    (folder / "2026-12-21.json").write_text('{"desk_seconds": "lots", "hours": [1, 2]')
    t, clock = tracker_for(tmp_path)
    run(t, clock, SEATED, 30)
    assert t.today.desk_seconds == pytest.approx(30, abs=1)
    stats = DayStats.from_json({"desk_seconds": float("nan"), "breaks": True, "hours": ["x"] * 24})
    assert stats.desk_seconds == 0 and stats.breaks == 0 and stats.hours == [0.0] * 24


def slouched(drop=0.0, tilt=0.0):
    """A seated body whose head sits `drop` lower toward its shoulders, shoulders tilted by `tilt`."""
    p = person(shoulder_y=0.6)
    pts = list(p.keypoints)
    pts[0] = (pts[0][0], pts[0][1] + drop, pts[0][2])
    pts[5] = (pts[5][0], pts[5][1] - tilt / 2, pts[5][2])
    pts[6] = (pts[6][0], pts[6][1] + tilt / 2, pts[6][2])
    return Person(pts)


def test_posture_reading_is_numbers_from_head_and_shoulders():
    height, tilt = posture_reading(person(), 0.3)
    assert height == pytest.approx(0.2 / (0.3 * 640 / 480))
    assert tilt == pytest.approx(0)
    assert posture_reading(slouched(drop=0.1), 0.3)[0] < height
    assert posture_reading(slouched(tilt=0.1), 0.3)[1] > 12
    side_on = Person([(0.5, 0.5, 0.9)] * 17)
    assert posture_reading(side_on, 0.3) is None
    assert posture_reading(Person([(0, 0, 0)] * 17), 0.3) is None


def test_posture_learns_your_upright_then_spots_slouching_and_nudges(tmp_path):
    t, clock = tracker_for(tmp_path, posture_nudge_seconds=120, posture_nudge_again_minutes=10)
    run(t, clock, SEATED, 120, person=person())
    assert t.posture == "upright"
    noticed = run(t, clock, SEATED, 125, person=slouched(drop=0.08))
    assert t.posture == "slouched"
    assert noticed == ["posture_nudge"]
    assert run(t, clock, SEATED, 300, person=slouched(drop=0.08)) == []  # at most every 10 minutes
    run(t, clock, SEATED, 30, person=slouched(tilt=0.15))
    assert t.posture == "leaning"
    day = t.today
    assert day.upright_seconds > 0 and day.slouched_seconds > 400 and day.leaning_seconds > 0
    assert day.posture_nudges == 1
    assert 0 <= day.upright_percent < 30
    t.save()
    # Your upright is kept for next time.
    again, clock2 = tracker_for(tmp_path, clock=Clock(NOON + timedelta(hours=1)))
    run(again, clock2, SEATED, 5, person=slouched(drop=0.08))
    assert again.posture == "slouched"


def test_standing_and_no_body_skip_posture(tmp_path):
    t, clock = tracker_for(tmp_path)
    run(t, clock, STOOD_UP, 120, person=person())
    run(t, clock, SEATED, 120)
    assert t.today.posture_seconds == 0 and t.today.upright_percent is None


def test_posture_off_judges_nothing(tmp_path):
    t, clock = tracker_for(tmp_path, posture=False)
    run(t, clock, SEATED, 200, person=slouched(drop=0.1))
    assert t.today.posture_seconds == 0


def test_day_line_fits_the_cable_and_parses():
    stats = DayStats(date="2026-12-21", desk_seconds=192 * 60, breaks=4, longest_stretch_seconds=52 * 60,
                     upright_seconds=82, slouched_seconds=18)
    assert day_line(stats) == "DAY 20261221 192 4 82 52"
    worst = DayStats(date="2026-12-21", desk_seconds=10**9, breaks=5000, longest_stretch_seconds=10**9)
    line = day_line(worst)
    assert line == "DAY 20261221 9999 999 - 9999" and len(line) <= protocol.MAX_LINE
    assert protocol.sendable(line) and not protocol.sendable("DAY 1 2 3 4 5")


def test_pc_time_reaches_the_pi_and_keeps_counting():
    now = {"t": 100.0}
    link = HelperLink("/dev/null", on_pause=lambda: None, clock=lambda: now["t"])
    assert link.local_time() is None
    link.handle(b"TIME 20261221 135302\n")
    now["t"] += 90
    assert link.local_time() == datetime(2026, 12, 21, 13, 54, 32)
    for bad in (b"TIME 20261321 135302\n", b"TIME 2026122 135302\n", b"TIME 20261221 13:53\n"):
        assert protocol.parse_time(bad) is None
    assert link.status is None  # a TIME line isn't a lock status


def test_minutes_text():
    assert minutes_text(45) == "45M"
    assert minutes_text(192) == "3H 12M"
    assert minutes_text(-3) == "0M"


def test_summary_card_draws_and_yields_to_urgent_things():
    card = Card("TODAY", 192, 4, 52, 82, tuple([0] * 4 + [60, 45, 30] + [0] * 17))
    image = render_card(card)
    assert image.size == (128, 64) and image.getbbox() is not None
    assert render_card(Card("YESTERDAY", 5000, 99, 900, None, (60,) * 24)).getbbox() is not None
    shown = Snapshot(phase="watching", frame_time=0.0, card=card, card_until=10.0)
    assert card_showing(shown, 5.0)
    assert not card_showing(shown, 11.0)
    from dataclasses import replace

    assert not card_showing(replace(shown, lock_seconds=3.0), 5.0)
    assert not card_showing(replace(shown, second_person=True), 5.0)


class FakeHelper:
    def __init__(self, when):
        self.status = protocol.UNLOCKED
        self.silent_for = 0.0
        self.input_age = None
        self.sent = []
        self.when = when

    @property
    def pc_locked(self):
        return False

    def send(self, m):
        assert protocol.sendable(m)
        self.sent.append(m)

    def local_time(self):
        return self.when()


class FakeDisplay:
    def __init__(self):
        self.shown = []

    def publish(self, snapshot):
        self.shown.append(snapshot)


def test_app_shows_summaries_nudges_and_tells_the_helper(tmp_path):
    clock = Clock()
    settings = config.Settings(event_log=str(tmp_path / "events.jsonl"))
    settings.habits.folder = str(tmp_path / "habits")
    settings.habits.remind_after_minutes = 2
    settings.gestures.enabled = False
    helper = FakeHelper(clock)
    habits = HabitTracker(settings.habits, wall=helper.local_time)
    # Yesterday, for the morning card.
    (tmp_path / "habits").mkdir()
    (tmp_path / "habits" / "2026-12-20.json").write_text(json.dumps({"desk_seconds": 7200, "breaks": 5}))
    display = FakeDisplay()
    app = DeskPresence(settings, PracticeKeyboard(), helper, EventLog(settings.event_log),
                       clock=lambda: clock.t, display=display, habits=habits)

    def go(seconds, people):
        end = clock.t + seconds
        while clock.t < end:
            clock.t += 0.5
            app.handle(frame(clock.t, people))

    go(2, [person()])
    card = display.shown[-1].card
    assert card is not None and card.title == "YESTERDAY" and card.desk_minutes == 120 and card.breaks == 5
    assert any(m.startswith("DAY 20261221 ") for m in helper.sent)
    go(130, [person()])
    assert protocol.BREAK_DUE in helper.sent
    assert display.shown[-1].action == "BREAK TIME"
    go(240, [])  # a 4 minute break
    go(2, [person()])
    card = display.shown[-1].card
    assert card.title == "TODAY" and card.breaks == 1
    assert helper.sent[-1].startswith("DAY 20261221 ") and helper.sent[-1].split()[3] == "1"
    events = [json.loads(line)["event"] for line in (tmp_path / "events.jsonl").read_text().splitlines()]
    assert "break_due" in events
    app.run([])  # saves on the way out
    assert (tmp_path / "habits" / "2026-12-21.json").exists()


def test_app_without_habits_still_runs(tmp_path):
    settings = config.Settings(event_log=str(tmp_path / "events.jsonl"))
    helper = FakeHelper(lambda: NOON)
    app = DeskPresence(settings, PracticeKeyboard(), helper, EventLog(settings.event_log), clock=lambda: 0)
    app.handle(frame(0.5, [person()]))
    assert not any(m.startswith("DAY") for m in helper.sent)


def test_habit_settings_are_checked(tmp_path):
    path = tmp_path / "c.toml"
    path.write_text("[habits]\nday_starts_hour = 25\n")
    with pytest.raises(ValueError):
        config.load(path)
    path.write_text("[habits]\nslouch_drop = 1.5\n")
    with pytest.raises(ValueError):
        config.load(path)
    path.write_text("[habits]\nbreak_minutes = 5\nremind_after_minutes = 0\n")
    assert config.load(path).habits.break_minutes == 5.0


def test_report_reads_the_days(tmp_path):
    t, clock = tracker_for(tmp_path)
    run(t, clock, SEATED, 3600, step=2, person=person())
    run(t, clock, AWAY, 600, step=2)
    run(t, clock, SEATED, 600, step=2, person=person())
    t.save()
    text = report(t.s, 7)
    assert "Mon Dec 21" in text and "1H 10M" in text and "100%" in text
    assert "12:00  ####" in text
    empty = config.HabitSettings(folder=str(tmp_path / "none"))
    assert "No habit history yet" in report(empty)


def test_posture_fixed_emits_after_grace_once_per_nudge(tmp_path):
    t, clock = tracker_for(tmp_path, posture_nudge_seconds=20, posture_nudge_again_minutes=5)
    run(t, clock, SEATED, 70, person=person())
    assert t.posture == "upright"
    assert not t._posture_nudged
    # Sitting upright without a prior nudge never emits posture_fixed.
    assert "posture_fixed" not in run(t, clock, SEATED, 10, person=person())

    # Slouch until nudged.
    noticed = run(t, clock, SEATED, 25, person=slouched(drop=0.08))
    assert "posture_nudge" in noticed
    assert t._posture_nudged

    # Brief upright (< POSTURE_GRACE=3s) does not emit posture_fixed and resets on slouch.
    assert run(t, clock, SEATED, 2, person=person()) == []
    assert t._posture_nudged
    assert run(t, clock, SEATED, 2, person=slouched(drop=0.08)) == []
    assert t._posture_nudged

    # Hold upright for full POSTURE_GRACE: emits posture_fixed once.
    fixed = run(t, clock, SEATED, 4, person=person())
    assert fixed == ["posture_fixed"]
    assert not t._posture_nudged
    assert run(t, clock, SEATED, 10, person=person()) == []

    # Daily JSON format stays unchanged (no _posture_nudged persisted).
    t.save()
    saved = json.loads((tmp_path / "habits" / "2026-12-21.json").read_text())
    assert "_posture_nudged" not in saved
    assert "posture_fixed" not in saved
    assert saved["posture_nudges"] == 1


def test_posture_nudged_resets_when_away_standing_or_posture_disabled(tmp_path):
    for reset_kind in ("away", "standing", "dark", "disabled"):
        sub = tmp_path / reset_kind
        t, clock = tracker_for(sub, posture_nudge_seconds=20, posture_nudge_again_minutes=5)
        run(t, clock, SEATED, 70, person=person())
        noticed = run(t, clock, SEATED, 25, person=slouched(drop=0.08))
        assert "posture_nudge" in noticed and t._posture_nudged

        if reset_kind == "away":
            run(t, clock, AWAY, 2)
        elif reset_kind == "standing":
            run(t, clock, STOOD_UP, 2, person=person())
        elif reset_kind == "dark":
            run(t, clock, DARK, 2)
        elif reset_kind == "disabled":
            t.s.posture = False
            run(t, clock, SEATED, 2, person=person())
            t.s.posture = True

        assert not t._posture_nudged
        assert "posture_fixed" not in run(t, clock, SEATED, 6, person=person())


def test_posture_nudged_not_cleared_by_brief_missing_person_while_seated(tmp_path):
    t, clock = tracker_for(tmp_path, posture_nudge_seconds=20, posture_nudge_again_minutes=5)
    run(t, clock, SEATED, 70, person=person())
    assert "posture_nudge" in run(t, clock, SEATED, 25, person=slouched(drop=0.08))
    assert t._posture_nudged
    # Two seconds upright, then missing person resets upright_since so grace restarts cleanly.
    assert run(t, clock, SEATED, 2, person=person()) == []
    assert run(t, clock, SEATED, 2, person=None) == []
    assert t._posture_nudged
    assert run(t, clock, SEATED, 2, person=person()) == []
    assert run(t, clock, SEATED, 3, person=person()) == ["posture_fixed"]


def test_posture_three_tier_escalation_and_reset(tmp_path):
    t, clock = tracker_for(tmp_path, posture_nudge_seconds=40, posture_nudge_again_minutes=1)
    run(t, clock, SEATED, 70, person=person())
    assert t.posture_tier == 0 and not t.posture_warning

    # Past 50% (20s) without hitting nudge threshold (40s): quiet Tier 1 warning, no extra event.
    assert run(t, clock, SEATED, 19, person=slouched(drop=0.08)) == []
    assert t.posture_tier == 0 and not t.posture_warning
    assert run(t, clock, SEATED, 2, person=slouched(drop=0.08)) == []
    assert t.posture_tier == 1 and t.posture_warning

    # First nudge fires at 40s -> Tier 2.
    assert run(t, clock, SEATED, 20, person=slouched(drop=0.08)) == ["posture_nudge"]
    assert t.posture_tier == 2 and not t.posture_warning
    assert t._slouch_nudges == 1

    # Staying slouched during cooldown remains at Tier 2 (never drops back to Tier 1).
    assert run(t, clock, SEATED, 50, person=slouched(drop=0.08)) == []
    assert t.posture_tier == 2 and not t.posture_warning

    # Second nudge cycle -> Tier 3 escalation.
    assert run(t, clock, SEATED, 15, person=slouched(drop=0.08)) == ["posture_nudge"]
    assert t.posture_tier == 3 and not t.posture_warning
    assert t._slouch_nudges == 2

    # Upright for POSTURE_GRACE resets tier and nudge counter and emits posture_fixed.
    assert run(t, clock, SEATED, 2, person=person()) == []
    assert t.posture_tier == 3
    assert run(t, clock, SEATED, 2, person=person()) == ["posture_fixed"]
    assert t.posture_tier == 0 and not t.posture_warning and t._slouch_nudges == 0


def test_posture_tier_warning_respects_pause_and_resets_without_fixed(tmp_path):
    t, clock = tracker_for(tmp_path, posture_nudge_seconds=40, posture_nudge_again_minutes=1)
    run(t, clock, SEATED, 70, person=person())

    # Paused slouching does not raise Tier 1 warning.
    assert run(t, clock, SEATED, 30, person=slouched(drop=0.08), paused=True) == []
    assert t.posture_tier == 0 and not t.posture_warning

    # Return upright to clear slouch timer, then unpaused enters Tier 1 and upright clears it silently.
    assert run(t, clock, SEATED, 4, person=person()) == []
    assert run(t, clock, SEATED, 25, person=slouched(drop=0.08)) == []
    assert t.posture_tier == 1 and t.posture_warning
    assert run(t, clock, SEATED, 4, person=person()) == []
    assert t.posture_tier == 0 and not t.posture_warning

    # Leaving SEATED or disabling posture resets Tier 3 cleanly.
    for reset_kind in ("away", "disabled"):
        run(t, clock, SEATED, 45, person=slouched(drop=0.08))
        run(t, clock, SEATED, 65, person=slouched(drop=0.08))
        assert t.posture_tier == 3
        if reset_kind == "away":
            run(t, clock, AWAY, 1)
        else:
            t.s.posture = False
            run(t, clock, SEATED, 1, person=person())
            t.s.posture = True
        assert t.posture_tier == 0 and t._slouch_nudges == 0 and not t.posture_warning


def test_posture_calibrator_math_and_clamping():
    upright = person()
    upright_h = posture_reading(upright, 0.3)[0]
    side_on = Person([(0.5, 0.5, 0.9)] * 17)

    # Fewer than 5 upright samples raises ValueError.
    too_few = PostureCalibrator(min_score=0.3)
    for _ in range(4):
        assert too_few.add_upright(upright)
    assert not too_few.add_upright(side_on)
    with pytest.raises(ValueError):
        too_few.result()

    # Normal midpoint slouch_drop (drop=0.08 -> ~40% drop -> midpoint ~0.20).
    cal = PostureCalibrator(min_score=0.3)
    for _ in range(6):
        assert cal.add_upright(upright)
    mild_slouch = slouched(drop=0.08)
    slouch_h = posture_reading(mild_slouch, 0.3)[0]
    for _ in range(6):
        assert cal.add_slouch(mild_slouch)
    res = cal.result()
    expected_drop = max(0.10, min(0.35, 0.5 * (upright_h - slouch_h) / upright_h))
    assert res["upright_height"] == pytest.approx(upright_h, abs=1e-4)
    assert res["slouch_drop"] == pytest.approx(expected_drop, abs=1e-4)

    # Clamped low (10% lower -> midpoint 0.05 -> clamped to 0.10).
    cal_low = PostureCalibrator(min_score=0.3)
    for _ in range(5):
        cal_low.add_upright(upright)
        cal_low.add_slouch(slouched(drop=0.02))
    assert cal_low.result()["slouch_drop"] == pytest.approx(0.10, abs=1e-4)

    # Clamped high (80% lower -> midpoint 0.40 -> clamped to 0.35).
    cal_high = PostureCalibrator(min_score=0.3)
    for _ in range(5):
        cal_high.add_upright(upright)
        cal_high.add_slouch(slouched(drop=0.16))
    assert cal_high.result()["slouch_drop"] == pytest.approx(0.35, abs=1e-4)

    # Slouch not meaningfully lower than upright omits slouch_drop.
    cal_same = PostureCalibrator(min_score=0.3)
    for _ in range(5):
        cal_same.add_upright(upright)
        cal_same.add_slouch(upright)
    assert "slouch_drop" not in cal_same.result()


def test_posture_json_backward_compat_and_calibrated_slouch_drop(tmp_path):
    folder = tmp_path / "habits"
    folder.mkdir()
    upright_h = posture_reading(person(), 0.3)[0]

    # Legacy posture.json without slouch_drop keeps settings.slouch_drop.
    (folder / "posture.json").write_text(json.dumps({"upright_height": upright_h}))
    t_legacy, clock = tracker_for(tmp_path, slouch_drop=0.25)
    assert t_legacy.judge.baseline == pytest.approx(upright_h)
    assert t_legacy.judge.slouch_drop is None
    # 15% drop is still upright under default 0.25.
    assert t_legacy.judge.judge((upright_h * 0.85, 0.0), 1.0) == "upright"
    run(t_legacy, clock, SEATED, 2, person=person())
    t_legacy.save()
    saved_legacy = json.loads((folder / "posture.json").read_text())
    assert "slouch_drop" not in saved_legacy

    # Calibrated posture.json with slouch_drop overrides threshold and survives save().
    path = save_calibrated_baseline(folder, upright_h, 0.12)
    assert path == folder / "posture.json"
    assert not list(folder.glob("*.tmp"))
    t_cal, clock2 = tracker_for(tmp_path, slouch_drop=0.25)
    assert t_cal.judge.slouch_drop == pytest.approx(0.12)
    assert t_cal.judge.judge((upright_h * 0.85, 0.0), 1.0) == "slouched"
    run(t_cal, clock2, SEATED, 2, person=person())
    t_cal.save()
    saved_cal = json.loads((folder / "posture.json").read_text())
    assert saved_cal["slouch_drop"] == pytest.approx(0.12, abs=1e-4)

    # Invalid slouch_drop falls back cleanly to settings.slouch_drop.
    (folder / "posture.json").write_text(json.dumps({"upright_height": upright_h, "slouch_drop": True}))
    t_bad, _ = tracker_for(tmp_path, slouch_drop=0.22)
    assert t_bad.judge.slouch_drop is None
    assert PostureJudge(t_bad.s, upright_h).judge((upright_h * 0.80, 0.0), 1.0) == "upright"


class FakeCalibrationCamera:
    def __init__(self, frames):
        self._frames = frames
        self.wants_images_results = []

    def frames(self, wants_images=None):
        assert wants_images is not None
        for f in self._frames:
            self.wants_images_results.append(wants_images())
            yield f


def test_run_posture_calibration_with_fake_camera(tmp_path):
    settings = config.HabitSettings(folder=str(tmp_path / "habits"))
    upright = person()
    slouch = slouched(drop=0.08)

    # Happy path: upright phase + slouch phase, never requests images.
    frames = [frame(float(i), [upright]) for i in range(0, 6)]
    frames += [frame(float(i), [slouch]) for i in range(6, 12)]
    cam = FakeCalibrationCamera(frames)
    lines = []
    rc = run_posture_calibration(
        settings, cam, upright_seconds=5.0, slouch_seconds=5.0, min_score=0.3, out=lines.append
    )
    assert rc == 0
    assert cam.wants_images_results and all(w is False for w in cam.wants_images_results)
    saved = json.loads((tmp_path / "habits" / "posture.json").read_text())
    assert "upright_height" in saved and "slouch_drop" in saved
    assert any("Saved calibrated posture baseline" in line for line in lines)

    # Failure path: too few valid upright samples returns 1 and writes no file.
    empty_settings = config.HabitSettings(folder=str(tmp_path / "empty_habits"))
    bad_cam = FakeCalibrationCamera([frame(float(i), []) for i in range(5)])
    bad_lines = []
    rc_bad = run_posture_calibration(
        empty_settings, bad_cam, upright_seconds=5.0, slouch_seconds=5.0, out=bad_lines.append
    )
    assert rc_bad == 1
    assert not (tmp_path / "empty_habits" / "posture.json").exists()
    assert any("Calibration failed" in line for line in bad_lines)


def test_weekly_summary_history_streak_weighting_and_cache(tmp_path):
    empty_t, _ = tracker_for(tmp_path / "empty")
    assert empty_t.weekly_summary() == ((0.0,) * 7, None, 0)
    assert empty_t.weekly_summary("not-a-date") == ((0.0,) * 7, None, 0)

    folder = tmp_path / "habits"
    folder.mkdir()
    # Anchor today is Monday 2026-12-21 (weekday() == 0).
    # 2026-12-16 (Wed, 2): active, 100u/0s (100%)
    (folder / "2026-12-16.json").write_text(json.dumps({
        "desk_seconds": 3600, "upright_seconds": 100, "slouched_seconds": 0,
    }))
    # 2026-12-17 (Thu, 3): < 60s, breaks streak
    (folder / "2026-12-17.json").write_text(json.dumps({"desk_seconds": 30}))
    # 2026-12-18 (Fri, 4): active, 100u/100s
    (folder / "2026-12-18.json").write_text(json.dumps({
        "desk_seconds": 1800, "upright_seconds": 100, "slouched_seconds": 100,
    }))
    # 2026-12-19 (Sat, 5): active, 300u/100s
    (folder / "2026-12-19.json").write_text(json.dumps({
        "desk_seconds": 3600, "upright_seconds": 300, "slouched_seconds": 100,
    }))
    # 2026-12-20 (Sun, 6): active, 200u/0s
    (folder / "2026-12-20.json").write_text(json.dumps({
        "desk_seconds": 7200, "upright_seconds": 200, "slouched_seconds": 0,
    }))

    t, clock = tracker_for(tmp_path)
    # Before opening today, falls back to latest saved day (Sun 2026-12-20).
    mins_saved, up_saved, streak_saved = t.weekly_summary()
    assert mins_saved[6] == pytest.approx(120.0)
    assert streak_saved == 3
    assert up_saved == round(100 * 700 / 900)

    # Start live today (Mon 2026-12-21) with 120s (< 60s first -> streak 0, then >= 60s -> streak 4).
    run(t, clock, SEATED, 30)
    mins_early, _, streak_early = t.weekly_summary()
    assert mins_early[0] == pytest.approx(0.5, abs=0.05)
    assert streak_early == 0

    # Cross t=121s so the 60s autosave runs before we start counting cache hits.
    run(t, clock, SEATED, 91)
    orig_load = t.load_day
    calls = []

    def counting_load(day):
        calls.append(day)
        return orig_load(day)

    t.load_day = counting_load
    mins, up, streak = t.weekly_summary()
    assert mins[0] == pytest.approx(2.0, abs=0.05)
    assert mins[2] == pytest.approx(60.0)
    assert mins[3] == pytest.approx(0.5)
    assert mins[4] == pytest.approx(30.0)
    assert mins[5] == pytest.approx(60.0)
    assert mins[6] == pytest.approx(120.0)
    assert streak == 4
    assert up == round(100 * 700 / 900)
    first_calls = len(calls)
    assert first_calls > 0

    # Live today updates in real time without re-reading historical JSON files
    # (step stays within SAVE_EVERY=60s so no save invalidates the cache).
    run(t, clock, SEATED, 30)
    mins2, _, streak2 = t.weekly_summary()
    assert mins2[0] == pytest.approx(2.5, abs=0.05)
    assert streak2 == 4
    assert len(calls) == first_calls

    # save() invalidates cache so next call reloads history.
    t.save()
    t.weekly_summary()
    assert len(calls) > first_calls

    # Under 60s total posture measured returns None upright %.
    low_t, low_clock = tracker_for(tmp_path / "low_posture")
    run(low_t, low_clock, SEATED, 120)
    _, low_up, low_streak = low_t.weekly_summary()
    assert low_up is None
    assert low_streak == 1


def test_last_height_pct_and_last_tilt_deg(tmp_path):
    t, clock = tracker_for(tmp_path)
    assert t.last_height_pct == 100.0
    assert t.last_tilt_deg == 0.0

    # Before baseline is learned, values stay at defaults.
    run(t, clock, SEATED, 10, person=slouched(drop=0.08))
    assert t.judge.baseline is None
    assert t.last_height_pct == 100.0
    assert t.last_tilt_deg == 0.0

    # Learn upright baseline (60+ samples).
    run(t, clock, SEATED, 70, person=person())
    assert t.judge.baseline is not None
    assert t.last_height_pct == pytest.approx(100.0, abs=2.0)
    assert t.last_tilt_deg == pytest.approx(0.0, abs=0.5)

    # Slouched frame lowers height pct below 100%.
    slouch_p = slouched(drop=0.08)
    expected_h, _ = posture_reading(slouch_p, 0.3)
    run(t, clock, SEATED, 1, person=slouch_p)
    assert t.last_height_pct == pytest.approx(
        max(0.0, min(150.0, expected_h / t.judge.baseline * 100.0)), abs=1.0
    )
    assert t.last_height_pct < 75.0

    # Tilted frame records tilt in degrees.
    tilt_p = slouched(tilt=0.15)
    _, expected_tilt = posture_reading(tilt_p, 0.3)
    run(t, clock, SEATED, 1, person=tilt_p)
    assert t.last_tilt_deg == pytest.approx(expected_tilt, abs=0.5)
    assert t.last_tilt_deg > 15.0

    # Very tall posture height clamps to 150%.
    tall = person(shoulder_y=0.6)
    pts = list(tall.keypoints)
    pts[0] = (pts[0][0], 0.01, pts[0][2])
    run(t, clock, SEATED, 1, person=Person(pts))
    assert t.last_height_pct == pytest.approx(150.0)
