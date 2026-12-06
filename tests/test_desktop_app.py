"""Unit tests for standalone Desktop App window launcher & full teardown."""

from __future__ import annotations

from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock

from petit_assistant.core.desktop_app import (
    APP_PROFILE_DIRNAME,
    DesktopAppLauncher,
    build_app_launch_cmd,
)


class _DummyProc:
    def __init__(self, pid: int = 43210) -> None:
        self.pid = pid
        self.returncode: int | None = None

    def poll(self) -> int | None:
        return self.returncode


class TestDesktopAppLauncher(unittest.TestCase):
    def test_build_app_launch_cmd_uses_isolated_profile_and_app_mode(self) -> None:
        profile = Path("/tmp") / APP_PROFILE_DIRNAME
        cmd = build_app_launch_cmd(
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            "http://127.0.0.1:8765",
            profile,
            width=1200,
            height=780,
        )
        self.assertEqual(cmd[0], r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
        self.assertIn("--app=http://127.0.0.1:8765", cmd)
        self.assertIn(f"--user-data-dir={profile}", cmd)
        self.assertIn("--window-size=1200,780", cmd)
        self.assertIn("--new-window", cmd)
        self.assertIn("--disable-background-mode", cmd)

    def test_standalone_launch_writes_ui_pid_and_close_all_cleans_up(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            profile_dir = root / "data" / APP_PROFILE_DIRNAME
            logs_dir = root / "logs"
            dummy_proc = _DummyProc(pid=54321)

            launcher = DesktopAppLauncher(
                url="http://127.0.0.1:8765",
                profile_dir=profile_dir,
                logs_dir=logs_dir,
                browser_exe="/fake/msedge.exe",
                on_window_closed=None,
            )

            with (
                mock.patch("petit_assistant.core.desktop_app.cleanup_profile_processes") as mock_clean,
                mock.patch("petit_assistant.core.desktop_app.subprocess.Popen", return_value=dummy_proc) as mock_popen,
                mock.patch("petit_assistant.core.desktop_app._kill_pid_tree") as mock_kill_pid,
                mock.patch("petit_assistant.core.desktop_app._post_close_app_windows") as mock_post_close,
            ):
                launched_standalone = launcher.launch()
                self.assertTrue(launched_standalone)
                self.assertTrue(launcher.is_standalone)
                self.assertTrue(profile_dir.is_dir())
                self.assertTrue(launcher.ui_pid_file.is_file())
                self.assertEqual(launcher.ui_pid_file.read_text(encoding="utf-8").strip(), "54321")
                mock_popen.assert_called_once()
                mock_clean.assert_called_once_with(APP_PROFILE_DIRNAME)

                launcher.close_all()
                mock_post_close.assert_called_once()
                mock_kill_pid.assert_called_once_with(54321)
                self.assertEqual(mock_clean.call_count, 2)
                self.assertFalse(launcher.ui_pid_file.exists())

    def test_prefer_browser_tab_falls_back_to_webbrowser(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            launcher = DesktopAppLauncher(
                url="http://127.0.0.1:8765",
                profile_dir=root / "data" / APP_PROFILE_DIRNAME,
                logs_dir=root / "logs",
                browser_exe="/fake/msedge.exe",
                prefer_browser_tab=True,
            )
            with mock.patch("petit_assistant.core.desktop_app.webbrowser.open") as mock_open:
                launched_standalone = launcher.launch()
                self.assertFalse(launched_standalone)
                self.assertFalse(launcher.is_standalone)
                mock_open.assert_called_once_with("http://127.0.0.1:8765")

    def test_window_close_monitor_invokes_shutdown_callback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            closed_evt = threading.Event()
            dummy_proc = _DummyProc(pid=65432)

            launcher = DesktopAppLauncher(
                url="http://127.0.0.1:8765",
                profile_dir=root / "data" / APP_PROFILE_DIRNAME,
                logs_dir=root / "logs",
                browser_exe="/fake/msedge.exe",
                on_window_closed=closed_evt.set,
            )

            with (
                mock.patch("petit_assistant.core.desktop_app.IS_WINDOWS", False),
                mock.patch("petit_assistant.core.desktop_app.cleanup_profile_processes"),
                mock.patch("petit_assistant.core.desktop_app.subprocess.Popen", return_value=dummy_proc),
                mock.patch("petit_assistant.core.desktop_app.time.sleep", return_value=None),
            ):
                launcher.launch()
                # Simulate window seen alive, then closed by user
                dummy_proc.returncode = 0
                self.assertTrue(closed_evt.wait(timeout=2.0))
                launcher._stop_monitor.set()


if __name__ == "__main__":
    unittest.main()
