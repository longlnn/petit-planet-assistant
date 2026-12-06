"""Unit tests for in-app GitHub Release Auto-Updater."""

from __future__ import annotations

import io
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import zipfile

from petit_assistant.core.updater import (
    AppUpdater,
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
            (root / "VERSION.txt").write_text("v1.2.3\n", encoding="utf-8")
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
            stage_payload_dir=Path(r"C:\Users\Minh\Trợ lý\data\_update_stage\extracted"),
            target_app_dir=Path(r"C:\Users\Minh\Trợ lý"),
            stage_root_dir=Path(r"C:\Users\Minh\Trợ lý\data\_update_stage"),
            old_pid=12345,
            relaunch_exe=Path(r"C:\Users\Minh\Trợ lý\PetitPlanetAssistant.exe"),
        )
        self.assertIn("data\\", ps1)
        self.assertIn("config\\user_config.json", ps1)
        self.assertIn("templates\\", ps1)
        self.assertIn("Start-Process -FilePath $exe", ps1)
        self.assertIn("Copy-WithRetry", ps1)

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
            extracted_exe = root / "data" / "_update_stage" / "extracted" / "PetitPlanetAssistant.exe"
            self.assertTrue(extracted_exe.is_file())


if __name__ == "__main__":
    unittest.main()
