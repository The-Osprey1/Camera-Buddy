"""Wires the camera, decisions, OLED, body, and USB keyboard together.

Uses a single-pass FrameContext per frame (body deduplication runs once) and a
thread-safe UiState holder for transient banners, face hints, and summary cards.
"""

from __future__ import annotations

import concurrent.futures
import logging
import math
import threading
import time
from collections import deque
from dataclasses import replace
from datetime import datetime
from typing import Iterable

from . import air_macros, faces, linux_runtime, mind, protocol
from .air_macros import AirMacroDetector, AirMacroDispatcher, action_caption
from .cards import CARDS_BY_TOKEN, CardScanner
from .config import Settings
from .display import RESULT_SECONDS, RecentCard, Snapshot, observed
from .events import EventLog
from .expressions import ExpressionDetector, head_box
from .eyes import HELLO_SECONDS
from .focus import FocusController
from .games import RockPaperScissors
from .gestures import GestureDetector
from .habits import HabitTracker, day_line
from .hands import HandReading
from .helper_link import HelperLink
from .keyboard import PracticeKeyboard, UsbKeyboard
from .leaving import LeavingNote
from .lighting import LightingMonitor
from .lock_watch import TRIES_BEFORE_ALARM, LockWatch
from .media_hid import MediaController, MediaHid
from .objects import DeskObjectMonitor, Pacer
from .pause import PauseSwitch
from .pipeline import FrameContext, build_frame_context
from .policy import LockPolicy
from .pose import Frame
from .presence import Observation, PresenceTracker, State, SteadyState
from .schedule import QuietSchedule
from .ui_state import UiState
from .unlock import UnlockPolicy, type_pin
from .wellness import WellnessMonitor

log = logging.getLogger(__name__)

# At most one look at the picture per this many seconds, so the camera keeps up.
LOOK_EVERY = 0.15
# Ask the PC helper for your PIN at most this often while the Pi doesn't have it.
ASK_PIN_EVERY = 60.0
# How often to look whether the Pi is on a network, while face unlock is on for real.
NETWORK_LOOK_EVERY = 2.0
# What the camera sees goes to the PC helper's log when it changes, and again this often.
CAMERA_EVERY = 60.0
# Keyboard use within this long after the Pi itself typed is the Pi's own.
OWN_KEYS_SECONDS = 2.0
# How long Buddy's wink back shows.
WINK_SECONDS = 1.6
# Today's habit totals go to the PC helper this often (and after each break).
DAY_EVERY = 300.0
# Optional systemd watchdog heartbeat interval (no-op unless NOTIFY_SOCKET is set).
WATCHDOG_EVERY = 15.0
# Air macro action name -> MediaHid method name.
_MACRO_TO_MEDIA_METHOD: dict[str, str] = {
    "media_play_pause": "play_pause",
    "media_next": "next_track",
    "media_prev": "prev_track",
    "volume_up": "volume_up",
    "volume_down": "volume_down",
    "volume_mute": "mute",
}


