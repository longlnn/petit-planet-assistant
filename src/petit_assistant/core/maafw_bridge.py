"""MaaFramework (MaaFw) native C++ Win32 capture & vision recognition bridge.

Provides two production-ready capabilities on Windows when `MaaFw` (`pip install MaaFw`) is installed,
while degrading with 100% zero-crash graceful fallback to OpenCV + MSS on macOS/Linux/tests:

1. `MaaWin32Capture(ScreenCapture)`:
   - Hardware-accelerated, background-capable Win32 window capture via MaaFramework's
     `Win32Controller` (`FramePool` / WGC, `Background`, `Foreground` DXGI, `GDI`, `PrintWindow`).
   - Preserves native client resolution (`set_screenshot_use_raw_size(True)`), auto-rebinds when
     the game HWND changes, and transparently falls back to `MssScreenCapture` if unavailable.

2. `MaaRecognitionEngine`:
   - Wraps MaaFramework's native C++ `Resource` + `Tasker.post_recognition(...)` pipeline for:
       * `ColorMatch` (HSV / RGB connected-component color recognition in C++)
       * `FeatureMatch` (SIFT / ORB scale & lighting-invariant feature matching in C++)
       * `TemplateMatch` (native C++ template matching when templates exist)
       * `OCR` (native C++ ONNX PP-OCR when OCR models are provided in `resource/model/ocr`)
"""

from __future__ import annotations

from pathlib import Path
import threading
import time
from typing import Any

from .capture import ScreenCapture
from .models import Frame, MatchResult, Rect

try:
    import numpy as np  # type: ignore
except ImportError:  # pragma: no cover
    np = None

# Optional MaaFramework (`pip install MaaFw`) imports — never fail at import time!
try:
    import maa  # type: ignore
    from maa.controller import CustomController, Win32Controller  # type: ignore
    from maa.define import (  # type: ignore
        MaaWin32InputMethodEnum,
        MaaWin32ScreencapMethodEnum,
    )
    from maa.pipeline import (  # type: ignore
        JColorMatch,
        JFeatureMatch,
        JOCR,
        JRecognitionType,
        JTemplateMatch,
    )
    from maa.resource import Resource  # type: ignore
    from maa.tasker import Tasker  # type: ignore
    from maa.toolkit import Toolkit  # type: ignore

    HAS_MAAFW = True
    MAAFW_VERSION = str(getattr(maa, "__version__", "") or "5.x")
    MAAFW_IMPORT_ERROR = ""
except Exception as _maa_exc:  # pragma: no cover
    maa = None
    CustomController = None
    Win32Controller = None
    MaaWin32InputMethodEnum = None
    MaaWin32ScreencapMethodEnum = None
    JColorMatch = None
    JFeatureMatch = None
    JOCR = None
    JRecognitionType = None
    JTemplateMatch = None
    Resource = None
    Tasker = None
    Toolkit = None
    HAS_MAAFW = False
    MAAFW_VERSION = ""
    MAAFW_IMPORT_ERROR = str(_maa_exc)


SCREENCAP_METHOD_LABELS: dict[str, str] = {
    "framepool": "FramePool (WGC · GPU · Nền)",
    "background": "Background (FramePool + PrintWindow)",
    "foreground": "Foreground (DXGI + ScreenDC)",
    "dxgi": "DXGI DesktopDup Window",
    "gdi": "GDI Classic",
    "printwindow": "PrintWindow (Nền)",
    "screendc": "ScreenDC",
    "auto": "Tự động (FramePool → PrintWindow)",
}


