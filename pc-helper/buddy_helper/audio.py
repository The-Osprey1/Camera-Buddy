"""Warm 48 kHz acoustic sound synthesizer and bounded FIFO playback worker."""

from __future__ import annotations

import atexit
import logging
import math
import os
import queue
import struct
import sys
import threading
import time
from array import array

from .hooks import get_hook, set_facade_attr

log = logging.getLogger("desk_helper")

SOUND_RATE = 48000
SOUND_VOLUME = 0.35
SOUND_LEAD_MS = 25
SOUND_TRAIL_MS = 40
SOUND_DEFAULT_STYLE = "marimba"
SOUND_STYLE_ENV = "CAMERA_BUDDY_SOUND_STYLE"
SOUND_QUEUE_MAX = 4

SOUND_STYLES = {
    "marimba": {
        "description": "warm wooden marimba",
        "attack_ms": 8.0,
        "release_ms": 22.0,
        "decay_scale": 0.85,
        "rolloff_hz": 1750.0,
        "volume_mult": 1.0,
        "partials": ((1.0, 1.0, 1.0), (2.0, 0.28, 2.3), (3.98, 0.20, 4.2)),
        "knock_partials": ((1.0, 1.0, 1.0), (1.58, 0.22, 3.0), (2.0, 0.34, 2.4)),
    },
    "chime": {
        "description": "soft warm bell chime",
        "attack_ms": 9.0,
        "release_ms": 30.0,
        "decay_scale": 1.45,
        "rolloff_hz": 2200.0,
        "volume_mult": 1.0,
        "partials": ((1.0, 1.0, 1.0), (2.0, 0.46, 1.8), (2.756, 0.09, 3.4), (3.0, 0.22, 2.6)),
        "knock_partials": ((1.0, 1.0, 1.0), (1.50, 0.18, 2.8), (2.0, 0.32, 2.2)),
    },
    "soft": {
        "description": "gentle muted felt tone",
        "attack_ms": 12.0,
        "release_ms": 34.0,
        "decay_scale": 1.15,
        "rolloff_hz": 900.0,
        "volume_mult": 0.90,
        "partials": ((1.0, 1.0, 1.0), (2.0, 0.06, 3.2)),
        "knock_partials": ((1.0, 1.0, 1.0), (2.0, 0.18, 2.8)),
    },
}

_VOICE_DECAY_MS = {
    "tone": 135.0,
    "ring": 195.0,
    "tap": 72.0,
    "knock": 56.0,
}