class DeskPresence:
    def __init__(
        self,
        settings: Settings,
        keyboard,
        helper,
        events: EventLog,
        clock=time.monotonic,
        face_engine=None,
        faceprint: faces.Faceprint | None = None,
        sleep=time.sleep,
        async_faces: bool = False,
        display=None,
        hands=None,
        webcam=None,
        card_scanner=None,
        ble=None,
        habits: HabitTracker | None = None,
        objects=None,
        expressions=None,
        body=None,
        media: MediaHid | None = None,
        macro_handler=None,
    ):
        self.settings = settings
        self.keyboard = keyboard
        self.helper = helper
        self.events = events
        self.clock = clock
        self.sleep = sleep
        self.tracker = PresenceTracker(settings.presence, settings.second_person)
        self.steady = SteadyState(settings.presence)
        self.policy = LockPolicy(settings.presence, settings.second_person)
        self.lock_watch = LockWatch()
        self.leaving = LeavingNote(
            settings.presence.min_keypoint_score, settings.presence.return_confirm_seconds
        )
        self.pause = PauseSwitch(settings.pause_seconds)
        self.state: State | None = None
        self.camera_sent: State | None = None
        self.camera_sent_at = float("-inf")
        self.face_engine = face_engine
        self.faceprint = faceprint
        live = settings.unlock.mode == "on" and not settings.practice_mode
        self.unlock = UnlockPolicy(settings.unlock, face_engine is not None and faceprint is not None, live)
        self.last_obs: Observation | None = None
        self.last_look = float("-inf")
        self.last_pin_ask = float("-inf")
        self.networks_up = linux_runtime.networks_up
        self.last_network_look = float("-inf")
        self.face_error_logged = False
        self._temporal_spoof = faces.TemporalAntiSpoof()
        self.async_faces = async_faces
        self._executor = concurrent.futures.ThreadPoolExecutor(max_workers=1) if async_faces else None
        self._pending_future: concurrent.futures.Future | None = None
        self._pending_gen = 0
        self._face_generation = 0
        self._state_lock = threading.Lock()
        self.display = display
        self._display_lock = threading.Lock()
        self._display_snapshot: Snapshot | None = None
        self.ui = UiState()
        self.typed_at = float("-inf")
        self.gestures = GestureDetector(settings.gestures, settings.presence.min_keypoint_score)
        self.hands = hands
        self.webcam = webcam
        blocked_signs = frozenset(
            sign for sign in ("thumbs_up", "palm", "point", "victory")
            if settings.gestures.enabled and getattr(settings.gestures, sign, False)
        )
        self.air_macros = AirMacroDetector(
            settings.air_macros,
            global_practice_mode=settings.practice_mode,
            min_sign_score=settings.gestures.min_sign_score,
            blocked_signs=blocked_signs,
        )
        self.macro_dispatcher = AirMacroDispatcher(
            settings.air_macros,
            global_practice_mode=settings.practice_mode,
            handler=macro_handler,
            fallback_handler=self._default_live_macro,
        )
        self.game = RockPaperScissors(
            settings.games, settings.presence.min_keypoint_score, settings.gestures.min_sign_score
        )
        self._hand_note = ""
        self.ble = ble
        self._ble_note: tuple[str, str] | None = None
        self.objects = objects
        self.object_monitor = DeskObjectMonitor(settings.objects)
        self.object_pacer = Pacer(settings.objects)
        self._object_note = ""
        self.last_had_body = False
        self.cards = card_scanner if card_scanner is not None else CardScanner(settings.cards)
        self.active_mode: str | None = None
        self.active_mode_until: float | None = None
        self.lighting = LightingMonitor(settings.lighting)
        self.focus = FocusController(settings.focus)
        self.expressions = expressions
        self.expression_detector = ExpressionDetector(settings.expressions)
        self.wellness_monitor = WellnessMonitor(settings.wellness)
        self.looking = False
        self._expression_note = ""
        self.habits = habits
        self._posture_fixed_at: float = 0.0
        self._usual_arrival_date = ""
        self._usual_arrival_cache: float | None = None
        self.body = body
        media_practice = settings.practice_mode or settings.media.practice_mode
        self.media_hid = media if media is not None else MediaHid(settings.media.device, practice_mode=media_practice)
        self.media = MediaController(settings.media, self.media_hid, global_practice_mode=settings.practice_mode)
        self.day_sent_at = float("-inf")
        self._watchdog_at = float("-inf")
        self.quiet_schedule = QuietSchedule(settings.schedule)
        self._quiet_hours = False
        self._recent_events: deque[tuple[str, str]] = deque(maxlen=8)
        self._screen_index: int = 0
        cpu_cls = getattr(linux_runtime, "CpuPercentSampler", None)
        self._cpu_sampler = cpu_cls() if cpu_cls is not None else None
        self._last_lux: float | None = None
        self._last_kelvin: float | None = None
        self._pi_health_cache: tuple[float, float | None, float | None, bool] = (float("-inf"), None, None, False)
        self._unlock_shoulders: dict[int, tuple[float, float, float]] = {}
        self._unlock_head_xy: tuple[float, float] | None = None

    # ---- Compatibility properties backed by thread-safe UiState ----

    @property
    def _display_action(self) -> tuple[str, float]:
        return self.ui.get_action()

    @_display_action.setter
    def _display_action(self, value: tuple[str, float]) -> None:
        self.ui.set_action(value[0], value[1])

    @property
    def _face_result(self) -> tuple[str, float]:
        return self.ui.get_face_result()

    @_face_result.setter
    def _face_result(self, value: tuple[str, float]) -> None:
        self.ui.set_face_result(value[0], value[1])

    @property
    def _face_hint(self) -> tuple[str, float]:
        return self.ui.get_face_hint()

    @_face_hint.setter
    def _face_hint(self, value: tuple[str, float]) -> None:
        self.ui.set_face_hint(value[0], value[1])

    @property
    def _card(self) -> tuple[object | None, float, float]:
        return self.ui.get_card()

    @_card.setter
    def _card(self, value: tuple[object | None, float, float]) -> None:
        self.ui.set_card(value[0], value[1], value[2])

    # ---- Camera stream demand flags ----

    @property
    def wants_images(self) -> bool:
        """Whether the camera should hand over its picture with the next frame."""
        obs = self.last_obs
        if obs is None:
            return False
        with self._state_lock:
            until = self.pause.until
        paused = until is not None and obs.time < until
        if self.webcam is not None and self.webcam.wants_images(obs, paused):
            return True
        if self._quiet_hours or self._is_quiet_hours(obs.time):
            return self.unlock.wants_faces(obs, self.helper.status)
        g = self.settings.gestures
        want_hand_frames = (g.enabled and (g.motion_wave or self.hands is not None)) or (
            self.settings.air_macros.enabled and self.hands is not None
        )
        if want_hand_frames and obs.state is not State.TOO_DARK and (
            obs.state in (State.SEATED, State.STOOD_UP) or self.last_had_body
        ):
            return True
        if self.settings.cards.enabled and obs.state in (State.SEATED, State.STOOD_UP):
            return True
        if self.expressions is not None and obs.state is State.SEATED:
            return True
        if self.objects is not None and getattr(self.objects, "active", True):
            want_faces = not paused and self.unlock.wants_faces(obs, self.helper.status)
            if (
                (obs.state in (State.SEATED, State.STOOD_UP) or want_faces)
                and self.object_pacer.peek(obs.time, want_faces)
            ):
                return True
        return self.unlock.wants_faces(obs, self.helper.status)

    @property
    def wants_highres(self) -> bool:
        """Whether face unlock is ready for a high-resolution picture on the next frame."""
        obs = self.last_obs
        if obs is None or self.pause.is_paused(obs.time):
            return False
        if self._pending_future is not None and not self._pending_future.done():
            return False
        return self.unlock.wants_faces(obs, self.helper.status)

    # ---- External callbacks (PC helper, button, touch pad) ----

    def receive_pin(self, pin: str) -> None:
        """Your PIN, from the PC helper's prompt. Kept in memory only, and never logged."""
        with self._state_lock:
            if not self.unlock.needs_pin:
                return
            self.unlock.set_pin(pin)
        self.events.write("pin_received")
        self.helper.send(protocol.PIN_OK)

    def input_age(self) -> float | None:
        """Seconds since a person used the PC's keyboard or mouse, ignoring the Pi's own keys."""
        age = getattr(self.helper, "input_age", None)
        if age is None:
            return None
        if self.clock() - age <= self.typed_at + OWN_KEYS_SECONDS:
            return None
        return age

    def toggle_pause(self) -> None:
        with self._state_lock:
            paused = self.pause.toggle(self.clock())
            until = self.pause.until
            if paused:
                self._face_generation += 1
                self._temporal_spoof.reset()
        self.body_moment("pause", self.clock())
        if paused:
            minutes = round(self.settings.pause_seconds / 60)
            self.events.write("paused", minutes=minutes)
            self.helper.send(protocol.PAUSED)
        else:
            self.events.write("resumed")
            self.helper.send(protocol.RESUMED)
        with self._display_lock:
            if self._display_snapshot is not None:
                self._publish_display_locked(replace(self._display_snapshot, pause_until=until))

    def _refresh_focus_display(self, now: float) -> None:
        st = self.focus.status(now)
        with self._display_lock:
            if self._display_snapshot is not None:
                self._publish_display_locked(replace(
                    self._display_snapshot,
                    on_call=st.on_call,
                    focus_label=st.label,
                    focus_progress=st.progress,
                ))

    def set_on_call(self, active: bool, now: float | None = None) -> None:
        at = self.clock() if now is None else now
        for ev in self.focus.set_call(active, at):
            self.events.write(ev.kind, **ev.details)
        self._refresh_focus_display(at)

    def start_focus(self, minutes: int | None = None, now: float | None = None) -> None:
        at = self.clock() if now is None else now
        try:
            events = self.focus.start_focus(at, minutes)
        except ValueError as e:
            log.warning("Ignoring invalid focus duration: %s", e)
            return
        for ev in events:
            self.events.write(ev.kind, **ev.details)
        self._refresh_focus_display(at)

    def stop_focus(self, now: float | None = None) -> None:
        at = self.clock() if now is None else now
        for ev in self.focus.stop_focus():
            self.events.write(ev.kind, **ev.details)
        self._refresh_focus_display(at)

    def touched(self) -> None:
        """A tap on the touch pad: hello, and today's summary."""
        now = self.clock()
        card = self.habits.card("TODAY", None) if self.habits is not None else None
        self.ui.set_action_and_card(
            "HELLO", now + RESULT_SECONDS,
            card, now + RESULT_SECONDS, now + RESULT_SECONDS + self.settings.habits.summary_seconds,
        )
        self.body_moment("hello", now)

    def body_moment(self, kind: str, now: float) -> None:
        if self.body is not None:
            self.body.moment(kind, now)

    def _set_display_action(self, text: str, until: float) -> None:
        self.ui.set_action(text, until)

    def show_card(self, title: str, start: float, stats=None) -> None:
        """A daily summary on the screen for a few seconds, from ``start``."""
        if self.habits is None:
            return
        card = self.habits.card(title, stats)
        self.ui.set_card(card, start, start + self.settings.habits.summary_seconds)

    def _local_time(self, now: float) -> datetime | time.struct_time | None:
        if self.habits is not None:
            local_fn = getattr(self.habits, "now_local", None)
            if callable(local_fn):
                known = local_fn(now)
                if known is not None:
                    return known
        if self.settings.schedule.enabled:
            return time.localtime()
        return None

    def _is_quiet_hours(self, now: float) -> bool:
        if not self.settings.schedule.enabled:
            return False
        return self.quiet_schedule.is_quiet(self._local_time(now))

    def _record_recent(self, label: str, now: float) -> None:
        when = self._local_time(now)
        if isinstance(when, datetime):
            stamp = when.strftime("%H:%M")
        elif isinstance(when, time.struct_time):
            stamp = time.strftime("%H:%M", when)
        else:
            stamp = time.strftime("%H:%M", time.localtime())
        self._recent_events.append((stamp, label.upper()))

    def recent_card(self) -> RecentCard:
        return RecentCard(title="RECENT", items=tuple(reversed(self._recent_events))[:4])

    def show_recent_card(self, now: float, seconds: float = 10.0) -> None:
        self.ui.set_card(self.recent_card(), now, now + seconds)

    def _build_screen_data(self, now: float):
        from . import oled_screens

        when = self._local_time(now)
        if isinstance(when, datetime):
            hh, mm = when.hour, when.minute
            date_label = when.strftime("%a %b %d").upper()
        elif isinstance(when, time.struct_time):
            hh, mm = when.tm_hour, when.tm_min
            date_label = time.strftime("%a %b %d", when).upper()
        else:
            lt = time.localtime()
            hh, mm = lt.tm_hour, lt.tm_min
            date_label = time.strftime("%a %b %d", lt).upper()

        stretch_min = self.habits.stretch_minutes(now) if self.habits is not None else 0
        stretch_lim = max(1, round(self.settings.habits.remind_after_minutes)) if self.habits is not None else 50
        focus_st = self.focus.status(now)
        focus_active = bool(focus_st.label)
        focus_break = focus_st.label.startswith("BREAK") if focus_st.label else False
        focus_total = (self.settings.focus.break_minutes if focus_break else self.settings.focus.work_minutes) * 60
        focus_rem = max(0, round(focus_total * (1.0 - (focus_st.progress or 0.0)))) if focus_active else focus_total

        week_mins = (0.0,) * 7
        week_up: int | None = None
        streak_days = 0
        cur_habits = None
        if self.habits is not None:
            cur_habits = self.habits.current()
            weekly_fn = getattr(self.habits, "weekly_summary", None)
            if callable(weekly_fn):
                week_mins, week_up, streak_days = weekly_fn()
            else:
                week_up = cur_habits.upright_percent
                week_mins = tuple(
                    float(getattr(cur_habits, "desk_seconds", 0.0) / 60.0) if i == 6 else 0.0
                    for i in range(7)
                )

        posture_state = (self.habits.posture.upper() if (self.habits is not None and self.habits.posture) else "UPRIGHT")
        posture_pct = float(getattr(self.habits, "last_height_pct", 100.0)) if self.habits is not None else 100.0
        posture_tilt = float(getattr(self.habits, "last_tilt_deg", 0.0)) if self.habits is not None else 0.0

        lux = self._last_lux
        kelvin = self._last_kelvin

        blinks_per_min: float | None = None
        eye_rest_in_min: int | None = None
        wm = getattr(self, "wellness_monitor", None)
        if wm is not None:
            bpm_fn = getattr(wm, "blinks_per_minute", None)
            if callable(bpm_fn):
                blinks_per_min = bpm_fn(now)
            interval_min = float(getattr(self.settings.wellness, "eye_rest_interval_minutes", 0.0))
            stare_s = getattr(wm, "screen_stare_seconds", None)
            if (
                interval_min > 0.0
                and isinstance(stare_s, (int, float))
                and not isinstance(stare_s, bool)
                and math.isfinite(stare_s)
            ):
                eye_rest_in_min = max(0, round(interval_min - stare_s / 60.0))

        hand_fps = 0.0
        hand_sign = ""
        hand_score = 0.0
        hand_fingers = None
        if self.hands is not None and hasattr(self.hands, "reading"):
            hr = self.hands.reading()
            if hr is not None:
                hand_fps = float(getattr(hr, "fps", 0.0))
                if hr.hands:
                    h0 = hr.hands[0]
                    hand_sign = (h0.sign or "").replace("_", " ").upper()
                    hand_score = float(h0.score)
                    hand_fingers = h0.fingers

        cache_at, pi_cpu, pi_temp, pi_throt = self._pi_health_cache
        if now - cache_at >= 2.0:
            pi_cpu = self._cpu_sampler.sample() if self._cpu_sampler is not None else None
            pi_temp = linux_runtime.read_cpu_temp_c()
            pi_throt = False
            self._pi_health_cache = (now, pi_cpu, pi_temp, pi_throt)

        pc_vitals = getattr(self.helper, "pc_vitals", None)
        pc_connected = getattr(self.helper, "status", None) is not None or pc_vitals is not None
        pc_cpu_pct = float(pc_vitals[0]) if pc_vitals is not None else 0.0
        pc_ram_pct = float(pc_vitals[1]) if pc_vitals is not None else 0.0
        pc_gpu_pct = float(pc_vitals[2]) if (pc_vitals is not None and pc_vitals[2] is not None) else 0.0
        pc_temp_c = float(pc_vitals[3]) if (pc_vitals is not None and pc_vitals[3] is not None) else 0.0

        pet_level = 1 + max(0, int(streak_days))
        if cur_habits is not None:
            desk_min = max(0.0, float(getattr(cur_habits, "desk_seconds", 0.0)) / 60.0)
            breaks_today = max(0, int(getattr(cur_habits, "breaks", 0)))
            pet_focus = min(100, round(100.0 * min(1.0, desk_min / 240.0) + (20.0 if focus_active else 0.0)))
            today_up = getattr(cur_habits, "upright_percent", None)
            pet_posture = today_up if today_up is not None else (week_up if week_up is not None else 50)
            expected_breaks = max(1.0, desk_min / max(1.0, float(stretch_lim)))
            if breaks_today > 0:
                pet_breaks = min(100, round(100.0 * breaks_today / expected_breaks))
            else:
                pet_breaks = max(0, min(100, round(100.0 * (1.0 - min(1.0, stretch_min / max(1.0, float(stretch_lim)))))))
        else:
            pet_focus = 80 if focus_active else 55
            pet_posture = 50
            pet_breaks = 50

        return oled_screens.ScreenData(
            date_label=date_label,
            hour=hh,
            minute=mm,
            stretch_minutes=stretch_min,
            stretch_limit_minutes=stretch_lim,
            focus_active=focus_active,
            focus_is_break=focus_break,
            focus_remaining_seconds=focus_rem,
            focus_total_seconds=max(1, focus_total),
            week_minutes=week_mins,
            week_upright_pct=week_up,
            streak_days=streak_days,
            posture_state=posture_state,
            posture_height_pct=posture_pct,
            posture_tilt_deg=posture_tilt,
            lux=lux,
            colour_temp_k=kelvin,
            blinks_per_min=blinks_per_min,
            eye_rest_in_min=eye_rest_in_min,
            hand_fps=hand_fps,
            hand_sign=hand_sign,
            hand_score=hand_score,
            hand_fingers=hand_fingers,
            pi_cpu_pct=pi_cpu,
            pi_temp_c=pi_temp,
            pi_throttled=pi_throt,
            on_call=focus_st.on_call,
            pc_connected=pc_connected,
            pc_cpu_pct=pc_cpu_pct,
            pc_ram_pct=pc_ram_pct,
            pc_gpu_pct=pc_gpu_pct,
            pc_temp_c=pc_temp_c,
            pet_mood="focused" if focus_active else ("sleepy" if self._quiet_hours else "happy"),
            pet_level=pet_level,
            pet_focus=pet_focus,
            pet_posture=pet_posture,
            pet_breaks=pet_breaks,
        )

    def show_screen(self, kind: str, now: float, seconds: float = 12.0) -> None:
        """Display one modular OLED screen (auto-returns to eyes after ``seconds``)."""
        from . import oled_screens

        data = self._build_screen_data(now)
        self.ui.set_card(oled_screens.ScreenCard(kind, data), now, now + seconds)

    def cycle_screen(self, now: float, seconds: float = 12.0) -> str:
        """Advance to the next modular OLED screen and show it briefly."""
        from . import oled_screens

        kind = oled_screens.ALL_SCREENS[self._screen_index % len(oled_screens.ALL_SCREENS)]
        self._screen_index = (self._screen_index + 1) % len(oled_screens.ALL_SCREENS)
        self.show_screen(kind, now, seconds=seconds)
        self.events.write("screen_preview", screen=kind)
        return kind

    # ---- Per-frame pipeline ----

    def _call_lock_holding(
        self, obs: Observation, pc_locked: bool | None, paused: bool, input_age: float | None
    ) -> bool:
        if (
            obs.state is not State.AWAY
            or not self.policy.armed
            or pc_locked is True
            or paused
            or self.policy.typing(input_age)
        ):
            return False
        absent_since = obs.time if self.policy.absent_since is None else self.policy.absent_since
        away_for = max(0.0, obs.time - absent_since)
        return self.focus.should_hold_lock_live(obs.time, away_for)

    def handle(self, frame: Frame) -> None:
        if frame.time - self._watchdog_at >= WATCHDOG_EVERY:
            self._watchdog_at = frame.time
            linux_runtime.sd_notify("WATCHDOG=1")

        ctx = build_frame_context(
            frame, self.tracker, self.steady, self.settings.presence.min_keypoint_score
        )
        seen, obs = ctx.seen, ctx.obs
        if obs.state is not self.state:
            self.events.write("state", state=obs.state.value)
            log.info("Now: %s", obs.state.value)
            self.state = obs.state

        with self._state_lock:
            was_paused = self.pause.until is not None
            paused = self.pause.is_paused(frame.time)
        if was_paused and not paused:
            self.events.write("resumed", reason="pause ran out")
            self.helper.send(protocol.RESUMED)
        if self.active_mode_until is not None and frame.time >= self.active_mode_until:
            self.active_mode = None
            self.active_mode_until = None
        if self.active_mode == "on_call" and not paused:
            self.active_mode = None
            self.active_mode_until = None

        self._quiet_hours = self._is_quiet_hours(frame.time)
        for ev in self.focus.step(frame.time, paused):
            self.events.write(ev.kind, **ev.details)
            if ev.kind == "focus_done":
                self.ui.set_action("FOCUS DONE", frame.time + RESULT_SECONDS)
                self._record_recent("FOCUS DONE", frame.time)
            elif ev.kind == "focus_break_done":
                self.ui.set_action("BREAK DONE", frame.time + RESULT_SECONDS)

        pc_locked = self.helper.pc_locked
        self.report_camera(obs, pc_locked)
        self._apply_lock_policy(ctx, pc_locked, paused)
        self._watch_lock(frame.time, pc_locked, paused)

        confirmed_seated = (
            self.policy.armed and obs.state is State.SEATED and not paused and pc_locked is not True
        )
        if self.media.on_return(confirmed_seated, self.events):
            self.typed_at = self.clock()

        self.handle_body(frame, obs, paused, _ctx=ctx)
        if not self._quiet_hours:
            self.handle_gesture(frame, obs, paused, pc_locked, _ctx=ctx)
            self.handle_cards(frame, obs)
        paused = self.pause.is_paused(frame.time)
        self.handle_webcam(frame, obs, paused, _ctx=ctx)
        self._note_ble()
        self.handle_lighting(frame, obs)
        if self._quiet_hours:
            blink_blocks_unlock = False
            phone_blocks_unlock = False
        else:
            blink_blocks_unlock = self.handle_expressions(frame, obs, paused, pc_locked, _ctx=ctx)
            phone_blocks_unlock = self.handle_objects(frame, obs, paused)
        self.handle_habits(frame, obs, paused, pc_locked, _ctx=ctx)

        # Publish before any PIN attempt (which can take several seconds).
        self.report_display(frame, obs, paused, _ctx=ctx)
        self.handle_unlock(
            frame,
            obs,
            paused,
            phone_blocks_unlock=phone_blocks_unlock,
            blink_blocks_unlock=blink_blocks_unlock,
            _ctx=ctx,
        )
        self.last_obs = obs
        self.report_display(frame, obs, paused, _ctx=ctx)

    def _apply_lock_policy(self, ctx: FrameContext, pc_locked: bool | None, paused: bool) -> None:
        frame, seen = ctx.frame, ctx.seen
        self.leaving.update(frame, seen, ctx.body)
        input_age = self.input_age()
        call_holding = self._call_lock_holding(seen, pc_locked, paused, input_age)
        for decision in self.policy.step(seen, pc_locked, paused or call_holding, input_age):
            if decision.action == "dim":
                self.events.write("dimmed", reason=decision.reason)
                self.helper.send(protocol.DIM)
            elif decision.action == "undim":
                reason = "on a call" if call_holding and not paused else decision.reason
                self.events.write("undimmed", reason=reason)
                self.helper.send(protocol.UNDIM)
            elif decision.action == "lock_held":
                self.ui.set_action("HELD: TYPING", frame.time + RESULT_SECONDS)
                self.events.write("lock_held", reason=decision.reason)
                self.helper.send(protocol.LOCK_HELD)
            elif decision.action == "warn_second_person":
                self._record_recent("2ND PERSON", frame.time)
                self.events.write("second_person", reason=decision.reason)
                self.helper.send(protocol.WARN_SECOND_PERSON)
            elif decision.action == "lock":
                if seen.state is State.AWAY and self.policy.absent_since is not None:
                    away_for = max(0.0, seen.time - self.policy.absent_since)
                    if self.focus.should_log_would_hold(seen.time, away_for):
                        self.events.write(
                            "would_hold_lock_call",
                            reason=decision.reason,
                            away_seconds=round(away_for, 1),
                        )
                if seen.state is State.AWAY and self.media.on_leave(frame.time, decision.reason, self.events):
                    self.typed_at = self.clock()
                left = self.leaving.details(frame.lux) if seen.state is State.AWAY else {}
                self.press_lock(
                    decision.reason, frame.time, pc_locked, face_unlock=True, left=left,
                    away=seen.state is State.AWAY,
                )

        if self.policy.absent_since is None:
            self.focus.reset_absence_hold()
        elif call_holding:
            away_for = max(0.0, seen.time - self.policy.absent_since)
            if away_for >= self.settings.presence.away_seconds and self.focus.claim_absence_hold():
                self.ui.set_action("HELD: ON CALL", frame.time + RESULT_SECONDS)
                self.events.write(
                    "lock_held_call",
                    reason=f"away for {away_for:.1f} seconds, but on a call",
                    away_seconds=round(away_for, 1),
                )
                self.helper.send(protocol.LOCK_HELD_CALL)

    def handle_body(self, frame: Frame, obs: Observation, paused: bool, *, _ctx: FrameContext | None = None) -> None:
        if self.body is None:
            return
        person = None
        if obs.state in (State.SEATED, State.STOOD_UP):
            if _ctx is not None:
                person = _ctx.body
            else:
                bodies = self.tracker.bodies(frame)
                person = bodies[0] if bodies else None
        countdown = None
        p = self.settings.presence
        if self.policy.dimmed and self.policy.dimmed_at is not None and p.away_seconds > p.dim_seconds:
            countdown = min(1.0, (frame.time - self.policy.dimmed_at) / (p.away_seconds - p.dim_seconds))
        self.body.update(frame.time, obs.state, person, paused, countdown)

    def press_lock(
        self, reason: str, now: float, pc_locked: bool | None, face_unlock: bool, left: dict | None = None,
        away: bool = False,
    ) -> None:
        radar = self.body.radar_present() if self.body is not None else None
        extra = dict(left or {})
        if radar is not None:
            extra["radar_present"] = radar
        if self.settings.practice_mode:
            self.ui.set_action("WOULD LOCK", now + RESULT_SECONDS)
            self._record_recent("WOULD LOCK", now)
            self.body_moment("would_lock", now)
            self.events.write("would_lock", reason=reason, pc_locked=pc_locked, **extra)
            self.helper.send(protocol.WOULD_LOCK)
            self.keyboard.lock_pc()
            if face_unlock:
                self.unlock.note_lock(now)
            return
        self.helper.send(protocol.LOCKING)
        error = self._press_windows_l()
        self.lock_watch.start(now, away=away, face_unlock=face_unlock, pressed=error is None)
        if error is not None:
            self.ui.set_action("LOCK FAILED", now + RESULT_SECONDS)
            self.events.write("lock_failed", reason=reason, error=str(error))
        else:
            self.ui.set_action("LOCK SENT", now + RESULT_SECONDS)
            self._record_recent("LOCKED", now)
            self.body_moment("lock", now)
            self.events.write("locked", reason=reason, **extra)
            if face_unlock:
                self.unlock.note_lock(now)

    def _press_windows_l(self) -> OSError | None:
        """Presses Windows+L. Returns what went wrong, if the keys didn't get through."""
        self.typed_at = self.clock()
        try:
            self.keyboard.lock_pc()
        except OSError as e:
            log.warning("Could not press Windows+L: %s", e)
            return e
        return None

    def _watch_lock(self, now: float, pc_locked: bool | None, paused: bool) -> None:
        """After a real lock, checks that the PC locked and tries again if it didn't."""
        watch = self.lock_watch
        result = watch.step(
            now, pc_locked, getattr(self.helper, "silent_for", None),
            back=self.policy.absent_since is None,
            using_pc=self.policy.typing(self.input_age()),
            paused=paused,
        )
        if result == "confirmed":
            self.events.write("lock_confirmed", tries=watch.tries)
            if watch.face_unlock and self.unlock.locked_at is None:
                self.unlock.note_lock(now)
        elif result == "unconfirmed":
            self.events.write("lock_unconfirmed", reason="the PC helper isn't running, so nobody can say")
        elif result == "stopped":
            self.unlock.forget_lock()  # it never locked, so there's nothing of ours to unlock
        elif result == "alarm":
            self.ui.set_action("LOCK FAILED", now + RESULT_SECONDS)
            self._record_recent("LOCK FAILED", now)
            self.events.write("lock_failed", reason=f"the PC is still open after {watch.tries} tries")
            log.warning("The PC is still open after %d tries to lock it", watch.tries)
            self.helper.send(protocol.LOCK_FAILED)
        elif result == "retry":
            if watch.tries <= TRIES_BEFORE_ALARM:  # after the alarm, the log has said enough
                self.events.write("lock_retry", tries=watch.tries)
            self.helper.send(protocol.LOCK_NOW)
            watch.tried(now, self._press_windows_l() is None)

    def handle_gesture(
        self,
        frame: Frame,
        obs: Observation,
        paused: bool,
        pc_locked: bool | None,
        *,
        _ctx: FrameContext | None = None,
    ) -> None:
        if _ctx is not None:
            has_body = bool(_ctx.bodies)
            person = _ctx.primary_person
            shoulder_body = _ctx.body
        else:
            from .pose import merged, same_person

            bodies = self.tracker.bodies(frame) if obs.state is not State.TOO_DARK else []
            has_body = bool(bodies)
            person = None
            if bodies:
                score = self.settings.presence.min_keypoint_score
                copies = [p for p in frame.people if p is not bodies[0] and same_person(p, bodies[0], score)]
                person = merged(bodies[0], copies)
            shoulder_body = bodies[0] if bodies else None
        self.last_had_body = has_body
        reading = None
        hands = None
        if self.hands is not None:
            want_faces = not paused and self.unlock.wants_faces(obs, self.helper.status)
            if self.game.active and not want_faces:
                self.hands.show(frame.image)
            elif person is not None and not want_faces:
                self.hands.show(frame.image, person=person)
            if hasattr(self.hands, "reading"):
                reading = self.hands.reading()
                hands = list(reading.hands) if reading is not None else None
            else:
                hands = self.hands.hands()
                if hands is not None:
                    reading = HandReading(hands=tuple(hands), fingers=tuple(h.fingers for h in hands))
            self._note_hands()
        image = None if self.body is not None and self.body.moving else frame.image
        gesture = self.gestures.update(person, frame.time, image, hands)
        now = frame.time
        if self.hands is not None:
            game_hands = (
                self.hands.hands_raw() if self.game.active and hasattr(self.hands, "hands_raw") else hands
            )
            if self.handle_game(person, game_hands, now, obs, paused, pc_locked):
                self.air_macros.reset()
                return
        if obs.state is State.TOO_DARK:
            self.air_macros.reset()
        else:
            score = self.settings.presence.min_keypoint_score
            person_shoulder_y = (
                shoulder_body.shoulder_y(score)
                if shoulder_body is not None and hasattr(shoulder_body, "shoulder_y")
                else None
            )
            self.handle_air_macros(
                reading if person is not None else None,
                frame.time,
                paused=paused,
                pc_locked=pc_locked,
                gesture_fired=gesture is not None,
                gesture_in_progress=self.gestures.progress(frame.time) is not None,
                wave_active=self.gestures.wave_started(frame.time),
                person_shoulder_y=person_shoulder_y,
            )
        if gesture is None:
            return
        if paused and gesture not in ("wave", "hands_up", "palm", "thumbs_up"):
            self.ui.set_action("PAUSED", now + RESULT_SECONDS)
            return
        self.events.write("gesture", name=gesture)
        if gesture == "wave":
            self.ui.set_action("HELLO", now + HELLO_SECONDS)
            self._record_recent("WAVE", now)
            if not paused and self.policy.absent_since is not None:
                self.policy.absent_since = None
                if self.policy.dimmed:
                    self.policy.dimmed = False
                    self.events.write("undimmed", reason="wave")
                    self.helper.send(protocol.UNDIM)
            self.helper.send(protocol.GESTURE_WAVE)
            self.body_moment("wave", now)
        elif gesture == "thumbs_up":
            card = self.habits.card("TODAY", None) if self.habits is not None else None
            self.ui.set_action_and_card(
                "THUMBS UP", now + RESULT_SECONDS,
                card, now + RESULT_SECONDS, now + RESULT_SECONDS + self.settings.habits.summary_seconds,
            )
        elif gesture == "love":
            self.ui.set_action("SUMMARY", now + 1.5)
            self.show_card("TODAY", now + 1.2)
            self.body_moment("hello", now)
        elif gesture == "thumbs_down":
            kind = self.cycle_screen(now, seconds=12.0)
            self.ui.set_action(kind.upper(), now + 1.0)
        elif gesture in ("hands_up", "palm"):
            self.toggle_pause()
            with self._state_lock:
                until = self.pause.until
            self.ui.set_action("PAUSED" if until is not None else "RESUMED", now + RESULT_SECONDS)
        elif gesture in ("phone", "victory"):
            self.ui.set_action("PLAY/PAUSE", now + RESULT_SECONDS)
            if self.media.gesture_play_pause(self.helper, self.events):
                self.typed_at = self.clock()
        elif gesture in ("lock", "point"):
            if pc_locked is True:
                return
            self.policy.armed = False
            reason = "hand raised" if gesture == "lock" else "finger pointing up"
            self.press_lock(reason, now, pc_locked, face_unlock=False)

    def handle_webcam(self, frame: Frame, obs: Observation, paused: bool, *, _ctx: FrameContext | None = None) -> None:
        if self.webcam is None:
            return
        if _ctx is not None:
            bodies = list(_ctx.bodies)
        else:
            bodies = self.tracker.bodies(frame) if obs.state is not State.TOO_DARK else []
        self.webcam.step(frame, obs, bodies, paused, self.events)

    def _default_live_macro(self, action: str) -> str | None:
        """Route live air macros to USB Consumer Control HID when available, else PC helper."""
        media_method = _MACRO_TO_MEDIA_METHOD.get(action)
        if (
            media_method is not None
            and self.settings.media.enabled
            and self.media_hid is not None
            and not self.media_hid.practice_mode
            and self.media_hid.available
        ):
            fn = getattr(self.media_hid, media_method, None)
            if callable(fn) and fn():
                return "media_hid"
        if action == "media_play_pause" and getattr(self.helper, "status", None) is not None:
            self.helper.send(protocol.MEDIA_PLAY_PAUSE)
            return "helper"
        return None

    def handle_air_macros(
        self,
        reading: HandReading | None,
        now: float,
        *,
        paused: bool,
        pc_locked: bool | None,
        gesture_fired: bool,
        gesture_in_progress: bool,
        wave_active: bool,
        person_shoulder_y: float | None = None,
    ) -> None:
        trigger = self.air_macros.update(
            reading,
            now,
            input_age=self.input_age(),
            paused=paused,
            pc_locked=pc_locked,
            gesture_fired=gesture_fired,
            gesture_in_progress=gesture_in_progress,
            wave_active=wave_active,
            person_shoulder_y=person_shoulder_y,
        )
        if trigger is None:
            return
        self.gestures.quiet_until = max(
            self.gestures.quiet_until, now + self.settings.air_macros.cooldown_seconds
        )
        result = self.macro_dispatcher.dispatch(
            trigger, events=self.events, global_practice_mode=self.settings.practice_mode
        )
        if result.status == "macro" and result.transport in ("handler", "media_hid"):
            self.typed_at = self.clock()
        self.ui.set_action(action_caption(result), now + RESULT_SECONDS)

    def handle_game(
        self,
        person,
        hands,
        now: float,
        obs: Observation,
        paused: bool,
        pc_locked: bool | None,
    ) -> bool:
        present = person is not None or obs.state in (State.SEATED, State.STOOD_UP)
        playable = not paused and pc_locked is not True and obs.state is not State.TOO_DARK
        was_active = self.game.active
        if not playable and not was_active:
            self.game.update(None, None, now)
            return False
        for moment in self.game.update(person, hands, now, present=present and playable):
            if moment == "start":
                self.events.write("game", stage="start")
                self.gestures = GestureDetector(self.settings.gestures, self.settings.presence.min_keypoint_score)
            elif moment == "round":
                you, buddy, outcome = self.game.last_round
                self.events.write(
                    "game", stage="round", you=you, buddy=buddy, outcome=outcome,
                    you_score=self.game.you_score, buddy_score=self.game.buddy_score,
                )
                message = {
                    "you": protocol.GAME_YOU_WIN,
                    "buddy": protocol.GAME_BUDDY_WINS,
                    "draw": protocol.GAME_DRAW,
                }.get(outcome)
                if message:
                    self.helper.send(message)
            elif moment == "over":
                self.events.write(
                    "game", stage="over",
                    you_score=self.game.you_score, buddy_score=self.game.buddy_score,
                )
        if self.game.active or was_active or now < self.game.quiet_until:
            if was_active and not self.game.active:
                self.gestures = GestureDetector(self.settings.gestures, self.settings.presence.min_keypoint_score)
            return True
        return False

    def handle_expressions(
        self,
        frame: Frame,
        obs: Observation,
        paused: bool,
        pc_locked: bool | None,
        *,
        _ctx: FrameContext | None = None,
    ) -> bool:
        if self.expressions is None:
            return False
        want_faces = not paused and self.unlock.wants_faces(obs, self.helper.status)
        want_liveness = (
            want_faces and self.settings.wellness.enabled and self.settings.wellness.require_blink_liveness
        )
        reading = None
        if obs.state is State.SEATED and not paused and not self.game.active and (pc_locked is not True or want_liveness):
            body = _ctx.body if _ctx is not None else (self.tracker.bodies(frame)[0] if self.tracker.bodies(frame) else None)
            if body is not None and frame.image is not None:
                height, width = frame.image.shape[:2]
                box = head_box(body, width, height, self.settings.presence.min_keypoint_score)
                self.expressions.show(frame.image, box, frame.time)
            reading = self.expressions.reading(frame.time)
        self._note_expressions()
        now = frame.time
        expr_reading = reading if pc_locked is not True else None
        for moment in self.expression_detector.update(expr_reading, now):
            if moment == "look":
                self.looking = self.settings.expressions.look_back
            elif moment == "look_away":
                self.looking = False
            elif moment == "wink":
                self.events.write("expression", name="wink")
                self.ui.set_action("WINK", now + WINK_SECONDS)
                self.body_moment("wave", now)
                self.helper.send(protocol.FACE_WINK)
            elif moment == "smile":
                self.events.write("expression", name="smile")
                self.ui.set_action("SMILE BACK", now + RESULT_SECONDS)
                self.body_moment("smile", now)
                self.helper.send(protocol.FACE_SMILE)
        sensor_available = getattr(self.expressions, "active", self.expressions.running)
        blink_blocks_unlock, wellness_decisions = self.wellness_monitor.step(
            obs,
            reading,
            want_faces=want_faces,
            paused=paused,
            pc_locked=pc_locked,
            global_practice=self.settings.practice_mode,
            sensor_available=sensor_available,
        )
        for decision in wellness_decisions:
            self.events.write(decision.action, **decision.details)
            if decision.action == "drowsy_nudge":
                self.ui.set_action("BREAK TIME", now + RESULT_SECONDS)
            elif decision.action == "eye_rest_due":
                self.ui.set_action("REST EYES 20S", now + RESULT_SECONDS)
                from . import oled_screens

                self.ui.set_card(
                    oled_screens.ScreenCard(
                        "breathe",
                        replace(
                            self._build_screen_data(now),
                            breathe_is_eye_rest=True,
                            eye_rest_remaining_s=20,
                        ),
                    ),
                    now,
                    now + 20.0,
                )
        return blink_blocks_unlock

    def _note_expressions(self) -> None:
        tracker = self.expressions
        if tracker.starts == 0 and not tracker.why_not:
            return
        note = "" if tracker.running else (tracker.why_not or "not running")
        if note != self._expression_note:
            self._expression_note = note
            if note:
                self.events.write("expressions_off", reason=note)
            else:
                self.events.write("expressions_on")

    def handle_habits(
        self,
        frame: Frame,
        obs: Observation,
        paused: bool,
        pc_locked: bool | None,
        *,
        _ctx: FrameContext | None = None,
    ) -> None:
        if self.habits is None:
            return
        person = None
        if obs.state is State.SEATED:
            person = _ctx.body if _ctx is not None else (self.tracker.bodies(frame)[0] if self.tracker.bodies(frame) else None)
        now = frame.time
        for noticed in self.habits.update(obs.state, now, person, paused or self._quiet_hours):
            if noticed == "new_day":
                yesterday = self.habits.yesterday()
                if yesterday is not None:
                    self.show_card("YESTERDAY", now, yesterday)
            elif noticed == "back_from_break":
                self.show_card("TODAY", now)
                self.day_sent_at = float("-inf")
            elif noticed == "break_due":
                if self._quiet_hours:
                    continue
                minutes = self.habits.stretch_minutes(now)
                self.ui.set_action("BREAK TIME", now + 2 * RESULT_SECONDS)
                self._record_recent("BREAK DUE", now)
                self.body_moment("break", now)
                self.events.write("break_due", minutes=minutes)
                self.helper.send(protocol.BREAK_DUE)
            elif noticed == "posture_nudge":
                if self._quiet_hours:
                    continue
                urgent = getattr(self.habits, "posture_tier", 2) >= 3
                self.ui.set_action("SIT UP URGENT" if urgent else "SIT UP", now + RESULT_SECONDS)
                self._record_recent("SIT UP", now)
                self.events.write("posture_nudge", posture=self.habits.posture)
                self.helper.send(protocol.SIT_UP)
            elif noticed == "posture_fixed":
                self._posture_fixed_at = now
                self.events.write("posture_fixed")
        today = self.habits.today
        if pc_locked is not None and today is not None and now - self.day_sent_at >= DAY_EVERY:
            self.day_sent_at = now
            self.helper.send(day_line(today))

    def _note_hands(self) -> None:
        if self.hands.starts == 0 and not self.hands.why_not:
            return
        note = "" if self.hands.running else (self.hands.why_not or "not running")
        if note != self._hand_note:
            self._hand_note = note
            if note:
                self.events.write("hand_tracking_off", reason=note)
            else:
                self.events.write("hand_tracking_on")

    def _set_pause_for(self, duration: float, now: float, reason: str = "card") -> None:
        until = max(self.clock(), now) + duration
        with self._state_lock:
            self.pause.until = until
            self._face_generation += 1
        self.events.write("paused", minutes=round(duration / 60), reason=reason)
        self.helper.send(protocol.PAUSED)
        with self._display_lock:
            if self._display_snapshot is not None:
                self._publish_display_locked(replace(self._display_snapshot, pause_until=until))

    def handle_cards(self, frame: Frame, obs: Observation) -> None:
        if not self.settings.cards.enabled:
            return
        if obs.state not in (State.SEATED, State.STOOD_UP):
            self.cards.reset()
            return
        if frame.image is None:
            return
        detection = self.cards.scan(frame.image, frame.time)
        if detection is None:
            return
        spec = CARDS_BY_TOKEN.get(detection.token)
        if spec is None:
            return
        now = frame.time
        if self.settings.practice_mode or self.settings.cards.practice_mode:
            self.events.write(
                "would_card_action", token=spec.token, action=spec.action, source=detection.source
            )
            self.ui.set_action(f"WOULD {spec.oled_label}", now + RESULT_SECONDS)
            return
        self.events.write("card_action", token=spec.token, action=spec.action, source=detection.source)
        if spec.token == "BUDDY:PAUSE":
            self.toggle_pause()
            with self._state_lock:
                paused_now = self.pause.until is not None
            if not paused_now and self.active_mode == "on_call":
                self.active_mode = None
                self.active_mode_until = None
            self.ui.set_action("PAUSED" if paused_now else "RESUMED", now + RESULT_SECONDS)
        elif spec.token == "BUDDY:PAUSE_2H":
            self._set_pause_for(7200.0, now, reason="card_pause_2h")
            self.ui.set_action("PAUSED 2H", now + RESULT_SECONDS)
        elif spec.token == "BUDDY:RESUME":
            with self._state_lock:
                was_paused = self.pause.until is not None
                self.pause.until = None
                self._face_generation += 1
            self.active_mode = None
            self.active_mode_until = None
            if was_paused:
                self.events.write("resumed", reason="card")
                self.helper.send(protocol.RESUMED)
                with self._display_lock:
                    if self._display_snapshot is not None:
                        self._publish_display_locked(replace(self._display_snapshot, pause_until=None))
            self.ui.set_action("RESUMED", now + RESULT_SECONDS)
        elif spec.token == "BUDDY:FOCUS_25":
            self.active_mode = "focus_25"
            self.active_mode_until = now + 1500.0
            self.start_focus(25, now)
            self.ui.set_action("FOCUS 25M", now + RESULT_SECONDS)
        elif spec.token == "BUDDY:FOCUS_45":
            self.active_mode = "focus_45"
            self.active_mode_until = now + 2700.0
            self.start_focus(45, now)
            self.ui.set_action("FOCUS 45M", now + RESULT_SECONDS)
        elif spec.token == "BUDDY:ON_CALL":
            self._set_pause_for(self.settings.pause_seconds, now, reason="card_on_call")
            self.active_mode = "on_call"
            with self._state_lock:
                self.active_mode_until = self.pause.until
            self.ui.set_action("ON CALL", now + RESULT_SECONDS)
        elif spec.token == "BUDDY:BEDTIME":
            self.active_mode = "bedtime"
            self.active_mode_until = None
            self.ui.set_action("BEDTIME", now + RESULT_SECONDS)
        elif spec.token == "BUDDY:SUMMARY":
            self.ui.set_action("SUMMARY", now + RESULT_SECONDS)
            if self.habits is not None:
                self.show_card("TODAY", now + RESULT_SECONDS)

    def _ble_snapshot(self):
        if self.ble is not None:
            return self.ble.snapshot()
        from .ble_presence import BleSnapshot, BleState

        return BleSnapshot(state=BleState.UNAVAILABLE, available=False, reason="device_mac not configured")

    def _note_ble(self) -> None:
        if not self.settings.ble.enabled:
            return
        snap = self._ble_snapshot()
        state = snap.state.value
        if state == "unknown":
            return
        key = (state, snap.reason if state == "unavailable" else "")
        if key == self._ble_note:
            return
        self._ble_note = key
        if state == "near":
            self.events.write("ble_phone_near", rssi=snap.rssi, connected=snap.connected, in_grace=snap.in_grace)
        elif state == "away":
            self.events.write("ble_phone_away", rssi=snap.rssi, age_seconds=snap.age_seconds)
        elif state == "unavailable":
            self.events.write(
                "ble_unavailable", reason=snap.reason, fail_open=self.settings.ble.fail_open_if_unavailable
            )

    def _allow_ble_unlock(self, now: float, decision) -> bool:
        ble_cfg = self.settings.ble
        if not ble_cfg.enabled:
            return True
        snap = self._ble_snapshot()
        state = snap.state.value
        live_block = (
            ble_cfg.enabled
            and ble_cfg.require_for_unlock
            and not ble_cfg.practice_mode
            and not self.settings.practice_mode
            and decision.action == "unlock"
        )
        if state == "near":
            self.events.write(
                "ble_unlock_confirmed", rssi=snap.rssi, connected=snap.connected,
                in_grace=snap.in_grace, practice=not live_block,
            )
            return True
        if state == "away":
            if live_block:
                self.ui.set_face_result("PHONE NOT NEAR", now + RESULT_SECONDS)
                self.events.write(
                    "unlock_blocked_no_phone", rssi=snap.rssi, age_seconds=snap.age_seconds, **decision.details
                )
                return False
            self.events.write(
                "would_block_unlock_no_phone", rssi=snap.rssi, age_seconds=snap.age_seconds,
                require_for_unlock=ble_cfg.require_for_unlock, **decision.details,
            )
            return True
        self.events.write(
            "ble_unavailable", reason=snap.reason, fail_open=ble_cfg.fail_open_if_unavailable, context="unlock"
        )
        if live_block and not ble_cfg.fail_open_if_unavailable:
            self.ui.set_face_result("BLE UNAVAILABLE", now + RESULT_SECONDS)
            self.events.write("unlock_blocked_ble_unavailable", reason=snap.reason, **decision.details)
            return False
        return True

    def handle_lighting(self, frame: Frame, obs: Observation) -> None:
        update = self.lighting.update(
            frame.time,
            lux=frame.lux,
            colour_temperature=frame.colour_temperature,
            present=obs.state in (State.SEATED, State.STOOD_UP),
        )
        if self.lighting.smoothed_lux is not None:
            self._last_lux = self.lighting.smoothed_lux
        if self.lighting.smoothed_kelvin is not None:
            self._last_kelvin = self.lighting.smoothed_kelvin
        contrast = self.settings.schedule.oled_contrast if self._quiet_hours else update.contrast
        if contrast is not None and self.display is not None:
            setter = getattr(self.display, "set_contrast", None)
            if callable(setter):
                try:
                    setter(contrast)
                except Exception:
                    log.debug("OLED contrast update failed; continuing", exc_info=True)
        for hint in update.hints:
            details: dict[str, object] = {}
            if hint.lux is not None:
                details["lux"] = round(hint.lux, 1)
            if hint.colour_temperature is not None:
                details["colour_temperature"] = round(hint.colour_temperature)
            self.events.write(hint.kind, **details)

    def handle_objects(self, frame: Frame, obs: Observation, paused: bool) -> bool:
        if self.objects is None:
            return False
        want_faces = not paused and self.unlock.wants_faces(obs, self.helper.status)
        if (
            (want_faces or (not self.game.active and obs.state in (State.SEATED, State.STOOD_UP)))
            and self.object_pacer.due(frame.time, want_faces)
        ):
            self.objects.show(frame.image)
        if hasattr(self.objects, "latest"):
            seq, detections = self.objects.latest()
        else:
            seq, detections = None, self.objects.objects()
        self._note_objects()
        block_unlock, decisions = self.object_monitor.step(
            obs,
            detections,
            want_faces=want_faces,
            paused=paused,
            global_practice=self.settings.practice_mode,
            seq=seq,
        )
        for decision in decisions:
            self.events.write(decision.action, **decision.details)
            if decision.action == "drink_reminder":
                self.ui.set_action("DRINK WATER", frame.time + RESULT_SECONDS)
        return block_unlock

    def _note_objects(self) -> None:
        if self.objects.starts == 0 and not self.objects.why_not:
            return
        note = "" if self.objects.running else (self.objects.why_not or "not running")
        if note != self._object_note:
            self._object_note = note
            if note:
                self.events.write("objects_off", reason=note)
            else:
                self.events.write("objects_on")

    def handle_unlock(
        self,
        frame: Frame,
        obs: Observation,
        paused: bool,
        phone_blocks_unlock: bool = False,
        blink_blocks_unlock: bool = False,
        *,
        _ctx: FrameContext | None = None,
    ) -> None:
        status = self.helper.status
        check = None
        want_faces = not paused and self.unlock.wants_faces(obs, status)
        face_image = frame.highres_image if getattr(frame, "highres_image", None) is not None else frame.image
        if phone_blocks_unlock:
            self.unlock.streak = []
            with self._state_lock:
                self._face_generation += 1
            self.ui.set_face_hint("PHONE IN VIEW", frame.time + RESULT_SECONDS)
            want_faces = False
        elif blink_blocks_unlock:
            self.unlock.streak = []
            with self._state_lock:
                self._face_generation += 1
            self.ui.set_face_hint("BLINK TO UNLOCK", frame.time + RESULT_SECONDS)
            want_faces = False
        else:
            self.ui.clear_face_hint_if("BLINK TO UNLOCK")
        if not want_faces:
            self._temporal_spoof.reset()
            self._unlock_shoulders.clear()
            self._unlock_head_xy = None
        if obs.state is not State.SEATED:
            self._unlock_shoulders.clear()
            self._unlock_head_xy = None
        if self._executor is not None:
            if not want_faces:
                with self._state_lock:
                    self._face_generation += 1
            if self._pending_future is not None and self._pending_future.done():
                future, gen = self._pending_future, self._pending_gen
                self._pending_future = None
                with self._state_lock:
                    current_gen = self._face_generation
                if gen == current_gen and want_faces:
                    try:
                        check, _ = future.result()
                    except Exception as e:
                        self.ui.set_face_hint("FACE UNAVAILABLE", frame.time + RESULT_SECONDS)
                        if not self.face_error_logged:
                            log.exception("Face check failed: %s", e)
                            self.face_error_logged = True
            if (
                self._pending_future is None
                and face_image is not None
                and frame.time - self.last_look >= LOOK_EVERY
                and want_faces
            ):
                self.last_look = frame.time
                if _ctx is not None:
                    raw_body = _ctx.primary_person or _ctx.body
                else:
                    bodies = self.tracker.bodies(frame)
                    raw_body = bodies[0] if bodies else None
                if raw_body is not None:
                    score = self.settings.presence.min_keypoint_score
                    body = self._steady_unlock_body(raw_body, frame.time, score)
                    img = face_image.copy() if hasattr(face_image, "copy") else face_image
                    with self._state_lock:
                        self._pending_gen = self._face_generation
                    spoof_gen = self._temporal_spoof.generation
                    self._pending_future = self._executor.submit(
                        faces.look, self.face_engine, img, body, score, self.faceprint,
                        True, self.settings.unlock, self._temporal_spoof, frame.time, spoof_gen,
                    )
        else:
            if face_image is not None and frame.time - self.last_look >= LOOK_EVERY and want_faces:
                self.last_look = frame.time
                if _ctx is not None:
                    raw_body = _ctx.primary_person or _ctx.body
                else:
                    bodies = self.tracker.bodies(frame)
                    raw_body = bodies[0] if bodies else None
                if raw_body is not None:
                    score = self.settings.presence.min_keypoint_score
                    body = self._steady_unlock_body(raw_body, frame.time, score)
                    try:
                        check, _ = faces.look(
                            self.face_engine, face_image, body, score, self.faceprint,
                            True, self.settings.unlock, self._temporal_spoof, frame.time,
                        )
                    except Exception as e:
                        self.ui.set_face_hint("FACE UNAVAILABLE", frame.time + RESULT_SECONDS)
                        if not self.face_error_logged:
                            log.exception("Face check failed: %s", e)
                            self.face_error_logged = True

        if check is not None:
            if not check.found:
                hint = "FACE NOT FOUND"
            elif check.too_dark:
                hint = "FACE TOO DARK"
            elif not check.fits_body:
                hint = "FACE OFF BODY"
            elif not check.facing_screen:
                hint = "FACE SCREEN"
            elif check.model_mismatch:
                hint = "FACE RE-ENROLL"
            elif getattr(check, "too_blurry", False):
                hint = "HOLD STILL"
            elif not check.usable:
                hint = "FACE UNAVAILABLE"
            elif check.similarity < self.settings.unlock.match_threshold:
                hint = "FACE NO MATCH"
            elif check.real_score is None:
                hint = "FACE UNAVAILABLE"
            elif check.real_score < self.settings.unlock.real_face_threshold:
                hint = "FACE CHECK FAILED"
            else:
                hint = ""
            self.ui.set_face_hint(hint, frame.time + RESULT_SECONDS)

        for decision in self.unlock.step(obs, check, status, paused, self.helper.silent_for):
            if decision.action in ("would_unlock", "unlock") and self.expressions is not None:
                sensor_available = getattr(self.expressions, "active", self.expressions.running)
                note = self.wellness_monitor.note_unlock_decision(
                    decision.action, frame.time,
                    global_practice=self.settings.practice_mode,
                    sensor_available=sensor_available,
                )
                if note is not None:
                    self.events.write(note.action, **note.details)
            if decision.action == "would_unlock":
                self._allow_ble_unlock(frame.time, decision)
                self.ui.set_face_result("WOULD UNLOCK", frame.time + RESULT_SECONDS)
                self.body_moment("unlock", frame.time)
                self.events.write("would_unlock", pc_status=status, **decision.details)
                self.helper.send(protocol.WOULD_UNLOCK)
            elif decision.action == "unlock":
                if self._allow_ble_unlock(frame.time, decision):
                    self.type_pin(decision.details)
            elif decision.action == "fake_face":
                self.ui.set_face_result("FACE REFUSED", frame.time + RESULT_SECONDS)
                self.body_moment("refused", frame.time)
                self.events.write("fake_face", practice=not self.unlock.live, **decision.details)
                if self.unlock.live:
                    self.helper.send(protocol.FACE_REFUSED)
            elif decision.action == "not_recognized":
                self.ui.set_face_result("FACE NOT RECOGNIZED", frame.time + RESULT_SECONDS)
                self.events.write("not_recognized", **decision.details)
                self.helper.send(protocol.NOT_RECOGNIZED)

        if frame.time - self.last_network_look >= NETWORK_LOOK_EVERY:
            self.last_network_look = frame.time
            self._look_at_networks()
        with self._state_lock:
            needs_pin = self.unlock.needs_pin
        if needs_pin and status == protocol.UNLOCKED and frame.time - self.last_pin_ask >= ASK_PIN_EVERY:
            self.last_pin_ask = frame.time
            self.helper.send(protocol.NEED_PIN)

    def _look_at_networks(self) -> None:
        """Face unlock for real waits until the Pi is off every network."""
        if not self.unlock.checks_networks:
            return
        names = self.networks_up()
        with self._state_lock:
            changed = self.unlock.set_networks(names)
        if changed:
            if names:
                self.events.write("unlock_waits", reason="the Pi is on a network", networks=names)
            else:
                self.last_pin_ask = float("-inf")
                self.events.write("unlock_offline")

    def type_pin(self, details: dict) -> None:
        self._look_at_networks()
        with self._state_lock:
            pin = self.unlock.pin
        if pin is None:
            return
        self.helper.send(protocol.UNLOCKING)
        with self._display_lock:
            if self._display_snapshot is not None:
                self._publish_display_locked(replace(
                    self._display_snapshot, face="UNLOCKING", action="UNLOCKING",
                    action_until=self.clock() + 12.0, face_result="", face_until=0.0,
                ))
        self.typed_at = self.clock()
        try:
            result = type_pin(self.keyboard, lambda: self.helper.status, pin, self.sleep, self.clock)
        except OSError as e:
            self.typed_at = self.clock()
            if self.display is not None:
                self.ui.set_face_result("UNLOCK FAILED", self.clock() + RESULT_SECONDS)
            self.events.write("unlock_failed", error=str(e), **details)
            log.warning("Could not type the PIN: %s", e)
            return
        self.typed_at = self.clock()
        if result == "unlocked":
            self.body_moment("unlock", self.clock())
            self._record_recent("UNLOCKED", self.clock())
            if self.display is not None:
                self.ui.set_face_result("UNLOCKED", self.clock() + RESULT_SECONDS)
            self.events.write("unlocked", **details)
        elif result == "not_typed":
            if self.display is not None:
                self.ui.set_face_result("UNLOCK SKIPPED", self.clock() + RESULT_SECONDS)
            self.events.write("unlock_skipped", reason="the lock screen went away", **details)
        else:
            if self.display is not None:
                self.ui.set_face_result("MANUAL UNLOCK NEEDED", self.clock() + RESULT_SECONDS)
            with self._state_lock:
                self.unlock.unlock_failed()
            self.events.write("unlock_failed", reason="still locked after typing the PIN", **details)
            self.helper.send(protocol.UNLOCK_FAILED)

    def _steady_unlock_body(self, body, now: float, min_score: float):
        """Bridge brief dim-light shoulder dropouts (<= 1.0s) while the head stays steady."""
        from .pose import LEFT_SHOULDER, RIGHT_SHOULDER, Person

        head = faces.head_point(body, min_score)
        if head is None:
            self._unlock_shoulders.clear()
            self._unlock_head_xy = None
            return body
        if (
            self._unlock_head_xy is not None
            and math.hypot(head[0] - self._unlock_head_xy[0], head[1] - self._unlock_head_xy[1]) > 0.15
        ):
            self._unlock_shoulders.clear()
        self._unlock_head_xy = head

        kps = list(body.keypoints)
        changed = False
        for idx in (LEFT_SHOULDER, RIGHT_SHOULDER):
            if idx >= len(kps):
                continue
            x, y, s = kps[idx]
            if s >= min_score:
                self._unlock_shoulders[idx] = (x, y, now)
            elif idx in self._unlock_shoulders:
                cx, cy, seen_at = self._unlock_shoulders[idx]
                if 0.0 <= now - seen_at <= 1.0:
                    kps[idx] = (cx, cy, min_score)
                    changed = True
                else:
                    del self._unlock_shoulders[idx]
        return Person(kps) if changed else body

    def _publish_display_locked(self, snapshot: Snapshot) -> None:
        self._display_snapshot = snapshot
        if self.display is not None:
            try:
                self.display.publish(snapshot)
            except Exception:
                log.exception("OLED status publishing failed; disabling the display")
                self.display = None

    def _publish_display(self, snapshot: Snapshot) -> None:
        with self._display_lock:
            self._publish_display_locked(snapshot)

    def face_status(self, obs: Observation, paused: bool) -> str:
        if self.settings.unlock.mode == "off":
            return "FACE OFF"
        if not self.unlock.active:
            return "FACE UNAVAILABLE"
        if self.unlock.off_until_hand_unlock:
            return "MANUAL UNLOCK NEEDED"
        if paused:
            return "FACE PAUSED"
        if self.unlock.live and self.helper.status is None:
            return "FACE NEED PC HELPER"
        if self.unlock.networks:
            return "FACE NEED OFFLINE"
        with self._state_lock:
            needs_pin = self.unlock.needs_pin
        if needs_pin:
            return "FACE NEED PIN"
        if self.unlock.given_up:
            return "FACE TRY NEXT RETURN"
        if self.unlock.wants_faces(obs, self.helper.status):
            hint, until = self.ui.get_face_hint()
            if hint and obs.time < until:
                return hint
            prefix = "FACE" if self.unlock.live else "TEST"
            count = min(len(self.unlock.streak), self.settings.unlock.match_frames)
            if count:
                return f"{prefix} MATCH {count}/{self.settings.unlock.match_frames}"
            return f"{prefix} CHECKING"
        return "FACE READY" if self.unlock.live else "FACE PRACTICE READY"

    def _mind_snapshot_fields(self, now: float) -> dict[str, object]:
        things: tuple = ()
        if self.objects is not None:
            confirmed = self.object_monitor.confirmed(now)
            if confirmed:
                things = tuple((label, *obj.center) for label, obj in confirmed.items())
        today_minutes: float | None = None
        usual: float | None = None
        if self.habits is not None:
            today = getattr(self.habits, "today", None)
            if today is not None:
                today_minutes = today.desk_seconds / 60.0
                if today.date != self._usual_arrival_date:
                    self._usual_arrival_date = today.date
                    self._usual_arrival_cache = mind.usual_arrival(self.habits)
                usual = self._usual_arrival_cache
        return {
            "things": things,
            "usual_arrival": usual,
            "today_minutes": today_minutes,
        }

    def report_display(
        self,
        frame: Frame,
        obs: Observation,
        paused: bool,
        *,
        _ctx: FrameContext | None = None,
    ) -> None:
        if self.display is None:
            return
        focus_status = self.focus.status(obs.time)
        remaining = None
        if (
            obs.state is State.AWAY
            and self.policy.armed
            and self.policy.absent_since is not None
            and not paused
            and self.helper.pc_locked is not True
            and not self._call_lock_holding(obs, self.helper.pc_locked, paused, self.input_age())
        ):
            away_rem = self.settings.presence.away_seconds - (obs.time - self.policy.absent_since)
            if self.policy.dimmed and self.policy.dimmed_at is not None:
                dim_rem = (self.settings.presence.away_seconds - self.settings.presence.dim_seconds) - (
                    obs.time - self.policy.dimmed_at
                )
                remaining = max(0.0, away_rem, dim_rem)
            else:
                remaining = max(0.0, away_rem)
        ui_fields = self.ui.snapshot_fields(obs.time)
        holding = self.gestures.progress(obs.time)
        game_hold = self.game.holding(obs.time)
        if game_hold is not None and holding is None and game_hold > 0.15:
            holding = ("game", game_hold)
        macro_prog = (
            self.air_macros.progress(obs.time)
            if not paused and self.air_macros is not None and hasattr(self.air_macros, "progress")
            else None
        )
        user_gaze = (
            getattr(self.expression_detector, "last_gaze", None)
            if obs.state is State.SEATED and not paused
            else None
        )
        hand_x: float | None = None
        hand_y: float | None = None
        if not paused and obs.state in (State.SEATED, State.STOOD_UP) and self.hands is not None:
            reader = getattr(self.hands, "reading", None)
            hand_reading = reader() if callable(reader) else None
            if hand_reading is not None:
                raised = [
                    h for h in (getattr(hand_reading, "hands", None) or ())
                    if hasattr(h, "x") and hasattr(h, "y") and h.y < 0.85
                ]
                if raised:
                    top_hand = min(raised, key=lambda h: h.y)
                    hand_x = top_hand.x
                    hand_y = top_hand.y
        with self._state_lock:
            pause_until = self.pause.until
        mind_fields = self._mind_snapshot_fields(obs.time)
        self._publish_display(observed(
            frame, obs, self.tracker, practice=self.settings.practice_mode,
            pc_status=self.helper.status, pause_until=pause_until,
            lock_seconds=remaining,
            action=ui_fields["action"], action_until=ui_fields["action_until"],
            face=self.face_status(obs, paused),
            face_result=ui_fields["face_result"], face_until=ui_fields["face_until"],
            holding=holding[0] if holding else "", hold=holding[1] if holding else 0.0,
            macro_holding=air_macros.hold_caption(macro_prog) if macro_prog is not None else "",
            macro_progress=macro_prog.progress if macro_prog is not None else 0.0,
            hand_x=hand_x,
            hand_y=hand_y,
            wave_hint=self.gestures.wave_started(obs.time),
            webcam_live=bool(self.webcam is not None and self.webcam.is_live),
            on_call=focus_status.on_call,
            focus_label=focus_status.label,
            focus_progress=focus_status.progress,
            looking=self.looking and obs.state is State.SEATED,
            user_gaze=user_gaze,
            posture_fixed_at=self._posture_fixed_at,
            game=self.game.view(obs.time),
            card=ui_fields["card"], card_until=ui_fields["card_until"],
            quiet_hours=self._quiet_hours,
            posture_warning=bool(getattr(self.habits, "posture_warning", False)) if self.habits is not None else False,
            **mind_fields,
        ))

    def report_camera(self, obs: Observation, pc_locked: bool | None) -> None:
        if pc_locked is None:
            self.camera_sent = None
            return
        if obs.state is not self.camera_sent or obs.time - self.camera_sent_at >= CAMERA_EVERY:
            self.helper.send(protocol.CAMERA[obs.state.value])
            self.camera_sent, self.camera_sent_at = obs.state, obs.time

    def run(self, frames: Iterable[Frame]) -> None:
        unlock = self.settings.unlock.mode if self.unlock.active else "off"
        if self.unlock.active and self.settings.unlock.mode == "on" and self.settings.practice_mode:
            unlock = "practice (it types your PIN only once practice_mode is off too)"
        self.events.write("started", practice_mode=self.settings.practice_mode, face_unlock=unlock)
        if self.ble is not None:
            self.ble.start()
        linux_runtime.sd_notify("READY=1")
        try:
            for frame in frames:
                self.handle(frame)
        finally:
            self.unlock.clear_pin()
            if hasattr(self.helper, "stop"):
                self.helper.stop()
            if self.webcam is not None:
                self.webcam.close()
            if self._executor is not None:
                self._executor.shutdown(wait=False, cancel_futures=True)
            if self.hands is not None:
                self.hands.stop()
            if self.ble is not None:
                self.ble.stop()
            if self.expressions is not None:
                self.expressions.stop()
            if self.habits is not None:
                self.habits.save()
            if self.objects is not None:
                self.objects.stop()
            if self.body is not None:
                self.body.close()


