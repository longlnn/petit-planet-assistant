"""In-game feedback: non-blocking Windows audio cues + native Win32 click-through HUD overlay.

Uses pure Python stdlib (`ctypes`, `winsound`) with a native Win32 GDI layered window —
NO Tkinter thread deadlocks, instant show/hide/move, guaranteed WM_CLOSE termination, and
safe no-op on macOS/Linux.
"""

from __future__ import annotations

import ctypes
import os
import threading
from typing import Any, Callable

from .window_win import IS_WINDOWS

# Win32 window styles & constants for click-through, always-on-top, non-activating HUD
WS_POPUP = 0x80000000
WS_EX_TOPMOST = 0x00000008
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000

LWA_ALPHA = 0x00000002

HWND_TOPMOST = -1
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040
SW_HIDE = 0
SW_SHOWNOACTIVATE = 4

WM_DESTROY = 0x0002
WM_PAINT = 0x000F
WM_CLOSE = 0x0010
WM_ERASEBKGND = 0x0014
WM_MOUSEACTIVATE = 0x0021
WM_NCHITTEST = 0x0084
WM_TIMER = 0x0113

MA_NOACTIVATE = 3
HTTRANSPARENT = -1
TRANSPARENT_BK = 1
DT_LEFT = 0x0000
DT_SINGLELINE = 0x0020
DT_VCENTER = 0x0004
DT_END_ELLIPSIS = 0x8000
DT_NOPREFIX = 0x0800

HUD_TITLE = "PP HUD Overlay"
HUD_WIDTH = 244
HUD_HEIGHT = 40
HUD_ALPHA = 208  # ~81% opacity

VALID_HUD_POSITIONS = (
    "top-left",
    "top-center",
    "top-right",
    "bottom-left",
    "bottom-center",
    "bottom-right",
)

SOUND_PATTERNS: dict[str, list[tuple[int, int]]] = {
    "switch": [(780, 55)],
    "start": [(660, 75), (990, 95)],
    "stop": [(880, 75), (520, 105)],
    "complete": [(660, 70), (880, 70), (1180, 110)],
    "emergency": [(520, 90), (420, 90), (330, 140)],
    "capture": [(940, 75)],
    "record_start": [(720, 70), (1040, 90)],
    "record_stop": [(1040, 70), (720, 110)],
}


def _hex_to_colorref(hex_color: str, fallback: int = 0x00CCA79A) -> int:
    """Convert '#RRGGBB' string into Win32 GDI COLORREF (0x00BBGGRR)."""
    s = str(hex_color or "").strip().lstrip("#")
    if len(s) != 6:
        return fallback
    try:
        r = int(s[0:2], 16)
        g = int(s[2:4], 16)
        b = int(s[4:6], 16)
        return (b << 16) | (g << 8) | r
    except ValueError:
        return fallback


class SoundNotifier:
    """Plays short, non-blocking Windows confirmation tones for bot state changes."""

    def __init__(self, enabled: bool = True) -> None:
        self.enabled = bool(enabled)

    def play(self, event: str) -> None:
        if not self.enabled or not IS_WINDOWS:
            return
        notes = SOUND_PATTERNS.get(event)
        if not notes:
            return

        def _worker() -> None:
            try:
                import winsound  # type: ignore

                for freq, dur_ms in notes:
                    winsound.Beep(int(freq), int(dur_ms))
            except Exception:
                pass

        threading.Thread(target=_worker, name=f"beep-{event}", daemon=True).start()


