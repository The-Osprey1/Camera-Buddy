"""Windows OS integrations (lock state, idle time, ConsentStore calls, hotkeys, Startup)."""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from .protocol import PI_PRODUCT_ID, PI_VENDOR_ID

log = logging.getLogger("desk_helper")

CALL_ON_DEBOUNCE = 2.0
CALL_OFF_DEBOUNCE = 3.0
CALL_REFRESH_EVERY = 10.0

CONSENT_STORE_PATHS = (
    r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\webcam",
    r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone",
)

SHORTCUT_NAME = "Desk presence helper.lnk"
SIGNAL_NAME = os.environ.get("DESK_HELPER_SIGNAL", "Local\\DeskPresenceHelper")


def _key_is_active(reg, key) -> bool:
    try:
        start, _ = reg.QueryValueEx(key, "LastUsedTimeStart")
        stop, _ = reg.QueryValueEx(key, "LastUsedTimeStop")
    except OSError:
        return False
    return (
        isinstance(start, int) and not isinstance(start, bool) and start > 0
        and isinstance(stop, int) and not isinstance(stop, bool) and stop == 0
    )


def _subkey_names(reg, key) -> list[str]:
    names: list[str] = []
    index = 0
    while True:
        try:
            names.append(reg.EnumKey(key, index))
        except OSError:
            break
        index += 1
    return names


def _consent_store_in_use(reg, paths: tuple[str, ...] = CONSENT_STORE_PATHS) -> bool:
    """Read-only Windows ConsentStore check (never reads app audio/video or logs names)."""
    access = getattr(reg, "KEY_READ", 0x20019)
    root = reg.HKEY_CURRENT_USER
    for store_path in paths:
        try:
            with reg.OpenKey(root, store_path, 0, access) as store:
                for name in _subkey_names(reg, store):
                    try:
                        with reg.OpenKey(store, name, 0, access) as sub:
                            if name.lower() == "nonpackaged":
                                for app_name in _subkey_names(reg, sub):
                                    try:
                                        with reg.OpenKey(sub, app_name, 0, access) as app_key:
                                            if _key_is_active(reg, app_key):
                                                return True
                                    except OSError:
                                        continue
                            elif _key_is_active(reg, sub):
                                return True
                    except OSError:
                        continue
        except OSError:
            continue
    return False


class CallMonitor:
    """Debounces raw webcam/mic-in-use readings so brief glitches don't flap CALL ON/OFF."""

    def __init__(self, on_debounce: float = CALL_ON_DEBOUNCE, off_debounce: float = CALL_OFF_DEBOUNCE):
        self.on_debounce = on_debounce
        self.off_debounce = off_debounce
        self.active = False
        self._pending: bool | None = None
        self._pending_since = 0.0

    def reset_pending(self) -> None:
        self._pending = None

    def update(self, raw_active: bool, now: float) -> bool:
        if raw_active == self.active:
            self._pending = None
            return False
        if self._pending != raw_active or now < self._pending_since:
            self._pending = raw_active
            self._pending_since = now
            return False
        needed = self.on_debounce if raw_active else self.off_debounce
        if now - self._pending_since >= needed:
            self.active = raw_active
            self._pending = None
            return True
        return False


def find_pi_port() -> str | None:
    from serial.tools import list_ports

    for port in list_ports.comports():
        if port.vid == PI_VENDOR_ID and port.pid == PI_PRODUCT_ID:
            return port.device
    return None


