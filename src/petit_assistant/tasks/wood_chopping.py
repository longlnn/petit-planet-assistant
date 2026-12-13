"""Auto Wood-Chopping & Proactive Hold-F Vacuum Multi-Pickup module for Petit Planet.

Eliminates the daily grind of chopping trees and picking up scattered wood logs/sap one by one:
  - Uses Petit Planet's native **Hold [F] multi-pickup** (`hold_start('f')` -> hold `hold_pickup_ms`
    -> `hold_end('f')`) across non-blocking 40 FPS ticks (always interruptible by F12!).
  - **Proactive & Decoupled Pickup Scanning (`pickup_mode = "proactive_scan"`, DEFAULT)**:
      * Does NOT force a rigid "chop first, vacuum later" sequence!
      * Whenever `[F] Nhặt` (pixel pill or OCR `"Nhặt"/"Hái"/"Lượm"`) is detected — before chopping,
        between swings, right after a tree falls, or while walking to the next tree — immediately
        holds `F` to vacuum all items nearby, repeating until nothing remains.
      * After finishing a tree, actively scans around the trunk (`scan_pickup_around`: camera sweep
        + gentle micro-probes in `spot_assist`, camera-only sweep in `orchard_grid`/`route_chop`)
        to catch scattered logs and Hold-`F` vacuum them all!
  - Also supports optional `pickup_mode = "fixed_sequence"` (classic fixed chop -> blind hold F).
  - Supports 3 effortless navigation modes:
      1. `spot_assist`  : Chop & proactively scan/vacuum around -> pause so you nudge WASD to next tree.
      2. `orchard_grid` : 100% AFK snake-grid walk across planted orchard rows (R x C).
      3. `route_chop`   : 100% AFK replay of recorded forest route (F8, `wood_forest`).
"""

from __future__ import annotations

import time
import unicodedata
from typing import Any

from ..core.models import Frame
from .base import BaseTask

OPPOSITE_DIR = {"w": "s", "s": "w", "a": "d", "d": "a"}
PICKUP_WORDS = ("nhat", "hai", "luom", "thu hoach", "pick", "gather", "collect", "harvest", "拾取", "采集", "捡起")


