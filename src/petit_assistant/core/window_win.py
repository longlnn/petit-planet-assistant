"""Windows Win32 window discovery, focus switching, DPI awareness, and global hotkey detection.

Safe to import on macOS/Linux (returns clean fallback values when not on Windows).
"""

from __future__ import annotations

import ctypes
import os
import sys
import threading
import time
from typing import Iterable

from .models import Rect, WindowInfo

IS_WINDOWS = sys.platform == "win32"

DEFAULT_EXCLUDE_KEYWORDS = [
    "assistant",
    "companion",
    "calibrator",
    "google chrome",
    "microsoft edge",
    "mozilla firefox",
    "brave",
    "opera",
    "cốc cốc",
    "coc coc",
    "windows powershell",
    "command prompt",
    "cmd.exe",
    "visual studio",
]

VK_MAP: dict[str, int] = {
    "mouse_left": 0x01,
    "mouse_right": 0x02,
    "mouse_middle": 0x04,
    "mouse_x1": 0x05,
    "mouse_x2": 0x06,
    "f1": 0x70,
    "f2": 0x71,
    "f3": 0x72,
    "f4": 0x73,
    "f5": 0x74,
    "f6": 0x75,
    "f7": 0x76,
    "f8": 0x77,
    "f9": 0x78,
    "f10": 0x79,
    "f11": 0x7A,
    "f12": 0x7B,
    "escape": 0x1B,
    "esc": 0x1B,
    "space": 0x20,
    "enter": 0x0D,
    "tab": 0x09,
    "shift": 0x10,
    "ctrl": 0x11,
    "alt": 0x12,
    "printscreen": 0x2C,
    "prtsc": 0x2C,
    "insert": 0x2D,
    "delete": 0x2E,
    "del": 0x2E,
    "backspace": 0x08,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pgup": 0x21,
    "pagedown": 0x22,
    "pgdn": 0x22,
    "pause": 0x13,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "tilde": 0xC0,
    "backquote": 0xC0,
    "minus": 0xBD,
    "equals": 0xBB,
    "numpad0": 0x60,
    "numpad1": 0x61,
    "numpad2": 0x62,
    "numpad3": 0x63,
    "numpad4": 0x64,
    "numpad5": 0x65,
    "numpad6": 0x66,
    "numpad7": 0x67,
    "numpad8": 0x68,
    "numpad9": 0x69,
}
for _ch in "abcdefghijklmnopqrstuvwxyz":
    VK_MAP[_ch] = ord(_ch.upper())
for _d in "0123456789":
    VK_MAP[_d] = ord(_d)


def key_name_to_vk(name: str) -> int:
    key = name.strip().lower()
    if key in VK_MAP:
        return VK_MAP[key]
    raise ValueError(f"Unsupported key name: {name!r}")


if IS_WINDOWS:
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    user32.GetAsyncKeyState.restype = ctypes.c_short
    user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
    user32.RegisterHotKey.restype = wintypes.BOOL
    user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.UnregisterHotKey.restype = wintypes.BOOL
    user32.PeekMessageW.argtypes = [ctypes.c_void_p, wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT]
    user32.PeekMessageW.restype = wintypes.BOOL

    SW_RESTORE = 9
    SW_SHOW = 5
    WM_HOTKEY = 0x0312
    PM_REMOVE = 0x0001
    MOD_NOREPEAT = 0x4000

    class _MSG(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("message", wintypes.UINT),
            ("wParam", wintypes.WPARAM),
            ("lParam", wintypes.LPARAM),
            ("time", wintypes.DWORD),
            ("pt", wintypes.POINT),
        ]

    class _POINT(ctypes.Structure):
        _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

    class _RECT(ctypes.Structure):
        _fields_ = [
            ("left", wintypes.LONG),
            ("top", wintypes.LONG),
            ("right", wintypes.LONG),
            ("bottom", wintypes.LONG),
        ]

    _WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


def is_user_admin() -> bool:
    """Return True if running with Administrator privileges on Windows."""
    if not IS_WINDOWS:
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def relaunch_as_admin(argv: list[str] | None = None) -> bool:
    """Re-launch the current process elevated via Windows UAC (`runas`).

    Returns True if ShellExecuteW succeeded (caller should exit immediately), False otherwise.
    """
    if not IS_WINDOWS or is_user_admin():
        return False
    try:
        import subprocess

        args = list(sys.argv[1:] if argv is None else argv)
        if getattr(sys, "frozen", False):
            exe = sys.executable
            params = subprocess.list2cmdline(args + ["--no-elevate"])
        else:
            exe = sys.executable
            params = subprocess.list2cmdline(["-m", "petit_assistant.main", *args, "--no-elevate"])
        ret = int(ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, params, os.getcwd(), 1))
        return ret > 32
    except Exception:
        return False


