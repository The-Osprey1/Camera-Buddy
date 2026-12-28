"""What gets logged about how you left, and a camera that stops sending pictures."""

import json

import pytest

from desk_presence import config
from desk_presence.app import DeskPresence
from desk_presence.camera import FIRST_PICTURE_SECONDS, PICTURE_SECONDS, CameraStopped, PoseCamera
from desk_presence.events import EventLog
from desk_presence.keyboard import PracticeKeyboard
from desk_presence.pose import Person
from helpers import frame, person
from test_parts import FakeHelper


def scrap():
    return Person([(0.5, 0.4, 0.9)] + [(0.0, 0.0, 0.0)] * 16)  # just a nose


def locks(tmp_path, people_at, seconds=12.0, lux=lambda t: 100.0):
    settings = config.Settings(event_log=str(tmp_path / "events.jsonl"))
    helper = FakeHelper()
    helper.pc_locked = None
    app = DeskPresence(settings, PracticeKeyboard(), helper, EventLog(settings.event_log), clock=lambda: 0)
    for i in range(int(seconds * 10)):
        t = round(i * 0.1, 1)
        app.handle(frame(t, people_at(t), lux=lux(t)))
    events = [json.loads(line) for line in (tmp_path / "events.jsonl").read_text().splitlines()]
    return [e for e in events if e["event"] == "would_lock"]


def test_walking_off_shows_movement_towards_the_edge(tmp_path):
    def people(t):
        return [person(x=0.5 + max(0.0, t - 3.0) * 0.4)] if t < 4.0 else []

    (lock,) = locks(tmp_path, people)
    left = lock["left"]
    assert left["x"] > 0.8 and left["moved"] > 0.3 and left["scraps"] == 0
    assert left["in_view_seconds"] == pytest.approx(3.9) and left["lux"] == 100.0


def test_losing_sight_of_you_shows_you_still_with_scraps_left_over(tmp_path):
    (lock,) = locks(tmp_path, lambda t: [person()] if t < 4.0 else [scrap()])
    left = lock["left"]
    assert left["x"] == 0.5 and left["moved"] == 0 and left["scraps"] == 1 and left["points"] == 7


def test_a_glimpse_does_not_replace_how_you_left(tmp_path):
    (lock,) = locks(tmp_path, lambda t: [person()] if t < 4.0 else [person(x=0.9)] if t in (5.0, 5.1) else [])
    assert lock["left"]["x"] == 0.5 and lock["left"]["in_view_seconds"] == pytest.approx(3.9)


def test_the_dark_forgets_how_you_left(tmp_path):
    def people(t):
        return [person()] if t < 3.0 or 5.0 <= t < 6.0 else []

    (lock,) = locks(tmp_path, people, lux=lambda t: 0.0 if 3.0 <= t < 5.0 else 100.0)
    assert lock["left"]["in_view_seconds"] == pytest.approx(0.9)


def test_a_camera_that_sends_nothing_is_an_error_not_an_endless_wait():
    waits = []

    class Picam:
        def capture_metadata(self, wait=None):
            waits.append(wait)
            if len(waits) == 3:
                raise TimeoutError
            return {}

    camera = PoseCamera.__new__(PoseCamera)
    camera.picam2 = Picam()
    camera._people = lambda metadata: None  # no result yet, so it asks again
    with pytest.raises(CameraStopped, match="unplug"):
        next(camera.frames())
    assert waits == [FIRST_PICTURE_SECONDS, PICTURE_SECONDS, PICTURE_SECONDS]
