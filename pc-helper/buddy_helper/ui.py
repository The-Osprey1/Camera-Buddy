"""Single-thread Tkinter UI host for screen dimming, notes, and the PIN box."""

from __future__ import annotations

import logging
import queue
import sys
import threading

from .protocol import valid_pin
from .win32 import user32

log = logging.getLogger("desk_helper")

NOTE_SECONDS = 20.0
PIN_PROMPT = (
    "Face unlock: so the Pi can unlock this PC when it recognizes you, type your Windows PIN "
    "(the one you type at the lock screen).\n\n"
    "The Pi keeps it in its memory only, never on its card, and forgets it when it's unplugged "
    "or restarts. This PC doesn't keep it either."
)


class _UiHost:
    """One lazy daemon thread owning a single hidden Tk root for dimmer, notes, and PIN box."""

    POLL_MS = 50

    def __init__(self, tk_module=None, user32_api=None):
        self._tk_override = tk_module
        self._user32_override = user32_api
        self._tk = None
        self._root = None
        self._queue: queue.Queue = queue.Queue()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self.broken = False
        self._quitting = False
        self._dimmer_win = None
        self._dimmer_hwnd = None
        self._dimmer_shown = False
        self._dimmer_broken = False
        self._note_win = None
        self._note_after = None

    def _get_user32(self):
        if self._user32_override is not None:
            return self._user32_override
        return user32 if sys.platform == "win32" else None

    def post(self, action: str, payload=None) -> bool:
        with self._lock:
            if self.broken:
                return False
            if self._thread is None:
                self._quitting = False
                self._thread = threading.Thread(target=self._run, name="ui-host", daemon=True)
                self._thread.start()
            self._queue.put((action, payload))
            return True

    def set_dimmer(self, want: bool, alpha: float = 0.6, on_error=None) -> bool:
        return self.post("dimmer", (bool(want), alpha, on_error))

    def show_note(self, title: str, text: str, seconds: float = NOTE_SECONDS) -> bool:
        return self.post("note", (title, text, seconds))

    def ask_pin(self) -> str | None:
        done = threading.Event()
        result: dict[str, str | None] = {"pin": None}
        if not self.post("pin", (done, result)):
            return None
        done.wait()
        return result["pin"]

    def _abort_command(self, action: str, payload) -> None:
        if action == "pin" and payload is not None:
            done, _result = payload
            done.set()
        elif action == "dimmer" and payload is not None and len(payload) >= 3 and payload[2] is not None:
            payload[2]()

    def _drain_pending(self, mark_broken: bool) -> None:
        with self._lock:
            if mark_broken:
                self.broken = True
            self._thread = None
            pending = []
            while True:
                try:
                    pending.append(self._queue.get_nowait())
                except queue.Empty:
                    break
        for action, payload in pending:
            self._abort_command(action, payload)

    def _drain_queue(self) -> None:
        while True:
            try:
                action, payload = self._queue.get_nowait()
            except queue.Empty:
                return
            self._dispatch(action, payload)

    def _dispatch(self, action: str, payload) -> None:
        if action == "dimmer":
            want, alpha, on_error = payload
            self._handle_dimmer(want, alpha, on_error)
        elif action == "note":
            title, text, seconds = payload
            self._handle_note(title, text, seconds)
        elif action == "pin":
            done, result = payload
            self._handle_pin(done, result)
        elif action == "quit":
            self._quitting = True
            if self._root is not None:
                self._root.quit()

    def _handle_dimmer(self, want: bool, alpha: float, on_error=None) -> None:
        if self._dimmer_broken:
            if on_error is not None:
                on_error()
            return
        u32 = self._get_user32()
        try:
            if not want:
                if self._dimmer_win is not None and self._dimmer_shown:
                    if u32 is not None and self._dimmer_hwnd is not None:
                        u32.ShowWindow(self._dimmer_hwnd, 0)
                    else:
                        self._dimmer_win.withdraw()
                    self._dimmer_shown = False
                return
            if self._dimmer_win is None:
                tk = self._tk
                win = tk.Toplevel(self._root)
                win.overrideredirect(True)
                win.attributes("-alpha", 0.0)
                win.attributes("-topmost", True)
                win.configure(bg="black")
                if u32 is not None:
                    SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 76, 77, 78, 79
                    GWL_EXSTYLE, SW_HIDE = -20, 0
                    WS_EX = 0x00080000 | 0x00000020 | 0x00000080 | 0x08000000
                    m = u32.GetSystemMetrics
                    x, y = m(SM_XVIRTUALSCREEN), m(SM_YVIRTUALSCREEN)
                    w, h = m(SM_CXVIRTUALSCREEN), m(SM_CYVIRTUALSCREEN)
                    win.geometry(f"{w}x{h}{x:+d}{y:+d}")
                    tk.Label(
                        win, text="Stepping away? The PC locks in a moment. Move the mouse to stay.",
                        fg="white", bg="black", font=("Segoe UI", 20),
                    ).place(relx=0.5, rely=0.85, anchor="center")
                    win.update()
                    hwnd = u32.GetParent(win.winfo_id()) or win.winfo_id()
                    u32.SetWindowLongW(hwnd, GWL_EXSTYLE, u32.GetWindowLongW(hwnd, GWL_EXSTYLE) | WS_EX)
                    u32.ShowWindow(hwnd, SW_HIDE)
                    self._dimmer_hwnd = hwnd
                else:
                    tk.Label(
                        win, text="Stepping away? The PC locks in a moment. Move the mouse to stay.",
                        fg="white", bg="black", font=("Segoe UI", 20),
                    ).place(relx=0.5, rely=0.85, anchor="center")
                win.attributes("-alpha", alpha)
                self._dimmer_win = win
            if u32 is not None and self._dimmer_hwnd is not None:
                u32.ShowWindow(self._dimmer_hwnd, 4)
            else:
                self._dimmer_win.deiconify()
            self._dimmer_win.attributes("-topmost", True)
            self._dimmer_shown = True
        except Exception:
            log.exception("Dimming the screen didn't work, so it's off until the helper restarts")
            self._dimmer_broken = True
            self._dimmer_shown = False
            if self._dimmer_win is not None:
                try:
                    self._dimmer_win.destroy()
                except Exception:
                    pass
                self._dimmer_win = None
                self._dimmer_hwnd = None
            if on_error is not None:
                on_error()

    def _close_note(self) -> None:
        after_id, self._note_after = self._note_after, None
        if after_id is not None and self._root is not None:
            try:
                self._root.after_cancel(after_id)
            except Exception:
                pass
        win, self._note_win = self._note_win, None
        if win is not None:
            try:
                win.destroy()
            except Exception:
                pass

    def _handle_note(self, title: str, text: str, seconds: float) -> None:
        self._close_note()
        u32 = self._get_user32()
        try:
            tk = self._tk
            win = tk.Toplevel(self._root)
            win.overrideredirect(True)
            win.attributes("-alpha", 0.0)
            win.attributes("-topmost", True)
            win.configure(bg="#06222e")
            frame = tk.Frame(win, bg="#06222e", padx=18, pady=14)
            frame.pack()
            tk.Label(frame, text=title, fg="#ff2e7e", bg="#06222e", font=("Segoe UI", 13, "bold"),
                     anchor="w", justify="left").pack(fill="x")
            tk.Label(frame, text=text, fg="#dff1f7", bg="#06222e", font=("Segoe UI", 11),
                     anchor="w", justify="left", wraplength=360).pack(fill="x", pady=(4, 0))
            win.update_idletasks()
            w, h = win.winfo_reqwidth(), win.winfo_reqheight()
            sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
            win.geometry(f"{w}x{h}+{sw - w - 24}+{sh - h - 72}")
            win.update()
            if u32 is not None:
                GWL_EXSTYLE, SW_SHOWNOACTIVATE = -20, 4
                WS_EX = 0x00000080 | 0x08000000
                hwnd = u32.GetParent(win.winfo_id()) or win.winfo_id()
                u32.SetWindowLongW(hwnd, GWL_EXSTYLE, u32.GetWindowLongW(hwnd, GWL_EXSTYLE) | WS_EX)
                u32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
            win.attributes("-alpha", 1.0)
            for widget in (win, frame, *frame.winfo_children()):
                widget.bind("<Button-1>", lambda _e: self._close_note())
            self._note_win = win
            self._note_after = self._root.after(max(1, int(seconds * 1000)), self._close_note)
        except Exception:
            log.exception("Couldn't show a note")
            self._close_note()

    def _handle_pin(self, done: threading.Event, result: dict[str, str | None]) -> None:
        tk = self._tk
        finished = False
        win = None

        def close(pin: str | None = None) -> None:
            nonlocal finished
            if finished:
                return
            finished = True
            result["pin"] = pin
            if win is not None:
                try:
                    win.grab_release()
                except Exception:
                    pass
                try:
                    win.destroy()
                except Exception:
                    pass
            done.set()

        try:
            win = tk.Toplevel(self._root)
            win.title("Desk presence")
            win.attributes("-topmost", True)
            win.resizable(False, False)
            win.protocol("WM_DELETE_WINDOW", lambda: close(None))
            tk.Label(win, text=PIN_PROMPT, justify="left", wraplength=380).pack(padx=16, pady=(16, 8))
            entry = tk.Entry(win, show="*", width=24)
            entry.pack(padx=16)
            problem = tk.Label(win, text="", fg="#b00020")
            problem.pack(padx=16)

            def give(_event=None) -> None:
                pin = entry.get().strip()
                if not valid_pin(pin):
                    problem.config(text="That isn't a PIN: it's 4 to 20 letters and digits.")
                    return
                close(pin)

            buttons = tk.Frame(win)
            buttons.pack(padx=16, pady=(8, 16), anchor="e")
            tk.Button(buttons, text="Not now", command=lambda: close(None)).pack(side="right", padx=(8, 0))
            tk.Button(buttons, text="Give it to the Pi", command=give, default="active").pack(side="right")
            win.bind("<Return>", give)
            win.bind("<Escape>", lambda _event: close(None))
            win.lift()
            try:
                win.grab_set()
            except Exception:
                pass
            win.after(200, lambda: entry.focus_force() if entry.winfo_exists() else None)
        except Exception:
            log.exception("Couldn't open the PIN box")
            close(None)

    def _run(self) -> None:
        try:
            tk = self._tk_override
            if tk is None:
                import tkinter as tk
            root = tk.Tk()
            root.withdraw()
            self._tk = tk
            self._root = root
        except Exception:
            log.exception("Could not start the helper UI thread")
            self._drain_pending(mark_broken=True)
            return

        def poll() -> None:
            self._drain_queue()
            if self._root is not None and not self._quitting:
                self._root.after(self.POLL_MS, poll)

        crashed = False
        try:
            poll()
            root.mainloop()
        except Exception:
            crashed = True
            log.exception("The helper UI thread stopped unexpectedly")
        finally:
            self._close_note()
            self._dimmer_win = None
            self._dimmer_hwnd = None
            self._dimmer_shown = False
            self._root = None
            self._drain_pending(mark_broken=crashed)


_ui_host = _UiHost()


def ask_for_pin() -> str | None:
    return _ui_host.ask_pin()


if sys.platform == "win32":
    class ScreenDimmer:
        ALPHA = 0.6

        def __init__(self):
            self.showing = False
            self.broken = False

        def _mark_broken(self) -> None:
            self.broken = True
            self.showing = False

        def show(self) -> None:
            if self.broken:
                return
            self.showing = True
            if not _ui_host.set_dimmer(True, self.ALPHA, self._mark_broken):
                self._mark_broken()

        def hide(self) -> None:
            self.showing = False
            if not self.broken:
                _ui_host.set_dimmer(False, self.ALPHA, self._mark_broken)

    def show_note(title: str, text: str, seconds: float = NOTE_SECONDS) -> None:
        _ui_host.show_note(title, text, seconds)
else:
    class ScreenDimmer:  # type: ignore[no-redef]
        def __init__(self):
            self.showing = False

        def show(self) -> None:
            self.showing = True

        def hide(self) -> None:
            self.showing = False

    def show_note(title: str, text: str, seconds: float = NOTE_SECONDS) -> None:
        pass
