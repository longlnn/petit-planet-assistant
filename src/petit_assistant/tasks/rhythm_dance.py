"""Auto Rhythm-Dance module for Petit Planet Galactic Bazaar (Aleo's Stage: Beat & Boogie / Decadanza).

Runs at 60 FPS (16ms tick) with zero audio dependencies:
  1. `lane_pulse`     : Real-time adaptive pixel onset detection across 3 (`A/W/D`) or 4 (`A/W/S/D`)
                        hit-target zones (<0.35ms/frame) with rapid double-tap re-attack for Hard mode.
  2. `demo_replay`    : Call-and-Response (MaaPetit AssistRhythm style) — watches host/cue demo sequence,
                        records exact beat intervals, and replays the exact `A/W/D` combo on the beat!
  3. `template_match` : Matches user-captured prompt icons (`rhythm_left.png`, `rhythm_up.png`,
                        `rhythm_right.png`, `rhythm_down.png`) with scale-locked `fast_mode=True`.
"""

from __future__ import annotations

import time
from typing import Any

from ..core.models import Frame
from ..core.rhythm_cv import (
    DEFAULT_LANES_3,
    DEFAULT_LANES_4,
    DIFFICULTY_PROFILES,
    KEY_PRESETS,
    RhythmLaneTracker,
)
from .base import BaseTask

LANE_TEMPLATE_MAP: dict[str, str] = {
    "left": "rhythm_left.png",
    "up": "rhythm_up.png",
    "down": "rhythm_down.png",
    "right": "rhythm_right.png",
}