SOUNDS = {
    "hello": ("You waved: Buddy waves back", [
        (0, 659.25, 659.25, 140, "tone", 0.95),
        (85, 587.33, 587.33, 140, "tone", 0.92),
        (175, 783.99, 783.99, 240, "ring", 1.02),
    ]),
    "paused": ("Paused (both hands up, or Ctrl+Alt+P)", [
        (0, 440.00, 440.00, 185, "tone", 0.96),
        (140, 293.66, 293.66, 235, "ring", 1.00),
    ]),
    "resumed": ("Watching again", [
        (0, 293.66, 293.66, 165, "tone", 0.94),
        (115, 440.00, 440.00, 240, "ring", 1.00),
    ]),
    "play_pause": ("Gesture: Play/Pause", [
        (0, 587.33, 587.33, 100, "tap", 1.00),
        (85, 440.00, 440.00, 120, "tap", 0.95),
    ]),
    "wink": ("You winked: Buddy winks back", [
        (0, 783.99, 783.99, 95, "tap", 0.95),
        (70, 659.25, 987.77, 165, "ring", 1.00),
    ]),
    "smile_back": ("You smiled: Buddy grins back", [
        (0, 523.25, 659.25, 130, "tone", 0.95),
        (100, 659.25, 783.99, 210, "ring", 1.02),
    ]),
    "game_you_win": ("Rock, paper, scissors: you won the round", [
        (0, 392.00, 392.00, 110, "tap", 0.95),
        (75, 493.88, 493.88, 110, "tap", 0.96),
        (150, 587.33, 587.33, 115, "tap", 0.98),
        (225, 783.99, 783.99, 220, "ring", 1.02),
    ]),
    "game_buddy_wins": ("Rock, paper, scissors: Buddy won the round", [
        (0, 440.00, 659.25, 145, "tone", 0.96),
        (125, 659.25, 783.99, 190, "ring", 1.00),
    ]),
    "game_draw": ("Rock, paper, scissors: a draw", [
        (0, 523.25, 523.25, 115, "tap", 0.96),
        (110, 523.25, 523.25, 145, "tap", 0.96),
    ]),
    "would_lock": ("Practice: would have locked", [
        (0, 392.00, 392.00, 150, "tone", 0.94),
        (95, 329.63, 329.63, 195, "ring", 1.00),
    ]),
    "locking": ("Locking: you walked away", [
        (0, 392.00, 392.00, 155, "tone", 0.94),
        (100, 329.63, 329.63, 160, "tone", 0.96),
        (205, 261.63, 261.63, 245, "ring", 1.02),
    ]),
    "would_unlock": ("Practice: would have unlocked (it knew you)", [
        (0, 523.25, 523.25, 150, "tone", 0.95),
        (95, 659.25, 659.25, 210, "ring", 1.00),
    ]),
    "unlocking": ("Unlocking: it knew you", [
        (0, 523.25, 523.25, 165, "tone", 0.92),
        (85, 659.25, 659.25, 180, "tone", 0.96),
        (175, 783.99, 783.99, 255, "ring", 1.02),
    ]),
    "someone_behind": ("Someone is standing behind you", [
        (0, 783.99, 783.99, 105, "tone", 0.95),
        (55, 880.00, 880.00, 125, "tone", 1.00),
        (210, 783.99, 783.99, 105, "tone", 0.95),
        (265, 880.00, 880.00, 155, "tone", 1.00),
    ]),
    "unlock_failed": ("Face unlock failed: unlock by hand once", [
        (0, 349.23, 349.23, 200, "tone", 0.96),
        (155, 293.66, 293.66, 270, "ring", 1.00),
    ]),
    "lock_failed": ("The PC won't lock, and you've walked away", [
        (0, 880.00, 880.00, 110, "tone", 1.00),
        (120, 587.33, 587.33, 110, "tone", 1.00),
        (240, 880.00, 880.00, 110, "tone", 1.00),
        (360, 587.33, 587.33, 150, "tone", 1.00),
    ]),
    "face_refused": ("Face unlock saw a photo or screen, not you", [
        (0, 246.94, 233.08, 120, "knock", 1.00),
        (135, 207.65, 196.00, 140, "knock", 1.04),
    ]),
    "break_due": ("Time for a break: you've been at your desk a long while", [
        (0, 349.23, 349.23, 180, "ring", 0.94),
        (125, 523.25, 523.25, 190, "ring", 0.96),
        (245, 440.00, 440.00, 235, "ring", 1.00),
    ]),
    "sit_up": ("Sit up tall: slouching or leaning for a while", [
        (0, 392.00, 392.00, 145, "tone", 0.92),
        (105, 523.25, 523.25, 215, "ring", 1.02),
    ]),
}