def windowless_python() -> Path:
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    return pythonw if pythonw.exists() else Path(sys.executable)


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32.OpenInputDesktop.restype = wintypes.HANDLE
    user32.OpenInputDesktop.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    user32.SwitchDesktop.argtypes = [wintypes.HANDLE]
    user32.CloseDesktop.argtypes = [wintypes.HANDLE]
    DESKTOP_SWITCHDESKTOP = 0x0100

    class LASTINPUTINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]

    user32.GetLastInputInfo.argtypes = [ctypes.POINTER(LASTINPUTINFO)]
    kernel32.GetTickCount.restype = wintypes.DWORD
    kernel32.CreateEventW.restype = wintypes.HANDLE
    kernel32.CreateEventW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.OpenEventW.restype = wintypes.HANDLE
    kernel32.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.SetEvent.argtypes = [wintypes.HANDLE]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    ERROR_ALREADY_EXISTS = 183
    EVENT_MODIFY_STATE = 0x0002
    SYNCHRONIZE = 0x00100000
    WAIT_OBJECT_0 = 0

    def pc_is_locked() -> bool:
        desktop = user32.OpenInputDesktop(0, False, DESKTOP_SWITCHDESKTOP)
        if not desktop:
            return True
        try:
            return not user32.SwitchDesktop(desktop)
        finally:
            user32.CloseDesktop(desktop)

    wtsapi32 = ctypes.WinDLL("wtsapi32", use_last_error=True)

    class WTSINFOEX_LEVEL1_W(ctypes.Structure):
        _fields_ = [
            ("SessionId", wintypes.ULONG),
            ("SessionState", ctypes.c_int),
            ("SessionFlags", wintypes.LONG),
            ("WinStationName", wintypes.WCHAR * 33),
            ("UserName", wintypes.WCHAR * 21),
            ("DomainName", wintypes.WCHAR * 18),
            ("LogonTime", wintypes.LARGE_INTEGER),
            ("ConnectTime", wintypes.LARGE_INTEGER),
            ("DisconnectTime", wintypes.LARGE_INTEGER),
            ("LastInputTime", wintypes.LARGE_INTEGER),
            ("CurrentTime", wintypes.LARGE_INTEGER),
            ("IncomingBytes", wintypes.DWORD),
            ("OutgoingBytes", wintypes.DWORD),
            ("IncomingFrames", wintypes.DWORD),
            ("OutgoingFrames", wintypes.DWORD),
            ("IncomingCompressedBytes", wintypes.DWORD),
            ("OutgoingCompressedBytes", wintypes.DWORD),
        ]

    class WTSINFOEXW(ctypes.Structure):
        _fields_ = [("Level", wintypes.DWORD), ("Data", WTSINFOEX_LEVEL1_W)]

    wtsapi32.WTSQuerySessionInformationW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, ctypes.c_int,
        ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.DWORD),
    ]
    wtsapi32.WTSFreeMemory.argtypes = [ctypes.c_void_p]
    WTS_CURRENT_SESSION = 0xFFFFFFFF
    WTS_SESSION_INFO_EX = 25
    WTS_SESSIONSTATE_LOCK = 0

    def lock_screen_showing() -> bool:
        buffer, size = ctypes.c_void_p(), wintypes.DWORD()
        if not wtsapi32.WTSQuerySessionInformationW(
            None, WTS_CURRENT_SESSION, WTS_SESSION_INFO_EX, ctypes.byref(buffer), ctypes.byref(size)
        ):
            return False
        try:
            if size.value < ctypes.sizeof(WTSINFOEXW):
                return False
            info = ctypes.cast(buffer, ctypes.POINTER(WTSINFOEXW)).contents
            return info.Level == 1 and info.Data.SessionFlags == WTS_SESSIONSTATE_LOCK
        finally:
            wtsapi32.WTSFreeMemory(buffer)

    def seconds_since_input() -> float | None:
        info = LASTINPUTINFO(ctypes.sizeof(LASTINPUTINFO), 0)
        if not user32.GetLastInputInfo(ctypes.byref(info)):
            return None
        return ((kernel32.GetTickCount() - info.dwTime) & 0xFFFFFFFF) / 1000

    class FILETIME(ctypes.Structure):
        _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", wintypes.DWORD),
            ("dwMemoryLoad", wintypes.DWORD),
            ("ullTotalPhys", ctypes.c_uint64),
            ("ullAvailPhys", ctypes.c_uint64),
            ("ullTotalPageFile", ctypes.c_uint64),
            ("ullAvailPageFile", ctypes.c_uint64),
            ("ullTotalVirtual", ctypes.c_uint64),
            ("ullAvailVirtual", ctypes.c_uint64),
            ("ullAvailExtendedVirtual", ctypes.c_uint64),
        ]

    kernel32.GetSystemTimes.restype = wintypes.BOOL
    kernel32.GetSystemTimes.argtypes = [
        ctypes.POINTER(FILETIME),
        ctypes.POINTER(FILETIME),
        ctypes.POINTER(FILETIME),
    ]
    kernel32.GlobalMemoryStatusEx.restype = wintypes.BOOL
    kernel32.GlobalMemoryStatusEx.argtypes = [ctypes.POINTER(MEMORYSTATUSEX)]

    def _filetime_to_int(ft: FILETIME) -> int:
        return (int(ft.dwHighDateTime) << 32) | int(ft.dwLowDateTime)

    def _read_system_times() -> tuple[int, int, int] | None:
        try:
            idle, kernel, user = FILETIME(), FILETIME(), FILETIME()
            if not kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
                return None
            return (_filetime_to_int(idle), _filetime_to_int(kernel), _filetime_to_int(user))
        except (OSError, AttributeError):
            return None

    def _read_memory_load() -> int | None:
        try:
            status = MEMORYSTATUSEX()
            status.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            if not kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return None
            return max(0, min(100, int(status.dwMemoryLoad)))
        except (OSError, AttributeError):
            return None

    class StopSignal:
        def __init__(self):
            ctypes.set_last_error(0)
            self.handle = kernel32.CreateEventW(None, False, False, SIGNAL_NAME)
            self.other_copy_running = bool(self.handle) and ctypes.get_last_error() == ERROR_ALREADY_EXISTS
            self.stopped = False

        def wait(self, seconds: float) -> bool:
            if not self.stopped:
                if self.handle:
                    waited = kernel32.WaitForSingleObject(self.handle, int(seconds * 1000))
                    self.stopped = waited == WAIT_OBJECT_0
                else:
                    time.sleep(seconds)
            return self.stopped

        def is_set(self) -> bool:
            return self.wait(0)

    def stop_running_helper(timeout: float = 10.0) -> bool | None:
        handle = kernel32.OpenEventW(EVENT_MODIFY_STATE, False, SIGNAL_NAME)
        if not handle:
            return None
        kernel32.SetEvent(handle)
        kernel32.CloseHandle(handle)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            time.sleep(0.2)
            handle = kernel32.OpenEventW(SYNCHRONIZE, False, SIGNAL_NAME)
            if not handle:
                return True
            kernel32.CloseHandle(handle)
        return False

    user32.LockWorkStation.restype = wintypes.BOOL
    user32.LockWorkStation.argtypes = []

    def lock_workstation() -> bool:
        """Asks Windows to lock. True means it agreed to, not that it's locked yet."""
        return bool(user32.LockWorkStation())

    def press_play_pause() -> None:
        VK_MEDIA_PLAY_PAUSE, KEYEVENTF_KEYUP = 0xB3, 0x0002
        user32.keybd_event(VK_MEDIA_PLAY_PAUSE, 0, 0, 0)
        user32.keybd_event(VK_MEDIA_PLAY_PAUSE, 0, KEYEVENTF_KEYUP, 0)

    def watch_hotkey(on_press) -> None:
        MOD_ALT, MOD_CONTROL, MOD_NOREPEAT = 0x0001, 0x0002, 0x4000
        WM_HOTKEY = 0x0312

        def loop():
            if not user32.RegisterHotKey(None, 1, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, ord("P")):
                log.warning("Ctrl+Alt+P is already used by another program; pause hotkey is off")
                return
            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY:
                    on_press()

        threading.Thread(target=loop, name="hotkey", daemon=True).start()

    def watch_focus_hotkeys(on_start, on_stop) -> None:
        MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_NOREPEAT = 0x0001, 0x0002, 0x0004, 0x4000
        WM_HOTKEY = 0x0312

        def loop():
            start_ok = bool(user32.RegisterHotKey(None, 2, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, ord("F")))
            if not start_ok:
                log.warning("Ctrl+Alt+F is already used by another program; focus start hotkey is off")
            stop_ok = bool(user32.RegisterHotKey(None, 3, MOD_CONTROL | MOD_ALT | MOD_SHIFT | MOD_NOREPEAT, ord("F")))
            if not stop_ok:
                log.warning("Ctrl+Alt+Shift+F is already used by another program; focus stop hotkey is off")
            if not (start_ok or stop_ok):
                return
            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY:
                    if msg.wParam == 2:
                        on_start()
                    elif msg.wParam == 3:
                        on_stop()

        threading.Thread(target=loop, name="focus-hotkey", daemon=True).start()

    def call_in_progress() -> bool:
        import winreg

        return _consent_store_in_use(winreg)

    def helper_is_running() -> bool:
        handle = kernel32.OpenEventW(SYNCHRONIZE, False, SIGNAL_NAME)
        if not handle:
            return False
        kernel32.CloseHandle(handle)
        return True

    def startup_folder() -> Path:
        import winreg

        key = r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
                return Path(os.path.expandvars(winreg.QueryValueEx(k, "Startup")[0]))
        except OSError:
            return Path(os.environ["APPDATA"], "Microsoft", "Windows", "Start Menu", "Programs", "Startup")

    def make_shortcut(link: Path, target: Path, arguments: str, folder: Path) -> None:
        command = (
            "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:DP_LINK); "
            "$s.TargetPath = $env:DP_TARGET; $s.Arguments = $env:DP_ARGUMENTS; "
            "$s.WorkingDirectory = $env:DP_FOLDER; $s.Description = 'Desk presence helper'; $s.Save()"
        )
        env = dict(os.environ, DP_LINK=str(link), DP_TARGET=str(target), DP_ARGUMENTS=arguments, DP_FOLDER=str(folder))
        link.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
            env=env, check=True, capture_output=True, timeout=60,
        )
        if not link.exists():
            raise OSError("Windows didn't make the shortcut")

    def start_in_background(program: Path, script: Path) -> None:
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        options = dict(
            cwd=script.parent, close_fds=True,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        try:
            subprocess.Popen(
                [str(program), str(script)],
                creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, **options,
            )
        except OSError:
            subprocess.Popen([str(program), str(script)], creationflags=flags, **options)

else:
    user32 = None  # type: ignore[assignment]
    kernel32 = None  # type: ignore[assignment]

    def pc_is_locked() -> bool:
        return False

    def lock_screen_showing() -> bool:
        return False

    def seconds_since_input() -> float | None:
        return None

    def _read_system_times() -> tuple[int, int, int] | None:
        return None

    def _read_memory_load() -> int | None:
        return None

    class StopSignal:  # type: ignore[no-redef]
        other_copy_running = False

        def __init__(self):
            self.event = threading.Event()

        def wait(self, seconds: float) -> bool:
            return self.event.wait(seconds)

        def is_set(self) -> bool:
            return self.event.is_set()

    def stop_running_helper(timeout: float = 10.0) -> bool | None:
        return None

    def lock_workstation() -> bool:
        return False

    def press_play_pause() -> None:
        pass

    def watch_hotkey(on_press) -> None:
        pass

    def watch_focus_hotkeys(on_start, on_stop) -> None:
        pass

    def call_in_progress() -> bool:
        return False

    def helper_is_running() -> bool:
        return False

    def startup_folder() -> Path:
        return Path.home()

    def make_shortcut(link: Path, target: Path, arguments: str, folder: Path) -> None:
        raise OSError("Only supported on Windows")

    def start_in_background(program: Path, script: Path) -> None:
        raise OSError("Only supported on Windows")


class PcVitalsSampler:
    """Pure-stdlib Windows CPU% (GetSystemTimes delta) and RAM% (GlobalMemoryStatusEx) sampler."""

    def __init__(self, times_reader=None, memory_reader=None):
        self._times_reader = times_reader
        self._memory_reader = memory_reader
        self._prev_times: tuple[int, int, int] | None = None

    def sample(self) -> tuple[int, int, int | None, int | None] | None:
        times_fn = self._times_reader if self._times_reader is not None else _read_system_times
        mem_fn = self._memory_reader if self._memory_reader is not None else _read_memory_load
        try:
            times = times_fn()
        except Exception:
            return None
        if not isinstance(times, tuple) or len(times) != 3:
            return None
        idle, kernel, user = times
        if any(isinstance(v, bool) or not isinstance(v, int) for v in (idle, kernel, user)):
            return None
        if self._prev_times is None:
            self._prev_times = (idle, kernel, user)
            return None
        prev_idle, prev_kernel, prev_user = self._prev_times
        self._prev_times = (idle, kernel, user)
        d_idle = idle - prev_idle
        d_kernel = kernel - prev_kernel
        d_user = user - prev_user
        total = d_kernel + d_user
        if total <= 0 or d_idle < 0 or d_kernel < 0 or d_user < 0:
            return None
        busy = total - d_idle
        if busy < 0:
            return None
        cpu = max(0, min(100, int(round((busy * 100.0) / total))))
        try:
            ram = mem_fn()
        except Exception:
            return None
        if ram is None or isinstance(ram, bool) or not isinstance(ram, int):
            return None
        ram_clamped = max(0, min(100, ram))
        return (cpu, ram_clamped, None, None)
