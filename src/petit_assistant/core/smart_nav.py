"""Smart local navigation helper: Anti-Stuck obstacle dodge, Camera Auto-Aim & Visual Item Seeking.

Runs 100% locally via OpenCV/NumPy + Win32 SendInput with zero API keys and near-zero latency.
"""

from __future__ import annotations

import time
from typing import Any, Callable

from ..config import ConfigManager
from .input_ctrl import InputController
from .models import Frame, Rect
from .vision import VisionEngine


class SmartNavigator:
    """Provides local vision-based obstacle avoidance, camera centering, and collectible seeking."""

    def __init__(
        self,
        config_manager: ConfigManager,
        vision: VisionEngine,
        input_ctrl: InputController,
        log_fn: Callable[[str, str], None],
    ) -> None:
        self.config_manager = config_manager
        self.vision = vision
        self.input_ctrl = input_ctrl
        self._log = log_fn
        self.low_motion_streak: int = 0
        self.unstuck_count: int = 0
        self.aim_adjust_count: int = 0
        self.seek_count: int = 0
        self._dodge_right: bool = False
        self._last_seek_ts: float = 0.0

    @property
    def cfg(self) -> dict[str, Any]:
        return self.config_manager.data.get("smart_nav", {})

    def reset(self) -> None:
        self.low_motion_streak = 0
        self.unstuck_count = 0
        self.aim_adjust_count = 0
        self.seek_count = 0
        self._dodge_right = False
        self._last_seek_ts = 0.0

    def _scene_motion(self, prev_frame: Frame | None, curr_frame: Frame) -> float | None:
        if "scene_motion" in curr_frame.mock_signals:
            return float(curr_frame.mock_signals["scene_motion"])
        if prev_frame is None or not self.vision.has_opencv or prev_frame.image is None or curr_frame.image is None:
            return None
        roi = self.config_manager.get_roi("scene_motion_area", curr_frame.width, curr_frame.height)
        return self.vision.motion_score(prev_frame, curr_frame, roi=roi)

    def check_and_unstick(
        self,
        prev_frame: Frame | None,
        curr_frame: Frame,
        moved_ms: int,
    ) -> bool:
        """Detect if a walking step failed to move the 3D scene and execute an alternating dodge maneuver."""
        cfg = self.cfg
        if not bool(cfg.get("anti_stuck_enabled", True)) or moved_ms < 220:
            return False

        motion = self._scene_motion(prev_frame, curr_frame)
        if motion is None:
            return False

        thresh = float(cfg.get("stuck_motion_threshold", 2.4))
        trigger_n = max(1, int(cfg.get("stuck_trigger_count", 2)))

        if motion < thresh:
            self.low_motion_streak += 1
        else:
            self.low_motion_streak = 0
            return False

        if self.low_motion_streak < trigger_n:
            return False

        # Trigger smart obstacle dodge (back up -> sidestep + gentle camera clear -> step forward)
        self.low_motion_streak = 0
        self.unstuck_count += 1
        self._dodge_right = not self._dodge_right
        side_key = "d" if self._dodge_right else "a"
        side_label = "PHẢI" if self._dodge_right else "TRÁI"
        cam_dx = 65 if self._dodge_right else -65

        self._log(
            "warning",
            f"🧭 Phát hiện kẹt vật cản (chuyển động={motion:.1f}) -> tự lùi & lách sang {side_label}!",
        )
        self.input_ctrl.replay_motion_batch(
            [
                {"keys": ["s"], "dx": 0, "dy": 0, "duration_ms": 260},
                {"keys": [side_key], "dx": cam_dx, "dy": 0, "duration_ms": 440},
                {"keys": ["w"], "dx": -cam_dx // 2, "dy": 0, "duration_ms": 240},
            ]
        )
        return True

    def center_camera_on_point(
        self,
        frame: Frame,
        target_xy: tuple[int, int],
        deadzone_ratio: float = 0.14,
    ) -> int:
        """Rotate 3D camera horizontally to bring a fish shadow / target closer to screen center.

        Returns the horizontal pixel delta applied (0 if already centered or disabled).
        """
        cfg = self.cfg
        if not bool(cfg.get("smart_camera_aim", True)):
            return 0
        tx, _ = target_xy
        half_w = max(1.0, frame.width / 2.0)
        err_x = (tx - half_w) / half_w  # -1.0 (far left) .. +1.0 (far right)
        if abs(err_x) <= deadzone_ratio:
            return 0

        gain = float(cfg.get("aim_camera_gain", 190.0))
        dx = int(round(max(-165.0, min(165.0, err_x * gain))))
        if abs(dx) < 8:
            return 0

        self.aim_adjust_count += 1
        self.input_ctrl.replay_motion_batch([{"keys": [], "dx": dx, "dy": 0, "duration_ms": 130}])
        side = "PHẢI" if dx > 0 else "TRÁI"
        self._log("info", f"🎯 Tự xoay camera sang {side} ({dx:+d}px) đưa bóng cá vào giữa tầm ngắm.")
        return dx

    def try_seek_collectible(
        self,
        frame: Frame,
        interact_key: str,
        now: float | None = None,
    ) -> tuple[bool, str]:
        """Look for a bright collectible glint slightly off-path, steer toward it gently, and pick it up."""
        cfg = self.cfg
        if not bool(cfg.get("smart_seek_items", True)):
            return False, ""
        ts = time.monotonic() if now is None else now
        cooldown = max(0.8, float(cfg.get("seek_cooldown_sec", 2.5)))
        if self._last_seek_ts and (ts - self._last_seek_ts) < cooldown:
            return False, ""

        roi = self.config_manager.get_roi("collectible_scan_area", frame.width, frame.height)
        target = self.vision.detect_collectible_target(frame, roi=roi)
        if not target.found or target.center is None:
            return False, ""

        tx, ty = target.center
        half_w = max(1.0, frame.width / 2.0)
        err_x = (tx - half_w) / half_w
        dx = int(round(max(-115.0, min(115.0, err_x * 125.0))))
        side_key = "d" if err_x > 0.12 else ("a" if err_x < -0.12 else "")
        walk_keys = ["w", side_key] if side_key else ["w"]

        self.input_ctrl.replay_motion_batch(
            [{"keys": walk_keys, "dx": dx, "dy": 0, "duration_ms": 300}]
        )
        self.input_ctrl.press(interact_key, hold_ms=75)
        self._last_seek_ts = ts
        self.seek_count += 1
        desc = f"✨ Tự bẻ lái ({dx:+d}px) tới vật phẩm tại ({tx},{ty}) & nhặt ({interact_key.upper()})"
        self._log("info", desc)
        return True, desc
