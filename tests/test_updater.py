"""Unit tests for in-app GitHub Release Auto-Updater."""

from __future__ import annotations

import io
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

from petit_assistant.core.updater import (
    CREATE_NEW_PROCESS_GROUP,
    CREATE_NO_WINDOW,
    AppUpdater,
    _resolve_powershell_exe,
    build_windows_updater_ps1,
    get_current_version,
    is_newer_version,
    parse_version,
)


class _FakeHTTPResp:
    def __init__(self, data: bytes) -> None:
        self._buf = io.BytesIO(data)
        self.headers = {"Content-Length": str(len(data))}

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def __enter__(self) -> "_FakeHTTPResp":
        return self

    def __exit__(self, *args: object) -> None:
        return None


class TestAppUpdater(unittest.TestCase):
    def test_version_parsing_and_comparison(self) -> None:
        self.assertEqual(parse_version("v1.0.11"), (1, 0, 11))
        self.assertTrue(is_newer_version("v1.0.12", "v1.0.11"))
        self.assertTrue(is_newer_version("v1.1.0", "v1.0.99"))
        self.assertFalse(is_newer_version("v1.0.11", "v1.0.11"))
        self.assertFalse(is_newer_version("v1.0.9", "v1.0.11"))

    def test_get_current_version_prefers_version_txt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Also handles UTF-8 BOM written by Windows PowerShell
            (root / "VERSION.txt").write_text("v1.2.3\n", encoding="utf-8-sig")
            self.assertEqual(get_current_version(root), "v1.2.3")

    def test_check_detects_newer_github_release(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "VERSION.txt").write_text("v1.0.10", encoding="utf-8")
            updater = AppUpdater(app_root=root, is_frozen=True)
            fake_rel = {
                "tag_name": "v1.0.12",
                "name": "Petit Planet Assistant v1.0.12",
                "body": "Faster auto-fishing",
                "html_url": "https://github.com/longlnn/petit-planet-assistant/releases/tag/v1.0.12",
                "published_at": "2026-12-06T12:00:00Z",
                "asset_name": "PetitPlanetAssistant-v1.0.12-win-x64.zip",
                "download_url": "https://example.invalid/v1.0.12.zip",
                "asset_size": 52428800,
            }
            with mock.patch("petit_assistant.core.updater.fetch_latest_github_release", return_value=fake_rel):
                st = updater.check(force=True)
                self.assertEqual(st["state"], "available")
                self.assertTrue(st["update_available"])
                self.assertEqual(st["current_version"], "v1.0.10")
                self.assertEqual(st["latest_version"], "v1.0.12")
                self.assertEqual(st["total_mb"], 50.0)

    def test_windows_updater_script_preserves_user_data_and_relaunches(self) -> None:
        ps1 = build_windows_updater_ps1(
            stage_payload_dir=Path(r"C:\Users\Minh\Trợ lý\_upd\x"),
            target_app_dir=Path(r"C:\Users\Minh\Trợ lý"),
            stage_root_dir=Path(r"C:\Users\Minh\Trợ lý\_upd"),
            old_pid=12345,
            relaunch_exe=Path(r"C:\Users\Minh\Trợ lý\PetitPlanetAssistant.exe"),
            target_version="v1.0.25",
        )
        self.assertIn("data\\", ps1)
        self.assertIn("config\\user_config.json", ps1)
        self.assertIn("templates\\", ps1)
        self.assertIn("Start-Process -FilePath $exe", ps1)
        self.assertIn("Move-WithRetry", ps1)
        self.assertIn("Copy-WithRetry", ps1)
        self.assertIn("UPDATE_SUCCESS", ps1)
        self.assertIn("v1.0.25", ps1)

    def test_download_and_extract_validates_exe_payload(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "VERSION.txt").write_text("v1.0.10", encoding="utf-8")
            zbuf = io.BytesIO()
            with zipfile.ZipFile(zbuf, "w") as zf:
                zf.writestr("PetitPlanetAssistant.exe", b"FAKE_EXE_BYTES")
                zf.writestr("_internal/app.dll", b"FAKE_DLL")
                zf.writestr("VERSION.txt", "v1.0.12")
            zip_bytes = zbuf.getvalue()

            updater = AppUpdater(app_root=root, is_frozen=False)
            with mock.patch("petit_assistant.core.updater.urlopen", return_value=_FakeHTTPResp(zip_bytes)):
                updater._run_download_and_apply("https://example.invalid/update.zip", "v1.0.12")
            st = updater.get_status()
            self.assertEqual(st["state"], "up_to_date")
            self.assertEqual(st["progress_pct"], 100)
            extracted_exe = root / "_upd" / "x" / "PetitPlanetAssistant.exe"
            self.assertTrue(extracted_exe.is_file())

    @unittest.skipUnless(sys.platform == "win32", "Windows-only real PowerShell 5.1 atomic updater E2E test")
    def test_windows_real_powershell_atomic_update_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app_dir = Path(tmp) / "Trợ lý Petit"
            app_dir.mkdir(parents=True, exist_ok=True)
            # Populate OLD installed application + user data/config/custom templates
            (app_dir / "PetitPlanetAssistant.exe").write_bytes(b"OLD_EXE_V1")
            (app_dir / "VERSION.txt").write_text("v1.0.23", encoding="utf-8")
            (app_dir / "_internal").mkdir(parents=True, exist_ok=True)
            (app_dir / "_internal" / "mod.dll").write_bytes(b"OLD_DLL_V1")
            (app_dir / "_internal" / "stale_old.dll").write_bytes(b"STALE_SHOULD_BE_REMOVED")
            (app_dir / "data").mkdir(parents=True, exist_ok=True)
            (app_dir / "data" / "companion.db").write_bytes(b"USER_SQLITE_DATA")
            (app_dir / "config").mkdir(parents=True, exist_ok=True)
            (app_dir / "config" / "user_config.json").write_text('{"custom": true}', encoding="utf-8")
            (app_dir / "templates").mkdir(parents=True, exist_ok=True)
            (app_dir / "templates" / "custom.png").write_bytes(b"USER_CROP_PNG")

            # Populate staged NEW release payload in short `_upd/x` folder
            stage_root = app_dir / "_upd"
            payload = stage_root / "x"
            (payload / "_internal").mkdir(parents=True, exist_ok=True)
            (payload / "PetitPlanetAssistant.exe").write_bytes(b"NEW_EXE_V2_LARGER_BINARY")
            (payload / "_internal" / "mod.dll").write_bytes(b"NEW_DLL_V2")
            (payload / "VERSION.txt").write_text("v1.0.25", encoding="utf-8")
            (payload / "README.md").write_text("new readme", encoding="utf-8")
            (payload / "templates").mkdir(parents=True, exist_ok=True)
            (payload / "templates" / "custom.png").write_bytes(b"BUILTIN_OVERWRITE_ATTEMPT")
            (payload / "templates" / "brand_new.png").write_bytes(b"NEW_BUILTIN_PNG")

            ps1_path = Path(tempfile.gettempdir()) / f"pp_test_updater_{id(self)}.ps1"
            script = build_windows_updater_ps1(
                stage_payload_dir=payload,
                target_app_dir=app_dir,
                stage_root_dir=stage_root,
                old_pid=0,
                relaunch_exe=app_dir / "PetitPlanetAssistant.exe",
                target_version="v1.0.25",
                skip_relaunch=True,
            )
            ps1_path.write_text(script, encoding="utf-8-sig")

            # Launch with the EXACT production flags (verifies no WinError 87 & clean execution!)
            proc = subprocess.Popen(
                [
                    _resolve_powershell_exe(),
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-WindowStyle",
                    "Hidden",
                    "-File",
                    str(ps1_path),
                ],
                cwd=tempfile.gettempdir(),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                creationflags=CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP,
            )
            rc = proc.wait(timeout=30)
            self.assertEqual(rc, 0)

            # Verify atomic binary & _internal replacement + stale DLL cleanup + VERSION.txt update
            self.assertEqual((app_dir / "PetitPlanetAssistant.exe").read_bytes(), b"NEW_EXE_V2_LARGER_BINARY")
            self.assertEqual((app_dir / "_internal" / "mod.dll").read_bytes(), b"NEW_DLL_V2")
            self.assertFalse((app_dir / "_internal" / "stale_old.dll").exists())
            self.assertEqual(get_current_version(app_dir), "v1.0.25")
            self.assertEqual((app_dir / "README.md").read_text(encoding="utf-8"), "new readme")

            # Verify user data, config & custom templates are 100% preserved while new builtin template seeded
            self.assertEqual((app_dir / "data" / "companion.db").read_bytes(), b"USER_SQLITE_DATA")
            self.assertEqual((app_dir / "config" / "user_config.json").read_text(encoding="utf-8"), '{"custom": true}')
            self.assertEqual((app_dir / "templates" / "custom.png").read_bytes(), b"USER_CROP_PNG")
            self.assertEqual((app_dir / "templates" / "brand_new.png").read_bytes(), b"NEW_BUILTIN_PNG")

            # Verify staging & backup folders cleaned up + updater log recorded UPDATE_SUCCESS
            self.assertFalse(stage_root.exists())
            self.assertFalse(ps1_path.exists())
            log_txt = (app_dir / "logs" / "updater.log").read_text(encoding="utf-8-sig")
            self.assertIn("UPDATE_SUCCESS", log_txt)


if __name__ == "__main__":
    unittest.main()