def make_sound(notes, style: str = SOUND_DEFAULT_STYLE) -> bytes:
    """Synthesize a 48 kHz 16-bit mono WAV in memory with smooth envelopes and even loudness."""
    if style not in SOUND_STYLES:
        raise ValueError(f"unknown sound style {style!r}; choose from: {', '.join(SOUND_STYLES)}")
    preset = SOUND_STYLES[style]
    rate = SOUND_RATE
    lead_n = round(rate * SOUND_LEAD_MS / 1000.0)
    trail_n = round(rate * SOUND_TRAIL_MS / 1000.0)

    active_n = 0
    parsed = []
    for onset_ms, start_hz, end_hz, dur_ms, voice, gain in notes:
        if voice not in _VOICE_DECAY_MS:
            raise ValueError(f"unknown note voice {voice!r}")
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
                   for v in (onset_ms, start_hz, end_hz, dur_ms, gain)):
            raise ValueError("note parameters must be finite numbers")
        if start_hz <= 0 or end_hz <= 0:
            raise ValueError("note frequencies must be positive")
        if onset_ms < 0 or dur_ms < 0 or gain < 0:
            raise ValueError("note onset, duration, and gain must be non-negative")
        start_idx = round(rate * onset_ms / 1000.0)
        n = round(rate * dur_ms / 1000.0)
        if n <= 1:
            continue
        active_n = max(active_n, start_idx + n)
        parsed.append((start_idx, float(start_hz), float(end_hz), n, voice, float(gain)))

    buf = [0.0] * active_n
    two_pi_over_rate = 2.0 * math.pi / rate
    rolloff_hz = preset["rolloff_hz"]
    attack_base = preset["attack_ms"]
    release_base = preset["release_ms"]
    decay_scale = preset["decay_scale"]
    sin = math.sin
    cos = math.cos

    for start_idx, start_hz, end_hz, n, voice, gain in parsed:
        is_knock = voice == "knock"
        raw_partials = preset["knock_partials"] if is_knock else preset["partials"]
        base_decay_ms = _VOICE_DECAY_MS[voice] * (1.0 if is_knock else decay_scale)
        if is_knock:
            attack_ms = 10.2
        elif voice == "tap":
            attack_ms = 8.0
        else:
            attack_ms = attack_base + (1.5 if voice == "ring" else 0.0)
        release_ms = min(release_base, n * 1000.0 / rate * 0.45)

        attack_n = max(1, min(n - 1, round(rate * attack_ms / 1000.0)))
        release_n = max(1, min(n - 1, round(rate * release_ms / 1000.0)))
        pi_over_att = math.pi / attack_n
        pi_over_rel = math.pi / release_n

        mid_hz = math.sqrt(start_hz * end_hz)
        partials = []
        for mult, amp, dmult in raw_partials:
            pf = mid_hz * mult
            if pf >= rate * 0.45:
                continue
            if mult > 1.0:
                amp *= 1.0 / (1.0 + (pf / rolloff_hz) ** 2)
            tau_s = (base_decay_ms / dmult) / 1000.0
            decay_step = math.exp(-1.0 / (rate * tau_s))
            partials.append([mult, decay_step, amp])

        phase = 0.0
        same_freq = abs(end_hz - start_hz) < 1e-6
        const_dp = two_pi_over_rate * start_hz
        ratio = end_hz / start_hz
        inv_denom = 1.0 / (n - 1)
        last = n - 1

        for i in range(n):
            if same_freq:
                phase += const_dp
            else:
                t = i * inv_denom
                u = (1.0 - math.exp(-5.0 * t)) if is_knock else t
                phase += two_pi_over_rate * (start_hz * (ratio ** u))

            win = 1.0
            if i < attack_n:
                win *= 0.5 * (1.0 - cos(pi_over_att * i))
            rem = last - i
            if rem < release_n:
                win *= 0.5 * (1.0 - cos(pi_over_rel * rem))

            val = 0.0
            for p in partials:
                val += p[2] * sin(p[0] * phase)
                p[2] *= p[1]

            buf[start_idx + i] += gain * win * val

    total_n = lead_n + active_n + trail_n
    peak = max((abs(x) for x in buf), default=0.0)
    energy = sum(x * x for x in buf)
    rms = math.sqrt(energy / total_n) if total_n and energy > 0.0 else 0.0
    if rms > 0.0 and peak > 0.0:
        target_rms = SOUND_VOLUME * 0.30 * preset["volume_mult"]
        peak_limit = min(0.85, SOUND_VOLUME * 2.2)
        norm = min(target_rms / rms, peak_limit / peak)
    else:
        norm = 0.0

    scale = 32767.0 * norm
    samples = array("h", [0] * total_n)
    for idx, x in enumerate(buf):
        v = round(x * scale)
        if v > 32767:
            v = 32767
        elif v < -32767:
            v = -32767
        samples[lead_n + idx] = v

    if sys.byteorder == "big":
        samples.byteswap()
    data = samples.tobytes()
    return (
        b"RIFF" + struct.pack("<I", 36 + len(data)) + b"WAVEfmt "
        + struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16)
        + b"data" + struct.pack("<I", len(data)) + data
    )


_sound_cache: dict[tuple[str, str], bytes] = {}
_sound_style: str | None = None
_warned_sound_style_env: str | None = None


def resolve_sound_style(style: str | None = None) -> str:
    """Resolve explicit style, active CLI style, CAMERA_BUDDY_SOUND_STYLE env var, or default."""
    global _warned_sound_style_env
    if style is not None:
        normalized = style.strip().lower()
        if normalized not in SOUND_STYLES:
            raise ValueError(f"unknown sound style {style!r}; choose from: {', '.join(SOUND_STYLES)}")
        return normalized
    active = get_hook("_sound_style", _sound_style)
    if active is not None:
        return active
    env_style = os.environ.get(SOUND_STYLE_ENV, "").strip().lower()
    if env_style:
        if env_style in SOUND_STYLES:
            return env_style
        warned = get_hook("_warned_sound_style_env", _warned_sound_style_env)
        if warned != env_style:
            _warned_sound_style_env = env_style
            set_facade_attr("_warned_sound_style_env", env_style)
            log.warning(
                "Ignoring unknown %s=%r; using %r (choose from: %s)",
                SOUND_STYLE_ENV, env_style, SOUND_DEFAULT_STYLE, ", ".join(SOUND_STYLES),
            )
    return SOUND_DEFAULT_STYLE