def load_faces(settings: Settings, events: EventLog):
    """The face models and your enrolled face, or (None, None) if face unlock is off."""
    if settings.unlock.mode == "off":
        return None, None
    faceprint, load_error = faces.load_faceprint_status(settings.unlock.face_file)
    if faceprint is None:
        if load_error is not None:
            events.write("face_unlock_off", reason=f"{load_error}; run desk-face enroll")
            log.warning("Face unlock is off (%s); run desk-face enroll", load_error)
        else:
            log.info("Face unlock: no face enrolled yet (run desk-face)")
        return None, None
    try:
        engine = faces.FaceEngine(
            settings.unlock.models_dir,
            unlock=settings.unlock,
            preferred_model=faceprint.model_name,
        )
    except faces.FaceModelsMissing as e:
        events.write("face_unlock_off", reason=str(e))
        log.warning("Face unlock is off: %s", e)
        return None, None
    if engine.embedding_dim != faceprint.embedding_dim:
        reason = (
            f"enrolled face uses {faceprint.model_name} ({faceprint.embedding_dim} numbers) "
            f"but active model is {engine.model_name} ({engine.embedding_dim} numbers); run desk-face enroll"
        )
        events.write("face_unlock_off", reason=reason)
        log.warning("Face unlock is off: %s", reason)
        return None, None
    return engine, faceprint