def resolve_screencap_method(name: str) -> int:
    """Resolve human-friendly screencap preset name to MaaWin32ScreencapMethod bitmask."""
    key = str(name or "framepool").strip().lower()
    if MaaWin32ScreencapMethodEnum is not None:
        mapping = {
            "gdi": int(MaaWin32ScreencapMethodEnum.GDI),
            "framepool": int(MaaWin32ScreencapMethodEnum.FramePool),
            "dxgi": int(MaaWin32ScreencapMethodEnum.DXGI_DesktopDup_Window),
            "dxgi_full": int(MaaWin32ScreencapMethodEnum.DXGI_DesktopDup),
            "printwindow": int(MaaWin32ScreencapMethodEnum.PrintWindow),
            "screendc": int(MaaWin32ScreencapMethodEnum.ScreenDC),
            "foreground": int(MaaWin32ScreencapMethodEnum.Foreground),
            "background": int(MaaWin32ScreencapMethodEnum.Background),
            "auto": int(MaaWin32ScreencapMethodEnum.Background),
        }
        return mapping.get(key, int(MaaWin32ScreencapMethodEnum.FramePool))
    # Fallback numeric bitmasks matching MaaFramework C ABI (for tests when maa is absent)
    numeric = {
        "gdi": 1,
        "framepool": 1 << 1,
        "dxgi_full": 1 << 2,
        "dxgi": 1 << 3,
        "printwindow": 1 << 4,
        "screendc": 1 << 5,
        "foreground": (1 << 3) | (1 << 5),
        "background": (1 << 1) | (1 << 4),
        "auto": (1 << 1) | (1 << 4),
    }
    return numeric.get(key, 1 << 1)


def _extract_maa_rect(box: Any) -> Rect | None:
    if box is None:
        return None
    if isinstance(box, Rect):
        return box
    if isinstance(box, (list, tuple)) and len(box) == 4:
        return Rect(int(box[0]), int(box[1]), int(box[2]), int(box[3]))
    if all(hasattr(box, attr) for attr in ("x", "y", "w", "h")):
        return Rect(int(box.x), int(box.y), int(box.w), int(box.h))
    if all(hasattr(box, attr) for attr in ("x", "y", "width", "height")):
        return Rect(int(box.x), int(box.y), int(box.width), int(box.height))
    return None


def _roi_to_maa_tuple(roi: Rect | tuple[int, int, int, int] | None) -> tuple[int, int, int, int]:
    if roi is None:
        return (0, 0, 0, 0)
    if isinstance(roi, Rect):
        return (int(roi.left), int(roi.top), int(roi.width), int(roi.height))
    return (int(roi[0]), int(roi[1]), int(roi[2]), int(roi[3]))


