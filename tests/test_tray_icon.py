"""Unit & real Windows Win32 tests for System Tray icon and Hide-to-Tray / Right-Click Open."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest import mock

from petit_assistant.companion.db import CompanionDB
from petit_assistant.config import ConfigManager
from petit_assistant.core.desktop_app import APP_PROFILE_DIRNAME, DesktopAppLauncher
from petit_assistant.core.tray_icon import (
    MENU_ID_EXIT,
    MENU_ID_HIDE,
    MENU_ID_OPEN,
    MENU_ID_STOP_BOT,
    WM_COMMAND,
    SystemTrayIcon,
    _build_planet_rgba_pixels,
)
from petit_assistant.tasks.runner import TaskOrchestrator
from petit_assistant.web.server import AssistantWebApp


class _DummyProc:
    def __init__(self, pid: int = 51234) -> None:
        self.pid = pid
        self.returncode: int | None = None

    def poll(self) -> int | None:
        return self.returncode


class TestSystemTrayIcon(unittest.TestCase):
    def test_planet_icon_pixels_have_expected_size_and_alpha(self) -> None:
        px = _build_planet_rgba_pixels(32)
        self.assertEqual(len(px), 32 * 32 * 4)
        # Corner (0,0) is transparent; center (16,16) is opaque warm planet core
        self.assertEqual(px[3], 0)
        center_idx = (16 * 32 + 16) * 4
        self.assertEqual(px[center_idx + 3], 255)

    def test_menu_commands_invoke_callbacks(self) -> None:
        ev_open = threading.Event()
        ev_hide = threading.Event()
        ev_stop = threading.Event()
        ev_exit = threading.Event()
        tray = SystemTrayIcon(
            on_open=ev_open.set,
            on_hide=ev_hide.set,
            on_stop_bot=ev_stop.set,
            on_exit=ev_exit.set,
        )
        self.assertTrue(tray.handle_menu_command(MENU_ID_OPEN))
        self.assertTrue(ev_open.wait(timeout=1.0))
        self.assertTrue(tray.handle_menu_command(MENU_ID_HIDE))
        self.assertTrue(ev_hide.wait(timeout=1.0))
        self.assertTrue(tray.handle_menu_command(MENU_ID_STOP_BOT))
        self.assertTrue(ev_stop.wait(timeout=1.0))
        self.assertTrue(tray.handle_menu_command(MENU_ID_EXIT))
        self.assertTrue(ev_exit.wait(timeout=1.0))
        self.assertFalse(tray.handle_menu_command(9999))

    def test_desktop_launcher_hide_to_tray_and_show_from_tray(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shutdown_called = threading.Event()
            proc1 = _DummyProc(pid=70001)
            proc2 = _DummyProc(pid=70002)

            launcher = DesktopAppLauncher(
                url="http://127.0.0.1:8765",
                profile_dir=root / "data" / APP_PROFILE_DIRNAME,
                logs_dir=root / "logs",
                browser_exe="/fake/msedge.exe",
                on_window_closed=shutdown_called.set,
            )

            with (
                mock.patch("petit_assistant.core.desktop_app.IS_WINDOWS", False),
                mock.patch("petit_assistant.core.desktop_app.cleanup_profile_processes"),
                mock.patch("petit_assistant.core.desktop_app._kill_pid_tree"),
                mock.patch("petit_assistant.core.desktop_app._post_close_app_windows"),
                mock.patch("petit_assistant.core.desktop_app.subprocess.Popen", side_effect=[proc1, proc2]) as mock_popen,
            ):
                self.assertTrue(launcher.launch())
                self.assertFalse(launcher.is_hidden_in_tray)

                # Hide to tray closes window cleanly WITHOUT triggering shutdown
                launcher.hide_to_tray()
                self.assertTrue(launcher.is_hidden_in_tray)
                self.assertFalse(shutdown_called.is_set())

                # Right-click Tray -> Open relaunches dashboard window cleanly
                self.assertTrue(launcher.show_from_tray())
                self.assertFalse(launcher.is_hidden_in_tray)
                self.assertEqual(mock_popen.call_count, 2)
                launcher.close_all()

    def test_web_api_hide_to_tray_endpoint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = ConfigManager(user_path=Path(tmp) / "user_config.json")
            db = CompanionDB(Path(tmp) / "companion.db")
            orch = TaskOrchestrator(cfg, companion_db=db, use_mock=True)
            hid_evt = threading.Event()
            app = AssistantWebApp(cfg, db, orch, on_hide_to_tray=hid_evt.set)

            code, ctype, raw = app.handle_request("POST", "/api/system/hide-to-tray", b"{}")
            self.assertEqual(code, 200)
            self.assertIn("application/json", ctype)
            data = json.loads(raw.decode("utf-8"))
            self.assertTrue(data["ok"])
            self.assertTrue(data["hidden"])
            self.assertTrue(hid_evt.wait(timeout=1.5))

    @unittest.skipUnless(sys.platform == "win32", "Windows-only real Win32 SystemTrayIcon lifecycle test")
    def test_windows_real_win32_tray_window_and_open_command(self) -> None:
        import ctypes
        from ctypes import wintypes

        opened_evt = threading.Event()
        tray = SystemTrayIcon(on_open=opened_evt.set)
        try:
            tray.start()
            # Even in headless CI without Explorer shell, hidden HWND & GDI HICON must initialize cleanly!
            self.assertGreater(tray._hwnd, 0)
            self.assertGreater(tray._hicon, 0)

            ctypes.windll.user32.PostMessageW(
                wintypes.HWND(tray._hwnd),
                WM_COMMAND,
                wintypes.WPARAM(MENU_ID_OPEN),
                wintypes.LPARAM(0),
            )
            self.assertTrue(opened_evt.wait(timeout=2.0))
        finally:
            tray.stop()
            self.assertEqual(tray._hwnd, 0)


if __name__ == "__main__":
    unittest.main()
