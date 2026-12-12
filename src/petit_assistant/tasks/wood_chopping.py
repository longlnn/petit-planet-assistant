"""Auto Wood-Chopping & Hold-F Vacuum Multi-Pickup module for Petit Planet.

Eliminates the daily grind of chopping trees and picking up scattered wood logs/sap one by one:
  - Uses Petit Planet's native **Hold [F] multi-pickup** (`hold_start('f')` -> hold `hold_pickup_ms`
    -> `hold_end('f')`) across non-blocking 40 FPS ticks (always interruptible by F12!).
  - Supports 3 effortless modes:
      1. `spot_assist`  : Chop `swings_per_tree` (default 3) -> Hold F to vacuum all wood/sap ->
                          pause `next_tree_wait_sec` so you can nudge WASD to the next tree -> repeat!
      2. `orchard_grid` : 100% AFK snake-grid walk across neatly planted orchard rows (R x C),
                          chopping & Hold-F vacuuming at every tree!
      3. `route_chop`   : 100% AFK replay of your recorded forest route (F8, `wood_forest`),
                          automatically stopping at every tree pause waypoint to chop & Hold-F vacuum!
  - Works seamlessly with Global Auto-Eat (`Z`) so stamina never stalls your daily wood run.
"""

from __future__ import annotations

import time
from typing import Any

from ..core.models import Frame
from .base import BaseTask

OPPOSITE_DIR = {"w": "s", "s": "w", "a": "d", "d": "a"}


