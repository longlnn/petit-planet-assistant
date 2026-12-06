"""Unit tests for the MaaFramework (MaaFw) native C++ capture & recognition bridge."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import tempfile
import unittest
from typing import Any

from petit_assistant.companion.db import CompanionDB
from petit_assistant.config import ConfigManager
from petit_assistant.core import pixel_cv
from petit_assistant.core.capture import MockScreenCapture
from petit_assistant.core.maafw_bridge import (
    HAS_MAAFW,
    MaaRecognitionEngine,
    MaaWin32Capture,
    resolve_screencap_method,
)
from petit_assistant.core.models import Frame, Rect
from petit_assistant.core.window_win import MockWindowManager
from petit_assistant.tasks.runner import TaskOrchestrator
from petit_assistant.web.server import AssistantWebApp


class _FakeJob:
    def __init__(self, result: Any, succeeded: bool = True) -> None:
        self._result = result
        self.succeeded = succeeded

    def wait(self) -> "_FakeJob":
        return self

    def get(self) -> Any:
        return self._result


class _FakeImageArray:
    """Minimal numpy-like 3D array stub so capture tests run cleanly even without NumPy on macOS."""

    ndim = 3

    def __init__(self, height: int = 720, width: int = 1280) -> None:
        self.shape = (height, width, 3)

    def __getitem__(self, _key: Any) -> "_FakeImageArray":
        return self


class _FakeWin32Controller:
    def __init__(self, hwnd: int, method_flags: int, *, fail_connect: bool = False, fail_grab: bool = False) -> None:
        self.hwnd = hwnd
        self.method_flags = method_flags
        self.fail_connect = fail_connect
        self.fail_grab = fail_grab
        self.raw_size_enabled = False
        self.connected = False
        self.grab_count = 0

    def set_screenshot_use_raw_size(self, enable: bool) -> bool:
        self.raw_size_enabled = bool(enable)
        return True

    def post_connection(self) -> _FakeJob:
        if self.fail_connect:
            self.connected = False
            return _FakeJob(None, succeeded=False)
        self.connected = True
        return _FakeJob(True, succeeded=True)

    def post_screencap(self) -> _FakeJob:
        self.grab_count += 1
        if self.fail_grab:
            raise RuntimeError("DXGI lost")
        if pixel_cv.HAS_CV2:
            import numpy as np  # type: ignore

            return _FakeJob(np.zeros((720, 1280, 3), dtype=np.uint8))
        return _FakeJob(_FakeImageArray(720, 1280))


@dataclass
class _FakeBestColor:
    count: int = 120


@dataclass
class _FakeBestScore:
    score: float = 0.91


@dataclass
class _FakeRecoDetail:
    hit: bool
    box: tuple[int, int, int, int] | None
    best_result: Any = None


@dataclass
class _FakeNodeDetail:
    recognition: _FakeRecoDetail


@dataclass
class _FakeTaskDetail:
    nodes: list[_FakeNodeDetail]


class _FakeTasker:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, Any]] = []

    def post_recognition(self, reco_type: Any, reco_param: Any, _image: Any) -> _FakeJob:
        self.calls.append((str(reco_type), reco_param))
        if "ColorMatch" in str(reco_type):
            return _FakeJob(_FakeTaskDetail([_FakeNodeDetail(_FakeRecoDetail(True, (620, 300, 32, 32), _FakeBestColor(180)))]))
        if "FeatureMatch" in str(reco_type):
            return _FakeJob(_FakeTaskDetail([_FakeNodeDetail(_FakeRecoDetail(True, (500, 220, 64, 48), _FakeBestColor(24)))]))
        return _FakeJob(_FakeTaskDetail([_FakeNodeDetail(_FakeRecoDetail(True, (960, 610, 168, 41), _FakeBestScore(0.93)))]))


class TestMaaFrameworkBridge(unittest.TestCase):
    def test_screencap_method_resolution(self) -> None:
        self.assertEqual(resolve_screencap_method("gdi"), 1)
        self.assertEqual(resolve_screencap_method("framepool"), 2)
        self.assertEqual(resolve_screencap_method("dxgi"), 8)
        self.assertEqual(resolve_screencap_method("background"), 2 | 16)
        self.assertEqual(resolve_screencap_method("foreground"), 8 | 32)

    def test_maa_win32_capture_grabs_and_falls_back_on_error(self) -> None:
        wm = MockWindowManager()
        fallback = MockScreenCapture(width=1280, height=720)
        created: list[_FakeWin32Controller] = []

        def factory(hwnd: int, method_flags: int) -> _FakeWin32Controller:
            ctrl = _FakeWin32Controller(hwnd, method_flags)
            created.append(ctrl)
            return ctrl

        cap = MaaWin32Capture(wm, fallback=fallback, enabled=True, screencap_method="framepool", controller_factory=factory)
        frame = cap.grab(Rect(0, 0, 1280, 720))
        self.assertEqual((frame.width, frame.height), (1280, 720))
        self.assertTrue(cap.is_connected)
        self.assertEqual(cap.active_backend, "maafw_framepool")
        self.assertTrue(created[0].raw_size_enabled)

        # Simulate grab error -> seamlessly falls back to MSS/Mock fallback without raising!
        created[0].fail_grab = True
        frame2 = cap.grab(Rect(0, 0, 1280, 720))
        self.assertEqual((frame2.width, frame2.height), (1280, 720))
        self.assertEqual(cap.active_backend, "mss_fallback")

        # Reconfiguring screencap method resets controller and reconnects cleanly
        cap.configure(screencap_method="foreground")
        self.assertFalse(cap.is_connected)
        frame3 = cap.grab(Rect(0, 0, 1280, 720))
        self.assertEqual((frame3.width, frame3.height), (1280, 720))
        self.assertEqual(cap.active_backend, "maafw_foreground")
        self.assertEqual(len(created), 2)

        # Disabling switches directly to fallback
        cap.configure(enabled=False)
        cap.grab(Rect(0, 0, 1280, 720))
        self.assertEqual(cap.active_backend, "mss")

    def test_maa_recognition_engine_color_feature_template_and_benchmark(self) -> None:
        fake_tasker = _FakeTasker()
        eng = MaaRecognitionEngine(enabled=True, tasker_override=fake_tasker)
        self.assertTrue(eng.available)
        self.assertTrue(eng.ready)

        frame = Frame(width=1280, height=720, image=_FakeImageArray(720, 1280))
        c_hit = eng.color_match(frame, lower=[[14, 105, 175]], upper=[[32, 255, 255]], roi=Rect(100, 100, 800, 500))
        self.assertTrue(c_hit.found)
        self.assertEqual(c_hit.source, "maafw_color")
        self.assertEqual(c_hit.rect, Rect(620, 300, 32, 32))

        f_hit = eng.feature_match(frame, "cook_button.png", detector="SIFT", count=4)
        self.assertTrue(f_hit.found)
        self.assertEqual(f_hit.source, "maafw_feature_sift")
        self.assertEqual(f_hit.rect, Rect(500, 220, 64, 48))

        t_hit = eng.template_match(frame, "cook_button.png", threshold=0.80)
        self.assertTrue(t_hit.found)
        self.assertEqual(t_hit.source, "maafw_template")
        self.assertAlmostEqual(t_hit.confidence, 0.93, places=2)

        bench = eng.benchmark_on_frame(frame)
        self.assertTrue(bench["found"])
        self.assertEqual(bench["key"], "maafw_cpp")

        # Disabling turns off recognition cleanly
        eng.set_enabled(False)
        self.assertFalse(eng.color_match(frame, lower=[[0, 0, 0]], upper=[[255, 255, 255]]).found)

    def test_status_and_config_api_expose_and_update_maafw_settings(self) -> None:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        cfg = ConfigManager(user_path=Path(td.name) / "user_config.json")
        db = CompanionDB(Path(td.name) / "companion.db")
        orch = TaskOrchestrator(cfg, companion_db=db, use_mock=True)
        app = AssistantWebApp(cfg, db, orch)

        code, _, raw = app.handle_request("GET", "/api/status")
        self.assertEqual(code, 200)
        st = json.loads(raw.decode("utf-8"))
        self.assertIn("has_maafw", st)
        self.assertIn("capture_backend", st)
        self.assertIn("recognition_backend", st)
        self.assertIn("maafw", st)

        # Update MaaFramework settings via POST /api/config
        body = json.dumps(
            {
                "maafw": {
                    "enabled": True,
                    "use_for_capture": True,
                    "use_for_recognition": False,
                    "screencap_method": "background",
                }
            }
        ).encode("utf-8")
        code2, _, raw2 = app.handle_request("POST", "/api/config", body)
        self.assertEqual(code2, 200)
        updated = json.loads(raw2.decode("utf-8"))["config"]
        self.assertEqual(updated["maafw"]["screencap_method"], "background")
        self.assertFalse(orch.vision.maafw.enabled)

    @unittest.skipUnless(HAS_MAAFW and pixel_cv.HAS_CV2, "Real MaaFw + OpenCV required for native C++ recognition test")
    def test_real_maafw_cpp_color_match_on_bgr_frame(self) -> None:
        import cv2  # type: ignore
        import numpy as np  # type: ignore

        eng = MaaRecognitionEngine(enabled=True)
        img = np.full((720, 1280, 3), (140, 125, 85), dtype=np.uint8)
        cv2.circle(img, (640, 320), 20, (86, 196, 238), -1)
        frame = Frame(width=1280, height=720, image=img)
        hit = eng.color_match(
            frame,
            lower=[[14, 105, 175]],
            upper=[[32, 255, 255]],
            method=40,
            count=120,
            connected=True,
            name="real_gold_badge",
        )
        self.assertTrue(hit.found)
        self.assertIsNotNone(hit.rect)
        self.assertEqual(hit.source, "maafw_color")


if __name__ == "__main__":
    unittest.main()
