"""Screen capture backends: Windows mss/OpenCV capture and Mock capture for testing."""

from __future__ import annotations

from abc import ABC, abstractmethod
import time
from typing import Any

from .models import Frame, Rect

try:
    import mss  # type: ignore
except ImportError:
    mss = None

try:
    import numpy as np  # type: ignore
except ImportError:
    np = None

try:
    import cv2  # type: ignore
except ImportError:
    cv2 = None


class ScreenCapture(ABC):
    @abstractmethod
    def grab(self, region: Rect | None = None) -> Frame:
        """Capture the target window client region (or full primary monitor if None)."""

    def encode_jpeg(self, frame: Frame, quality: int = 75) -> bytes | None:
        if frame.image is None or cv2 is None:
            return None
        ok, buf = cv2.imencode(".jpg", frame.image, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
        return bytes(buf) if ok else None

    def close(self) -> None:
        pass


class MssScreenCapture(ScreenCapture):
    """High-FPS Windows/Desktop screen capture using mss + numpy/OpenCV."""

    def __init__(self) -> None:
        if mss is None or np is None:
            raise RuntimeError(
                "mss and numpy are required for MssScreenCapture. "
                "Install requirements-windows.txt on Windows."
            )
        self._sct = mss.mss()

    def grab(self, region: Rect | None = None) -> Frame:
        if region is None:
            monitor = self._sct.monitors[1]
            ox, oy = int(monitor["left"]), int(monitor["top"])
        else:
            monitor = {
                "left": region.left,
                "top": region.top,
                "width": region.width,
                "height": region.height,
            }
            ox, oy = region.left, region.top
        raw = self._sct.grab(monitor)
        # Convert BGRA -> BGR for OpenCV
        img = np.array(raw, dtype=np.uint8)[:, :, :3]
        h, w = img.shape[:2]
        sw = region.width if region is not None and region.width > 0 else w
        sh = region.height if region is not None and region.height > 0 else h
        return Frame(
            width=w,
            height=h,
            timestamp=time.time(),
            image=img,
            origin_x=ox,
            origin_y=oy,
            screen_width=sw,
            screen_height=sh,
        )

    def close(self) -> None:
        try:
            self._sct.close()
        except Exception:
            pass


class MockScreenCapture(ScreenCapture):
    """Produces synthetic frames (with optional scripted signals) for tests & dry-run demos."""

    def __init__(self, width: int = 1920, height: int = 1080) -> None:
        self.width = width
        self.height = height
        self._scripted_signals: list[dict[str, Any]] = []
        self._default_signals: dict[str, Any] = {}

    def set_default_signals(self, signals: dict[str, Any]) -> None:
        self._default_signals = dict(signals)

    def enqueue_signals(self, signals: dict[str, Any]) -> None:
        self._scripted_signals.append(dict(signals))

    def grab(self, region: Rect | None = None) -> Frame:
        w = region.width if region else self.width
        h = region.height if region else self.height
        ox = region.left if region else 0
        oy = region.top if region else 0
        signals = self._scripted_signals.pop(0) if self._scripted_signals else dict(self._default_signals)
        return Frame(
            width=w,
            height=h,
            timestamp=time.time(),
            image=None,
            origin_x=ox,
            origin_y=oy,
            mock_signals=signals,
        )