def _norm_txt(text: str) -> str:
    low = str(text or "").strip().lower().replace("đ", "d")
    decomposed = unicodedata.normalize("NFD", low)
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")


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
        self._vacuum_pass_count: int = 0
        self._vacuum_resume_state: str = "chopping"
        self._vacuum_is_post_chop: bool = False
        self._last_proactive_pickup_ts: float = 0.0
        self._proactive_block_until: float = 0.0
        self._last_ocr_scan_ts: float = 0.0
        # Post-chop around-scan state
        self._scan_phase_idx: int = 0
        self._scan_phase_ts: float = 0.0
        self._scan_probe_dispatched: bool = False
        self._scan_found_any: bool = False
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
        self._vacuum_pass_count = 0
        self._vacuum_resume_state = "chopping"
        self._vacuum_is_post_chop = False
        self._last_proactive_pickup_ts = 0.0
        self._proactive_block_until = 0.0
        self._last_ocr_scan_ts = 0.0
        self._scan_phase_idx = 0
        self._scan_phase_ts = 0.0
        self._scan_probe_dispatched = False
        self._scan_found_any = False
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
            "pickup_mode": str(self.cfg.get("pickup_mode", "proactive_scan")).strip().lower(),
            "trees_chopped": 0,
            "total_swings": 0,
            "vacuum_pickups": 0,
            "swings_per_tree": int(self.cfg.get("swings_per_tree", 3)),
            "hold_pickup_ms": int(self.cfg.get("hold_pickup_ms", 1200)),
            "route_steps": len(self._route_steps),
        }

    def on_stop(self) -> None:
        self._release_f_if_held()
        self._release_axe_if_held()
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

    def _release_axe_if_held(self) -> None:
        if self._holding_axe:
            axe_key = str(self.cfg.get("axe_key", "mouse_left")).strip().lower() or "mouse_left"
            self.input_ctrl.hold_end(axe_key)
            self._holding_axe = False

    def _detect_pickup_prompt(self, frame: Frame, ts: float, *, allow_live_ocr: bool = False) -> tuple[bool, str]:
        """Fast (<0.5ms) pure-pixel `[F] Nhặt` scanner + optional throttled OCR text check."""
        if hasattr(self.vision, "detect_interact_pickup_pixel"):
            pix = self.vision.detect_interact_pickup_pixel(frame)
            if pix.found:
                return True, f"pixel [F] ({pix.confidence:.2f})"

        has_mock_ocr = "ocr_text" in frame.mock_signals
        if has_mock_ocr or (allow_live_ocr and getattr(self.vision, "has_ocr", False) and (ts - self._last_ocr_scan_ts) >= 0.45):
            if not has_mock_ocr:
                self._last_ocr_scan_ts = ts
            try:
                roi = self.roi("interact_prompt", frame)
                raw_txt = self.vision.read_text(frame, roi=roi).strip()
            except Exception:
                raw_txt = ""
            if raw_txt:
                norm = _norm_txt(raw_txt)
                for kw in PICKUP_WORDS:
                    if kw in norm:
                        return True, f"chữ '{raw_txt[:18]}'"
        return False, ""

    def _start_vacuum(
        self,
        ts: float,
        ikey: str,
        hold_pickup_ms: int,
        *,
        resume_state: str,
        is_post_chop: bool,
        reason: str,
    ) -> str:
        self._release_axe_if_held()
        self.input_ctrl.hold_start(ikey)
        self._holding_f = True
        self._hold_started_at = ts
        self._vacuum_pass_count = 0
        self._vacuum_resume_state = resume_state
        self._vacuum_is_post_chop = is_post_chop
        self.metrics.actions_performed += 1
        self.metrics.last_action = f"🧲 {reason} -> GIỮ [{ikey.upper()}] ({hold_pickup_ms}ms) hút sạch đồ!"
        self.log("info", self.metrics.last_action)
        self._transition("vacuum_pickup", ts)
        return self.state

    def _enter_post_chop_scan(self, ts: float) -> str:
        self._scan_phase_idx = 0
        self._scan_phase_ts = ts
        self._scan_probe_dispatched = False
        self._scan_found_any = False
        self._transition("scan_pickup_around", ts)
        return self.state

    def _finish_tree_and_route_next(self, ts: float) -> str:
        cfg = self.cfg
        mode = str(cfg.get("mode", "spot_assist")).strip().lower()
        target_trees = max(0, int(cfg.get("target_trees", 0)))

        self._trees_chopped += 1
        self._scan_phase_idx = 0
        self._scan_found_any = False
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
        pickup_mode = str(cfg.get("pickup_mode", "proactive_scan")).strip().lower()
        proactive = pickup_mode != "fixed_sequence"
        scan_around = bool(cfg.get("scan_around_enabled", True))
        max_vac_passes = max(1, min(6, int(cfg.get("max_vacuum_passes", 4 if proactive else 2))))
        axe_key = str(cfg.get("axe_key", "mouse_left")).strip().lower() or "mouse_left"
        ikey = str(self.keybinds.get("interact", "f")).strip().lower() or "f"
        swings_per_tree = max(1, min(12, int(cfg.get("swings_per_tree", 3))))
        chop_input_mode = str(cfg.get("chop_input_mode", "tap")).strip().lower()
        swing_interval = max(0.35, min(2.5, float(cfg.get("swing_interval_sec", 1.15))))
        swing_hold_ms = max(45, min(300, int(cfg.get("swing_hold_ms", 120))))
        hold_pickup_ms = max(350, min(3500, int(cfg.get("hold_pickup_ms", 1200))))
        hold_pickup_sec = hold_pickup_ms / 1000.0

        self.metrics.extra["pickup_mode"] = pickup_mode

        if self.state_entered_at == 0.0:
            self.state_entered_at = ts
        elapsed = ts - self.state_entered_at

        # -------------------- 0. DECOUPLED PROACTIVE PICKUP INTERRUPT (ANYTIME!) --------------------
        # When `proactive_scan` is active, spotting `[F] Nhặt` while standing, between swings,
        # or walking to the next tree IMMEDIATELY triggers Hold-F vacuum — no need to wait for chop order!
        if (
            proactive
            and not self._holding_f
            and not self._holding_axe
            and ts >= self._proactive_block_until
            and (ts - self._last_proactive_pickup_ts) >= 0.25
            and self.state in ("chopping", "waiting_next_tree")
        ):
            found_p, src_p = self._detect_pickup_prompt(frame, ts, allow_live_ocr=False)
            if found_p:
                resume_st = self.state
                res = self._start_vacuum(
                    ts,
                    ikey,
                    hold_pickup_ms,
                    resume_state=resume_st,
                    is_post_chop=False,
                    reason=f"Thấy {src_p} xung quanh",
                )
                self.prev_frame = frame
                return res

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
                    self._vacuum_pass_count = 0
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
                    self._vacuum_pass_count = 0
                    self._transition("vacuum_settle", post_ts)
            self.prev_frame = frame
            return self.state

        # -------------------- 2. WAIT FOR FINAL AXE SWING & DROPPED LOGS TO LAND --------------------
        if self.state == "vacuum_settle":
            settle_sec = max(0.08, float(cfg.get("drop_settle_sec", 0.95)))
            self.metrics.last_detection = f"🪵 Đợi gỗ rơi xuống đất ({elapsed:.2f}/{settle_sec:.2f}s)..."

            # In proactive mode, as soon as the final swing clears (>=0.25s) and `[F] Nhặt` appears, vacuum immediately!
            if proactive and elapsed >= min(0.25, settle_sec):
                found_p, src_p = self._detect_pickup_prompt(frame, ts, allow_live_ocr=False)
                if found_p:
                    self._scan_found_any = True
                    res = self._start_vacuum(
                        ts,
                        ikey,
                        hold_pickup_ms,
                        resume_state="scan_pickup_around",
                        is_post_chop=True,
                        reason=f"Chặt xong thấy {src_p}",
                    )
                    self.prev_frame = frame
                    return res

            if elapsed >= settle_sec:
                if proactive:
                    # Enter active around-scan instead of blindly holding F when nothing is in range!
                    res = self._enter_post_chop_scan(ts)
                    self.prev_frame = frame
                    return res

                # Legacy `fixed_sequence`: blindly hold F right after settle
                res = self._start_vacuum(
                    ts,
                    ikey,
                    hold_pickup_ms,
                    resume_state="chopping",
                    is_post_chop=True,
                    reason="Chặt xong -> giữ F hút gỗ",
                )
                self.prev_frame = frame
                return res

            self.prev_frame = frame
            return self.state

        # -------------------- 2B. PROACTIVE POST-CHOP AROUND-SCAN (`scan_pickup_around`) --------------------
        if self.state == "scan_pickup_around":
            found_p, src_p = self._detect_pickup_prompt(frame, ts, allow_live_ocr=True)
            if found_p:
                self._scan_found_any = True
                res = self._start_vacuum(
                    ts,
                    ikey,
                    hold_pickup_ms,
                    resume_state="scan_pickup_around",
                    is_post_chop=True,
                    reason=f"Quét quanh cây thấy {src_p}",
                )
                self.prev_frame = frame
                return res

            phase_elapsed = ts - self._scan_phase_ts
            # Phase 0: quick in-place scan (0.28s) before nudging/sweeping around
            if self._scan_phase_idx == 0:
                self.metrics.last_detection = "🔎 Đang quét chữ [F] Nhặt ngay tại chỗ..."
                if phase_elapsed >= 0.28:
                    if not scan_around:
                        res = self._finish_tree_and_route_next(ts)
                        self.prev_frame = frame
                        return res
                    self._scan_phase_idx = 1
                    self._scan_phase_ts = ts
                    self._scan_probe_dispatched = False
                self.prev_frame = frame
                return self.state

            # Probes 1..4 around the tree trunk (micro-steps in spot_assist; camera-only in orchard_grid/route_chop)
            probes: list[tuple[str, int, str, int]]
            if mode == "spot_assist":
                probes = [
                    ("Quét bên trái gốc cây", -110, "a", 150),
                    ("Quét bên phải gốc cây", 220, "d", 260),
                    ("Quét phía trước gốc cây", -110, "w", 160),
                    ("Quét vòng lại quanh gốc", 0, "s", 160),
                ]
            else:
                probes = [
                    ("Xoay camera quét bên trái", -130, "", 0),
                    ("Xoay camera quét bên phải", 260, "", 0),
                    ("Đưa camera về giữa", -130, "", 0),
                ]

            # Execute current probe once when entering its phase, then watch for 0.26s at 40 FPS
            probe_i = self._scan_phase_idx - 1
            if probe_i < len(probes):
                label, cam_dx, mv_key, mv_ms = probes[probe_i]
                if not self._scan_probe_dispatched:
                    self._scan_probe_dispatched = True
                    self._scan_phase_ts = ts
                    if cam_dx and hasattr(self.input_ctrl, "move_relative"):
                        self.input_ctrl.move_relative(cam_dx, 0)
                    if mv_key and mv_ms > 0:
                        try:
                            self.input_ctrl.press(mv_key, hold_ms=mv_ms, fast=True)
                        except TypeError:
                            self.input_ctrl.press(mv_key, hold_ms=mv_ms)
                    self.metrics.last_action = f"🔎 {label} tìm chữ [F] Nhặt"
                self.metrics.last_detection = f"🔎 {label} ({probe_i + 1}/{len(probes)})..."
                if (ts - self._scan_phase_ts) >= 0.26:
                    self._scan_phase_idx += 1
                    self._scan_phase_ts = ts
                    self._scan_probe_dispatched = False
                self.prev_frame = frame
                return self.state

            # Finished full around-scan cleanly -> move on to next tree!
            if self._scan_found_any:
                self.log("info", f"✅ Đã quét & hút sạch đồ quanh cây #{self._trees_chopped + 1}!")
            else:
                self.log("info", f"🔎 Quét quanh cây #{self._trees_chopped + 1} không còn chữ [F] Nhặt -> sang cây tiếp.")
            res = self._finish_tree_and_route_next(ts)
            self.prev_frame = frame
            return res

        # -------------------- 3. HOLD [F] MULTI-PICKUP VACUUM (NON-BLOCKING!) --------------------
        if self.state == "vacuum_pickup":
            if not self._holding_f:
                self.input_ctrl.hold_start(ikey)
                self._holding_f = True
                self._hold_started_at = ts

            held_sec = ts - self._hold_started_at
            target_hold = min(0.85, hold_pickup_sec) if self._vacuum_pass_count > 0 else hold_pickup_sec
            self.metrics.last_detection = f"🧲 Đang GIỮ [{ikey.upper()}] hút gỗ ({held_sec:.2f}/{target_hold:.2f}s · lượt {self._vacuum_pass_count + 1})..."

            if held_sec >= target_hold:
                self._release_f_if_held()
                self._vacuum_pickups += 1
                self._vacuum_pass_count += 1
                self.metrics.extra["vacuum_pickups"] = self._vacuum_pickups

                # Keep holding [F] while `[F] Nhặt` is STILL visible (up to max_vac_passes)!
                if bool(cfg.get("auto_extra_vacuum", True)) and self._vacuum_pass_count < max_vac_passes:
                    still_found, still_src = self._detect_pickup_prompt(frame, ts, allow_live_ocr=False)
                    if still_found:
                        self.log(
                            "info",
                            f"🧲 Vẫn thấy {still_src} -> GIỮ [{ikey.upper()}] hút sạch thêm lượt {self._vacuum_pass_count + 1}!",
                        )
                        self.input_ctrl.hold_start(ikey)
                        self._holding_f = True
                        self._hold_started_at = ts
                        self._transition("vacuum_pickup", ts)
                        self.prev_frame = frame
                        return self.state

                # Done vacuuming current batch -> route cleanly!
                if self._vacuum_is_post_chop:
                    if proactive and scan_around and self._scan_phase_idx == 0:
                        # Quickly check around the tree once after initial pickup to catch any stray logs!
                        self._scan_phase_idx = 1
                        self._scan_phase_ts = ts
                        self._scan_probe_dispatched = False
                        self._transition("scan_pickup_around", ts)
                        self.prev_frame = frame
                        return self.state
                    if proactive and scan_around and self._vacuum_resume_state == "scan_pickup_around":
                        # Resume remaining around-scan probes so scattered drops on the opposite side aren't missed
                        self._scan_phase_idx += 1
                        self._scan_phase_ts = ts
                        self._scan_probe_dispatched = False
                        self._transition("scan_pickup_around", ts)
                        self.prev_frame = frame
                        return self.state
                    res_state = self._finish_tree_and_route_next(ts)
                    self.prev_frame = frame
                    return res_state

                # Decoupled proactive vacuum (triggered before chopping / mid-chop / while walking)
                self._last_proactive_pickup_ts = ts
                if self._vacuum_pass_count >= max_vac_passes:
                    # Guard against getting stuck forever on a persistent non-loot [F] prompt
                    self._proactive_block_until = ts + 2.0
                resume_target = self._vacuum_resume_state or "chopping"
                self._transition(resume_target, ts)
                self.prev_frame = frame
                return self.state

            self.prev_frame = frame
            return self.state

        # -------------------- 4. WAIT FOR PLAYER TO WALK TO NEXT TREE (`spot_assist`) --------------------
        if self.state == "waiting_next_tree":
            wait_sec = max(0.35, min(6.0, float(cfg.get("next_tree_wait_sec", 1.8))))
            self.metrics.last_detection = f"🚶 Đi tới cây tiếp (quét [F] tự động · {elapsed:.1f}/{wait_sec:.1f}s · đã chặt {self._trees_chopped} cây)"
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
                        break

                if batch:
                    self.input_ctrl.replay_motion_batch(batch)
                    self.metrics.actions_performed += 1
                    self.metrics.last_action = f"🗺️ Di chuyển theo lộ trình rừng ({len(batch)} đoạn, {self._route_walk_accum_ms}ms)"

                if reached_tree_stop or self._route_walk_accum_ms >= max_walk_ms or self._route_index >= len(self._route_steps):
                    self._route_walk_accum_ms = 0
                    self._swings_on_tree = 0
                    self._transition("chopping", ts)
                self.prev_frame = frame
                return self.state

        self.prev_frame = frame
        return self.state