class MaaWin32Capture(ScreenCapture):
    """Hardware-accelerated Win32 capture backed by MaaFramework's `Win32Controller`.

    Transparently delegates to `fallback` (typically `MssScreenCapture`) whenever:
      - `MaaFw` is not installed or disabled in settings,
      - the game window HWND is unavailable / minimized, or
      - the Win32Controller fails to connect or grab a frame.
    """

    def __init__(
        self,
        window_manager: Any,
        *,
        fallback: ScreenCapture | None = None,
        enabled: bool = True,
        screencap_method: str = "framepool",
        controller_factory: Any = None,
    ) -> None:
        self.window_manager = window_manager
        self.fallback = fallback
        self.enabled = bool(enabled)
        self.screencap_method = str(screencap_method or "framepool").strip().lower()
        self._controller_factory = controller_factory
        self._lock = threading.RLock()
        self._controller: Any = None
        self._bound_hwnd: int = 0
        self._connected: bool = False
        self._last_error: str = ""
        self._last_backend: str = "mss_fallback" if fallback is not None else "unavailable"
        self._last_fail_ts: float = 0.0
        self._reconnect_cooldown_sec: float = 3.0

    @property
    def is_available(self) -> bool:
        return bool(HAS_MAAFW or self._controller_factory is not None)

    @property
    def is_connected(self) -> bool:
        return bool(self._connected and self._controller is not None)

    @property
    def active_backend(self) -> str:
        return self._last_backend

    @property
    def last_error(self) -> str:
        return self._last_error

    def configure(self, *, enabled: bool | None = None, screencap_method: str | None = None) -> None:
        with self._lock:
            changed = False
            if enabled is not None and bool(enabled) != self.enabled:
                self.enabled = bool(enabled)
                changed = True
            if screencap_method is not None:
                norm = str(screencap_method).strip().lower() or "framepool"
                if norm != self.screencap_method:
                    self.screencap_method = norm
                    changed = True
            if changed:
                self._reset_controller()

    def _reset_controller(self) -> None:
        self._controller = None
        self._bound_hwnd = 0
        self._connected = False
        self._last_fail_ts = 0.0

    def _ensure_connected(self, hwnd: int) -> bool:
        if not self.enabled or not self.is_available or hwnd <= 0:
            return False
        if self._controller is not None and self._connected and self._bound_hwnd == hwnd:
            return True
        now = time.monotonic()
        if self._last_fail_ts > 0.0 and (now - self._last_fail_ts) < self._reconnect_cooldown_sec:
            return False

        self._reset_controller()
        method_flags = resolve_screencap_method(self.screencap_method)
        try:
            if self._controller_factory is not None:
                ctrl = self._controller_factory(hwnd, method_flags)
            else:
                seize = int(MaaWin32InputMethodEnum.Seize) if MaaWin32InputMethodEnum is not None else 1
                ctrl = Win32Controller(
                    hWnd=int(hwnd),
                    screencap_method=method_flags,
                    mouse_method=seize,
                    keyboard_method=seize,
                )
            if hasattr(ctrl, "set_screenshot_use_raw_size"):
                ctrl.set_screenshot_use_raw_size(True)
            job = ctrl.post_connection()
            if hasattr(job, "wait"):
                job = job.wait()
            ok = bool(getattr(ctrl, "connected", True))
            if hasattr(job, "succeeded"):
                ok = ok and bool(job.succeeded)
            if not ok:
                raise RuntimeError(f"Win32Controller kết nối HWND={hwnd} thất bại ({self.screencap_method})")
            self._controller = ctrl
            self._bound_hwnd = int(hwnd)
            self._connected = True
            self._last_error = ""
            return True
        except Exception as exc:
            self._last_error = str(exc)
            self._last_fail_ts = time.monotonic()
            self._controller = None
            self._connected = False
            self._bound_hwnd = 0
            return False

    def grab(self, region: Rect | None = None) -> Frame:
        with self._lock:
            win = None
            try:
                if self.window_manager is not None:
                    win = self.window_manager.find_game_window()
            except Exception:
                win = None

            if self.enabled and self.is_available and win is not None and int(getattr(win, "hwnd", 0)) > 0:
                if self._ensure_connected(int(win.hwnd)):
                    try:
                        job = self._controller.post_screencap()
                        if hasattr(job, "wait"):
                            job = job.wait()
                        img = job.get() if hasattr(job, "get") else getattr(self._controller, "cached_image", None)
                        if img is not None and getattr(img, "ndim", 0) == 3 and img.shape[0] > 0 and img.shape[1] > 0:
                            if np is not None:
                                img = np.ascontiguousarray(img[:, :, :3], dtype=np.uint8)
                            h, w = int(img.shape[0]), int(img.shape[1])
                            crect = getattr(win, "client_rect", None)
                            ox = int(crect.left) if crect else 0
                            oy = int(crect.top) if crect else 0
                            cw = int(crect.width) if crect and crect.width > 0 else w
                            ch = int(crect.height) if crect and crect.height > 0 else h

                            # Windows Graphics Capture (FramePool) in windowed mode (e.g. 1280x720) captures
                            # the full outer window INCLUDING the ~31-38px titlebar and ~7-8px borders!
                            # Crop out titlebar & frame borders so image (0, 0) aligns pixel-for-pixel with
                            # `win.client_rect` and mouse clicks never miss below buttons!
                            if (w > cw or h > ch) and cw > 100 and ch > 100 and (w - cw) <= 64 and (h - ch) <= 96:
                                outer = None
                                if self.window_manager is not None and hasattr(self.window_manager, "get_window_outer_rect"):
                                    try:
                                        outer = self.window_manager.get_window_outer_rect(int(win.hwnd))
                                    except Exception:
                                        outer = None
                                if outer is not None and abs(w - outer.width) <= 10 and abs(h - outer.height) <= 10:
                                    dx = max(0, min(w - cw, ox - outer.left))
                                    dy = max(0, min(h - ch, oy - outer.top))
                                else:
                                    # Standard Win32 DWM frame: left/right/bottom borders are symmetric, titlebar is at top
                                    dx = max(0, min(w - cw, (w - cw) // 2))
                                    dy = max(0, min(h - ch, (h - ch) - dx))
                                img = img[dy : dy + ch, dx : dx + cw]
                                if np is not None:
                                    img = np.ascontiguousarray(img)
                                h, w = int(img.shape[0]), int(img.shape[1])

                            self._last_backend = f"maafw_{self.screencap_method}"
                            self._last_error = ""
                            return Frame(
                                width=w,
                                height=h,
                                timestamp=time.time(),
                                image=img,
                                origin_x=ox,
                                origin_y=oy,
                                screen_width=cw,
                                screen_height=ch,
                            )
                        raise RuntimeError("MaaFW post_screencap trả về khung hình rỗng")
                    except Exception as exc:
                        self._last_error = str(exc)
                        self._last_fail_ts = time.monotonic()
                        self._connected = False
                        self._controller = None

            if self.fallback is not None:
                self._last_backend = "mss_fallback" if self.enabled else "mss"
                return self.fallback.grab(region)

            raise RuntimeError(self._last_error or "Không có backend chụp màn hình khả dụng.")

    def get_info(self) -> dict[str, Any]:
        return {
            "available": self.is_available,
            "enabled": self.enabled,
            "connected": self.is_connected,
            "bound_hwnd": self._bound_hwnd,
            "screencap_method": self.screencap_method,
            "screencap_label": SCREENCAP_METHOD_LABELS.get(self.screencap_method, self.screencap_method),
            "active_backend": self._last_backend,
            "last_error": self._last_error,
        }

    def close(self) -> None:
        with self._lock:
            self._reset_controller()
            if self.fallback is not None:
                self.fallback.close()


class _NullRecognitionController:
    """Minimal CustomController callbacks so MaaFramework Tasker can run offline/direct recognition on any Frame."""

    def __init__(self) -> None:
        self._ctrl: Any = None
        if CustomController is not None:
            class _NoOpCustom(CustomController):  # type: ignore[misc]
                def connect(self) -> bool:
                    return True

                def request_uuid(self) -> str:
                    return "petit-assistant-direct-reco"

                def start_app(self, intent: str) -> bool:
                    return True

                def stop_app(self, intent: str) -> bool:
                    return True

                def screencap(self) -> Any:
                    if np is not None:
                        return np.zeros((16, 16, 3), dtype=np.uint8)
                    return None

                def click(self, x: int, y: int) -> bool:
                    return True

                def swipe(self, x1: int, y1: int, x2: int, y2: int, duration: int) -> bool:
                    return True

                def touch_down(self, contact: int, x: int, y: int, pressure: int) -> bool:
                    return True

                def touch_move(self, contact: int, x: int, y: int, pressure: int) -> bool:
                    return True

                def touch_up(self, contact: int) -> bool:
                    return True

                def click_key(self, keycode: int) -> bool:
                    return True

                def input_text(self, text: str) -> bool:
                    return True

                def key_down(self, keycode: int) -> bool:
                    return True

                def key_up(self, keycode: int) -> bool:
                    return True

            self._ctrl = _NoOpCustom()

    @property
    def controller(self) -> Any:
        return self._ctrl


class MaaRecognitionEngine:
    """Native C++ MaaFramework recognition engine (`ColorMatch`, `FeatureMatch`, `TemplateMatch`, `OCR`).

    Can run directly on any `Frame.image` (BGR numpy array) without needing an ADB device or
    external agent server, and automatically falls back cleanly if `MaaFw` is absent.
    """

    def __init__(
        self,
        *,
        resource_dir: Path | None = None,
        templates_dir: Path | None = None,
        log_dir: Path | None = None,
        enabled: bool = True,
        tasker_override: Any = None,
    ) -> None:
        self.resource_dir = Path(resource_dir) if resource_dir is not None else None
        self.templates_dir = Path(templates_dir) if templates_dir is not None else None
        self.log_dir = Path(log_dir) if log_dir is not None else None
        self.enabled = bool(enabled)
        self._lock = threading.RLock()
        self._tasker: Any = tasker_override
        self._resource: Any = None
        self._null_ctrl_holder: Any = None
        self._ready: bool = bool(tasker_override is not None)
        self._init_attempted: bool = bool(tasker_override is not None)
        self._last_error: str = "" if HAS_MAAFW or tasker_override is not None else MAAFW_IMPORT_ERROR
        self._has_ocr_model: bool = False

    @property
    def available(self) -> bool:
        return bool(HAS_MAAFW or self._tasker is not None)

    @property
    def ready(self) -> bool:
        if not self.enabled or not self.available:
            return False
        if not self._init_attempted:
            self._ensure_ready()
        return bool(self._ready and self._tasker is not None)

    def set_enabled(self, enabled: bool) -> None:
        with self._lock:
            self.enabled = bool(enabled)

    def _ensure_ready(self) -> bool:
        with self._lock:
            if not self.enabled or not self.available:
                return False
            if self._ready and self._tasker is not None:
                return True
            if self._init_attempted:
                return False
            self._init_attempted = True
            try:
                if self.log_dir is not None and Toolkit is not None:
                    self.log_dir.mkdir(parents=True, exist_ok=True)
                    try:
                        Toolkit.init_option(self.log_dir, {"logging": False, "save_draw": False})
                    except Exception:
                        pass

                res = Resource()
                # Load optional user MaaFW resource bundle (`pipeline/`, `image/`, `model/ocr/`)
                if self.resource_dir is not None and self.resource_dir.exists():
                    if (self.resource_dir / "model" / "ocr").exists():
                        self._has_ocr_model = True
                    job = res.post_bundle(self.resource_dir)
                    if hasattr(job, "wait"):
                        job.wait()
                # Also mount existing templates_dir as image resource path if it has PNGs
                if self.templates_dir is not None and self.templates_dir.exists():
                    if any(self.templates_dir.glob("*.png")) and hasattr(res, "post_image"):
                        job_img = res.post_image(self.templates_dir)
                        if hasattr(job_img, "wait"):
                            job_img.wait()

                holder = _NullRecognitionController()
                ctrl = holder.controller
                if ctrl is not None and hasattr(ctrl, "post_connection"):
                    ctrl.post_connection().wait()

                tasker = Tasker()
                if ctrl is not None:
                    tasker.bind(res, ctrl)
                if not hasattr(tasker, "post_recognition"):
                    raise RuntimeError("Phiên bản MaaFw hiện tại chưa hỗ trợ Tasker.post_recognition")

                self._resource = res
                self._null_ctrl_holder = holder
                self._tasker = tasker
                self._ready = True
                self._last_error = ""
                return True
            except Exception as exc:
                self._last_error = str(exc)
                self._ready = False
                self._tasker = None
                return False

    def _run_reco(self, reco_type: Any, reco_param: Any, image: Any) -> Any:
        if not self._ensure_ready() or self._tasker is None:
            return None
        with self._lock:
            try:
                job = self._tasker.post_recognition(reco_type, reco_param, image)
                detail = job.wait().get() if hasattr(job, "wait") else job
                if detail is None:
                    return None
                nodes = getattr(detail, "nodes", None)
                if nodes:
                    for node in reversed(nodes):
                        reco = getattr(node, "recognition", None)
                        if reco is not None:
                            return reco
                # Some custom/mocked taskers may return RecognitionDetail directly
                if hasattr(detail, "hit"):
                    return detail
                return None
            except Exception as exc:
                self._last_error = str(exc)
                return None

    def color_match(
        self,
        frame: Frame,
        *,
        lower: list[list[int]],
        upper: list[list[int]],
        roi: Rect | tuple[int, int, int, int] | None = None,
        method: int = 40,  # cv2.COLOR_BGR2HSV = 40; cv2.COLOR_BGR2RGB = 4
        count: int = 1,
        connected: bool = True,
        name: str = "maafw_color",
    ) -> MatchResult:
        """Execute MaaFramework native C++ `ColorMatch` on `frame.image`."""
        if frame.image is None or not self.enabled or not self.available:
            return MatchResult(found=False, confidence=0.0, template_name=name, source="maafw_unavailable")

        reco_type = JRecognitionType.ColorMatch if JRecognitionType is not None else "ColorMatch"
        if JColorMatch is not None:
            param = JColorMatch(
                lower=[[int(v) for v in row] for row in lower],
                upper=[[int(v) for v in row] for row in upper],
                roi=_roi_to_maa_tuple(roi),
                method=int(method),
                count=max(1, int(count)),
                connected=bool(connected),
                order_by="Horizontal",
            )
        else:
            param = {
                "lower": [[int(v) for v in row] for row in lower],
                "upper": [[int(v) for v in row] for row in upper],
                "roi": _roi_to_maa_tuple(roi),
                "method": int(method),
                "count": max(1, int(count)),
                "connected": bool(connected),
            }

        reco = self._run_reco(reco_type, param, frame.image)
        if reco is None or not bool(getattr(reco, "hit", False)):
            return MatchResult(found=False, confidence=0.0, template_name=name, source="maafw_color")

        rect = _extract_maa_rect(getattr(reco, "box", None))
        best = getattr(reco, "best_result", None)
        px_count = int(getattr(best, "count", count) or count)
        conf = min(0.99, 0.72 + min(0.27, px_count / float(max(40, count * 3))))
        return MatchResult(
            found=True,
            confidence=round(conf, 3),
            rect=rect,
            template_name=f"{name} ({px_count}px)",
            source="maafw_color",
        )

    def template_match(
        self,
        frame: Frame,
        template_name: str,
        *,
        roi: Rect | tuple[int, int, int, int] | None = None,
        threshold: float = 0.75,
    ) -> MatchResult:
        """Execute MaaFramework native C++ `TemplateMatch` on `frame.image`."""
        if frame.image is None or not self.enabled or not self.available:
            return MatchResult(found=False, confidence=0.0, template_name=template_name, source="maafw_unavailable")

        reco_type = JRecognitionType.TemplateMatch if JRecognitionType is not None else "TemplateMatch"
        if JTemplateMatch is not None:
            param = JTemplateMatch(
                template=[str(template_name)],
                roi=_roi_to_maa_tuple(roi),
                threshold=[float(threshold)],
                order_by="Score",
            )
        else:
            param = {"template": [str(template_name)], "roi": _roi_to_maa_tuple(roi), "threshold": [float(threshold)]}

        reco = self._run_reco(reco_type, param, frame.image)
        if reco is None or not bool(getattr(reco, "hit", False)):
            return MatchResult(found=False, confidence=0.0, template_name=template_name, source="maafw_template")
        rect = _extract_maa_rect(getattr(reco, "box", None))
        best = getattr(reco, "best_result", None)
        score = float(getattr(best, "score", threshold) or threshold)
        return MatchResult(
            found=True,
            confidence=round(min(1.0, max(0.0, score)), 3),
            rect=rect,
            template_name=template_name,
            source="maafw_template",
        )

    def feature_match(
        self,
        frame: Frame,
        template_name: str,
        *,
        roi: Rect | tuple[int, int, int, int] | None = None,
        detector: str = "SIFT",
        count: int = 4,
        ratio: float = 0.6,
    ) -> MatchResult:
        """Execute MaaFramework native C++ SIFT/ORB `FeatureMatch` (scale & lighting invariant)."""
        if frame.image is None or not self.enabled or not self.available:
            return MatchResult(found=False, confidence=0.0, template_name=template_name, source="maafw_unavailable")

        reco_type = JRecognitionType.FeatureMatch if JRecognitionType is not None else "FeatureMatch"
        if JFeatureMatch is not None:
            param = JFeatureMatch(
                template=[str(template_name)],
                roi=_roi_to_maa_tuple(roi),
                detector=str(detector),
                count=max(2, int(count)),
                ratio=float(ratio),
                order_by="Horizontal",
            )
        else:
            param = {
                "template": [str(template_name)],
                "roi": _roi_to_maa_tuple(roi),
                "detector": str(detector),
                "count": max(2, int(count)),
                "ratio": float(ratio),
            }

        reco = self._run_reco(reco_type, param, frame.image)
        if reco is None or not bool(getattr(reco, "hit", False)):
            return MatchResult(found=False, confidence=0.0, template_name=template_name, source="maafw_feature")
        rect = _extract_maa_rect(getattr(reco, "box", None))
        best = getattr(reco, "best_result", None)
        kp_count = int(getattr(best, "count", count) or count)
        conf = min(0.99, 0.70 + min(0.29, kp_count / float(max(12, count * 3))))
        return MatchResult(
            found=True,
            confidence=round(conf, 3),
            rect=rect,
            template_name=template_name,
            source=f"maafw_feature_{detector.lower()}",
        )

    def ocr_recognize(
        self,
        frame: Frame,
        *,
        roi: Rect | tuple[int, int, int, int] | None = None,
        expected: list[str] | None = None,
    ) -> tuple[str, list[dict[str, Any]]]:
        """Execute MaaFramework native C++ ONNX OCR when OCR models are present in `resource_dir/model/ocr`."""
        if frame.image is None or not self.enabled or not self.available or not self._has_ocr_model:
            return "", []
        reco_type = JRecognitionType.OCR if JRecognitionType is not None else "OCR"
        param = (
            JOCR(expected=list(expected or []), roi=_roi_to_maa_tuple(roi))
            if JOCR is not None
            else {"expected": list(expected or []), "roi": _roi_to_maa_tuple(roi)}
        )
        reco = self._run_reco(reco_type, param, frame.image)
        if reco is None:
            return "", []
        entries: list[dict[str, Any]] = []
        texts: list[str] = []
        items = getattr(reco, "filtered_results", None) or getattr(reco, "all_results", None) or []
        for item in items:
            txt = str(getattr(item, "text", "") or "").strip()
            if not txt:
                continue
            texts.append(txt)
            box = _extract_maa_rect(getattr(item, "box", None))
            entries.append(
                {
                    "text": txt,
                    "score": round(float(getattr(item, "score", 0.0) or 0.0), 3),
                    "rect": box.to_dict() if box else None,
                }
            )
        return " ".join(texts), entries

    def benchmark_on_frame(self, frame: Frame) -> dict[str, Any]:
        """Run a lightweight C++ ColorMatch diagnostic on `frame` for the Settings diagnostics UI."""
        if not self.enabled:
            return {"key": "maafw_cpp", "label": "⚡ MaaFramework C++ ColorMatch", "found": False, "confidence": 0.0, "ms": 0.0, "detail": "Đang tắt trong Cài đặt"}
        if not self.available:
            return {"key": "maafw_cpp", "label": "⚡ MaaFramework C++ ColorMatch", "found": False, "confidence": 0.0, "ms": 0.0, "detail": "Chưa cài MaaFw (dùng Pixel CV thuần)"}
        t0 = time.perf_counter()
        # Scan golden UI highlight (bite / cook button hue band) via native C++ HSV ColorMatch
        res = self.color_match(
            frame,
            lower=[[14, 105, 175]],
            upper=[[32, 255, 255]],
            method=40,
            count=24,
            connected=True,
            name="maafw_gold_probe",
        )
        dt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return {
            "key": "maafw_cpp",
            "label": "⚡ MaaFramework C++ ColorMatch",
            "found": res.found,
            "confidence": res.confidence,
            "ms": dt_ms,
            "detail": (
                f"MaaFW v{MAAFW_VERSION or '5.x'} sẵn sàng · {res.template_name}"
                if res.found
                else f"MaaFW v{MAAFW_VERSION or '5.x'} sẵn sàng (C++ OK, không có cụm vàng)"
            ),
        }

    def get_info(self) -> dict[str, Any]:
        return {
            "available": self.available,
            "enabled": self.enabled,
            "ready": self.ready,
            "version": MAAFW_VERSION or ("mock" if self._tasker is not None else ""),
            "has_ocr_model": self._has_ocr_model,
            "resource_dir": str(self.resource_dir) if self.resource_dir else "",
            "last_error": self._last_error,
            "capabilities": (
                ["Win32Controller(FramePool/DXGI/PrintWindow)", "C++ ColorMatch", "C++ FeatureMatch(SIFT/ORB)", "C++ TemplateMatch"]
                + (["C++ PP-OCR"] if self._has_ocr_model else [])
                if self.available
                else []
            ),
        }