def enable_dpi_awareness() -> bool:
    """Request Per-Monitor DPI awareness on Windows so coordinates match raw screen pixels."""
    if not IS_WINDOWS:
        return False
    try:
        fn = ctypes.windll.user32.SetProcessDpiAwarenessContext
        fn.argtypes = [ctypes.c_void_p]
        fn.restype = ctypes.c_bool
        if bool(fn(ctypes.c_void_p(-4))):  # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
            return True
    except Exception:
        pass
    try:
        res = int(ctypes.windll.shcore.SetProcessDpiAwareness(2))  # PROCESS_PER_MONITOR_DPI_AWARE
        if res in (0, -2147024891):  # S_OK or E_ACCESSDENIED (already set)
            return True
    except Exception:
        pass
    try:
        return bool(ctypes.windll.user32.SetProcessDPIAware())
    except Exception:
        return False


def matches_game_title(
    title: str,
    include_keywords: Iterable[str],
    exclude_keywords: Iterable[str],
) -> bool:
    """Pure title matcher that includes game titles while rejecting browser/assistant windows."""
    low = title.strip().lower()
    if not low:
        return False
    if any(ex in low for ex in exclude_keywords if ex):
        return False
    return any(inc in low for inc in include_keywords if inc)


class WindowManager:
    """Finds the Petit Planet game window, switches focus for calibration, and reads global hotkeys."""

    def __init__(
        self,
        title_keywords: Iterable[str],
        exclude_keywords: Iterable[str] | None = None,
        pinned_title: str = "",
    ) -> None:
        self.title_keywords = [k.lower() for k in title_keywords if k.strip()]
        raw_ex = DEFAULT_EXCLUDE_KEYWORDS if exclude_keywords is None else exclude_keywords
        self.exclude_keywords = [k.lower() for k in raw_ex if k.strip()]
        self.pinned_title = pinned_title.strip()
        self._own_pid = os.getpid()
        if IS_WINDOWS:
            enable_dpi_awareness()

    def set_keywords(
        self,
        title_keywords: Iterable[str],
        exclude_keywords: Iterable[str] | None = None,
        pinned_title: str | None = None,
    ) -> None:
        self.title_keywords = [k.lower() for k in title_keywords if k.strip()]
        if exclude_keywords is not None:
            self.exclude_keywords = [k.lower() for k in exclude_keywords if k.strip()]
        if pinned_title is not None:
            self.pinned_title = pinned_title.strip()

    def list_visible_windows(self) -> list[WindowInfo]:
        """List visible top-level desktop windows on Windows (excluding this process)."""
        if not IS_WINDOWS:
            return []
        windows: list[WindowInfo] = []
        fg_hwnd = int(user32.GetForegroundWindow())
        fg_pid_dw = wintypes.DWORD(0)
        if fg_hwnd:
            user32.GetWindowThreadProcessId(fg_hwnd, ctypes.byref(fg_pid_dw))
        fg_pid = int(fg_pid_dw.value)

        def _enum_callback(hwnd: int, _lparam: int) -> bool:
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            pid = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            win_pid = int(pid.value)
            if win_pid == self._own_pid:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value.strip()
            if not title:
                return True
            rect = _RECT()
            width, height, sx, sy = 0, 0, 0, 0
            if user32.GetClientRect(hwnd, ctypes.byref(rect)):
                width = int(rect.right - rect.left)
                height = int(rect.bottom - rect.top)
                pt = _POINT(0, 0)
                user32.ClientToScreen(hwnd, ctypes.byref(pt))
                sx, sy = int(pt.x), int(pt.y)
            # Keep minimized windows too if they have a valid title so we can restore & capture them
            is_iconic = bool(user32.IsIconic(hwnd))
            if is_iconic or (width > 200 and height > 200):
                same_proc_fg = (fg_pid > 0 and win_pid == fg_pid)
                windows.append(
                    WindowInfo(
                        hwnd=int(hwnd),
                        title=title,
                        client_rect=Rect(sx, sy, max(0, width), max(0, height)),
                        is_foreground=(int(hwnd) == fg_hwnd or same_proc_fg),
                    )
                )
            return True

        cb = _WNDENUMPROC(_enum_callback)
        user32.EnumWindows(cb, 0)
        return windows

    def find_game_window(self) -> WindowInfo | None:
        if not IS_WINDOWS:
            return None
        all_wins = self.list_visible_windows()
        # 1. Exact user-pinned window title takes priority (ignores exclude list)
        if self.pinned_title:
            pinned_low = self.pinned_title.lower()
            exact = [w for w in all_wins if w.title.strip().lower() == pinned_low]
            if exact:
                exact.sort(
                    key=lambda w: (w.is_foreground, w.client_rect.width * w.client_rect.height),
                    reverse=True,
                )
                return exact[0]
        # 2. Keyword match with browser/assistant exclusions
        matches = [
            w
            for w in all_wins
            if matches_game_title(w.title, self.title_keywords, self.exclude_keywords)
        ]
        if not matches:
            return None
        matches.sort(
            key=lambda w: (w.is_foreground, w.client_rect.width * w.client_rect.height),
            reverse=True,
        )
        return matches[0]

    def get_foreground_hwnd(self) -> int | None:
        if not IS_WINDOWS:
            return None
        hwnd = int(user32.GetForegroundWindow())
        return hwnd or None

    def get_cursor_pos(self) -> tuple[int, int] | None:
        if not IS_WINDOWS:
            return None
        try:
            pt = _POINT(0, 0)
            if user32.GetCursorPos(ctypes.byref(pt)):
                return (int(pt.x), int(pt.y))
        except Exception:
            pass
        return None

    def get_window_outer_rect(self, hwnd: int) -> Rect | None:
        """Return outer window rectangle (including titlebar & frame borders) via GetWindowRect."""
        if not IS_WINDOWS or not hwnd:
            return None
        try:
            rect = _RECT()
            if user32.GetWindowRect(int(hwnd), ctypes.byref(rect)):
                w = int(rect.right - rect.left)
                h = int(rect.bottom - rect.top)
                if w > 0 and h > 0:
                    return Rect(int(rect.left), int(rect.top), w, h)
        except Exception:
            pass
        return None

    def focus_window(self, hwnd: int) -> bool:
        """Bring a window to foreground on Windows (restoring if minimized)."""
        if not IS_WINDOWS or not hwnd:
            return False
        try:
            if user32.IsIconic(hwnd):
                user32.ShowWindow(hwnd, SW_RESTORE)
            else:
                user32.ShowWindow(hwnd, SW_SHOW)

            fg_hwnd = int(user32.GetForegroundWindow())
            cur_tid = int(kernel32.GetCurrentThreadId())
            fg_tid = int(user32.GetWindowThreadProcessId(fg_hwnd, None)) if fg_hwnd else 0
            target_tid = int(user32.GetWindowThreadProcessId(hwnd, None))

            attached_fg = False
            attached_target = False
            if fg_tid and fg_tid != cur_tid:
                attached_fg = bool(user32.AttachThreadInput(fg_tid, cur_tid, True))
            if target_tid and target_tid != cur_tid:
                attached_target = bool(user32.AttachThreadInput(target_tid, cur_tid, True))
            try:
                user32.BringWindowToTop(hwnd)
                user32.SetForegroundWindow(hwnd)
            finally:
                if attached_target:
                    user32.AttachThreadInput(target_tid, cur_tid, False)
                if attached_fg:
                    user32.AttachThreadInput(fg_tid, cur_tid, False)
            time.sleep(0.05)
            return int(user32.GetForegroundWindow()) == int(hwnd)
        except Exception:
            return False

    def is_key_pressed(self, key_name: str) -> bool:
        """Check if a global key (e.g. F12 emergency stop) is currently pressed on Windows."""
        if not IS_WINDOWS:
            return False
        try:
            vk = key_name_to_vk(key_name)
            state = int(user32.GetAsyncKeyState(vk))
            return bool(state & 0x8000)
        except Exception:
            return False

    def poll_key_state(self, key_name: str) -> tuple[bool, bool]:
        """Return `(is_down_now, was_pressed_since_last_call)` using GetAsyncKeyState.

        Checking the low bit (`0x0001`) ensures fast taps (30-60ms) that finish between polls
        are never missed on Windows.
        """
        if not IS_WINDOWS:
            return False, False
        try:
            vk = key_name_to_vk(key_name)
            state = int(user32.GetAsyncKeyState(vk))
            return bool(state & 0x8000), bool(state & 0x0001)
        except Exception:
            return False, False


