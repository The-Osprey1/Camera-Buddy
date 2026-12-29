"""Drop-in facade for Camera Buddy's modular Windows PC helper (`buddy_helper`).

Double-click `start-helper.cmd` once to add it to Startup apps and run it quietly.
Run `py desk_helper.py --scorecard`, `--habits`, `--sounds`, `--focus 25`, or
`--uninstall` from a terminal.
"""

from __future__ import annotations

import logging
import sys
import time

from buddy_helper.audio import (
    SOUND_DEFAULT_STYLE,
    SOUND_LEAD_MS,
    SOUND_QUEUE_MAX,
    SOUND_RATE,
    SOUND_STYLE_ENV,
    SOUND_STYLES,
    SOUND_TRAIL_MS,
    SOUND_VOLUME,
    SOUNDS,
    SoundPlayer,
    _sound_cache,
    _sound_style,
    _warned_sound_style_env,
    close_sound_player,
    make_sound,
    play,
    play_all_sounds,
    resolve_sound_style,
    set_sound_style,
    sound,
)
from buddy_helper.cli import (
    FOCUS_CMD_NAME,
    HABITS_NAME,
    HISTORY_NAME,
    LOG_NAME,
    build_parser,
    follow,
    install,
    log_file,
    main,
    send_focus_cli,
    uninstall,
)
from buddy_helper.helper import (
    ASLEEP_GAP,
    DIM_MAX,
    LONG_IDLE,
    OWN_KEYS_GAP,
    PIN_SNOOZE,
    STATUS_EVERY,
    SUMMARY_AT,
    SUMMARY_MIN_MINUTES,
    TIME_EVERY,
    WRITE_TIMEOUT,
    WRONG_AFTER,
    WRONG_BACK,
    WRONG_BEFORE,
    WRONG_UNLOCK,
    Helper,
)
from buddy_helper.protocol import (
    CAMERA,
    CRITICAL_SOUNDS,
    DAY_PATTERN,
    FOCUS_MAX_MINUTES,
    FOCUS_MIN_MINUTES,
    FOCUS_MINUTES_PATTERN,
    FROM_PI,
    MAX_LINE,
    NOTES,
    PI_PRODUCT_ID,
    PI_VENDOR_ID,
    PIN_PATTERN,
    TO_PI,
    format_focus_start,
    parse_from_pi,
    valid_pin,
    validate_focus_command,
)
from buddy_helper.records import (
    CAMERA_QUIET,
    GOAL,
    MISSED_NOBODY,
    READY_LOCKS,
    SUMMARY_SHOWN_KEY,
    CameraLog,
    _is_finite_number,
    _read_habits_raw,
    _write_habits,
    aside,
    habits_report,
    hours_minutes,
    last_used,
    percent,
    read_habits,
    read_history,
    read_summary_shown,
    scorecard,
    span,
    summary_note,
)
from buddy_helper.ui import (
    NOTE_SECONDS,
    PIN_PROMPT,
    ScreenDimmer,
    _UiHost,
    _ui_host,
    ask_for_pin,
    show_note,
)
from buddy_helper.win32 import (
    CALL_OFF_DEBOUNCE,
    CALL_ON_DEBOUNCE,
    CALL_REFRESH_EVERY,
    CONSENT_STORE_PATHS,
    SHORTCUT_NAME,
    SIGNAL_NAME,
    CallMonitor,
    StopSignal,
    _consent_store_in_use,
    _key_is_active,
    _subkey_names,
    call_in_progress,
    find_pi_port,
    helper_is_running,
    kernel32,
    lock_screen_showing,
    lock_workstation,
    pc_is_locked,
    press_play_pause,
    seconds_since_input,
    watch_focus_hotkeys,
    watch_hotkey,
    windowless_python,
)

log = logging.getLogger("desk_helper")

if __name__ == "__main__":
    sys.exit(main())
