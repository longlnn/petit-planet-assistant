"""Ultra-fast (<0.35ms) pure-pixel Computer Vision engine for the Petit Planet
Galactic Bazaar Rhythm Dance minigame (Aleo's Stage: Beat & Boogie / Decadanza Dance-A-Thon).

Supports:
  1. Real-time 60 FPS Hit-Zone / Beat-Ring Onset Tracking (`RhythmLaneTracker`) across
     3 lanes (`A / W / D`) or 4 lanes (`A / W / S / D`), with adaptive disco-light baseline
     subtraction and rapid double-tap re-attack detection for Hard mode.
  2. Call-and-Response Host Pose & Demo Sequence Tracking (`detect_host_pose_cue`) for
     mirroring Aleo / stage host dance moves on the beat (`demo_replay` mode).
  3. Zero-dependency graceful fallback when OpenCV/NumPy are absent (unit tests / macOS).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .models import Rect

try:
    import cv2  # type: ignore
except ImportError:
    cv2 = None

try:
    import numpy as np  # type: ignore
except ImportError:
    np = None

HAS_CV2 = cv2 is not None and np is not None


# Default normalized (cx, cy, radius_w) hit-target zones for Galactic Bazaar Beat & Boogie
DEFAULT_LANES_3: dict[str, list[float]] = {
    "left": [0.365, 0.805, 0.052],   # A / Left
    "up": [0.500, 0.775, 0.052],     # W / Up
    "right": [0.635, 0.805, 0.052],  # D / Right
}

DEFAULT_LANES_4: dict[str, list[float]] = {
    "left": [0.340, 0.805, 0.048],   # A
    "up": [0.447, 0.805, 0.048],     # W
    "down": [0.553, 0.805, 0.048],   # S
    "right": [0.660, 0.805, 0.048],  # D
}

KEY_PRESETS: dict[str, dict[str, str]] = {
    "awd": {"left": "a", "up": "w", "right": "d"},
    "awsd": {"left": "a", "up": "w", "down": "s", "right": "d"},
    "arrows": {"left": "left", "up": "up", "right": "right"},
    "arrows4": {"left": "left", "up": "up", "down": "down", "right": "right"},
}

DIFFICULTY_PROFILES: dict[str, dict[str, Any]] = {
    "easy": {"min_gap_ms": 180, "hold_ms": 48, "sensitivity": 0.52},
    "medium": {"min_gap_ms": 135, "hold_ms": 38, "sensitivity": 0.58},
    "hard": {"min_gap_ms": 95, "hold_ms": 28, "sensitivity": 0.64},
}


@dataclass
class LaneEvent:
    lane: str
    score: float
    timestamp: float
    is_reattack: bool = False
    rect: Rect | None = None


@dataclass
class RhythmFrameReport:
    triggered: list[LaneEvent] = field(default_factory=list)
    lane_scores: dict[str, float] = field(default_factory=dict)
    host_pose: str = ""
    host_energy: float = 0.0


def _lane_rect(fw: int, fh: int, norm_spec: list[float]) -> Rect:
    cx_n = max(0.03, min(0.97, float(norm_spec[0])))
    cy_n = max(0.03, min(0.97, float(norm_spec[1])))
    rad_n = max(0.018, min(0.16, float(norm_spec[2]) if len(norm_spec) > 2 else 0.052))
    rx = max(12, int(round(fw * rad_n)))
    ry = max(12, int(round(fw * rad_n)))  # Keep square hit-circle aspect across 16:9 / 16:10
    cx = int(round(fw * cx_n))
    cy = int(round(fh * cy_n))
    x0 = max(0, min(fw - 16, cx - rx))
    y0 = max(0, min(fh - 16, cy - ry))
    x1 = max(x0 + 16, min(fw, cx + rx))
    y1 = max(y0 + 16, min(fh, cy + ry))
    return Rect(x=x0, y=y0, width=x1 - x0, height=y1 - y0)


class RhythmLaneTracker:
    """Adaptive 60 FPS multi-lane visual onset detector (<0.35ms per frame).

    Maintains a slowly adapting idle baseline for each hit zone so disco lighting shifts
    do not false-trigger, while notes/rings/glows hitting the zone produce sharp spikes.
    """

    def __init__(self) -> None:
        self._base_bgr: dict[str, Any] = {}
        self._base_v: dict[str, float] = {}
        self._base_s: dict[str, float] = {}
        self._prev_score: dict[str, float] = {}
        self._active: dict[str, bool] = {}
        self._last_hit_ts: dict[str, float] = {}
        self._warmup_frames: int = 0
        self._prev_host_gray: Any = None
        self._last_host_pose_ts: float = 0.0

    def reset(self) -> None:
        self._base_bgr.clear()
        self._base_v.clear()
        self._base_s.clear()
        self._prev_score.clear()
        self._active.clear()
        self._last_hit_ts.clear()
        self._warmup_frames = 0
        self._prev_host_gray = None
        self._last_host_pose_ts = 0.0

    def analyze_lanes(
        self,
        frame_bgr: Any,
        lanes: dict[str, list[float]],
        *,
        ts: float,
        sensitivity: float = 0.58,
        min_gap_sec: float = 0.12,
    ) -> RhythmFrameReport:
        report = RhythmFrameReport()
        if not HAS_CV2 or frame_bgr is None or getattr(frame_bgr, "ndim", 0) != 3:
            return report

        fh, fw = int(frame_bgr.shape[0]), int(frame_bgr.shape[1])
        if fw < 160 or fh < 120:
            return report

        # Higher sensitivity -> lower trigger threshold
        sens = max(0.15, min(0.92, float(sensitivity)))
        threshold = max(0.24, min(0.85, 0.82 - 0.58 * sens))
        release_thresh = threshold * 0.62
        self._warmup_frames += 1

        for lane_id, spec in lanes.items():
            rect = _lane_rect(fw, fh, spec)
            patch = frame_bgr[rect.top : rect.bottom, rect.left : rect.right]
            if patch.size == 0:
                continue

            # Downsample patch to 20x20 for <0.05ms per lane & noise immunity
            small = cv2.resize(patch, (20, 20), interpolation=cv2.INTER_AREA)
            small_f = small.astype(np.float32)
            hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
            cur_s = float(np.mean(hsv[:, :, 1]))
            cur_v = float(np.mean(hsv[:, :, 2]))

            if lane_id not in self._base_bgr:
                self._base_bgr[lane_id] = small_f.copy()
                self._base_v[lane_id] = cur_v
                self._base_s[lane_id] = cur_s
                self._prev_score[lane_id] = 0.0
                self._active[lane_id] = False
                report.lane_scores[lane_id] = 0.0
                continue

            base_f = self._base_bgr[lane_id]
            delta_bgr = float(np.mean(np.abs(small_f - base_f))) / 52.0
            bright_spike = max(0.0, (cur_v - self._base_v[lane_id]) / 46.0)
            sat_spike = max(0.0, (cur_s - self._base_s[lane_id]) / 54.0)

            # High-contrast inner core energy (catches crisp note icon landing on hit ring)
            core_delta = float(np.mean(np.abs(small_f[4:16, 4:16] - base_f[4:16, 4:16]))) / 52.0
            score = round(min(1.8, 0.45 * delta_bgr + 0.30 * core_delta + 0.35 * max(bright_spike, sat_spike)), 4)
            report.lane_scores[lane_id] = score

            prev_sc = self._prev_score.get(lane_id, 0.0)
            was_active = self._active.get(lane_id, False)
            last_hit = self._last_hit_ts.get(lane_id, -999.0)

            # Gently adapt idle baseline to disco stage lights ONLY when lane is quiet
            if score < release_thresh:
                alpha = 0.25 if self._warmup_frames <= 6 else 0.05
                self._base_bgr[lane_id] = (1.0 - alpha) * base_f + alpha * small_f
                self._base_v[lane_id] = (1.0 - alpha) * self._base_v[lane_id] + alpha * cur_v
                self._base_s[lane_id] = (1.0 - alpha) * self._base_s[lane_id] + alpha * cur_s
                self._active[lane_id] = False
            elif self._warmup_frames >= 2 and score >= threshold and (ts - last_hit) >= min_gap_sec:
                # Edge trigger on entry OR sharp re-attack spike (rapid same-key double-taps!)
                is_reattack = was_active and (score - prev_sc) >= 0.14
                if (not was_active) or is_reattack:
                    self._active[lane_id] = True
                    self._last_hit_ts[lane_id] = ts
                    report.triggered.append(
                        LaneEvent(
                            lane=lane_id,
                            score=score,
                            timestamp=ts,
                            is_reattack=is_reattack,
                            rect=rect,
                        )
                    )

            self._prev_score[lane_id] = score

        # Sort strongest simultaneous triggers first (supports chords/simultaneous notes cleanly)
        report.triggered.sort(key=lambda ev: ev.score, reverse=True)
        return report

    def detect_host_pose_cue(
        self,
        frame_bgr: Any,
        *,
        ts: float,
        host_roi_norm: list[float] | None = None,
        min_gap_sec: float = 0.22,
    ) -> tuple[str, float]:
        """Classify center-stage bunny host (Aleo) directional pose burst: 'left', 'up', 'right', or ''."""
        if not HAS_CV2 or frame_bgr is None or getattr(frame_bgr, "ndim", 0) != 3:
            return "", 0.0

        fh, fw = int(frame_bgr.shape[0]), int(frame_bgr.shape[1])
        r = host_roi_norm if (host_roi_norm and len(host_roi_norm) == 4) else [0.35, 0.20, 0.30, 0.44]
        x0 = max(0, min(fw - 24, int(round(fw * float(r[0])))))
        y0 = max(0, min(fh - 24, int(round(fh * float(r[1])))))
        w = max(24, min(fw - x0, int(round(fw * float(r[2])))))
        h = max(24, min(fh - y0, int(round(fh * float(r[3])))))

        crop = frame_bgr[y0 : y0 + h, x0 : x0 + w]
        gray = cv2.cvtColor(cv2.resize(crop, (48, 48), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
        if self._prev_host_gray is None:
            self._prev_host_gray = gray
            return "", 0.0

        diff = cv2.absdiff(gray, self._prev_host_gray)
        self._prev_host_gray = gray

        # Split motion energy into Left band, Top/Jump band, Right band
        left_e = float(np.mean(diff[12:44, 0:18]))
        top_e = float(np.mean(diff[0:18, 12:36]))
        right_e = float(np.mean(diff[12:44, 30:48]))
        peak = max(left_e, top_e, right_e)
        if peak < 14.0 or (ts - self._last_host_pose_ts) < min_gap_sec:
            return "", round(peak, 2)

        ordered = sorted([("left", left_e), ("up", top_e), ("right", right_e)], key=lambda x: x[1], reverse=True)
        winner, w_val = ordered[0]
        runner_up = ordered[1][1]
        # Require clear directional dominance so background disco flashes don't confuse pose
        if w_val >= runner_up * 1.28:
            self._last_host_pose_ts = ts
            return winner, round(w_val, 2)
        return "", round(peak, 2)