def build(settings: Settings, display=None) -> DeskPresence:
    keyboard = PracticeKeyboard() if settings.practice_mode else UsbKeyboard(settings.keyboard_device)
    events = EventLog(settings.event_log)
    engine, faceprint = load_faces(settings, events)
    holder: dict = {}
    helper = HelperLink(
        settings.helper_device,
        on_pause=lambda: holder["app"].toggle_pause(),
        on_pin=lambda pin: holder["app"].receive_pin(pin),
        on_call_change=lambda active: holder["app"].set_on_call(active),
        on_focus_start=lambda minutes: holder["app"].start_focus(minutes),
        on_focus_stop=lambda: holder["app"].stop_focus(),
        call_timeout=settings.focus.call_timeout_seconds,
    )
    from . import ble_presence, body, expressions, hands, objects, webcam

    habits = None
    if settings.habits.enabled:
        habits = HabitTracker(
            settings.habits, wall=helper.local_time, min_score=settings.presence.min_keypoint_score
        )
    app = DeskPresence(
        settings, keyboard, helper, events, face_engine=engine, faceprint=faceprint, async_faces=True,
        display=display,
        hands=hands.build(settings.gestures, min_pose_score=settings.presence.min_keypoint_score),
        webcam=webcam.build(
            settings.webcam,
            global_practice_mode=settings.practice_mode,
            min_keypoint_score=settings.presence.min_keypoint_score,
        ),
        ble=ble_presence.build(settings.ble),
        habits=habits,
        objects=objects.build(settings.objects),
        expressions=expressions.build(settings.expressions, settings.gestures.hand_python),
    )
    holder["app"] = app
    parts = body.build(
        settings,
        on_tap=lambda: holder["app"].touched(),
        on_hold=lambda: holder["app"].toggle_pause(),
    )
    for part, why in parts.failed.items():
        events.write("body_part_off", part=part, reason=why)
    app.body = parts if parts.any else None
    helper.start()
    if settings.pause_button_pin:
        from gpiozero import Button

        button = Button(settings.pause_button_pin, bounce_time=0.1)
        button.when_pressed = app.toggle_pause
        app._button = button
    return app
