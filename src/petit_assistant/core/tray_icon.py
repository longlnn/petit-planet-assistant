"""Native Win32 System Tray icon (`Shell_NotifyIconW`) with right-click Open / Hide / Exit menu.

Zero external dependencies (no pystray / Tkinter / PyQt), 64-bit ctypes-safe, clean teardown
(`NIM_DELETE`), Explorer restart recovery (`TaskbarCreated`), and non-Windows no-op fallback.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import sys
import threading
import time
from typing import Callable

IS_WINDOWS = sys.platform == "win32"

WM_NULL = 0x0000
WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_COMMAND = 0x0111
WM_USER = 0x0400
WM_TRAYICON = WM_USER + 42

WM_RBUTTONUP = 0x0205
WM_CONTEXTMENU = 0x007B

NIM_ADD = 0x00000000
NIM_MODIFY = 0x00000001
NIM_DELETE = 0x00000002

NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004
NIF_INFO = 0x00000010
NIIF_INFO = 0x00000001

MF_STRING = 0x00000000
MF_SEPARATOR = 0x00000800
TPM_LEFTALIGN = 0x0000
TPM_BOTTOMALIGN = 0x0020
TPM_RIGHTBUTTON = 0x0002
TPM_RETURNCMD = 0x0100

IDI_APPLICATION = 32512

MENU_ID_OPEN = 1001
MENU_ID_HIDE = 1002
MENU_ID_STOP_BOT = 1003
MENU_ID_EXIT = 1004


def _build_planet_rgba_pixels(size: int = 32) -> bytes:
    """Render a crisp 32x32 BGRA planet-badge icon in pure Python (no Pillow/file dependency)."""
    buf = bytearray(size * size * 4)
    cx = (size - 1) * 0.5
    cy = (size - 1) * 0.5
    r_outer = size * 0.45
    r_inner = size * 0.31

    for y in range(size):
        for x in range(size):
            dx = x - cx
            dy = y - cy
            dist = (dx * dx + dy * dy) ** 0.5
            idx = (y * size + x) * 4

            # Tilted ring ellipse behind/across the planet
            rx = dx * 0.86 + dy * 0.50
            ry = -dx * 0.50 + dy * 0.86
            ring_d = ((rx / (size * 0.46)) ** 2 + (ry / (size * 0.14)) ** 2) ** 0.5
            on_ring = 0.80 <= ring_d <= 1.12 and (ry > -1.0 or dist > r_inner)

            if dist <= r_inner:
                # Warm golden-amber Petit Planet core (BGRA)
                t = max(0.0, min(1.0, (dx + dy) / (size * 0.65) + 0.5))
                b = int(78 + (1.0 - t) * 52)
                g = int(172 + (1.0 - t) * 58)
                r = int(235 + (1.0 - t) * 18)
                buf[idx : idx + 4] = bytes((b, g, r, 255))
            elif on_ring:
                # Bright cream-gold planetary ring
                buf[idx : idx + 4] = bytes((190, 236, 252, 255))
            elif dist <= r_outer:
                # Cozy dark espresso-teal circular badge backing
                buf[idx : idx + 4] = bytes((68, 56, 46, 245))
            else:
                buf[idx : idx + 4] = bytes((0, 0, 0, 0))
    return bytes(buf)


class SystemTrayIcon:
    """Windows System Tray controller with right-click Open / Hide / Stop / Exit menu."""

    def __init__(
        self,
        *,
        on_open: Callable[[], None] | None = None,
        on_hide: Callable[[], None] | None = None,
        on_stop_bot: Callable[[], None] | None = None,
        on_exit: Callable[[], None] | None = None,
        tooltip: str = "Petit Planet Assistant (Nhấp phải -> Open)",
    ) -> None:
        self._on_open = on_open
        self._on_hide = on_hide
        self._on_stop_bot = on_stop_bot
        self._on_exit = on_exit
        self.tooltip = tooltip[:126]

        self._thread: threading.Thread | None = None
        self._ready_evt = threading.Event()
        self._stop_evt = threading.Event()
        self._hwnd: int = 0
        self._hicon: int = 0
        self._custom_hicon: bool = False
        self._wndproc_ref: object | None = None
        self._class_name = f"PetitPlanetTrayWnd_{id(self)}"
        self._active = False

    @property
    def is_active(self) -> bool:
        return bool(self._active and self._hwnd)

    def handle_menu_command(self, cmd_id: int) -> bool:
        """Dispatch a tray menu command ID (also directly unit-testable on all OSes)."""
        if cmd_id == MENU_ID_OPEN:
            if self._on_open is not None:
                threading.Thread(target=self._on_open, name="pp-tray-open", daemon=True).start()
            return True
        if cmd_id == MENU_ID_HIDE:
            if self._on_hide is not None:
                threading.Thread(target=self._on_hide, name="pp-tray-hide", daemon=True).start()
            return True
        if cmd_id == MENU_ID_STOP_BOT:
            if self._on_stop_bot is not None:
                threading.Thread(target=self._on_stop_bot, name="pp-tray-stop-bot", daemon=True).start()
            return True
        if cmd_id == MENU_ID_EXIT:
            if self._on_exit is not None:
                threading.Thread(target=self._on_exit, name="pp-tray-exit", daemon=True).start()
            return True
        return False

    def start(self) -> bool:
        """Start the Win32 system tray icon thread (no-op outside Windows)."""
        if not IS_WINDOWS:
            return False
        if self._thread and self._thread.is_alive():
            return self.is_active
        self._stop_evt.clear()
        self._ready_evt.clear()
        self._thread = threading.Thread(target=self._win32_main, name="pp-system-tray", daemon=True)
        self._thread.start()
        self._ready_evt.wait(timeout=3.0)
        return self.is_active

    def show_balloon(self, title: str, message: str) -> bool:
        """Show a subtle Windows tray notification balloon (e.g. when hidden to tray)."""
        if not IS_WINDOWS or not self._hwnd or not self._active:
            return False
        try:
            shell32 = ctypes.windll.shell32
            nid = self._make_nid(NIF_INFO)
            nid.szInfoTitle = str(title)[:63]
            nid.szInfo = str(message)[:255]
            nid.dwInfoFlags = NIIF_INFO
            return bool(shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid)))
        except Exception:
            return False

    def stop(self) -> None:
        """Remove tray icon cleanly (`NIM_DELETE`) and stop Win32 message loop."""
        self._stop_evt.set()
        if IS_WINDOWS and self._hwnd:
            try:
                ctypes.windll.user32.PostMessageW(wintypes.HWND(self._hwnd), WM_CLOSE, 0, 0)
            except Exception:
                pass
        if self._thread and self._thread.is_alive() and self._thread is not threading.current_thread():
            self._thread.join(timeout=1.5)
        self._active = False
        self._hwnd = 0

    def _make_nid(self, flags: int) -> object:
        class GUID(ctypes.Structure):
            _fields_ = [
                ("Data1", wintypes.DWORD),
                ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8),
            ]

        class NOTIFYICONDATAW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("hWnd", wintypes.HWND),
                ("uID", wintypes.UINT),
                ("uFlags", wintypes.UINT),
                ("uCallbackMessage", wintypes.UINT),
                ("hIcon", wintypes.HICON),
                ("szTip", wintypes.WCHAR * 128),
                ("dwState", wintypes.DWORD),
                ("dwStateMask", wintypes.DWORD),
                ("szInfo", wintypes.WCHAR * 256),
                ("uVersion", wintypes.UINT),
                ("szInfoTitle", wintypes.WCHAR * 64),
                ("dwInfoFlags", wintypes.DWORD),
                ("guidItem", GUID),
                ("hBalloonIcon", wintypes.HICON),
            ]

        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self._hwnd
        nid.uID = 1
        nid.uFlags = flags
        nid.uCallbackMessage = WM_TRAYICON
        nid.hIcon = self._hicon
        nid.szTip = self.tooltip[:126]
        return nid

    def _create_win32_icon(self) -> tuple[int, bool]:
        """Build a 32x32 ARGB HICON via GDI CreateIconIndirect (falls back to default app icon)."""
        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32
        size = 32
        try:
            class BITMAPV5HEADER(ctypes.Structure):
                _fields_ = [
                    ("bV5Size", wintypes.DWORD),
                    ("bV5Width", wintypes.LONG),
                    ("bV5Height", wintypes.LONG),
                    ("bV5Planes", wintypes.WORD),
                    ("bV5BitCount", wintypes.WORD),
                    ("bV5Compression", wintypes.DWORD),
                    ("bV5SizeImage", wintypes.DWORD),
                    ("bV5XPelsPerMeter", wintypes.LONG),
                    ("bV5YPelsPerMeter", wintypes.LONG),
                    ("bV5ClrUsed", wintypes.DWORD),
                    ("bV5ClrImportant", wintypes.DWORD),
                    ("bV5RedMask", wintypes.DWORD),
                    ("bV5GreenMask", wintypes.DWORD),
                    ("bV5BlueMask", wintypes.DWORD),
                    ("bV5AlphaMask", wintypes.DWORD),
                    ("bV5CSType", wintypes.DWORD),
                    ("bV5Endpoints", ctypes.c_byte * 36),
                    ("bV5GammaRed", wintypes.DWORD),
                    ("bV5GammaGreen", wintypes.DWORD),
                    ("bV5GammaBlue", wintypes.DWORD),
                    ("bV5Intent", wintypes.DWORD),
                    ("bV5ProfileData", wintypes.DWORD),
                    ("bV5ProfileSize", wintypes.DWORD),
                    ("bV5Reserved", wintypes.DWORD),
                ]

            class ICONINFO(ctypes.Structure):
                _fields_ = [
                    ("fIcon", wintypes.BOOL),
                    ("xHotspot", wintypes.DWORD),
                    ("yHotspot", wintypes.DWORD),
                    ("hbmMask", wintypes.HBITMAP),
                    ("hbmColor", wintypes.HBITMAP),
                ]

            gdi32.CreateDIBSection.argtypes = [
                wintypes.HDC,
                ctypes.c_void_p,
                wintypes.UINT,
                ctypes.POINTER(ctypes.c_void_p),
                wintypes.HANDLE,
                wintypes.DWORD,
            ]
            gdi32.CreateDIBSection.restype = wintypes.HBITMAP
            gdi32.CreateBitmap.argtypes = [ctypes.c_int, ctypes.c_int, wintypes.UINT, wintypes.UINT, ctypes.c_void_p]
            gdi32.CreateBitmap.restype = wintypes.HBITMAP
            gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
            gdi32.DeleteObject.restype = wintypes.BOOL
            user32.CreateIconIndirect.argtypes = [ctypes.POINTER(ICONINFO)]
            user32.CreateIconIndirect.restype = wintypes.HICON

            bi = BITMAPV5HEADER()
            bi.bV5Size = ctypes.sizeof(BITMAPV5HEADER)
            bi.bV5Width = size
            bi.bV5Height = -size  # top-down DIB
            bi.bV5Planes = 1
            bi.bV5BitCount = 32
            bi.bV5Compression = 3  # BI_BITFIELDS
            bi.bV5RedMask = 0x00FF0000
            bi.bV5GreenMask = 0x0000FF00
            bi.bV5BlueMask = 0x000000FF
            bi.bV5AlphaMask = 0xFF000000

            bits_ptr = ctypes.c_void_p()
            hbm_color = gdi32.CreateDIBSection(None, ctypes.byref(bi), 0, ctypes.byref(bits_ptr), None, 0)
            if not hbm_color or not bits_ptr.value:
                raise OSError("CreateDIBSection failed")

            pixels = _build_planet_rgba_pixels(size)
            ctypes.memmove(bits_ptr.value, pixels, len(pixels))
            hbm_mask = gdi32.CreateBitmap(size, size, 1, 1, None)

            ii = ICONINFO()
            ii.fIcon = True
            ii.hbmMask = hbm_mask
            ii.hbmColor = hbm_color
            hicon = user32.CreateIconIndirect(ctypes.byref(ii))
            gdi32.DeleteObject(hbm_color)
            if hbm_mask:
                gdi32.DeleteObject(hbm_mask)
            if hicon:
                return int(hicon), True
        except Exception:
            pass

        user32.LoadIconW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
        user32.LoadIconW.restype = wintypes.HICON
        fallback = user32.LoadIconW(None, ctypes.c_void_p(IDI_APPLICATION))
        return int(fallback or 0), False

    def _show_context_menu(self, hwnd: int) -> None:
        user32 = ctypes.windll.user32
        user32.CreatePopupMenu.restype = wintypes.HMENU
        user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
        user32.AppendMenuW.restype = wintypes.BOOL
        user32.SetMenuDefaultItem.argtypes = [wintypes.HMENU, wintypes.UINT, wintypes.UINT]
        user32.SetMenuDefaultItem.restype = wintypes.BOOL
        user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
        user32.GetCursorPos.restype = wintypes.BOOL
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.SetForegroundWindow.restype = wintypes.BOOL
        user32.TrackPopupMenu.argtypes = [
            wintypes.HMENU,
            wintypes.UINT,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.HWND,
            ctypes.c_void_p,
        ]
        user32.TrackPopupMenu.restype = wintypes.BOOL
        user32.DestroyMenu.argtypes = [wintypes.HMENU]
        user32.DestroyMenu.restype = wintypes.BOOL
        user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.PostMessageW.restype = wintypes.BOOL

        hmenu = user32.CreatePopupMenu()
        if not hmenu:
            return
        try:
            user32.AppendMenuW(hmenu, MF_STRING, MENU_ID_OPEN, "Open — Mở bảng hệ thống")
            user32.AppendMenuW(hmenu, MF_STRING, MENU_ID_HIDE, "Ẩn xuống khay")
            user32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)
            user32.AppendMenuW(hmenu, MF_STRING, MENU_ID_STOP_BOT, "Dừng bot khẩn cấp (F12)")
            user32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)
            user32.AppendMenuW(hmenu, MF_STRING, MENU_ID_EXIT, "Exit — Tắt hẳn ứng dụng")
            user32.SetMenuDefaultItem(hmenu, MENU_ID_OPEN, 0)

            pt = wintypes.POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            user32.SetForegroundWindow(hwnd)
            cmd = int(
                user32.TrackPopupMenu(
                    hmenu,
                    TPM_LEFTALIGN | TPM_BOTTOMALIGN | TPM_RIGHTBUTTON | TPM_RETURNCMD,
                    pt.x,
                    pt.y,
                    0,
                    hwnd,
                    None,
                )
            )
            user32.PostMessageW(hwnd, WM_NULL, 0, 0)
            if cmd:
                self.handle_menu_command(cmd)
        finally:
            user32.DestroyMenu(hmenu)

    def _win32_main(self) -> None:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        shell32 = ctypes.windll.shell32

        LRESULT = ctypes.c_ssize_t
        WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

        user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.DefWindowProcW.restype = LRESULT
        user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
        user32.RegisterWindowMessageW.restype = wintypes.UINT
        user32.DestroyWindow.argtypes = [wintypes.HWND]
        user32.DestroyWindow.restype = wintypes.BOOL
        user32.DestroyIcon.argtypes = [wintypes.HICON]
        user32.DestroyIcon.restype = wintypes.BOOL
        user32.PostQuitMessage.argtypes = [ctypes.c_int]
        user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
        user32.GetMessageW.restype = wintypes.BOOL
        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetModuleHandleW.restype = wintypes.HMODULE
        shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.c_void_p]
        shell32.Shell_NotifyIconW.restype = wintypes.BOOL

        taskbar_created_msg = int(user32.RegisterWindowMessageW("TaskbarCreated"))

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

        user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
        user32.RegisterClassExW.restype = wintypes.ATOM
        user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
        user32.UnregisterClassW.restype = wintypes.BOOL
        user32.CreateWindowExW.argtypes = [
            wintypes.DWORD,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.DWORD,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.HWND,
            wintypes.HMENU,
            wintypes.HINSTANCE,
            wintypes.LPVOID,
        ]
        user32.CreateWindowExW.restype = wintypes.HWND

        def _add_tray_icon() -> bool:
            if not self._hwnd:
                return False
            nid = self._make_nid(NIF_MESSAGE | NIF_ICON | NIF_TIP)
            return bool(shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)))

        def _remove_tray_icon() -> None:
            if not self._hwnd:
                return
            try:
                nid = self._make_nid(0)
                shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
            except Exception:
                pass

        def _wndproc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
            if msg == WM_TRAYICON:
                ev = lparam & 0xFFFF
                # Strictly open popup menu on right-click; user clicks "Open" to show dashboard
                if ev in (WM_RBUTTONUP, WM_CONTEXTMENU):
                    self._show_context_menu(hwnd)
                    return 0
            elif msg == WM_COMMAND:
                cmd_id = wparam & 0xFFFF
                if self.handle_menu_command(cmd_id):
                    return 0
            elif taskbar_created_msg and msg == taskbar_created_msg:
                _add_tray_icon()
                return 0
            elif msg == WM_CLOSE:
                _remove_tray_icon()
                user32.DestroyWindow(hwnd)
                return 0
            elif msg == WM_DESTROY:
                _remove_tray_icon()
                user32.PostQuitMessage(0)
                return 0
            return int(user32.DefWindowProcW(hwnd, msg, wparam, lparam))

        hinst = kernel32.GetModuleHandleW(None)
        self._wndproc_ref = WNDPROC(_wndproc)
        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = hinst
        wc.lpszClassName = self._class_name

        atom = user32.RegisterClassExW(ctypes.byref(wc))
        if not atom:
            self._ready_evt.set()
            return

        hwnd = user32.CreateWindowExW(
            0,
            self._class_name,
            "PetitPlanetTrayHost",
            0,
            0,
            0,
            0,
            0,
            None,
            None,
            hinst,
            None,
        )
        if not hwnd:
            user32.UnregisterClassW(self._class_name, hinst)
            self._ready_evt.set()
            return

        self._hwnd = int(hwnd)
        self._hicon, self._custom_hicon = self._create_win32_icon()
        self._active = _add_tray_icon()
        self._ready_evt.set()

        msg = wintypes.MSG()
        while not self._stop_evt.is_set():
            ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if ret <= 0:
                break
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

        _remove_tray_icon()
        self._active = False
        if self._custom_hicon and self._hicon:
            try:
                user32.DestroyIcon(self._hicon)
            except Exception:
                pass
        self._hicon = 0
        self._hwnd = 0
        try:
            user32.UnregisterClassW(self._class_name, hinst)
        except Exception:
            pass
