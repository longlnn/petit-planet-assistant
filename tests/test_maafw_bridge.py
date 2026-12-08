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

    def __getitem__(self, key: Any) -> "_FakeImageArray":
        if isinstance(key, tuple) and len(key) >= 2 and isinstance(key[0], slice) and isinstance(key[1], slice):
            h0, w0, _ = self.shape
            r_start, r_stop, _ = key[0].indices(h0)
            c_start, c_stop, _ = key[1].indices(w0)
            return _FakeImageArray(max(0, r_stop - r_start), max(0, c_stop - c_start))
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

    def test_windowed_1280x720_framepool_titlebar_crop_and_click_targeting(self) -> None:
        """Windowed 1280x720 FramePool captures with titlebar/borders MUST be cropped to exact client area."""
        from petit_assistant.core.input_ctrl import MockInputController
        from petit_assistant.core.models import WindowInfo

        class _WindowedWM(MockWindowManager):
            def find_game_window(self) -> WindowInfo:
                return WindowInfo(
                    hwnd=777,
                    title="Petit Planet",
                    client_rect=Rect(320, 180, 1280, 720),
                    is_foreground=True,
                )

            def get_window_outer_rect(self, hwnd: int) -> Rect:
                # 8px left/right/bottom DWM border + 31px titlebar at top => 1296x759
                return Rect(312, 149, 1296, 759)

        class _FramePoolOuterCtrl(_FakeWin32Controller):
            def post_screencap(self) -> _FakeJob:
                if pixel_cv.HAS_CV2:
                    import numpy as np  # type: ignore

                    img = np.zeros((759, 1296, 3), dtype=np.uint8)
                    # Put bright golden marker at client (1044, 630) => outer (1044+8, 630+31) = (1052, 661)
                    img[661, 1052] = (82, 183, 227)
                    return _FakeJob(img)
                return _FakeJob(_FakeImageArray(759, 1296))

        cap = MaaWin32Capture(
            _WindowedWM(),
            fallback=MockScreenCapture(1280, 720),
            enabled=True,
            screencap_method="framepool",
            controller_factory=lambda hwnd, flags: _FramePoolOuterCtrl(hwnd, flags),
        )
        frame = cap.grab(Rect(320, 180, 1280, 720))
        self.assertEqual((frame.width, frame.height), (1280, 720))
        self.assertEqual((frame.origin_x, frame.origin_y), (320, 180))
        self.assertEqual((frame.screen_width, frame.screen_height), (1280, 720))
        self.assertEqual(frame.to_screen(1044, 630), (1364, 810))
        if pixel_cv.HAS_CV2:
            self.assertEqual(tuple(int(v) for v in frame.image[630, 1044]), (82, 183, 227))

        # DPI-scaled Frame.to_screen maps client coordinates accurately
        dpi_frame = Frame(width=1280, height=720, origin_x=100, origin_y=50, screen_width=1600, screen_height=900)
        self.assertEqual(dpi_frame.to_screen(640, 360), (900, 500))

        # click_at triggers micro relative wiggle before mouse-down so Unity UI EventSystem registers hover
        inp = MockInputController(dry_run=False, min_interval_ms=0, jitter_ms=0)
        inp.click_at(1364, 810)
        self.assertEqual(
            inp.raw_events,
            [
                ("move", (1364, 810)),
                ("move_rel", (1, 0)),
                ("move_rel", (-1, 0)),
                ("down", "mouse_left"),
                ("up", "mouse_left"),
            ],
        )


if __name__ == "__main__":
    unittest.main()
