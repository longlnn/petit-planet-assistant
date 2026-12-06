"""Farming automation module for Petit Planet.

Supports 3 modes (because planting & watering in Petit Planet have no on-screen prompt buttons):
  1. `grid_auto`   : Snake-pattern traversal over a (grid_cols x grid_rows) garden bed using
                     equipped tool (Watering Can / Seeds / Harvest), auto-stops when bed is done.
  2. `assist_walk` : Player steers freely with WASD; assistant presses the equipped tool key
                     rhythmically (great for irregular garden layouts).
  3. `template`    : Optional CV template detection (`farm_harvest.png` / `farm_water.png` / `farm_plant.png`).
"""

from __future__ import annotations

import time
from typing import Any

from ..core.models import Frame
from .base import BaseTask

OPPOSITE_DIR = {"d": "a", "a": "d", "w": "s", "s": "w"}
ACTION_LABELS = {
    "water": "Tưới nước",
    "plant": "Gieo hạt",
    "harvest": "Thu hoạch",
}


class FarmingTask(BaseTask):
    name = "farming"
    display_name = "Trồng trọt, tưới nước & thu hoạch (Farming)"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.state = "idle"
        self.last_action_ts: float = 0.0
        self._next_allowed_ts: float = 0.0
        self._grid_plan: list[tuple[str, Any]] = []
        self._plan_index: int = 0

    def _build_grid_plan(self) -> list[tuple[str, Any]]:
        cfg = self.cfg
        cols = max(1, min(30, int(cfg.get("grid_cols", 4))))
        rows = max(1, min(30, int(cfg.get("grid_rows", 3))))
        first_dir = str(cfg.get("first_row_dir", "d")).strip().lower()
        if first_dir not in ("a", "d", "w", "s"):
            first_dir = "d"
        next_row_dir = str(cfg.get("next_row_dir", "s")).strip().lower()
        if next_row_dir not in ("a", "d", "w", "s"):
            next_row_dir = "s"
        reverse_dir = OPPOSITE_DIR.get(first_dir, "a")

        plan: list[tuple[str, Any]] = []
        for r in range(rows):
            row_dir = first_dir if (r % 2 == 0) else reverse_dir
            for c in range(cols):
                plot_col = (c + 1) if (r % 2 == 0) else (cols - c)
                plan.append(("act", (r + 1, plot_col, rows, cols)))
                if c < cols - 1:
                    plan.append(("move", row_dir))
            if r < rows - 1:
                plan.append(("move", next_row_dir))
        return plan

    def reset(self) -> None:
        super().reset()
        mode = str(self.cfg.get("mode", "grid_auto"))
        self.last_action_ts = 0.0
        self._next_allowed_ts = 0.0
        self._plan_index = 0
        self._grid_plan = self._build_grid_plan() if mode == "grid_auto" else []
        self.state = "running_grid" if mode == "grid_auto" else ("assist_walk" if mode == "assist_walk" else "scanning_plot")
        self.metrics.state = self.state
        self.metrics.extra = {
            "mode": mode,
            "action_type": str(self.cfg.get("action_type", "water")),
            "harvested": 0,
            "watered": 0,
            "planted": 0,
            "plots_done": 0,
            "plots_total": int(self.cfg.get("grid_cols", 4)) * int(self.cfg.get("grid_rows", 3))
            if mode == "grid_auto"
            else 0,
        }

    def step(self, frame: Frame, now: float | None = None) -> str:
        ts = time.monotonic() if now is None else now
        mode = str(self.cfg.get("mode", "grid_auto"))
        if mode == "grid_auto":
            return self._step_grid_auto(frame, ts)
        if mode == "assist_walk":
            return self._step_assist_walk(frame, ts)
        return self._step_template(frame, ts)

    def _record_plot_action(self, action_type: str) -> None:
        if action_type == "harvest":
            self.metrics.extra["harvested"] = self.metrics.extra.get("harvested", 0) + 1
        elif action_type == "plant":
            self.metrics.extra["planted"] = self.metrics.extra.get("planted", 0) + 1
        else:
            self.metrics.extra["watered"] = self.metrics.extra.get("watered", 0) + 1
        self.metrics.extra["plots_done"] = self.metrics.extra.get("plots_done", 0) + 1
        self.metrics.cycles_completed += 1

    def _step_grid_auto(self, frame: Frame, ts: float) -> str:
        if ts < self._next_allowed_ts:
            self.prev_frame = frame
            return self.state

        if self._plan_index >= len(self._grid_plan):
            action_type = str(self.cfg.get("action_type", "water"))
            label = ACTION_LABELS.get(action_type, action_type)
            cols = int(self.cfg.get("grid_cols", 4))
            rows = int(self.cfg.get("grid_rows", 3))
            if action_type == "plant" and self.companion_db is not None:
                crop_name = str(self.cfg.get("default_crop_name", "Starberry"))
                growth_min = int(self.cfg.get("default_crop_growth_minutes", 45))
                try:
                    self.companion_db.add_crop_timer(
                        crop_name=crop_name,
                        plot_label=f"Luống {cols}x{rows}",
                        growth_minutes=growth_min,
                    )
                    self.log("info", f"Đã tạo bộ đếm thu hoạch {crop_name} ({growth_min} phút) cho luống {cols}x{rows}.")
                except Exception:
                    pass
            self.log("info", f"Hoàn tất {label} toàn bộ luống {cols}x{rows} ({self.metrics.extra.get('plots_done', 0)} ô)!")
            self.state = "completed"
            self.metrics.state = self.state
            self.prev_frame = frame
            return "completed"

        op, payload = self._grid_plan[self._plan_index]
        self._plan_index += 1
        cfg = self.cfg

        if op == "act":
            row_i, col_i, total_r, total_c = payload
            action_type = str(cfg.get("action_type", "water"))
            label = ACTION_LABELS.get(action_type, action_type)
            tool_key = str(cfg.get("tool_key", "mouse_left"))
            hold_ms = int(cfg.get("tool_hold_ms", 140))
            wait_sec = float(cfg.get("action_wait_sec", 1.1))

            self.input_ctrl.press(tool_key, hold_ms=hold_ms)
            self.metrics.actions_performed += 1
            self._record_plot_action(action_type)
            self.metrics.last_action = f"{label} hàng {row_i}/{total_r} - ô {col_i}/{total_c} ({tool_key})"
            self.log("info", self.metrics.last_action)
            self.state = f"grid_r{row_i}_c{col_i}"
            self.metrics.state = self.state
            self._next_allowed_ts = ts + max(0.15, wait_sec)
        else:
            move_key = str(payload)
            move_ms = int(cfg.get("step_move_ms", 320))
            self.input_ctrl.press(move_key, hold_ms=move_ms)
            self.metrics.actions_performed += 1
            self.metrics.last_action = f"Bước sang ô tiếp ({move_key.upper()}, {move_ms}ms)"
            self.state = "moving_next_plot"
            self.metrics.state = self.state
            self._next_allowed_ts = ts + 0.35

        self.prev_frame = frame
        return self.state

    def _step_assist_walk(self, frame: Frame, ts: float) -> str:
        cfg = self.cfg
        wait_sec = max(0.25, float(cfg.get("action_wait_sec", 0.9)))
        if self.last_action_ts and (ts - self.last_action_ts) < wait_sec:
            self.prev_frame = frame
            return self.state

        action_type = str(cfg.get("action_type", "water"))
        label = ACTION_LABELS.get(action_type, action_type)
        tool_key = str(cfg.get("tool_key", "mouse_left"))
        hold_ms = int(cfg.get("tool_hold_ms", 140))

        self.input_ctrl.press(tool_key, hold_ms=hold_ms)
        self.metrics.actions_performed += 1
        self._record_plot_action(action_type)
        self.metrics.last_action = f"{label} theo nhịp ({tool_key})"
        self.last_action_ts = ts
        self.state = "assist_walk"
        self.metrics.state = self.state
        self.prev_frame = frame
        return self.state

    def _step_template(self, frame: Frame, ts: float) -> str:
        cfg = self.cfg
        delay = float(cfg.get("step_delay_sec", 1.1))
        if self.last_action_ts and (ts - self.last_action_ts) < delay:
            self.prev_frame = frame
            return self.state

        prompt_roi = self.roi("farming_prompt", frame)
        thresh = float(cfg.get("template_threshold", 0.76))

        # Priority 1: Harvest ripe crop
        harvest = self.vision.match_template(frame, "farm_harvest.png", roi=prompt_roi, threshold=thresh)
        if harvest.found:
            key = self.keybinds.get("interact", "f")
            self.input_ctrl.press(key, hold_ms=85)
            self.metrics.actions_performed += 1
            self._record_plot_action("harvest")
            self.metrics.last_detection = f"icon thu hoạch ({harvest.confidence:.2f})"
            self.metrics.last_action = f"Thu hoạch ({key.upper()})"
            self.log("info", "Phát hiện cây chín -> thực hiện thu hoạch.")
            self.last_action_ts = ts
            self.state = "harvested"
            self.metrics.state = self.state
            self.prev_frame = frame
            return self.state

        # Priority 2: Water dry plot
        if bool(cfg.get("auto_water", True)):
            water = self.vision.match_template(frame, "farm_water.png", roi=prompt_roi, threshold=thresh)
            if water.found:
                key = self.keybinds.get("water_can", "e")
                self.input_ctrl.press(key, hold_ms=110)
                self.metrics.actions_performed += 1
                self._record_plot_action("water")
                self.metrics.last_detection = f"icon tưới nước ({water.confidence:.2f})"
                self.metrics.last_action = f"Tưới nước ({key.upper()})"
                self.log("info", "Phát hiện ô đất cần tưới -> tưới nước.")
                self.last_action_ts = ts
                self.state = "watered"
                self.metrics.state = self.state
                self.prev_frame = frame
                return self.state

        # Priority 3: Plant seed on empty plot & register timer in Companion DB
        if bool(cfg.get("auto_replant", True)):
            plant = self.vision.match_template(frame, "farm_plant.png", roi=prompt_roi, threshold=thresh)
            if plant.found:
                key = self.keybinds.get("plant_seed", "r")
                self.input_ctrl.press(key, hold_ms=90)
                self.metrics.actions_performed += 1
                self._record_plot_action("plant")
                crop_name = str(cfg.get("default_crop_name", "Starberry"))
                growth_min = int(cfg.get("default_crop_growth_minutes", 45))
                self.metrics.last_detection = f"icon gieo hạt ({plant.confidence:.2f})"
                self.metrics.last_action = f"Gieo hạt {crop_name} ({key.upper()})"
                if self.companion_db is not None:
                    try:
                        self.companion_db.add_crop_timer(
                            crop_name=crop_name,
                            plot_label=f"Ô vườn #{self.metrics.extra['planted']}",
                            growth_minutes=growth_min,
                        )
                    except Exception:
                        pass
                self.log(
                    "info",
                    f"Đã gieo hạt {crop_name} và tạo bộ đếm thu hoạch {growth_min} phút trong Companion.",
                )
                self.last_action_ts = ts
                self.state = "planted"
                self.metrics.state = self.state
                self.prev_frame = frame
                return self.state

        self.state = "scanning_plot"
        self.metrics.state = self.state
        self.prev_frame = frame
        return self.state