class RhythmDanceTask(BaseTask):
    name = "rhythm_dance"
    display_name = "Nhảy nhịp điệu Chợ Ngân Hà"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.tracker = RhythmLaneTracker()
        self._notes_hit: int = 0
        self._rounds_replayed: int = 0
        self._pending_hits: list[tuple[float, str, str]] = []  # (due_ts, lane, key)
        self._demo_seq: list[tuple[str, float]] = []  # (lane, relative_sec_from_first)
        self._demo_first_ts: float = 0.0
        self._demo_last_ts: float = 0.0
        self._replay_queue: list[tuple[float, str]] = []  # (due_ts, lane)
        self._last_tmpl_hit: dict[str, float] = {}
        self._last_continue_ts: float = 0.0
        self._last_key_label: str = ""

    def reset(self) -> None:
        super().reset()
        self.tracker.reset()
        self.state = "listening"
        self._notes_hit = 0
        self._rounds_replayed = 0
        self._pending_hits = []
        self._demo_seq = []
        self._demo_first_ts = 0.0
        self._demo_last_ts = 0.0
        self._replay_queue = []
        self._last_tmpl_hit = {}
        self._last_continue_ts = 0.0
        self._last_key_label = ""
        self.metrics.state = self.state
        self.metrics.extra = {
            "mode": str(self.cfg.get("mode", "lane_pulse")),
            "difficulty": str(self.cfg.get("difficulty", "medium")),
            "key_preset": str(self.cfg.get("key_preset", "awd")),
            "notes_hit": 0,
            "rounds_replayed": 0,
            "demo_recorded": 0,
            "last_key": "",
        }

    def _active_key_map(self) -> dict[str, str]:
        preset = str(self.cfg.get("key_preset", "awd")).strip().lower()
        return dict(KEY_PRESETS.get(preset, KEY_PRESETS["awd"]))

    def _active_lanes(self, key_map: dict[str, str]) -> dict[str, list[float]]:
        defaults = DEFAULT_LANES_4 if "down" in key_map else DEFAULT_LANES_3
        custom = self.cfg.get("lane_zones")
        out: dict[str, list[float]] = {}
        for lane_id, def_val in defaults.items():
            if lane_id not in key_map:
                continue
            if isinstance(custom, dict) and isinstance(custom.get(lane_id), (list, tuple)) and len(custom[lane_id]) >= 2:
                raw = custom[lane_id]
                rad = float(raw[2]) if len(raw) >= 3 else def_val[2]
                out[lane_id] = [float(raw[0]), float(raw[1]), rad]
            else:
                out[lane_id] = list(def_val)
        return out

    def _timing_params(self) -> tuple[float, int, float, float]:
        diff = str(self.cfg.get("difficulty", "medium")).strip().lower()
        prof = DIFFICULTY_PROFILES.get(diff, DIFFICULTY_PROFILES["medium"])
        min_gap_ms = int(self.cfg.get("min_gap_ms", prof["min_gap_ms"]))
        hold_ms = int(self.cfg.get("hold_ms", prof["hold_ms"]))
        sens = float(self.cfg.get("sensitivity", prof["sensitivity"]))
        offset_ms = float(self.cfg.get("timing_offset_ms", 0.0))
        return (
            max(0.05, min(0.50, min_gap_ms / 1000.0)),
            max(16, min(140, hold_ms)),
            max(0.15, min(0.92, sens)),
            max(-0.15, min(0.25, offset_ms / 1000.0)),
        )

    def _fire_key(self, lane: str, key: str, hold_ms: int, source_note: str) -> None:
        if hasattr(self.input_ctrl, "fast_tap"):
            self.input_ctrl.fast_tap(key, hold_ms=hold_ms, count=1)
        else:
            self.input_ctrl.press(key, hold_ms=hold_ms)
        self._notes_hit += 1
        self._last_key_label = key.upper()
        self.metrics.actions_performed += 1
        self.metrics.cycles_completed = self._notes_hit
        self.metrics.extra["notes_hit"] = self._notes_hit
        self.metrics.extra["last_key"] = self._last_key_label
        self.metrics.last_action = f"🎵 Bấm [{key.upper()}] ({source_note} · #{self._notes_hit})"

    def _flush_pending(self, ts: float, hold_ms: int) -> bool:
        fired = False
        still_waiting: list[tuple[float, str, str]] = []
        for due_ts, lane, key in self._pending_hits:
            if ts >= due_ts:
                self._fire_key(lane, key, hold_ms, f"nhịp {lane}")
                fired = True
            else:
                still_waiting.append((due_ts, lane, key))
        self._pending_hits = still_waiting
        return fired

    def _schedule_or_fire(self, lane: str, key: str, ts: float, hold_ms: int, offset_sec: float, source_note: str) -> None:
        if offset_sec > 0.008:
            self._pending_hits.append((ts + offset_sec, lane, key))
        else:
            self._fire_key(lane, key, hold_ms, source_note)

    def step(self, frame: Frame, now: float | None = None) -> str:
        ts = time.monotonic() if now is None else now
        cfg = self.cfg
        mode = str(cfg.get("mode", "lane_pulse")).strip().lower()
        key_map = self._active_key_map()
        lanes = self._active_lanes(key_map)
        min_gap_sec, hold_ms, sensitivity, offset_sec = self._timing_params()

        self.metrics.extra["mode"] = mode
        self.metrics.extra["difficulty"] = str(cfg.get("difficulty", "medium"))
        self.metrics.extra["key_preset"] = str(cfg.get("key_preset", "awd"))

        # 0. Flush any timing-offset delayed notes first
        if self._flush_pending(ts, hold_ms):
            self.state = "hitting"
            self.metrics.state = self.state

        # 1. Optional auto-dismiss post-song reward / continue banner so player stays ready for next dance
        if bool(cfg.get("auto_continue", False)) and (ts - self._last_continue_ts) >= 2.0:
            if hasattr(self.vision, "detect_cook_reward_pixel"):
                rw = self.vision.detect_cook_reward_pixel(frame)
                if rw.found:
                    self._last_continue_ts = ts
                    pt = frame.to_screen(frame.width * 0.50, frame.height * 0.80)
                    try:
                        self.input_ctrl.click_at(pt[0], pt[1], fast=True)
                    except TypeError:
                        self.input_ctrl.click_at(pt[0], pt[1])
                    self.metrics.last_action = "🎁 Bấm tiếp tục sau màn nhảy Chợ Ngân Hà"
                    self.log("info", self.metrics.last_action)
                    self.state = "continuing"
                    self.metrics.state = self.state
                    self.prev_frame = frame
                    return self.state

        # 2. MODE A: CALL-AND-RESPONSE DEMO REPLAY (MaaPetit AssistRhythm style)
        if mode == "demo_replay":
            # 2a. Currently replaying a recorded host sequence on-beat!
            if self._replay_queue:
                remaining: list[tuple[float, str]] = []
                fired_any = False
                for due_ts, lane in self._replay_queue:
                    if ts >= due_ts:
                        key = key_map.get(lane)
                        if key:
                            self._fire_key(lane, key, hold_ms, "nhảy lại theo Host")
                            fired_any = True
                    else:
                        remaining.append((due_ts, lane))
                self._replay_queue = remaining
                if not self._replay_queue:
                    self._rounds_replayed += 1
                    self.metrics.extra["rounds_replayed"] = self._rounds_replayed
                    self.log("info", f"💃 Hoàn thành lượt nhảy #{self._rounds_replayed} ({self._notes_hit} nhịp) -> chờ Host ra mẫu mới!")
                    self.state = "watching_demo"
                else:
                    self.state = "replaying"
                self.metrics.state = self.state
                self.metrics.last_detection = f"💃 Đang nhảy lại ({len(self._replay_queue)} nhịp còn lại)"
                self.prev_frame = frame
                return self.state

            # 2b. Watching host demo / lane demo cues
            detected_lane = ""
            mock_demo = frame.mock_signals.get("rhythm_demo_cue")
            if isinstance(mock_demo, str) and mock_demo in key_map:
                detected_lane = mock_demo
            elif frame.image is not None:
                # Check lane cue flashes first (exact if game flashes A/W/D preview), then host body pose!
                rep = self.tracker.analyze_lanes(
                    frame.image, lanes, ts=ts, sensitivity=sensitivity, min_gap_sec=min_gap_sec
                )
                if rep.triggered:
                    detected_lane = rep.triggered[0].lane
                else:
                    pose_lane, energy = self.tracker.detect_host_pose_cue(
                        frame.image, ts=ts, min_gap_sec=max(0.18, min_gap_sec)
                    )
                    if pose_lane in key_map:
                        detected_lane = pose_lane
                    self.metrics.extra["host_energy"] = energy

            if detected_lane:
                if not self._demo_seq:
                    self._demo_first_ts = ts
                rel = round(ts - self._demo_first_ts, 4)
                self._demo_seq.append((detected_lane, rel))
                self._demo_last_ts = ts
                self.metrics.extra["demo_recorded"] = len(self._demo_seq)
                self.state = "recording_demo"
                self.metrics.state = self.state
                self.metrics.last_detection = f"🐰 Ghi nhịp Host #{len(self._demo_seq)}: {key_map[detected_lane].upper()}"
                self.prev_frame = frame
                return self.state

            # If Host paused for >= demo_gap_sec after demonstrating >= 2 beats -> start on-beat replay!
            demo_gap = max(0.35, float(cfg.get("demo_gap_sec", 0.75)))
            if len(self._demo_seq) >= 2 and (ts - self._demo_last_ts) >= demo_gap:
                replay_lead = max(0.0, offset_sec)
                self._replay_queue = [(ts + replay_lead + rel, ln) for ln, rel in self._demo_seq]
                seq_txt = " → ".join(key_map[ln].upper() for ln, _ in self._demo_seq if ln in key_map)
                self.log("info", f"🎶 Bắt đầu nhảy lại chuỗi {len(self._demo_seq)} nhịp: {seq_txt}")
                self._demo_seq = []
                self.metrics.extra["demo_recorded"] = 0
                self.state = "replaying"
                self.metrics.state = self.state
                # Fire beat #1 immediately if due right now
                if self._replay_queue and ts >= self._replay_queue[0][0]:
                    due0, ln0 = self._replay_queue.pop(0)
                    if ln0 in key_map:
                        self._fire_key(ln0, key_map[ln0], hold_ms, "nhảy lại theo Host")
                self.prev_frame = frame
                return self.state

            self.state = "watching_demo"
            self.metrics.state = self.state
            self.metrics.last_detection = (
                f"🐰 Đang nhìn Host nhảy mẫu ({len(self._demo_seq)} nhịp đã ghi)..."
                if self._demo_seq
                else "🐰 Đang chờ Host Chợ Ngân Hà bắt đầu nhảy mẫu..."
            )
            self.prev_frame = frame
            return self.state

        # 3. MODE B: TEMPLATE MATCHING (`rhythm_left.png` / `rhythm_up.png` / `rhythm_right.png`)
        if mode == "template_match":
            thresh = float(cfg.get("template_threshold", 0.72))
            hit_any = False
            for lane_id, key in key_map.items():
                tmpl_name = LANE_TEMPLATE_MAP.get(lane_id, "")
                if not tmpl_name:
                    continue
                if (ts - self._last_tmpl_hit.get(lane_id, -999.0)) < min_gap_sec:
                    continue
                matcher = getattr(self.vision, "match_template_scaled", self.vision.match_template)
                try:
                    res = matcher(frame, tmpl_name, roi=None, threshold=thresh, fast_mode=True)
                except TypeError:
                    res = matcher(frame, tmpl_name, roi=None, threshold=thresh)
                if res.found:
                    self._last_tmpl_hit[lane_id] = ts
                    self._schedule_or_fire(lane_id, key, ts, hold_ms, offset_sec, f"ảnh {tmpl_name}")
                    hit_any = True
            self.state = "hitting" if hit_any else "listening"
            self.metrics.state = self.state
            self.metrics.last_detection = (
                f"🎵 Khớp phím {self._last_key_label} (tổng {self._notes_hit} nhịp)"
                if hit_any
                else "🖼️ Đang quét 60 FPS ảnh nút A/W/D..."
            )
            self.prev_frame = frame
            return self.state

        # 4. MODE C (DEFAULT): REAL-TIME 60 FPS ADAPTIVE PIXEL LANE ONSET DETECTION (`lane_pulse`)
        mock_lanes = frame.mock_signals.get("rhythm_lanes")
        if isinstance(mock_lanes, list):
            hit_any = False
            for ln in mock_lanes:
                lane_id = str(ln).strip().lower()
                if lane_id in key_map:
                    self._schedule_or_fire(lane_id, key_map[lane_id], ts, hold_ms, offset_sec, f"ô {lane_id}")
                    hit_any = True
            self.state = "hitting" if hit_any else "listening"
            self.metrics.state = self.state
            self.metrics.last_detection = (
                f"🎵 Đã bấm {self._last_key_label} ({self._notes_hit} nhịp)"
                if hit_any
                else "🎧 Đang lắng nghe 60 FPS 3 ô nhịp A / W / D..."
            )
            self.prev_frame = frame
            return self.state

        report = self.tracker.analyze_lanes(
            frame.image,
            lanes,
            ts=ts,
            sensitivity=sensitivity,
            min_gap_sec=min_gap_sec,
        )
        if report.lane_scores:
            self.metrics.extra["lane_scores"] = report.lane_scores

        if report.triggered:
            for ev in report.triggered:
                key = key_map.get(ev.lane)
                if key:
                    tag = "liên kích" if ev.is_reattack else f"ô {ev.lane} {ev.score:.2f}"
                    self._schedule_or_fire(ev.lane, key, ts, hold_ms, offset_sec, tag)
            self.state = "hitting"
            self.metrics.state = self.state
            self.metrics.last_detection = f"🎵 Bấm {self._last_key_label} (tổng {self._notes_hit} nhịp)"
        else:
            self.state = "listening"
            self.metrics.state = self.state
            score_txt = " · ".join(f"{key_map[k].upper()}:{v:.2f}" for k, v in report.lane_scores.items() if k in key_map)
            self.metrics.last_detection = (
                f"🎧 Quét 60 FPS [{score_txt}]"
                if score_txt
                else "🎧 Đang quét 60 FPS các ô nhịp Chợ Ngân Hà..."
            )

        self.prev_frame = frame
        return self.state