class MockWindowManager(WindowManager):
    """Deterministic window manager for tests and macOS/headless preview."""

    def __init__(
        self,
        title: str = "Petit Planet",
        width: int = 1920,
        height: int = 1080,
        is_foreground: bool = True,
    ) -> None:
        super().__init__(title_keywords=["Petit Planet", "PetitPlanet"])
        self._window = WindowInfo(
            hwnd=1001,
            title=title,
            client_rect=Rect(0, 0, width, height),
            is_foreground=is_foreground,
        )
        self.pressed_keys: set[str] = set()
        self.focus_history: list[int] = []

    def set_foreground(self, foreground: bool) -> None:
        self._window = WindowInfo(
            hwnd=self._window.hwnd,
            title=self._window.title,
            client_rect=self._window.client_rect,
            is_foreground=foreground,
        )

    def list_visible_windows(self) -> list[WindowInfo]:
        return [self._window]

    def find_game_window(self) -> WindowInfo | None:
        return self._window

    def get_foreground_hwnd(self) -> int | None:
        return self._window.hwnd if self._window.is_foreground else 9999

    def get_cursor_pos(self) -> tuple[int, int] | None:
        return (int(self._window.client_rect.width * 0.82), int(self._window.client_rect.height * 0.85))

    def focus_window(self, hwnd: int) -> bool:
        self.focus_history.append(int(hwnd))
        self.set_foreground(int(hwnd) == self._window.hwnd)
        return True

    def is_key_pressed(self, key_name: str) -> bool:
        return key_name.strip().lower() in self.pressed_keys

    def poll_key_state(self, key_name: str) -> tuple[bool, bool]:
        down = self.is_key_pressed(key_name)
        return down, False