def set_sound_style(style: str | None) -> str:
    """Set the active sound style (or pass None to reset to env/default)."""
    global _sound_style
    _sound_style = None if style is None else resolve_sound_style(style)
    set_facade_attr("_sound_style", _sound_style)
    return resolve_sound_style()


def sound(name: str, style: str | None = None) -> bytes:
    resolved = resolve_sound_style(style)
    key = (name, resolved)
    if key not in _sound_cache:
        _sound_cache[key] = make_sound(SOUNDS[name][1], style=resolved)
    return _sound_cache[key]


_SOUND_STOP = object()


def _play_wav_default(wav: bytes) -> None:
    if sys.platform != "win32":
        return
    import winsound

    try:
        winsound.PlaySound(wav, winsound.SND_MEMORY | winsound.SND_NODEFAULT)
    except RuntimeError:
        pass


class SoundPlayer:
    """Single daemon worker with a bounded FIFO queue preserving cue order."""

    def __init__(self, backend=_play_wav_default, maxsize: int = SOUND_QUEUE_MAX):
        if isinstance(maxsize, bool) or not isinstance(maxsize, int) or maxsize < 1:
            raise ValueError("maxsize must be at least 1")
        self._backend = backend
        self._queue: queue.Queue = queue.Queue(maxsize=maxsize)
        self._lock = threading.Lock()
        self._worker: threading.Thread | None = None
        self._closed = False
        self.dropped = 0

    def _ensure_worker(self) -> None:
        if self._worker is None or not self._worker.is_alive():
            self._worker = threading.Thread(target=self._run, name="sound-player", daemon=True)
            self._worker.start()

    def _run(self) -> None:
        while True:
            item = self._queue.get()
            try:
                if item is _SOUND_STOP:
                    return
                wav, done = item
                try:
                    self._backend(wav)
                except Exception:
                    log.debug("Sound playback failed", exc_info=True)
                finally:
                    if done is not None:
                        done.set()
            finally:
                self._queue.task_done()

    def enqueue(self, wav: bytes, wait: bool = False) -> bool:
        done = threading.Event() if wait else None
        item = (wav, done)
        with self._lock:
            if self._closed:
                return False
            self._ensure_worker()
            while True:
                try:
                    self._queue.put_nowait(item)
                    break
                except queue.Full:
                    try:
                        stale = self._queue.get_nowait()
                        self._queue.task_done()
                    except queue.Empty:
                        continue
                    if stale is not _SOUND_STOP:
                        self.dropped += 1
                        if stale[1] is not None:
                            stale[1].set()
        if done is not None:
            done.wait()
        return True

    def close(self, timeout: float = 2.0) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            worker = self._worker
            if worker is None or not worker.is_alive():
                return
            while True:
                try:
                    stale = self._queue.get_nowait()
                    self._queue.task_done()
                    if stale is not _SOUND_STOP and stale[1] is not None:
                        stale[1].set()
                except queue.Empty:
                    break
            try:
                self._queue.put_nowait(_SOUND_STOP)
            except queue.Full:
                pass
        worker.join(timeout)


_sound_player = SoundPlayer()


def close_sound_player(timeout: float = 0.5) -> None:
    _sound_player.close(timeout=timeout)


atexit.register(close_sound_player)


def play(name: str, wait: bool = False, style: str | None = None) -> None:
    wav = sound(name, style=style)
    _sound_player.enqueue(wav, wait=wait)


def play_all_sounds(pause: float = 0.7, name: str | None = None, style: str | None = None) -> None:
    resolved = resolve_sound_style(style)
    if name is not None and name != "all":
        if name not in SOUNDS:
            raise KeyError(name)
        targets = [name]
    else:
        targets = list(SOUNDS)
    print(f"Sound style: {resolved} ({SOUND_STYLES[resolved]['description']})")
    play_fn = get_hook("play", play)
    for idx, cue in enumerate(targets):
        meaning = SOUNDS[cue][0]
        print(f"{cue:15} {meaning}")
        if style is None:
            play_fn(cue, wait=True)
        else:
            play_fn(cue, wait=True, style=resolved)
        if idx + 1 < len(targets):
            get_hook("time", time).sleep(pause)