class WoodChoppingTask(BaseTask):
    name = "wood_chop"
    display_name = "Chặt gỗ & Giữ F hút nhặt"

    def __init__(self, *args: Any, route_recorder: Any = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.route_recorder = route_recorder
        self.state: str = "idle"
        self.state_entered_at: float = 0.0
        self._swings_on_tree: int = 0
        self._last_swing_ts: float = 0.0
        self._trees_chopped: int = 0
        self._total_swings: int = 0
        self._vacuum_pickups: int = 0
        self._holding_f: bool = False
        self._holding_axe: bool = False
        self._hold_started_at: float = 0.0
        self._extra_vacuum_done: bool = False
        # Orchard grid state
        self._grid_col: int = 0
        self._grid_row: int = 0
        self._grid_dir_sign: int = 1
        # Route chop state
        self._route_steps: list[dict[str, Any]] = []
        self._route_index: int = 0
        self._route_walk_accum_ms: int = 0

    def reset(self) -> None:
        super().reset()
        self.state = "chopping"
        self.state_entered_at = 0.0
        self._swings_on_tree = 0
        self._last_swing_ts = 0.0
        self._trees_chopped = 0
        self._total_swings = 0
        self._vacuum_pickups = 0
        self._holding_f = False
        self._holding_axe = False
        self._hold_started_at = 0.0
        self._extra_vacuum_done = False
        self._grid_col = 0
        self._grid_row = 0
        self._grid_dir_sign = 1
        self._route_steps = []
        self._route_index = 0
        self._route_walk_accum_ms = 0

        mode = str(self.cfg.get("mode", "spot_assist")).strip().lower()
        if mode == "route_chop" and self.route_recorder is not None:
            self._route_steps = self.route_recorder.load_route("wood_forest")
            # In route_chop mode, start by walking to the first tree stop if route starts with movement
            if self._route_steps and self._route_steps[0].get("keys"):
                self.state = "moving_next"

        self.metrics.state = self.state
        self.metrics.extra = {
            "mode": mode,
            "trees_chopped": 0,
            "total_swings": 0,
            "vacuum_pickups": 0,
            "swings_per_tree": int(self.cfg.get("swings_per_tree", 3)),
            "hold_pickup_ms": int(self.cfg.get("hold_pickup_ms", 1100)),
            "route_steps": len(self._route_steps),
        }

    def on_stop(self) -> None:
        if self._holding_f:
            ikey = str(self.keybinds.get("interact", "f"))
            self.input_ctrl.hold_end(ikey)
            self._holding_f = False
        if self._holding_axe:
            axe_key = str(self.cfg.get("axe_key", "mouse_left")).strip().lower() or "mouse_left"
            self.input_ctrl.hold_end(axe_key)
            self._holding_axe = False
        super().on_stop()

    def _transition(self, new_state: str, ts: float) -> None:
        self.state = new_state
        self.state_entered_at = ts
        self.metrics.state = new_state

    def _release_f_if_held(self) -> None:
        if self._holding_f:
            ikey = str(self.keybinds.get("interact", "f"))
            self.input_ctrl.hold_end(ikey)
            self._holding_f = False

    def _finish_tree_and_route_next(self, ts: float) -> str:
        cfg = self.cfg
        mode = str(cfg.get("mode", "spot_assist")).strip().lower()
        target_trees = max(0, int(cfg.get("target_trees", 0)))

        self._trees_chopped += 1
        self.metrics.cycles_completed = self._trees_chopped
        self.metrics.extra["trees_chopped"] = self._trees_chopped

        if target_trees > 0 and self._trees_chopped >= target_trees:
            self.log(
                "info",
                f"🪵 Hoàn thành chặt & hút gỗ đủ {self._trees_chopped}/{target_trees} cây ({self._total_swings} nhát, {self._vacuum_pickups} lần giữ F)!",
            )
            self._transition("completed", ts)
            return "completed"

        if mode == "orchard_grid":
            cols = max(1, int(cfg.get("grid_cols", 4)))
            rows = max(1, int(cfg.get("grid_rows", 3)))
            if self._trees_chopped >= cols * rows:
                if bool(cfg.get("route_loop", False)):
                    self._grid_col = 0
                    self._grid_row = 0
                    self._grid_dir_sign = 1
                else:
                    self.log(
                        "info",
                        f"🌳 Đã chặt & hút sạch toàn bộ vườn {cols}×{rows} ({self._trees_chopped} cây)!",
                    )
                    self._transition("completed", ts)
                    return "completed"
            self._transition("moving_next", ts)
            return self.state

        if mode == "route_chop":
            if not self._route_steps or self._route_index >= len(self._route_steps):
                if bool(cfg.get("route_loop", False)) and self._route_steps:
                    self._route_index = 0
                    self._route_walk_accum_ms = 0
                    self.log("info", "🔁 Hoàn tất 1 vòng rừng cây -> bắt đầu vòng tiếp theo!")
                    self._transition("moving_next", ts)
                    return self.state
                self.log(
                    "info",
                    f"🗺️ Hoàn tất lộ trình chặt gỗ ({self._trees_chopped} cây, {self._vacuum_pickups} lần giữ F hút gỗ)!",
                )
                self._transition("completed", ts)
                return "completed"
            self._transition("moving_next", ts)
            return self.state

        # Default `spot_assist`: pause briefly so player can walk to next tree (or stop if repeat disabled)
        if not bool(cfg.get("repeat_spot", True)):
            self.log("info", f"🪵 Đã chặt & giữ F hút xong cây #{self._trees_chopped}!")
            self._transition("completed", ts)
            return "completed"

        self._transition("waiting_next_tree", ts)
        return self.state

    def step(self, frame: Frame, now: float | None = None) -> str:
        ts = time.monotonic() if now is None else now
        cfg = self.cfg
        mode = str(cfg.get("mode", "spot_assist")).strip().lower()
        axe_key = str(cfg.get("axe_key", "mouse_left")).strip().lower() or "mouse_left"
        ikey = str(self.keybinds.get("interact", "f")).strip().lower() or "f"
        swings_per_tree = max(1, min(12, int(cfg.get("swings_per_tree", 3))))
        chop_input_mode = str(cfg.get("chop_input_mode", "tap")).strip().lower()
        swing_interval = max(0.35, min(2.5, float(cfg.get("swing_interval_sec", 1.15))))
        swing_hold_ms = max(45, min(300, int(cfg.get("swing_hold_ms", 120))))
        hold_pickup_ms = max(350, min(3500, int(cfg.get("hold_pickup_ms", 1200))))
        hold_pickup_sec = hold_pickup_ms / 1000.0

        if self.state_entered_at == 0.0:
            self.state_entered_at = ts
        elapsed = ts - self.state_entered_at

        # -------------------- 1. CHOP TREE (SWING AXE N TIMES OR HOLD AXE) --------------------
        if self.state == "chopping":
            if chop_input_mode == "hold_axe":
                total_hold_sec = swings_per_tree * swing_interval
                if not self._holding_axe:
                    self.input_ctrl.hold_start(axe_key)
                    self._holding_axe = True
                    self._hold_started_at = ts
                    self.metrics.actions_performed += 1
                    self.metrics.last_action = f"🪓 Nhấn GIỮ chuột chặt cây #{self._trees_chopped + 1} ({swings_per_tree} nhát ~{total_hold_sec:.1f}s)"
                held_axe = ts - self._hold_started_at
                est_swings = min(swings_per_tree, max(1, int(held_axe / swing_interval) + 1))
                self.metrics.last_detection = f"🪓 Đang GIỮ rìu chặt cây #{self._trees_chopped + 1} ({est_swings}/{swings_per_tree} nhát)"
                if held_axe >= total_hold_sec:
                    self.input_ctrl.hold_end(axe_key)
                    self._holding_axe = False
                    self._total_swings += swings_per_tree
                    self.metrics.extra["total_swings"] = self._total_swings
                    self._swings_on_tree = 0
                    self._extra_vacuum_done = False
                    self._transition("vacuum_settle", ts)
                self.prev_frame = frame
                return self.state

            if self._swings_on_tree == 0 or (ts - self._last_swing_ts) >= swing_interval:
                try:
                    self.input_ctrl.press(axe_key, hold_ms=swing_hold_ms, fast=True)
                except TypeError:
                    self.input_ctrl.press(axe_key, hold_ms=swing_hold_ms)
                post_ts = time.monotonic() if now is None else ts
                self._swings_on_tree += 1
                self._total_swings += 1
                self._last_swing_ts = post_ts
                self.metrics.actions_performed += 1
                self.metrics.extra["total_swings"] = self._total_swings
                self.metrics.last_detection = f"🪓 Đang chặt cây #{self._trees_chopped + 1} ({self._swings_on_tree}/{swings_per_tree} nhát)"
                self.metrics.last_action = f"🪓 Vung rìu nhát {self._swings_on_tree}/{swings_per_tree} (cây #{self._trees_chopped + 1})"

                if self._swings_on_tree >= swings_per_tree:
                    self._swings_on_tree = 0
                    self._extra_vacuum_done = False
                    self._transition("vacuum_settle", post_ts)
            self.prev_frame = frame
            return self.state

        # -------------------- 2. WAIT FOR FINAL AXE SWING & DROPPED LOGS TO LAND --------------------
        if self.state == "vacuum_settle":
            settle_sec = max(0.08, float(cfg.get("drop_settle_sec", 0.95)))
            self.metrics.last_detection = f"🪵 Đợi gỗ rơi xuống đất ({elapsed:.2f}/{settle_sec:.2f}s)..."
            if elapsed >= settle_sec:
                self.input_ctrl.hold_start(ikey)
                self._holding_f = True
                self._hold_started_at = ts
                self.metrics.actions_performed += 1
                self.metrics.last_action = f"🧲 Nhấn GIỮ [{ikey.upper()}] ({hold_pickup_ms}ms) hút toàn bộ gỗ xung quanh..."
                self.log("info", self.metrics.last_action)
                self._transition("vacuum_pickup", ts)
            self.prev_frame = frame
            return self.state

        # -------------------- 3. HOLD [F] MULTI-PICKUP VACUUM (NON-BLOCKING!) --------------------
        if self.state == "vacuum_pickup":
            if not self._holding_f:
                self.input_ctrl.hold_start(ikey)
                self._holding_f = True
                self._hold_started_at = ts

            held_sec = ts - self._hold_started_at
            target_hold = min(0.85, hold_pickup_sec) if self._extra_vacuum_done else hold_pickup_sec
            self.metrics.last_detection = f"🧲 Đang GIỮ [{ikey.upper()}] hút gỗ ({held_sec:.2f}/{target_hold:.2f}s)..."

            if held_sec >= target_hold:
                self._release_f_if_held()
                self._vacuum_pickups += 1
                self.metrics.extra["vacuum_pickups"] = self._vacuum_pickups

                # Smart 2nd vacuum pass if `[F]` pickup prompt is STILL visible (extra scattered logs/sap!)
                if (
                    bool(cfg.get("auto_extra_vacuum", True))
                    and not self._extra_vacuum_done
                    and hasattr(self.vision, "detect_interact_pickup_pixel")
                ):
                    still_drop = self.vision.detect_interact_pickup_pixel(frame)
                    if still_drop.found:
                        self._extra_vacuum_done = True
                        self.log("info", f"🧲 Vẫn còn vật phẩm gần đó -> GIỮ [{ikey.upper()}] hút sạch thêm 1 lượt!")
                        self.input_ctrl.hold_start(ikey)
                        self._holding_f = True
                        self._hold_started_at = ts
                        self._transition("vacuum_pickup", ts)
                        self.prev_frame = frame
                        return self.state

                res_state = self._finish_tree_and_route_next(ts)
                self.prev_frame = frame
                return res_state

            self.prev_frame = frame
            return self.state

        # -------------------- 4. WAIT FOR PLAYER TO WALK TO NEXT TREE (`spot_assist`) --------------------
        if self.state == "waiting_next_tree":
            wait_sec = max(0.35, min(6.0, float(cfg.get("next_tree_wait_sec", 1.8))))
            self.metrics.last_detection = f"🚶 Đi tới cây tiếp theo ({elapsed:.1f}/{wait_sec:.1f}s) · đã chặt {self._trees_chopped} cây"
            if elapsed >= wait_sec:
                self._swings_on_tree = 0
                self._transition("chopping", ts)
            self.prev_frame = frame
            return self.state

        # -------------------- 5. AUTO-MOVE TO NEXT TREE (`orchard_grid` OR `route_chop`) --------------------
        if self.state == "moving_next":
            if mode == "orchard_grid":
                cols = max(1, int(cfg.get("grid_cols", 4)))
                first_dir = str(cfg.get("first_row_dir", "d")).strip().lower() or "d"
                next_row_dir = str(cfg.get("next_row_dir", "s")).strip().lower() or "s"
                step_ms = max(150, int(cfg.get("step_move_ms", 650)))
                row_ms = max(150, int(cfg.get("row_move_ms", 850)))

                if self._grid_col < cols - 1:
                    move_key = first_dir if self._grid_dir_sign > 0 else OPPOSITE_DIR.get(first_dir, "a")
                    dur = step_ms
                    self._grid_col += 1
                else:
                    move_key = next_row_dir
                    dur = row_ms
                    self._grid_row += 1
                    self._grid_col = 0
                    self._grid_dir_sign *= -1

                self.input_ctrl.press(move_key, hold_ms=dur)
                self.metrics.actions_performed += 1
                self.metrics.last_action = f"🚶 Đi tới cây hàng {self._grid_row + 1} cột {self._grid_col + 1} ({move_key.upper()} {dur}ms)"
                self._swings_on_tree = 0
                self._transition("chopping", ts)
                self.prev_frame = frame
                return self.state

            if mode == "route_chop":
                if not self._route_steps or self._route_index >= len(self._route_steps):
                    self._swings_on_tree = 0
                    self._transition("chopping", ts)
                    self.prev_frame = frame
                    return self.state

                batch: list[dict[str, Any]] = []
                reached_tree_stop = False
                max_walk_ms = max(800, int(float(cfg.get("route_chop_interval_sec", 3.0)) * 1000))

                while self._route_index < len(self._route_steps):
                    seg = self._route_steps[self._route_index]
                    self._route_index += 1
                    keys = seg.get("keys", [])
                    dur = int(seg.get("duration_ms", 100))
                    # Recorded pause >= 350ms while standing still = Tree Chop Waypoint!
                    if not keys and int(seg.get("dx", 0)) == 0 and int(seg.get("dy", 0)) == 0 and dur >= 350:
                        reached_tree_stop = True
                        break
                    batch.append(seg)
                    self._route_walk_accum_ms += dur
                    if self._route_walk_accum_ms >= max_walk_ms:
                        self._route_walk_accum_ms = 0
                        reached_tree_stop = True
                        break

                if batch:
                    self.input_ctrl.replay_motion_batch(batch)
                    self.metrics.actions_performed += 1
                    self.metrics.last_action = f"🗺️ Di chuyển theo lộ trình rừng ({self._route_index}/{len(self._route_steps)})"

                if reached_tree_stop or self._route_index >= len(self._route_steps):
                    self._route_walk_accum_ms = 0
                    self._swings_on_tree = 0
                    self._transition("chopping", ts)
                self.prev_frame = frame
                return self.state

            self._transition("chopping", ts)

        self.prev_frame = frame
        return self.state