class RawMouseTracker:
    """Captures exact relative mouse movement deltas (dx, dy) via Win32 Raw Input (WM_INPUT).

    Works even when 3D games lock & re-center the cursor every frame. Safe no-op outside Windows.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._dx: int = 0
        self._dy: int = 0
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._hwnd: int = 0

    def start(self) -> None:
        if not IS_WINDOWS:
            return
        if self._thread and self._thread.is_alive():
            return
        with self._lock:
            self._dx = 0
            self._dy = 0
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._msg_loop, name="raw-mouse-tracker", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if IS_WINDOWS and self._hwnd:
            try:
                ctypes.windll.user32.PostMessageW(self._hwnd, 0x0010, 0, 0)  # WM_CLOSE
            except Exception:
                pass
        t = self._thread
        if t and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=0.5)

    def inject_delta(self, dx: int, dy: int) -> None:
        """Test helper to feed synthetic mouse deltas."""
        with self._lock:
            self._dx += int(dx)
            self._dy += int(dy)

    def consume_delta(self) -> tuple[int, int]:
        with self._lock:
            dx, dy = self._dx, self._dy
            self._dx = 0
            self._dy = 0
            return dx, dy

    def _msg_loop(self) -> None:
        if not IS_WINDOWS:
            return
        try:
            from ctypes import wintypes

            WM_INPUT = 0x00FF
            WM_CLOSE = 0x0010
            WM_DESTROY = 0x0002
            RID_INPUT = 0x10000003
            RIM_TYPEMOUSE = 0
            RIDEV_INPUTSINK = 0x00000100
            HWND_MESSAGE = ctypes.c_void_p(-3)

            LRESULT = ctypes.c_ssize_t
            WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

            class WNDCLASSEXW(ctypes.Structure):
                _fields_ = [
                    ("cbSize", wintypes.UINT),
                    ("style", wintypes.UINT),
                    ("lpfnWndProc", WNDPROC),
                    ("cbClsExtra", ctypes.c_int),
                    ("cbWndExtra", ctypes.c_int),
                    ("hInstance", wintypes.HINSTANCE),
                    ("hIcon", wintypes.HICON),
                    ("hCursor", wintypes.HANDLE),
                    ("hbrBackground", wintypes.HBRUSH),
                    ("lpszMenuName", wintypes.LPCWSTR),
                    ("lpszClassName", wintypes.LPCWSTR),
                    ("hIconSm", wintypes.HICON),
                ]

            class RAWINPUTDEVICE(ctypes.Structure):
                _fields_ = [
                    ("usUsagePage", wintypes.USHORT),
                    ("usUsage", wintypes.USHORT),
                    ("dwFlags", wintypes.DWORD),
                    ("hwndTarget", wintypes.HWND),
                ]

            class RAWINPUTHEADER(ctypes.Structure):
                _fields_ = [
                    ("dwType", wintypes.DWORD),
                    ("dwSize", wintypes.DWORD),
                    ("hDevice", wintypes.HANDLE),
                    ("wParam", wintypes.WPARAM),
                ]

            class RAWMOUSE(ctypes.Structure):
                _fields_ = [
                    ("usFlags", wintypes.USHORT),
                    ("_pad", wintypes.USHORT),
                    ("usButtonFlags", wintypes.USHORT),
                    ("usButtonData", wintypes.USHORT),
                    ("ulRawButtons", wintypes.ULONG),
                    ("lLastX", wintypes.LONG),
                    ("lLastY", wintypes.LONG),
                    ("ulExtraInformation", wintypes.ULONG),
                ]

            class RAWINPUT(ctypes.Structure):
                _fields_ = [
                    ("header", RAWINPUTHEADER),
                    ("mouse", RAWMOUSE),
                ]

            u32 = ctypes.WinDLL("user32", use_last_error=True)
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)

            u32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            u32.DefWindowProcW.restype = LRESULT
            u32.GetRawInputData.argtypes = [
                wintypes.HANDLE,
                wintypes.UINT,
                ctypes.c_void_p,
                ctypes.POINTER(wintypes.UINT),
                wintypes.UINT,
            ]
            u32.GetRawInputData.restype = wintypes.UINT
            u32.RegisterRawInputDevices.argtypes = [ctypes.POINTER(RAWINPUTDEVICE), wintypes.UINT, wintypes.UINT]
            u32.RegisterRawInputDevices.restype = wintypes.BOOL
            u32.CreateWindowExW.restype = wintypes.HWND
            k32.GetModuleHandleW.restype = wintypes.HMODULE

            tracker = self

            def _wnd_proc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
                if msg == WM_INPUT:
                    size = wintypes.UINT(ctypes.sizeof(RAWINPUT))
                    raw = RAWINPUT()
                    res = u32.GetRawInputData(
                        ctypes.c_void_p(lparam),
                        RID_INPUT,
                        ctypes.byref(raw),
                        ctypes.byref(size),
                        ctypes.sizeof(RAWINPUTHEADER),
                    )
                    if res != 0xFFFFFFFF and raw.header.dwType == RIM_TYPEMOUSE:
                        # Only accumulate relative deltas (bit 0 == 0 is MOUSE_MOVE_RELATIVE)
                        if (raw.mouse.usFlags & 0x01) == 0:
                            dx = int(raw.mouse.lLastX)
                            dy = int(raw.mouse.lLastY)
                            if dx or dy:
                                with tracker._lock:
                                    tracker._dx += dx
                                    tracker._dy += dy
                    return 0
                if msg == WM_CLOSE:
                    u32.DestroyWindow(hwnd)
                    return 0
                if msg == WM_DESTROY:
                    u32.PostQuitMessage(0)
                    return 0
                return int(u32.DefWindowProcW(hwnd, msg, wparam, lparam))

            wnd_proc_cb = WNDPROC(_wnd_proc)
            hinst = k32.GetModuleHandleW(None)
            cls_name = f"PPRawMouseCls_{os.getpid()}_{id(self)}"
            wc = WNDCLASSEXW()
            wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
            wc.lpfnWndProc = wnd_proc_cb
            wc.hInstance = hinst
            wc.lpszClassName = cls_name
            u32.RegisterClassExW(ctypes.byref(wc))

            hwnd = u32.CreateWindowExW(0, cls_name, "", 0, 0, 0, 0, 0, HWND_MESSAGE, None, hinst, None)
            if not hwnd:
                return
            self._hwnd = int(hwnd)

            rid = RAWINPUTDEVICE(usUsagePage=0x01, usUsage=0x02, dwFlags=RIDEV_INPUTSINK, hwndTarget=hwnd)
            u32.RegisterRawInputDevices(ctypes.byref(rid), 1, ctypes.sizeof(RAWINPUTDEVICE))

            msg = wintypes.MSG()
            while not self._stop_event.is_set():
                ret = u32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret <= 0:
                    break
                u32.TranslateMessage(ctypes.byref(msg))
                u32.DispatchMessageW(ctypes.byref(msg))

            self._hwnd = 0
            u32.UnregisterClassW(cls_name, hinst)
        except Exception:
            self._hwnd = 0


_HDR_CACHE: tuple[float, bool] = (0.0, False)


def is_windows_hdr_active() -> bool:
    """Cached Win32 QueryDisplayConfig check for active Windows Display HDR."""
    global _HDR_CACHE
    if not IS_WINDOWS:
        return False
    now = time.monotonic()
    if (now - _HDR_CACHE[0]) < 15.0:
        return _HDR_CACHE[1]
    hdr_on = False
    try:
        from ctypes import wintypes

        class _LUID(ctypes.Structure):
            _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]

        class _DISPLAYCONFIG_PATH_SOURCE_INFO(ctypes.Structure):
            _fields_ = [
                ("adapterId", _LUID),
                ("id", wintypes.UINT),
                ("modeInfoIdx", wintypes.UINT),
                ("statusFlags", wintypes.UINT),
            ]

        class _DISPLAYCONFIG_RATIONAL(ctypes.Structure):
            _fields_ = [("Numerator", wintypes.UINT), ("Denominator", wintypes.UINT)]

        class _DISPLAYCONFIG_PATH_TARGET_INFO(ctypes.Structure):
            _fields_ = [
                ("adapterId", _LUID),
                ("id", wintypes.UINT),
                ("modeInfoIdx", wintypes.UINT),
                ("outputTechnology", wintypes.UINT),
                ("rotation", wintypes.UINT),
                ("scaling", wintypes.UINT),
                ("refreshRate", _DISPLAYCONFIG_RATIONAL),
                ("scanLineOrdering", wintypes.UINT),
                ("targetAvailable", wintypes.BOOL),
                ("statusFlags", wintypes.UINT),
            ]

        class _DISPLAYCONFIG_PATH_INFO(ctypes.Structure):
            _fields_ = [
                ("sourceInfo", _DISPLAYCONFIG_PATH_SOURCE_INFO),
                ("targetInfo", _DISPLAYCONFIG_PATH_TARGET_INFO),
                ("flags", wintypes.UINT),
            ]

        class _DISPLAYCONFIG_MODE_INFO(ctypes.Structure):
            _fields_ = [("raw", ctypes.c_byte * 64)]

        class _DISPLAYCONFIG_DEVICE_INFO_HEADER(ctypes.Structure):
            _fields_ = [
                ("type", wintypes.UINT),
                ("size", wintypes.UINT),
                ("adapterId", _LUID),
                ("id", wintypes.UINT),
            ]

        class _DISPLAYCONFIG_GET_ADVANCED_COLOR_INFO(ctypes.Structure):
            _fields_ = [
                ("header", _DISPLAYCONFIG_DEVICE_INFO_HEADER),
                ("value", wintypes.UINT),
                ("colorEncoding", wintypes.UINT),
                ("bitsPerColorChannel", wintypes.UINT),
            ]

        QDC_ONLY_ACTIVE_PATHS = 0x00000002
        DISPLAYCONFIG_DEVICE_INFO_GET_ADVANCED_COLOR_INFO = 9
        n_paths = wintypes.UINT(0)
        n_modes = wintypes.UINT(0)
        if user32.GetDisplayConfigBufferSizes(QDC_ONLY_ACTIVE_PATHS, ctypes.byref(n_paths), ctypes.byref(n_modes)) == 0:
            if n_paths.value > 0:
                paths = (_DISPLAYCONFIG_PATH_INFO * n_paths.value)()
                modes = (_DISPLAYCONFIG_MODE_INFO * max(1, n_modes.value))()
                if (
                    user32.QueryDisplayConfig(
                        QDC_ONLY_ACTIVE_PATHS,
                        ctypes.byref(n_paths),
                        paths,
                        ctypes.byref(n_modes),
                        modes,
                        None,
                    )
                    == 0
                ):
                    for i in range(n_paths.value):
                        info = _DISPLAYCONFIG_GET_ADVANCED_COLOR_INFO()
                        info.header.type = DISPLAYCONFIG_DEVICE_INFO_GET_ADVANCED_COLOR_INFO
                        info.header.size = ctypes.sizeof(info)
                        info.header.adapterId = paths[i].targetInfo.adapterId
                        info.header.id = paths[i].targetInfo.id
                        if user32.DisplayConfigGetDeviceInfo(ctypes.byref(info)) == 0:
                            if (info.value & 0x2) != 0:
                                hdr_on = True
                                break
    except Exception:
        hdr_on = False
    _HDR_CACHE = (now, hdr_on)
    return hdr_on
