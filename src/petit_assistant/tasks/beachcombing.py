"""Beachcombing automation module for Petit Planet.

Supports 3 coastline-coverage modes:
  1. `recorded_route`: Replays the player's own recorded full-coastline WASD route (`config/beach_route.json`,
                       recorded with F8), chunked into crisp <=700ms `press_combo` steps followed by clean
                       pickup taps (no stuck-key desync on focus switch, works reliably with Petit Planet).
  2. `long_sweep`    : Sweeps long multi-step stretches along the shoreline (e.g. 12 steps right -> shift lane ->
                       12 steps left) while continuously tapping interact / scanning templates.
  3. `assist_walk`   : Player walks freely around the coastline with WASD; assistant automatically picks up
                       items by pressing interact whenever `interact_prompt.png` appears or on a steady rhythm.
"""

from __future__ import annotations

import time
from typing import Any

from ..core.models import Frame
from .base import BaseTask

MAX_ROUTE_CHUNK_MS = 700


class BeachcombingTask(BaseTask):
    name = "beachcombing"
    display_name = "Nhặt đồ bãi biển (Beachcombing)"

    def __init__(self, *args: Any, route_recorder: Any = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.route_recorder = route_recorder
        self.state = "idle"
        self.last_step_ts: float = 0.0
        self.last_interact_ts: float = 0.0
        self.patrol_index: int = 0
        self._sweep_plan: list[str] = []
        self._route_chunks: list[dict[str, Any]] = []
        self._route_idx: int = 0
        self._last_moved_ms: int = 0

    def _build_long_sweep_plan(self) -> list[str]:
        cfg = self.cfg
        axis = str(cfg.get("sweep_axis", "horizontal")).lower()
        steps = max(2, min(60, int(cfg.get("sweep_steps", 12))))
        lanes = max(1, min(6, int(cfg.get("sweep_lanes", 2))))
        if axis == "vertical":
            fwd, back, shift = "w", "s", "d"
        else:
            fwd, back, shift = "d", "a", "s"

        plan: list[str] = []
        for lane in range(lanes):
            direction = fwd if (lane % 2 == 0) else back
            plan.extend([direction] * steps)
            if lane < lanes - 1:
                plan.append(shift)
        if lanes > 1:
            return_shift = "a" if shift == "d" else "w"
            plan.extend([return_shift] * (lanes - 1))
        return plan

    @staticmethod
    def _batch_route(segments: list[dict[str, Any]], max_batch_ms: int = MAX_ROUTE_CHUNK_MS) -> list[list[dict[str, Any]]]:
        """Group recorded WASD + mouse-turn steps into <=max_batch_ms smooth playback batches."""
        expanded: list[dict[str, Any]] = []
        for seg in segments:
            keys = [str(k).lower() for k in seg.get("keys", []) if str(k).strip()]
            dx = int(seg.get("dx", 0))
            dy = int(seg.get("dy", 0))
            rem = int(seg.get("duration_ms", 0))
            if not keys and dx == 0 and dy == 0:
                if rem >= 80:
                    expanded.append({"keys": [], "dx": 0, "dy": 0, "duration_ms": min(200, rem)})
                continue
            if rem <= max_batch_ms:
                expanded.append({"keys": keys, "dx": dx, "dy": dy, "duration_ms": max(30, rem)})
            else:
                parts = max(2, int((rem + max_batch_ms - 1) // max_batch_ms))
                sent_x = 0
                sent_y = 0
                sent_ms = 0
                for i in range(1, parts + 1):
                    tx = int(round(dx * i / float(parts)))
                    ty = int(round(dy * i / float(parts)))
                    tms = int(round(rem * i / float(parts)))
                    expanded.append(
                        {
                            "keys": keys,
                            "dx": tx - sent_x,
                            "dy": ty - sent_y,
                            "duration_ms": max(30, tms - sent_ms),
                        }
                    )
                    sent_x, sent_y, sent_ms = tx, ty, tms

        batches: list[list[dict[str, Any]]] = []
        cur_batch: list[dict[str, Any]] = []
        cur_ms = 0
        for step in expanded:
            d = int(step["duration_ms"])
            if cur_batch and cur_ms + d > max_batch_ms:
                batches.append(cur_batch)
                cur_batch = []
                cur_ms = 0
            cur_batch.append(step)
            cur_ms += d
        if cur_batch:
            batches.append(cur_batch)
        return batches

    def reset(self) -> None:
        super().reset()
        mode = str(self.cfg.get("mode", "long_sweep"))
        self.last_step_ts = 0.0
        self.last_interact_ts = 0.0
        self.patrol_index = 0
        self._route_idx = 0
        self._last_moved_ms = 0
        self._sweep_plan = self._build_long_sweep_plan()
        raw_segments = self.route_recorder.load_route() if self.route_recorder is not None else []
        self._route_chunks = self._batch_route(raw_segments)

        if mode == "recorded_route" and not self._route_chunks:
            self.log(
                "warning",
                "Chưa có lộ trình bờ biển đã ghi (nhấn F8 trong game để ghi 1 vòng). Tạm chuyển sang chế độ Quét dài.",
            )
            mode = "long_sweep"

        self.state = f"beach_{mode}"
        self.metrics.state = self.state
        self.metrics.extra = {
            "mode": mode,
            "items_picked": 0,
            "patrol_steps": 0,
            "route_progress": f"0/{len(self._route_chunks)}" if mode == "recorded_route" else "",
            "last_match_score": 0.0,
        }

    def on_stop(self) -> None:
        super().on_stop()
        self.state = "idle"

    def _scan_and_pickup(self, frame: Frame, ts: float, allow_blind: bool = False) -> bool:
        cfg = self.cfg
        interact_roi = self.roi("interact_prompt", frame)
        thresh = float(cfg.get("template_threshold", 0.72))
        pickup_gap = max(0.20, float(cfg.get("pickup_interval_sec", 0.45)))
        key = self.keybinds.get("interact", "f")
        matcher = getattr(self.vision, "match_template_scaled", self.vision.match_template)

        # Shared pickup detection: uses unified `pickup_label.png` (chữ "Nhặt") first,
        # falling back gracefully to legacy `interact_prompt.png` or OCR "Nhặt"/"Nhat"/"Pick".
        prompt = matcher(frame, "pickup_label.png", roi=interact_roi, threshold=thresh)
        if not prompt.found and prompt.source == "missing_template":
            prompt = matcher(frame, "interact_prompt.png", roi=interact_roi, threshold=thresh)
        elif not prompt.found and (
            "interact_prompt.png" in frame.mock_signals.get("templates", {})
            or "interact_prompt.png" in self.vision.list_templates()
        ):
            alt = matcher(frame, "interact_prompt.png", roi=interact_roi, threshold=thresh)
            if alt.found or alt.confidence > prompt.confidence:
                prompt = alt

        ocr_found = False
        if not prompt.found and (self.vision.has_ocr or "ocr_text" in frame.mock_signals):
            txt = self.vision.read_text(frame, roi=interact_roi).strip().lower()
            if txt and any(kw in txt for kw in ("nhặt", "nhat", "nhật", "pick", "gather", "拾取", "捡")):
                ocr_found = True

        self.metrics.extra["last_match_score"] = round(prompt.confidence, 3)
        if ocr_found:
            self.metrics.last_detection = "OCR chữ 'Nhặt'"
        elif prompt.source == "missing_template":
            self.metrics.last_detection = "Không dùng mẫu (bấm nhặt tự động)"
        else:
            self.metrics.last_detection = f"{prompt.template_name}: {prompt.confidence:.2f} / {thresh:.2f}"

        if (prompt.found or ocr_found) and (ts - self.last_interact_ts) >= 0.25:
            self.input_ctrl.press(key, hold_ms=75)
            self.metrics.actions_performed += 1
            self.metrics.cycles_completed += 1
            self.metrics.extra["items_picked"] = self.metrics.extra.get("items_picked", 0) + 1
            self.metrics.last_action = f"Nhặt vật phẩm ({key.upper()})"
            self.log("info", f"Phát hiện nút tương tác ({prompt.confidence:.2f}) -> nhấn {key.upper()}.")
            self.last_interact_ts = ts
            return True

        if allow_blind and (ts - self.last_interact_ts) >= pickup_gap:
            self.input_ctrl.press(key, hold_ms=70)
            self.metrics.actions_performed += 1
            self.metrics.cycles_completed += 1
            self.last_interact_ts = ts
            return True

        return False

    def step(self, frame: Frame, now: float | None = None) -> str:
        ts = time.monotonic() if now is None else now
        mode = str(self.metrics.extra.get("mode") or self.cfg.get("mode", "long_sweep"))
        if mode == "recorded_route":
            return self._step_recorded_route(frame, ts)
        if mode == "assist_walk":
            return self._step_assist_walk(frame, ts)
        return self._step_long_sweep(frame, ts)

    def _step_recorded_route(self, frame: Frame, ts: float) -> str:
        cfg = self.cfg
        blind = bool(cfg.get("blind_interact_on_patrol", True))

        # 0. Anti-stuck check after previous movement step
        if self._last_moved_ms > 0:
            moved_ms = self._last_moved_ms
            self._last_moved_ms = 0
            if self.smart_nav.check_and_unstick(self.prev_frame, frame, moved_ms):
                self.metrics.extra["unstuck_count"] = self.smart_nav.unstuck_count
                self.metrics.last_action = "🧭 Tự lách né vật cản trên bãi biển"
                self.state = "unstuck"
                self.metrics.state = self.state
                self.prev_frame = frame
                return "unstuck"

        # 1. Immediate template pickup if prompt already visible before stepping
        if self._scan_and_pickup(frame, ts, allow_blind=False):
            self.state = "picked"
            self.metrics.state = self.state
            self.prev_frame = frame
            return "picked"

        # 1b. Smart visual seek: gently steer toward bright nearby collectible glint
        sought, seek_desc = self.smart_nav.try_seek_collectible(
            frame,
            interact_key=self.keybinds.get("interact", "f"),
            now=ts,
        )
        if sought:
            self.metrics.actions_performed += 2
            self.metrics.cycles_completed += 1
            self.metrics.extra["items_picked"] = self.metrics.extra.get("items_picked", 0) + 1
            self.metrics.extra["smart_seeks"] = self.smart_nav.seek_count
            self.metrics.last_action = seek_desc
            self.state = "smart_seeking"
            self.metrics.state = self.state
            self.prev_frame = frame
            return "smart_seeking"

        # 2. Check completion of all route chunks
        if self._route_idx >= len(self._route_chunks):
            if bool(cfg.get("route_loop", False)) and self._route_chunks:
                self._route_idx = 0
                self.log("info", "Hoàn tất 1 vòng lộ trình bờ biển -> lặp lại từ đầu.")
            else:
                self.log("info", f"Hoàn tất toàn bộ lộ trình bờ biển ({len(self._route_chunks)} nhịp)!")
                self.state = "completed"
                self.metrics.state = self.state
                self.prev_frame = frame
                return "completed"

        # 3. Execute 1 smooth movement + camera-rotation batch (<=700ms) then clean pickup tap
        batch = self._route_chunks[self._route_idx]
        self._route_idx += 1
        dur_ms = sum(int(s.get("duration_ms", 0)) for s in batch)
        total_dx = sum(int(s.get("dx", 0)) for s in batch)
        all_keys = sorted({str(k).upper() for s in batch for k in s.get("keys", [])})

        self.input_ctrl.replay_motion_batch(batch)
        self._last_moved_ms = dur_ms if all_keys else 0
        self.metrics.actions_performed += 1
        self.metrics.extra["patrol_steps"] = self.metrics.extra.get("patrol_steps", 0) + 1
        self.metrics.extra["route_progress"] = f"{self._route_idx}/{len(self._route_chunks)}"

        key_str = "+".join(all_keys) if all_keys else "CAMERA"
        cam_note = f", xoay {total_dx:+d}px" if total_dx else ""
        desc = f"Lộ trình {self._route_idx}/{len(self._route_chunks)}: {key_str} ({dur_ms}ms{cam_note})"

        if all_keys and blind:
            interact_key = self.keybinds.get("interact", "f")
            self.input_ctrl.press(interact_key, hold_ms=70)
            self.metrics.actions_performed += 1
            self.metrics.cycles_completed += 1
            self.last_interact_ts = ts
            desc += f" + nhặt ({interact_key.upper()})"

        self.metrics.last_action = desc
        self.log("info", desc)
        self.state = "replaying_route"
        self.metrics.state = self.state
        self.prev_frame = frame
        return self.state

    def _step_assist_walk(self, frame: Frame, ts: float) -> str:
        blind = bool(self.cfg.get("blind_interact_on_patrol", True))
        picked = self._scan_and_pickup(frame, ts, allow_blind=blind)
        self.state = "picked" if picked else "assist_walk"
        self.metrics.state = self.state
        self.prev_frame = frame
        return self.state

    def _step_long_sweep(self, frame: Frame, ts: float) -> str:
        cfg = self.cfg
        pause_sec = float(cfg.get("scan_pause_sec", 0.25))
        blind = bool(cfg.get("blind_interact_on_patrol", True))

        if self._last_moved_ms > 0:
            moved_ms = self._last_moved_ms
            self._last_moved_ms = 0
            if self.smart_nav.check_and_unstick(self.prev_frame, frame, moved_ms):
                self.metrics.extra["unstuck_count"] = self.smart_nav.unstuck_count
                self.metrics.last_action = "🧭 Tự lách né vật cản trên bãi biển"
                self.state = "unstuck"
                self.metrics.state = self.state
                self.prev_frame = frame
                return "unstuck"

        if self._scan_and_pickup(frame, ts, allow_blind=False):
            self.last_step_ts = ts
            self.state = "picked"
            self.metrics.state = self.state
            self.prev_frame = frame
            return "picked"

        sought, seek_desc = self.smart_nav.try_seek_collectible(
            frame,
            interact_key=self.keybinds.get("interact", "f"),
            now=ts,
        )
        if sought:
            self.metrics.actions_performed += 2
            self.metrics.cycles_completed += 1
            self.metrics.extra["items_picked"] = self.metrics.extra.get("items_picked", 0) + 1
            self.metrics.extra["smart_seeks"] = self.smart_nav.seek_count
            self.metrics.last_action = seek_desc
            self.last_step_ts = ts
            self.state = "smart_seeking"
            self.metrics.state = self.state
            self.prev_frame = frame
            return "smart_seeking"

        if bool(cfg.get("patrol_enabled", True)) and (ts - self.last_step_ts) >= pause_sec:
            seq = self._sweep_plan or cfg.get("patrol_sequence", ["d", "d", "w", "a", "a", "s"])
            if seq:
                move_key = str(seq[self.patrol_index % len(seq)])
                step_ms = int(cfg.get("patrol_step_ms", 750))
                self.patrol_index += 1
                self.input_ctrl.press(move_key, hold_ms=step_ms)
                self._last_moved_ms = step_ms
                self.metrics.actions_performed += 1
                self.metrics.extra["patrol_steps"] = self.metrics.extra.get("patrol_steps", 0) + 1
                action_desc = f"Quét bờ biển #{self.metrics.extra['patrol_steps']}/{len(seq)}: {move_key.upper()} ({step_ms}ms)"

                if blind:
                    key = self.keybinds.get("interact", "f")
                    self.input_ctrl.press(key, hold_ms=70)
                    self.metrics.actions_performed += 1
                    self.metrics.cycles_completed += 1
                    self.last_interact_ts = ts
                    action_desc += f" + nhặt ({key.upper()})"

                self.metrics.last_action = action_desc
                self.log("info", action_desc)
                self.last_step_ts = ts
                self.state = "patrolling"
                self.metrics.state = self.state
                self.prev_frame = frame
                return "patrolling"

        self.state = "scanning"
        self.metrics.state = self.state
        self.prev_frame = frame
        return self.state
