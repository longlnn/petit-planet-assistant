"""Standalone Desktop App window launcher & full process-tree teardown for Windows."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from typing import Callable

IS_WINDOWS = sys.platform == "win32"
CREATE_NO_WINDOW = 0x08000000

APP_PROFILE_DIRNAME = "pp_app_profile"
# Unique markers present in our HTML <title> ("PP Companion — Petit Planet Assistant")
# so we never accidentally match VS Code, Explorer, or terminal windows.
APP_WINDOW_TITLE_MARKERS = ("pp companion", "petit planet assistant")

SW_SHOW = 5
SW_RESTORE = 9
WM_CLOSE = 0x0010


def find_app_browser_exe() -> str | None:
    """Locate a Chromium-based browser on Windows that supports standalone --app mode."""
    if not IS_WINDOWS:
        return None

    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    local_app = os.environ.get("LOCALAPPDATA", "")

    candidates = [
        # Microsoft Edge (pre-installed on Windows 10/11)
        Path(pf86) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        Path(pf) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        Path(local_app) / "Microsoft" / "Edge" / "Application" / "msedge.exe" if local_app else Path(),
        # Google Chrome
        Path(pf) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(pf86) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(local_app) / "Google" / "Chrome" / "Application" / "chrome.exe" if local_app else Path(),
        # Brave
        Path(pf) / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe",
        Path(local_app) / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe" if local_app else Path(),
    ]
    for path in candidates:
        try:
            if path and str(path) not in ("", ".") and path.is_file():
                return str(path)
        except OSError:
            continue

    for binary in ("msedge", "chrome", "brave"):
        found = shutil.which(binary)
        if found:
            return found
    return None


def build_app_launch_cmd(
    browser_exe: str,
    url: str,
    profile_dir: Path,
    *,
    width: int = 1200,
    height: int = 780,
) -> list[str]:
    """Build Chromium/Edge standalone desktop app command with an isolated profile."""
    return [
        browser_exe,
        f"--app={url}",
        f"--user-data-dir={profile_dir}",
        f"--window-size={int(width)},{int(height)}",
        "--new-window",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-extensions",
        "--disable-sync",
        "--disable-background-mode",
        "--disable-features=msEdgeSidebarV2",
    ]


def _find_app_hwnds(title_markers: tuple[str, ...] = APP_WINDOW_TITLE_MARKERS) -> list[int]:
    """Find visible top-level Win32 HWNDs belonging to the Petit Planet Assistant UI."""
    if not IS_WINDOWS:
        return []
    user32 = ctypes.windll.user32
    found: list[int] = []
    markers = tuple(m.lower() for m in title_markers if m)

    enum_proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _cb(hwnd: int, _lparam: int) -> bool:
        try:
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value.strip()
            low = title.lower()
            if any(m in low for m in markers):
                # Never match our own stop_windows console or editor windows
                if "stop all" in low or "visual studio" in low or "powershell" in low:
                    return True
                found.append(int(hwnd))
        except Exception:
            pass
        return True

    try:
        user32.EnumWindows(enum_proc_type(_cb), 0)
    except Exception:
        pass
    return found


def focus_existing_app_window() -> bool:
    """Bring an already-open standalone app window to the foreground on Windows."""
    if not IS_WINDOWS:
        return False
    hwnds = _find_app_hwnds()
    if not hwnds:
        return False
    user32 = ctypes.windll.user32
    hwnd = hwnds[0]
    try:
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, SW_RESTORE)
        else:
            user32.ShowWindow(hwnd, SW_SHOW)
        user32.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False


def _post_close_app_windows() -> None:
    """Politely ask visible app windows to close via WM_CLOSE."""
    if not IS_WINDOWS:
        return
    user32 = ctypes.windll.user32
    for hwnd in _find_app_hwnds():
        try:
            user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
        except Exception:
            pass


def _kill_pid_tree(pid: int) -> None:
    """Force-terminate a PID and all of its child processes without flashing a console."""
    if pid <= 0:
        return
    if IS_WINDOWS:
        try:
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=CREATE_NO_WINDOW,
                timeout=3.0,
                check=False,
            )
        except Exception:
            pass
    else:
        try:
            os.kill(pid, 15)
        except Exception:
            pass


def cleanup_profile_processes(profile_marker: str = APP_PROFILE_DIRNAME) -> None:
    """Terminate ONLY Chromium/Edge processes using our isolated app profile directory."""
    if not IS_WINDOWS or not profile_marker:
        return
    safe_marker = profile_marker.replace("'", "")
    ps_cmd = (
        "Get-CimInstance Win32_Process | "
        f"Where-Object {{ $_.CommandLine -like '*{safe_marker}*' }} | "
        "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
    )
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps_cmd],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=CREATE_NO_WINDOW,
            timeout=4.0,
            check=False,
        )
    except Exception:
        pass


class DesktopAppLauncher:
    """Manages opening the Dashboard as a standalone desktop window and closing it cleanly."""

    def __init__(
        self,
        url: str,
        *,
        profile_dir: Path,
        logs_dir: Path,
        on_window_closed: Callable[[], None] | None = None,
        browser_exe: str | None = None,
        prefer_browser_tab: bool = False,
        width: int = 1200,
        height: int = 780,
    ) -> None:
        self.url = url
        self.profile_dir = Path(profile_dir)
        self.logs_dir = Path(logs_dir)
        self._on_window_closed = on_window_closed
        self._explicit_browser_exe = browser_exe
        self._prefer_browser_tab = prefer_browser_tab
        self.width = int(width)
        self.height = int(height)

        self._proc: subprocess.Popen | None = None
        self._is_standalone = False
        self._hidden_in_tray = False
        self._stop_monitor = threading.Event()
        self._monitor_thread: threading.Thread | None = None
        self._lock = threading.Lock()

    @property
    def is_standalone(self) -> bool:
        return self._is_standalone

    @property
    def is_hidden_in_tray(self) -> bool:
        return self._hidden_in_tray

    @property
    def ui_pid_file(self) -> Path:
        return self.logs_dir / "ui.pid"

    def launch(self) -> bool:
        """Launch standalone desktop app window (falls back to default browser if unavailable).

        Returns True if launched in standalone app mode, False if opened in a normal browser tab.
        """
        with self._lock:
            exe = None if self._prefer_browser_tab else (self._explicit_browser_exe or find_app_browser_exe())
            if exe:
                try:
                    self.profile_dir.mkdir(parents=True, exist_ok=True)
                    self.logs_dir.mkdir(parents=True, exist_ok=True)
                    # Clean any orphaned app-window helper from a previous crash before starting fresh
                    cleanup_profile_processes(self.profile_dir.name)
                    cmd = build_app_launch_cmd(
                        exe,
                        self.url,
                        self.profile_dir,
                        width=self.width,
                        height=self.height,
                    )
                    kwargs: dict[str, object] = {
                        "stdout": subprocess.DEVNULL,
                        "stderr": subprocess.DEVNULL,
                    }
                    if IS_WINDOWS:
                        kwargs["creationflags"] = CREATE_NO_WINDOW
                    self._proc = subprocess.Popen(cmd, **kwargs)  # type: ignore[arg-type]
                    self._is_standalone = True
                    self._hidden_in_tray = False
                    try:
                        self.ui_pid_file.write_text(str(self._proc.pid), encoding="utf-8")
                    except OSError:
                        pass
                    self._start_monitor()
                    return True
                except Exception:
                    self._proc = None
                    self._is_standalone = False

            # Fallback: open in default browser
            self._is_standalone = False
            try:
                webbrowser.open(self.url)
            except Exception:
                pass
            return False

    def _start_monitor(self) -> None:
        if self._on_window_closed is None:
            return
        self._stop_monitor.clear()
        self._monitor_thread = threading.Thread(
            target=self._watch_app_window,
            name="pp-desktop-window-watch",
            daemon=True,
        )
        self._monitor_thread.start()

    def _watch_app_window(self) -> None:
        """Auto-shutdown the backend + HUD the moment the user closes the standalone app window."""
        start_ts = time.monotonic()
        seen_window = False
        missing_streak = 0

        while not self._stop_monitor.is_set():
            time.sleep(0.45)
            if self._stop_monitor.is_set():
                return

            elapsed = time.monotonic() - start_ts
            proc = self._proc
            proc_exited = proc is not None and (proc.poll() is not None)
            has_win = bool(_find_app_hwnds()) if IS_WINDOWS else (not proc_exited)

            if has_win:
                seen_window = True
                missing_streak = 0
                continue

            if seen_window:
                # App window was open and has now been closed by the user (X button / Alt+F4).
                # Note: minimizing keeps IsWindowVisible() == True on Windows, so minimizing won't trigger this.
                missing_streak += 1
                if missing_streak >= 2:
                    if not self._stop_monitor.is_set() and self._on_window_closed is not None:
                        self._on_window_closed()
                    return
            elif proc_exited and elapsed >= 3.0:
                if not self._stop_monitor.is_set() and self._on_window_closed is not None:
                    self._on_window_closed()
                return
            elif elapsed >= 15.0:
                # Window never matched our title marker; stop watching without false exit.
                return

    def hide_to_tray(self) -> None:
        """Hide the standalone dashboard window into the Windows System Tray without stopping the backend."""
        self._hidden_in_tray = True
        self.close_all()

    def show_from_tray(self) -> bool:
        """Reopen or bring forward the dashboard window when the user clicks Tray -> Open."""
        self._hidden_in_tray = False
        if IS_WINDOWS and focus_existing_app_window():
            return True
        return self.launch()

    def close_all(self) -> None:
        """Close & end-task the standalone app window and all of its isolated helper processes."""
        self._stop_monitor.set()
        with self._lock:
            proc = self._proc
            was_standalone = self._is_standalone
            self._proc = None

        pid_to_kill: int | None = proc.pid if proc is not None else None
        if pid_to_kill is None and self.ui_pid_file.exists():
            try:
                pid_to_kill = int(self.ui_pid_file.read_text(encoding="utf-8").strip())
            except Exception:
                pid_to_kill = None

        if was_standalone:
            _post_close_app_windows()
            time.sleep(0.12)

        if pid_to_kill is not None:
            _kill_pid_tree(pid_to_kill)

        if was_standalone or pid_to_kill is not None:
            cleanup_profile_processes(self.profile_dir.name)

        try:
            if self.ui_pid_file.exists():
                self.ui_pid_file.unlink()
        except OSError:
            pass