class HudOverlay:
    """Native Win32 always-on-top, click-through compact HUD pill (zero Tkinter deadlocks)."""

    def __init__(
        self,
        state_provider: Callable[[], dict[str, Any]],
        enabled: bool = False,
        corner: str = "top-center",
    ) -> None:
        self.state_provider = state_provider
        self.enabled = bool(enabled)
        self.corner = corner if corner in VALID_HUD_POSITIONS else "top-center"
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._dirty_geometry = False
        self._hwnd: int = 0

    def configure(self, enabled: bool | None = None, corner: str | None = None) -> None:
        if enabled is not None:
            self.enabled = bool(enabled)
            # Immediately hide/show asynchronously so UI toggle reacts in <1ms
            if IS_WINDOWS and self._hwnd:
                try:
                    u32 = ctypes.windll.user32
                    u32.ShowWindowAsync(ctypes.c_void_p(self._hwnd), SW_SHOWNOACTIVATE if self.enabled else SW_HIDE)
                except Exception:
                    pass
        if corner in VALID_HUD_POSITIONS:
            if corner != self.corner:
                self.corner = corner
            self._dirty_geometry = True

    def start(self) -> None:
        if not IS_WINDOWS:
            return
        if self._thread and self._thread.is_alive():
            return
        self._close_stale_huds()
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._win32_main, name="hud-overlay", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if IS_WINDOWS and self._hwnd:
            try:
                u32 = ctypes.windll.user32
                hwnd_ptr = ctypes.c_void_p(self._hwnd)
                u32.ShowWindowAsync(hwnd_ptr, SW_HIDE)
                u32.PostMessageW(hwnd_ptr, WM_CLOSE, 0, 0)
            except Exception:
                pass
        thread = self._thread
        if thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=0.5)
        self._hwnd = 0

    @staticmethod
    def _close_stale_huds() -> None:
        """Close any leftover HUD overlay windows from a previous session without blocking."""
        if not IS_WINDOWS:
            return
        try:
            from ctypes import wintypes

            user32 = ctypes.WinDLL("user32", use_last_error=True)
            WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

            def _cb(hwnd: int, _lparam: int) -> bool:
                length = user32.GetWindowTextLengthW(hwnd)
                if length > 0:
                    buf = ctypes.create_unicode_buffer(length + 1)
                    user32.GetWindowTextW(hwnd, buf, length + 1)
                    if buf.value.strip() == HUD_TITLE:
                        user32.ShowWindowAsync(hwnd, SW_HIDE)
                        user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
                return True

            user32.EnumWindows(WNDENUMPROC(_cb), 0)
        except Exception:
            pass

    def _compute_bounds(self, screen_w: int, screen_h: int, width: int = HUD_WIDTH, height: int = HUD_HEIGHT) -> tuple[int, int, int, int]:
        sw = max(320, int(screen_w))
        sh = max(240, int(screen_h))
        margin_x, margin_y = 10, 8
        bottom_y = max(0, sh - height - 48)
        center_x = max(0, (sw - width) // 2)
        if self.corner == "top-center":
            x, y = center_x, margin_y
        elif self.corner == "top-right":
            x, y = max(0, sw - width - margin_x), margin_y
        elif self.corner == "bottom-left":
            x, y = margin_x, bottom_y
        elif self.corner == "bottom-center":
            x, y = center_x, bottom_y
        elif self.corner == "bottom-right":
            x, y = max(0, sw - width - margin_x), bottom_y
        else:
            x, y = margin_x, margin_y
        return x, y, width, height

    def _win32_main(self) -> None:
        if not IS_WINDOWS:
            return
        try:
            from ctypes import wintypes

            LRESULT = ctypes.c_ssize_t
            WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

            class _RECT(ctypes.Structure):
                _fields_ = [
                    ("left", wintypes.LONG),
                    ("top", wintypes.LONG),
                    ("right", wintypes.LONG),
                    ("bottom", wintypes.LONG),
                ]

            class _PAINTSTRUCT(ctypes.Structure):
                _fields_ = [
                    ("hdc", wintypes.HDC),
                    ("fErase", wintypes.BOOL),
                    ("rcPaint", _RECT),
                    ("fRestore", wintypes.BOOL),
                    ("fIncUpdate", wintypes.BOOL),
                    ("rgbReserved", ctypes.c_byte * 32),
                ]

            class _WNDCLASSEXW(ctypes.Structure):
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

            u32 = ctypes.WinDLL("user32", use_last_error=True)
            g32 = ctypes.WinDLL("gdi32", use_last_error=True)
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)

            # Explicit 64-bit safe prototypes so pointers never truncate
            k32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
            k32.GetModuleHandleW.restype = wintypes.HMODULE

            u32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            u32.DefWindowProcW.restype = LRESULT
            u32.RegisterClassExW.argtypes = [ctypes.POINTER(_WNDCLASSEXW)]
            u32.RegisterClassExW.restype = wintypes.ATOM
            u32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
            u32.UnregisterClassW.restype = wintypes.BOOL
            u32.CreateWindowExW.argtypes = [
                wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
            ]
            u32.CreateWindowExW.restype = wintypes.HWND
            u32.DestroyWindow.argtypes = [wintypes.HWND]
            u32.DestroyWindow.restype = wintypes.BOOL
            u32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
            u32.ShowWindow.restype = wintypes.BOOL
            u32.SetWindowPos.argtypes = [
                wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT
            ]
            u32.SetWindowPos.restype = wintypes.BOOL
            u32.SetLayeredWindowAttributes.argtypes = [wintypes.HWND, wintypes.COLORREF, ctypes.c_ubyte, wintypes.DWORD]
            u32.SetLayeredWindowAttributes.restype = wintypes.BOOL
            u32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p]
            u32.SetTimer.restype = ctypes.c_size_t
            u32.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]
            u32.KillTimer.restype = wintypes.BOOL
            u32.InvalidateRect.argtypes = [wintypes.HWND, ctypes.POINTER(_RECT), wintypes.BOOL]
            u32.InvalidateRect.restype = wintypes.BOOL
            u32.BeginPaint.argtypes = [wintypes.HWND, ctypes.POINTER(_PAINTSTRUCT)]
            u32.BeginPaint.restype = wintypes.HDC
            u32.EndPaint.argtypes = [wintypes.HWND, ctypes.POINTER(_PAINTSTRUCT)]
            u32.EndPaint.restype = wintypes.BOOL
            u32.FillRect.argtypes = [wintypes.HDC, ctypes.POINTER(_RECT), wintypes.HBRUSH]
            u32.FillRect.restype = ctypes.c_int
            u32.FrameRect.argtypes = [wintypes.HDC, ctypes.POINTER(_RECT), wintypes.HBRUSH]
            u32.FrameRect.restype = ctypes.c_int
            u32.DrawTextW.argtypes = [wintypes.HDC, wintypes.LPCWSTR, ctypes.c_int, ctypes.POINTER(_RECT), wintypes.UINT]
            u32.DrawTextW.restype = ctypes.c_int
            u32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(_RECT)]
            u32.GetClientRect.restype = wintypes.BOOL
            u32.GetSystemMetrics.argtypes = [ctypes.c_int]
            u32.GetSystemMetrics.restype = ctypes.c_int
            u32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
            u32.GetMessageW.restype = wintypes.BOOL

            g32.CreateSolidBrush.argtypes = [wintypes.COLORREF]
            g32.CreateSolidBrush.restype = wintypes.HBRUSH
            g32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
            g32.SelectObject.restype = wintypes.HGDIOBJ
            g32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
            g32.DeleteObject.restype = wintypes.BOOL
            g32.SetBkMode.argtypes = [wintypes.HDC, ctypes.c_int]
            g32.SetBkMode.restype = ctypes.c_int
            g32.SetTextColor.argtypes = [wintypes.HDC, wintypes.COLORREF]
            g32.SetTextColor.restype = wintypes.COLORREF
            g32.CreateFontW.argtypes = [
                ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                wintypes.LPCWSTR,
            ]
            g32.CreateFontW.restype = wintypes.HFONT

            bg_brush = g32.CreateSolidBrush(_hex_to_colorref("#11162b"))
            title_font = g32.CreateFontW(-12, 0, 0, 0, 700, 0, 0, 0, 1, 0, 0, 5, 0, "Segoe UI")
            sub_font = g32.CreateFontW(-10, 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 5, 0, "Segoe UI")

            state = {
                "color": "#9aa7cc",
                "headline": "PP · Sẵn sàng",
                "detail": "F7 Đổi · F9 Chạy · F12 Dừng",
                "visible": self.enabled,
            }

            overlay = self

            def _wnd_proc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
                if msg == WM_NCHITTEST:
                    return HTTRANSPARENT
                if msg == WM_MOUSEACTIVATE:
                    return MA_NOACTIVATE
                if msg == WM_ERASEBKGND:
                    return 1
                if msg == WM_TIMER:
                    if overlay._stop_event.is_set():
                        u32.ShowWindow(hwnd, SW_HIDE)
                        u32.DestroyWindow(hwnd)
                        return 0
                    if not overlay.enabled:
                        if state["visible"]:
                            u32.ShowWindow(hwnd, SW_HIDE)
                            state["visible"] = False
                        return 0
                    try:
                        info = overlay.state_provider() or {}
                    except Exception:
                        info = {}
                    if info.get("visible") is False:
                        if state["visible"]:
                            u32.ShowWindow(hwnd, SW_HIDE)
                            state["visible"] = False
                        return 0
                    if not state["visible"] or overlay._dirty_geometry:
                        overlay._dirty_geometry = False
                        sw = u32.GetSystemMetrics(0)
                        sh = u32.GetSystemMetrics(1)
                        nx, ny, nw, nh = overlay._compute_bounds(sw, sh)
                        u32.SetWindowPos(
                            hwnd,
                            wintypes.HWND(HWND_TOPMOST),
                            nx,
                            ny,
                            nw,
                            nh,
                            SWP_NOACTIVATE | SWP_SHOWWINDOW,
                        )
                        u32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
                        state["visible"] = True
                    try:
                        new_color = str(info.get("color", "#9aa7cc"))
                        new_head = str(info.get("headline", "Đang tắt"))[:36]
                        new_det = str(info.get("detail", "F7 Đổi · F9 Chạy · F12 Dừng"))[:44]
                        if (
                            new_color != state["color"]
                            or new_head != state["headline"]
                            or new_det != state["detail"]
                        ):
                            state["color"] = new_color
                            state["headline"] = new_head
                            state["detail"] = new_det
                            u32.InvalidateRect(hwnd, None, False)
                    except Exception:
                        pass
                    return 0

                if msg == WM_PAINT:
                    ps = _PAINTSTRUCT()
                    hdc = u32.BeginPaint(hwnd, ctypes.byref(ps))
                    if hdc:
                        rc = _RECT()
                        u32.GetClientRect(hwnd, ctypes.byref(rc))
                        u32.FillRect(hdc, ctypes.byref(rc), bg_brush)

                        accent_col = _hex_to_colorref(state["color"])
                        border_brush = g32.CreateSolidBrush(accent_col)
                        u32.FrameRect(hdc, ctypes.byref(rc), border_brush)
                        # Small colored status bar on left edge
                        dot_rc = _RECT(left=5, top=8, right=9, bottom=17)
                        u32.FillRect(hdc, ctypes.byref(dot_rc), border_brush)
                        g32.DeleteObject(border_brush)

                        g32.SetBkMode(hdc, TRANSPARENT_BK)
                        flags = DT_LEFT | DT_SINGLELINE | DT_VCENTER | DT_END_ELLIPSIS | DT_NOPREFIX

                        old_font = g32.SelectObject(hdc, title_font)
                        g32.SetTextColor(hdc, _hex_to_colorref("#edf2ff"))
                        rc_title = _RECT(left=14, top=3, right=rc.right - 6, bottom=21)
                        u32.DrawTextW(hdc, state["headline"], -1, ctypes.byref(rc_title), flags)

                        g32.SelectObject(hdc, sub_font)
                        g32.SetTextColor(hdc, _hex_to_colorref("#9aa7cc"))
                        rc_sub = _RECT(left=14, top=20, right=rc.right - 6, bottom=rc.bottom - 3)
                        u32.DrawTextW(hdc, state["detail"], -1, ctypes.byref(rc_sub), flags)

                        if old_font:
                            g32.SelectObject(hdc, old_font)
                        u32.EndPaint(hwnd, ctypes.byref(ps))
                    return 0

                if msg == WM_CLOSE:
                    u32.ShowWindow(hwnd, SW_HIDE)
                    u32.DestroyWindow(hwnd)
                    return 0

                if msg == WM_DESTROY:
                    u32.KillTimer(hwnd, 1)
                    u32.PostQuitMessage(0)
                    return 0

                return int(u32.DefWindowProcW(hwnd, msg, wparam, lparam))

            wnd_proc_cb = WNDPROC(_wnd_proc)
            hinst = k32.GetModuleHandleW(None)
            cls_name = f"PPHudOverlayCls_{os.getpid()}_{id(self)}"
            wc = _WNDCLASSEXW()
            wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
            wc.lpfnWndProc = wnd_proc_cb
            wc.hInstance = hinst
            wc.lpszClassName = cls_name
            u32.RegisterClassExW(ctypes.byref(wc))

            sw = u32.GetSystemMetrics(0)
            sh = u32.GetSystemMetrics(1)
            x, y, w, h = self._compute_bounds(sw, sh)
            ex_style = WS_EX_TOPMOST | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
            hwnd = u32.CreateWindowExW(
                ex_style, cls_name, HUD_TITLE, WS_POPUP, x, y, w, h, None, None, hinst, None
            )
            if not hwnd:
                g32.DeleteObject(bg_brush)
                g32.DeleteObject(title_font)
                g32.DeleteObject(sub_font)
                u32.UnregisterClassW(cls_name, hinst)
                return

            self._hwnd = int(hwnd)
            u32.SetLayeredWindowAttributes(hwnd, 0, HUD_ALPHA, LWA_ALPHA)
            if self.enabled:
                u32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
                state["visible"] = True
            else:
                u32.ShowWindow(hwnd, SW_HIDE)
                state["visible"] = False

            # Fast 220ms native Win32 timer (also checks _stop_event reliably!)
            u32.SetTimer(hwnd, 1, 220, None)

            msg = wintypes.MSG()
            while not self._stop_event.is_set():
                ret = u32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret <= 0:
                    break
                u32.TranslateMessage(ctypes.byref(msg))
                u32.DispatchMessageW(ctypes.byref(msg))

            self._hwnd = 0
            g32.DeleteObject(bg_brush)
            g32.DeleteObject(title_font)
            g32.DeleteObject(sub_font)
            u32.UnregisterClassW(cls_name, hinst)
        except Exception:
            self._hwnd = 0
