"""MaaPetit-style 3D Map Beacon Auto-Walk (`beacon_nav`).

Place a waypoint pin/beacon on your Petit Planet map -> start Beacon Auto-Walk:
  - Continuously tracks the beacon icon on screen (`map_beacon.png` or bright cyan/gold marker).
  - Smoothly rotates 3D camera toward the beacon while running (`W` + optional `Shift`).
  - Automatically jumps (`Space`) or dodges around fences/rocks/trees when Anti-Stuck triggers.
  - Stops cleanly when the beacon vanishes after walking (arrived at destination!).
"""

from __future__ import annotations

import time
from typing import Any

from ..core.models import Frame
from .base import BaseTask


class BeaconNavTask(BaseTask):
    name = "beacon_nav"
    display_name = "Tự chạy theo Pin bản đồ 3D (Beacon Auto-Walk)"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.state = "idle"
        self._has_seen_beacon: bool = False
        self._last_beacon_ts: float = 0.0
        self._last_moved_ms: int = 0
        self._jumped_once: bool = False

    def reset(self) -> None:
        super().reset()
        self.state = "searching_beacon"
        self._has_seen_beacon = False
        self._last_beacon_ts = 0.0
        self._last_moved_ms = 0
        self._jumped_once = False
        self.metrics.state = self.state
        self.metrics.extra = {
            "steps_taken": 0,
            "jumps": 0,
            "unstuck_count": 0,
            "beacon_seen": False,
        }

    def step(self, frame: Frame, now: float | None = None) -> str:
        ts = time.monotonic() if now is None else now
        cfg = self.cfg

        # Anti-stuck obstacle jump/dodge check after previous run step
        if self._last_moved_ms > 0:
            moved_ms = self._last_moved_ms
            self._last_moved_ms = 0
            motion = self.smart_nav._scene_motion(self.prev_frame, frame)
            stuck_thresh = float(self.smart_nav.cfg.get("stuck_motion_threshold", 2.4))
            if motion is not None and motion < stuck_thresh and bool(cfg.get("auto_jump_obstacles", True)) and not self._jumped_once:
                self._jumped_once = True
                self.input_ctrl.press("space", hold_ms=80)
                self.metrics.actions_performed += 1
                self.metrics.extra["jumps"] = self.metrics.extra.get("jumps", 0) + 1
                self.metrics.last_action = "🦘 Nhảy vượt vật cản (Space)"
                self.log("info", "Phát hiện chướng ngại vật phía trước -> nhảy vượt (Space)!")
                self.state = "jumping"
                self.metrics.state = self.state
                self.prev_frame = frame
                return self.state
            elif self.smart_nav.check_and_unstick(self.prev_frame, frame, moved_ms):
                self._jumped_once = False
                self.metrics.extra["unstuck_count"] = self.smart_nav.unstuck_count
                self.metrics.last_action = "🧭 Lách vòng qua vật cản"
                self.state = "unstuck"
                self.metrics.state = self.state
                self.prev_frame = frame
                return self.state
            else:
                self._jumped_once = False

        beacon_roi = self.roi("beacon_scan_area", frame)
        beacon = self.vision.detect_map_beacon(frame, roi=beacon_roi)
        arrival_sec = max(1.0, float(cfg.get("arrival_miss_sec", 3.0)))

        if beacon.found and beacon.center is not None:
            self._has_seen_beacon = True
            self._last_beacon_ts = ts
            self.metrics.extra["beacon_seen"] = True

            tx, ty = beacon.center
            half_w = max(1.0, frame.width / 2.0)
            err_x = (tx - half_w) / half_w
            gain = float(cfg.get("camera_gain", 175.0))
            dx = 0 if abs(err_x) <= 0.06 else int(round(max(-165.0, min(165.0, err_x * gain))))
            step_ms = max(200, int(cfg.get("step_ms", 520)))
            run_keys = ["w", "shift"] if bool(cfg.get("sprint_enabled", True)) else ["w"]

            self.input_ctrl.replay_motion_batch([{"keys": run_keys, "dx": dx, "dy": 0, "duration_ms": step_ms}])
            self._last_moved_ms = step_ms
            self.metrics.actions_performed += 1
            self.metrics.cycles_completed += 1
            self.metrics.extra["steps_taken"] = self.metrics.extra.get("steps_taken", 0) + 1
            self.metrics.last_detection = f"pin tại ({tx},{ty}) ({beacon.confidence:.2f})"
            self.metrics.last_action = f"🗺️ Chạy tới Pin (xoay {dx:+d}px, {step_ms}ms)"
            self.state = "running_to_beacon"
            self.metrics.state = self.state
            self.prev_frame = frame
            return self.state

        # Beacon not visible
        if self._has_seen_beacon and (ts - self._last_beacon_ts) >= arrival_sec:
            if bool(cfg.get("auto_interact_on_arrive", False)):
                ikey = self.keybinds.get("interact", "f")
                self.input_ctrl.press(ikey, hold_ms=80)
                self.metrics.actions_performed += 1
            self.log("info", f"🏁 Đã tới vị trí Pin bản đồ sau {self.metrics.extra['steps_taken']} bước chạy!")
            self.metrics.last_action = "🏁 Đã đến đích!"
            self.state = "completed"
            self.metrics.state = self.state
            self.prev_frame = frame
            return "completed"

        self.metrics.last_detection = "Đang tìm Pin bản đồ 3D (hãy đặt Pin trên bản đồ hoặc xoay nhẹ camera)"
        self.state = "searching_beacon"
        self.metrics.state = self.state
        self.prev_frame = frame
        return self.state
