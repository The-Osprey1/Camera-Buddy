"""The turning head must never keep the PC open: someone who gets up and stays in the room
has to leave the picture, as they would with a camera that stands still.

A small room in numbers: the camera sits on the desk, 0.95 m above the floor, and people
are points at an angle and a distance from it. That matters, because someone standing
3 m away has their shoulders as high in the picture as someone sitting at the desk."""

import math

import pytest

from desk_presence import config
from desk_presence.body import PanTilt
from desk_presence.config import MotorSettings
from desk_presence.pose import Person
from virtual_desk import VirtualDesk

CAMERA_HEIGHT = 0.95
DESK = 0.75  # metres from the camera to you, at your desk


class Room:
    def __init__(self, tmp_path, monkeypatch, follow=True):
        self.desk = VirtualDesk(
            tmp_path, monkeypatch, practice_mode=False, unlock=config.UnlockSettings(mode="off")
        )
        self.motors = PanTilt(MotorSettings(enabled=True, follow=follow), 0.3)
        room = self

        class Body:
            moving = False

            def update(self, now, state, person, paused, countdown):
                room.motors.update(now, state, person, paused)

            def moment(self, *a):
                pass

            def radar_present(self):
                return None

        self.desk.app.body = Body()

    def seen(self, angle, distance, standing):
        """What the camera sees of someone there, or nobody."""
        s = self.motors.s
        up = 0.4 if standing else 0.0
        points = [(0.0, 0.0, 0.0)] * 17

        def put(i, sideways, height):
            x = 0.5 + (angle - self.motors.pan + math.degrees(math.atan2(sideways, distance))) / s.camera_hfov_degrees
            above = math.degrees(math.atan2(height + up - CAMERA_HEIGHT, distance))
            y = 0.5 - (above - self.motors.tilt) / s.camera_vfov_degrees
            if 0 < x < 1 and 0 < y < 1:
                points[i] = (x, y, 0.9)

        for i, sideways, height in (
            (0, 0, 1.25), (1, -0.03, 1.28), (2, 0.03, 1.28), (3, -0.07, 1.26), (4, 0.07, 1.26),
            (5, -0.2, 1.05), (6, 0.2, 1.05), (11, -0.15, 0.6), (12, 0.15, 0.6),
        ):
            put(i, sideways, height)
        return [Person(points)] if any(p[2] for p in points) else []

    def play(self, seconds, where, step=0.1):
        """`where(t)` gives (angle, distance, standing) for `seconds`."""
        for i in range(round(seconds / step)):
            self.desk.run(step, self.seen(*where(i * step)), step=step)

    def sit(self, seconds, angle=0.0):
        self.play(seconds, lambda t: (angle, DESK, False))


def along(points):
    """Walks through (time, angle, distance) points in straight lines, standing."""
    def where(t):
        for (t0, a0, d0), (t1, a1, d1) in zip(points, points[1:]):
            if t < t1:
                k = (t - t0) / (t1 - t0)
                return a0 + k * (a1 - a0), d0 + k * (d1 - d0), True
        return points[-1][1], points[-1][2], True
    return where


WALKS = {
    "to the counter beside the desk": [(0, 0, DESK), (1, 0, DESK), (3, 70, 1.2)],
    "slowly to the far side of the room": [(0, 0, DESK), (1, 0, DESK), (9, 65, 3.0)],
    "back first, then sideways": [(0, 0, DESK), (1, 0, DESK), (4, 0, 3.0), (9, 65, 3.0)],
    "back, a pause, then sideways": [(0, 0, DESK), (1, 0, DESK), (4, 0, 2.0), (12, 0, 2.0), (16, 70, 2.0)],
    "briefly out of view and past the chair": [
        (0, 0, DESK), (1, 0, DESK), (2, 60, 1.0), (4, 60, 1.0), (5, 25, 1.0), (7, 70, 1.0)],
}


@pytest.mark.parametrize("walk", WALKS)
@pytest.mark.parametrize("follow", [False, True])
def test_getting_up_and_staying_in_the_room_locks_the_pc(tmp_path, monkeypatch, walk, follow):
    room = Room(tmp_path, monkeypatch, follow)
    room.sit(20)
    room.play(60, along(WALKS[walk]))
    assert room.desk.pc.locked


def test_it_still_turns_to_you_while_you_sit(tmp_path, monkeypatch):
    room = Room(tmp_path, monkeypatch)
    room.sit(20)
    room.sit(5, angle=25)  # you rolled your chair along the desk
    assert room.motors.pan == pytest.approx(25, abs=6)


def test_it_turns_to_you_again_after_you_stood_up_and_sat_down(tmp_path, monkeypatch):
    room = Room(tmp_path, monkeypatch)
    room.sit(20)
    room.play(3, lambda t: (0, DESK, True))
    room.sit(10, angle=20)
    assert room.motors.pan == pytest.approx(20, abs=6)


def test_it_holds_still_while_you_stand(tmp_path, monkeypatch):
    room = Room(tmp_path, monkeypatch)
    room.sit(20)
    room.play(10, lambda t: (min(25, 10 * t), 1.0, True))
    assert abs(room.motors.pan) < 6


def test_someone_new_who_sits_further_back_is_followed_after_the_desk_was_empty(tmp_path, monkeypatch):
    room = Room(tmp_path, monkeypatch)
    room.sit(20)
    room.desk.leave(30)
    room.play(10, lambda t: (20, 1.6, False))
    assert room.motors.pan == pytest.approx(20, abs=6)
