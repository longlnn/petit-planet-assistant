"""Fishing automation module tailored to Petit Planet PC mechanics.

Supports 2 operating modes:
  1. `assist_reel_only` (AI Reel Intervention):
     Player walks and casts manually at any fish they want. The assistant silently monitors for
     the reel-crank icon (`fishing_reel_icon.png` or `fishing_bite.png`), automatically takes over
     the tug-of-war reeling phase using real-time Struggle vs Tired AI analysis, and releases
     control cleanly the moment the fish is landed!
  2. `full_auto`:
     Scans water for fish shadows -> auto-centers camera -> aims & casts -> hooks bite -> runs
     the same real-time AI reeling analyzer -> collects -> retries until fish disappears -> moves spot.

Real-time AI Reel Analyzer (`ai_tired_reel`):
  - FISH STRUGGLING / TENSE (red line OR high water thrash motion OR tension icon):
      Immediately RELEASES reel hold so the line never snaps!
  - FISH TIRED (white/safe line AND calm water motion confirmed for `tired_confirm_sec`, OR
      optional `fishing_fish_tired.png` icon):
      HOLDS reel firmly to pull the fish in rapidly (with brief safety breather after
      `max_continuous_hold_sec` to guard against sudden struggle bursts).
"""

from __future__ import annotations

import time
from typing import Any

from ..core.models import Frame, MatchResult
from ..core.vision import LineRegionLock
from .base import BaseTask

BITE_OCR_KEYWORDS = ("bite", "got a bite", "cắn câu", "上钩", "咬钩")


class FishingTask(BaseTask):
    name = "fishing"
    display_name = "Câu cá tự động & AI Kéo cá (Fishing)"

    def __init__(self, *args: Any, route_recorder: Any = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.route_recorder = route_recorder
        self.state = "idle"
        self.state_entered_at: float = 0.0
        self._holding_reel: bool = False
        self._hold_started_at: float = 0.0
        self._breather_until: float = 0.0
        self._fish_state: str = "tired"  # 'struggling' | 'tired' | 'cooling'
        self._calm_since_ts: float = 0.0
        self._reel_icon_seen: bool = False
        self._reel_icon_last_seen_ts: float = 0.0
        self._mash_mode_active: bool = False
        self._red_alert: bool = False
        self._last_tap_ts: float = 0.0
        self._last_ocr_ts: float = 0.0
        self._last_heavy_ui_ts: float = 0.0
        self._cached_tap_icon: MatchResult = MatchResult(found=False, confidence=0.0)
        self._cached_reel_icon: MatchResult = MatchResult(found=False, confidence=0.0)
        self._calm_motion_ema: float = 0.0
        self._calm_samples: int = 0
        self._motion_spike_streak: int = 0
        self._ui_bite_streak: int = 0
        self._line_lock = LineRegionLock()
        self._red_clear_streak: int = 0
        self._red_next_tap_ts: float = 0.0
        self._tab_return_streak: int = 0
        self._peak_bite_conf: float = 0.0
        self._peak_reel_conf: float = 0.0
        self._peak_tap_conf: float = 0.0
        self._pulse_phase: str = "hold"
        self._pulse_until: float = 0.0
        self._spot_empty_timeouts: int = 0
        self._spot_fail_retries: int = 0
        self._spot_index: int = 0
        self._spot_dir_forward: bool = True
        self._caught_in_last_reel: bool = False
        self._target_shadow_center: tuple[int, int] | None = None
        self._target_is_golden: bool = False
        self._last_eat_ts: float = 0.0
        self._aim_adjusts_on_shadow: int = 0
        self._last_moved_ms: int = 0
        self._route_segments: list[dict[str, Any]] = []
        self._route_cursor: int = 0

    def reset(self) -> None:
        super().reset()
        self._release_reel()
        fmode = str(self.cfg.get("fishing_mode", "full_auto"))
        self.state = "watching_reel_icon" if fmode == "assist_reel_only" else "scanning_spot"
        self.state_entered_at = 0.0
        self._holding_reel = False
        self._hold_started_at = 0.0
        self._breather_until = 0.0
        self._fish_state = "tired"
        self._calm_since_ts = 0.0
        self._reel_icon_seen = False
        self._reel_icon_last_seen_ts = 0.0
        self._mash_mode_active = False
        self._red_alert = False
        self._last_tap_ts = 0.0
        self._last_ocr_ts = 0.0
        self._last_heavy_ui_ts = 0.0
        self._cached_tap_icon = MatchResult(found=False, confidence=0.0)
        self._cached_reel_icon = MatchResult(found=False, confidence=0.0)
        self._calm_motion_ema = 0.0
        self._calm_samples = 0
        self._motion_spike_streak = 0
        self._ui_bite_streak = 0
        self._line_lock.reset()
        self._red_clear_streak = 0
        self._red_next_tap_ts = 0.0
        self._tab_return_streak = 0
        self._peak_bite_conf = 0.0
        self._peak_reel_conf = 0.0
        self._peak_tap_conf = 0.0
        self._pulse_phase = "hold"
        self._pulse_until = 0.0
        self._spot_empty_timeouts = 0
        self._spot_fail_retries = 0
        self._spot_index = 0
        self._spot_dir_forward = True
        self._caught_in_last_reel = False
        self._target_shadow_center = None
        self._target_is_golden = False
        self._last_eat_ts = 0.0
        self._aim_adjusts_on_shadow = 0
        self._last_moved_ms = 0
        if self.route_recorder is not None:
            self._route_segments = (
                self.route_recorder.load_route("fishing_coast") or self.route_recorder.load_route("beach")
            )
        else:
            self._route_segments = []
        self._route_cursor = 0
        self.metrics.state = self.state
        self.metrics.extra = {
            "fishing_mode": fmode,
            "fish_state": "idle",
            "shadows_found": 0,
            "golden_shadows": 0,
            "golden_catches": 0,
            "foods_eaten": 0,
            "aim_adjusts": 0,
            "unstuck_count": 0,
            "bites_detected": 0,
            "catches": 0,
            "retries": 0,
            "timeouts": 0,
            "tension_releases": 0,
            "tired_pulls": 0,
            "rapid_taps": 0,
            "spots_moved": 0,
        }

    def on_stop(self) -> None:
        self._release_reel()
        super().on_stop()
        self.state = "idle"

    def _transition(self, new_state: str, now: float) -> None:
        self.state = new_state
        self.state_entered_at = now
        self.metrics.state = new_state

    def _start_reel_hold(self, ts: float) -> None:
        if not self._holding_reel:
            reel_key = self.keybinds.get("reel", "mouse_left")
            self.input_ctrl.hold_start(reel_key)
            self._holding_reel = True
            self._hold_started_at = ts
            self.metrics.actions_performed += 1

    def _release_reel(self) -> None:
        if self._holding_reel:
            self.input_ctrl.hold_end(self.keybinds.get("reel", "mouse_left"))
            self._holding_reel = False
            self._hold_started_at = 0.0

    def _match_reel_icon(self, frame: Frame, allow_fullscreen: bool = True) -> MatchResult:
        thresh = float(self.cfg.get("reel_icon_threshold", 0.72))
        res = self.vision.match_template(
            frame, "fishing_reel_icon.png", roi=self.roi("fishing_reel_area", frame), threshold=thresh
        )
        if res.found or res.source == "missing_template" or not allow_fullscreen:
            return res
        full_thresh = max(thresh, 0.78)
        full = self.vision.match_template(frame, "fishing_reel_icon.png", roi=None, threshold=full_thresh)
        return full if full.confidence >= res.confidence else res

    def _match_bite_icon(self, frame: Frame) -> MatchResult:
        """Fast 3-scale shape + color verification for the bite icon (tolerant to user-cropped ocean background)."""
        bite_roi = self.roi("fishing_bite_icon", frame)
        cc_thresh = float(self.cfg.get("template_threshold", 0.72))
        sq_thresh = float(self.cfg.get("bite_sq_threshold", 0.45))
        if bool(self.cfg.get("use_multiscale_bite", True)):
            return self.vision.match_template_multiscale(
                frame,
                "fishing_bite.png",
                roi=bite_roi,
                scales=(0.85, 1.00, 1.15),
                cc_threshold=cc_thresh,
                sq_threshold=sq_thresh,
            )
        return self.vision.match_template(frame, "fishing_bite.png", roi=bite_roi, threshold=cc_thresh)

    def _check_tool_tab(self, frame: Frame) -> tuple[bool, bool]:
        """Return `(tab_template_available, is_tab_visible)` for the bottom-right `[Tab]` tool badge.

        In Petit Planet, `[Tab]` hides while the fishing line is in the water and reappears
        the moment the fish is landed (or the cast is retracted/cancelled).
        """
        tab_roi = self.roi("fishing_tool_tab_area", frame)
        res = self.vision.match_template_multiscale(
            frame,
            "fishing_tool_tab.png",
            roi=tab_roi,
            scales=(1.0,),
            cc_threshold=0.72,
            sq_threshold=0.55,
        )
        available = res.source not in ("missing_template", "unavailable")
        return available, res.found

    def _match_tap_icon(self, frame: Frame, allow_fullscreen: bool = True) -> MatchResult:
        """Detect the rapid-click / mash-mouse icon shown by fish that require continuous clicking."""
        thresh = float(self.cfg.get("reel_icon_threshold", 0.72))
        res = self.vision.match_template(
            frame, "fishing_tap_icon.png", roi=self.roi("fishing_reel_area", frame), threshold=thresh
        )
        if res.found or res.source == "missing_template" or not allow_fullscreen:
            return res
        full_thresh = max(thresh, 0.78)
        full = self.vision.match_template(frame, "fishing_tap_icon.png", roi=None, threshold=full_thresh)
        return full if full.confidence >= res.confidence else res

    def _enter_reeling(
        self,
        ts: float,
        reason: str,
        from_reel_icon: bool = False,
        start_in_mash: bool = False,
    ) -> None:
        pull_style = str(self.cfg.get("tired_pull_style", "auto_detect"))
        use_mash = bool(start_in_mash) or (pull_style == "rapid_tap_pull")
        self._spot_empty_timeouts = 0
        self._reel_icon_seen = from_reel_icon
        self._reel_icon_last_seen_ts = ts if from_reel_icon else 0.0
        self._mash_mode_active = use_mash
        self._red_alert = False
        self._line_lock.reset()
        self._red_clear_streak = 0
        self._red_next_tap_ts = 0.0
        self._tab_return_streak = 0
        self._fish_state = "mash" if use_mash else "tired"
        self._calm_since_ts = ts
        self._breather_until = 0.0
        self._last_tap_ts = 0.0
        self._last_heavy_ui_ts = 0.0
        self._pulse_phase = "hold"
        self._pulse_until = ts + float(self.cfg.get("reel_pulse_hold_sec", 0.85))
        self.metrics.extra["bites_detected"] = self.metrics.extra.get("bites_detected", 0) + 1
        self.metrics.last_detection = reason
        if use_mash:
            self._release_reel()
            reel_key = self.keybinds.get("reel", "mouse_left")
            tap_ms = int(self.cfg.get("mash_tap_hold_ms", 32))
            burst_n = max(1, int(self.cfg.get("mash_burst_clicks", 3)))
            fired = self.input_ctrl.fast_tap(reel_key, hold_ms=tap_ms, count=burst_n, gap_ms=34)
            self._last_tap_ts = ts
            self.metrics.actions_performed += fired
            self.metrics.extra["rapid_taps"] = self.metrics.extra.get("rapid_taps", 0) + fired
            self.metrics.last_action = f"⚡ AI NHẤP NHANH ({fired} click/nhịp · {reason})"
            self.log("info", f"Vào pha kéo cá ({reason}) -> AI NHẤP CHUỘT TỐC ĐỘ CAO ({burst_n} click/nhịp, vẫn canh dây đỏ)!")
        else:
            self._start_reel_hold(ts)
            self.metrics.last_action = f"🤖 AI tiếp quản kéo cá ({reason})"
            self.log("info", f"Vào pha kéo cá ({reason}) -> AI đang phân tích Cá giẫy / Cá mệt theo thời gian thực!")
        self._transition("reeling", ts)

    def _should_move_spot(self) -> bool:
        cfg = self.cfg
        if not bool(cfg.get("auto_move_spots", True)):
            return False
        empty_limit = max(1, int(cfg.get("empty_spot_timeouts", 2)))
        return self._spot_empty_timeouts >= empty_limit

    def _maybe_auto_eat_stamina(self, frame: Frame, ts: float) -> bool:
        cfg = self.cfg
        if not bool(cfg.get("auto_eat_stamina", False)):
            return False
        if (ts - self._last_eat_ts) < 8.0 and self._last_eat_ts > 0.0:
            return False
        stam_roi = self.roi("stamina_bar_area", frame)
        stam = self.vision.detect_stamina_ratio(frame, roi=stam_roi)
        if stam is None:
            return False
        low_thresh = float(cfg.get("stamina_low_threshold", 0.18))
        if stam <= low_thresh:
            food_key = str(cfg.get("food_hotkey", "1")).strip() or "1"
            self.input_ctrl.press(food_key, hold_ms=80)
            self._last_eat_ts = ts
            self.metrics.actions_performed += 1
            self.metrics.extra["foods_eaten"] = self.metrics.extra.get("foods_eaten", 0) + 1
            self.metrics.last_action = f"🍱 Thể lực câu thấp ({stam*100:.0f}%) -> ăn hồi lực ({food_key})"
            self.log("info", self.metrics.last_action)
            return True
        return False

    def step(self, frame: Frame, now: float | None = None) -> str:
        ts = time.monotonic() if now is None else now
        cfg = self.cfg
        fmode = str(cfg.get("fishing_mode", "full_auto"))

        if self.state == "idle":
            self._transition("watching_reel_icon" if fmode == "assist_reel_only" else "scanning_spot", ts)
        if self.state_entered_at == 0.0:
            self.state_entered_at = ts

        # Anti-stuck check right after a shoreline spot movement (full_auto only)
        if self._last_moved_ms > 0:
            moved_ms = self._last_moved_ms
            self._last_moved_ms = 0
            if self.smart_nav.check_and_unstick(self.prev_frame, frame, moved_ms):
                self.metrics.extra["unstuck_count"] = self.smart_nav.unstuck_count
                self.metrics.last_action = "🧭 Tự lách né vật cản dọc bờ nước"
                self.prev_frame = frame
                return "unstuck"

        elapsed = ts - self.state_entered_at

        # -------------------- A. ASSIST MODE: WATCH FOR REEL-CRANK OR TAP ICON --------------------
        if self.state == "watching_reel_icon":
            tap_icon = self._match_tap_icon(frame)
            reel_icon = self._match_reel_icon(frame)
            bite_icon = self._match_bite_icon(frame)
            if tap_icon.found:
                self._enter_reeling(
                    ts, f"biểu tượng nhấp liên tục ({tap_icon.confidence:.2f})", from_reel_icon=True, start_in_mash=True
                )
            elif reel_icon.found:
                self._enter_reeling(ts, f"biểu tượng quay cần ({reel_icon.confidence:.2f})", from_reel_icon=True)
            elif bite_icon.found:
                self._enter_reeling(ts, f"icon cắn câu ({bite_icon.confidence:.2f})", from_reel_icon=False)
            else:
                if (
                    reel_icon.source == "missing_template"
                    and tap_icon.source == "missing_template"
                    and bite_icon.source == "missing_template"
                ):
                    self.metrics.last_detection = "Cần cắt fishing_reel_icon.png / fishing_tap_icon.png (F10)"
                else:
                    self.metrics.last_detection = f"Canh quay cần={reel_icon.confidence:.2f} · nhấp={tap_icon.confidence:.2f}"
                self.metrics.extra["fish_state"] = "watching"
            self.prev_frame = frame
            return self.state

        # -------------------- 0. SCANNING WATER FOR FISH SHADOW --------------------
        if self.state == "scanning_spot":
            tap_icon = self._match_tap_icon(frame)
            if tap_icon.found:
                self._enter_reeling(
                    ts, f"biểu tượng nhấp liên tục ({tap_icon.confidence:.2f})", from_reel_icon=True, start_in_mash=True
                )
                self.prev_frame = frame
                return self.state
            reel_icon = self._match_reel_icon(frame)
            if reel_icon.found:
                self._enter_reeling(ts, f"biểu tượng quay cần ({reel_icon.confidence:.2f})", from_reel_icon=True)
                self.prev_frame = frame
                return self.state

            if self._maybe_auto_eat_stamina(frame, ts):
                self.prev_frame = frame
                return "eating_stamina"

            # MaaPetit-style cast state check: if `[Tab]` tool badge is calibrated and currently HIDDEN,
            # the player already cast the line manually -> skip casting and monitor bite directly!
            tab_avail, tab_visible = self._check_tool_tab(frame)
            if tab_avail and not tab_visible:
                self._caught_in_last_reel = False
                self._red_alert = False
                self._calm_motion_ema = 0.0
                self._calm_samples = 0
                self._motion_spike_streak = 0
                self._ui_bite_streak = 0
                self._tab_return_streak = 0
                self.metrics.last_action = "🎣 Phát hiện phao đã quăng sẵn -> canh cá cắn ngay"
                self.log("info", "Nút [Tab] đang ẩn (phao đã ở dưới nước) -> bỏ qua bước quăng cần, chờ cá cắn câu!")
                self._transition("waiting_bite", ts)
                self.prev_frame = frame
                return self.state

            use_shadow = bool(cfg.get("detect_fish_shadow", True))
            can_scan_shadow = (
                self.vision.has_opencv
                or ("fish_shadow" in frame.mock_signals)
                or ("golden_fish_shadow" in frame.mock_signals)
            )
            if not use_shadow or not can_scan_shadow:
                self._target_shadow_center = None
                self._target_is_golden = False
                self._transition("casting", ts)
            else:
                water_roi = self.roi("fishing_water_area", frame)
                golden_priority = bool(cfg.get("golden_shadow_priority", True))
                shadow = (
                    self.vision.detect_golden_fish_shadow(frame, roi=water_roi)
                    if golden_priority
                    else MatchResult(found=False, confidence=0.0)
                )
                is_golden = bool(shadow.found and shadow.center is not None)
                if not is_golden:
                    shadow = self.vision.detect_fish_shadow(frame, roi=water_roi)

                if shadow.found and shadow.center is not None:
                    self._target_shadow_center = shadow.center
                    self._target_is_golden = is_golden
                    self._spot_empty_timeouts = 0
                    if self._aim_adjusts_on_shadow < 2:
                        dx = self.smart_nav.center_camera_on_point(frame, shadow.center)
                        if dx != 0:
                            self._aim_adjusts_on_shadow += 1
                            self.metrics.extra["aim_adjusts"] = self.smart_nav.aim_adjust_count
                            self.metrics.last_action = f"🎯 Xoay camera ngắm bóng cá ({dx:+d}px)"
                            self.prev_frame = frame
                            return "aiming_camera"
                    self._aim_adjusts_on_shadow = 0
                    self.metrics.extra["shadows_found"] = self.metrics.extra.get("shadows_found", 0) + 1
                    if is_golden:
                        self.metrics.extra["golden_shadows"] = self.metrics.extra.get("golden_shadows", 0) + 1
                        self.metrics.last_detection = f"🌟 bóng cá HIẾM VIỀN VÀNG tại {shadow.center} ({shadow.confidence:.2f})"
                        self.log("info", f"🌟 Phát hiện bóng cá HIẾM VIỀN VÀNG tại {shadow.center} -> ưu tiên ngắm & quăng cần!")
                    else:
                        self.metrics.last_detection = f"bóng cá tại {shadow.center} ({shadow.confidence:.2f})"
                        self.log("info", f"Phát hiện bóng cá dưới nước tại {shadow.center} -> ngắm & quăng cần!")
                    self._transition("casting", ts)
                else:
                    scan_sec = max(0.4, float(cfg.get("shadow_scan_sec", 1.6)))
                    self.metrics.last_detection = f"Đang quét bóng cá ({elapsed:.1f}/{scan_sec:.1f}s)"
                    if elapsed >= scan_sec:
                        if bool(cfg.get("auto_move_spots", True)):
                            self._target_shadow_center = None
                            self.log("info", "Mặt nước trước mặt không có bóng cá -> di chuyển dọc bờ tìm cá mới!")
                            self._transition("moving_spot", ts)
                        else:
                            self._target_shadow_center = None
                            self._transition("casting", ts)
                    self.prev_frame = frame
                    return self.state

        # -------------------- 1. CASTING (AIM OVER FISH SHADOW) --------------------
        if self.state == "casting":
            cast_key = self.keybinds.get("cast_rod", "mouse_left")
            hold_ms = int(cfg.get("cast_hold_ms", 520))
            aim_enabled = bool(cfg.get("aim_at_fish_shadow", True))

            if aim_enabled and self._target_shadow_center is not None and cast_key == "mouse_left":
                tx, ty = self._target_shadow_center
                self.input_ctrl.aim_and_cast(
                    frame.origin_x + tx,
                    frame.origin_y + ty,
                    button=cast_key,
                    hold_ms=hold_ms,
                )
                self.metrics.last_action = f"Ngắm bóng cá ({tx},{ty}) & quăng cần ({hold_ms}ms)"
            else:
                self.input_ctrl.press(cast_key, hold_ms=hold_ms)
                self.metrics.last_action = f"Quăng cần ({cast_key}, {hold_ms}ms)"

            self.metrics.actions_performed += 1
            self.log("info", f"{self.metrics.last_action} — chờ cá cắn câu...")
            self._caught_in_last_reel = False
            self._red_alert = False
            self._calm_motion_ema = 0.0
            self._calm_samples = 0
            self._motion_spike_streak = 0
            self._ui_bite_streak = 0
            self._tab_return_streak = 0
            self._peak_bite_conf = 0.0
            self._peak_reel_conf = 0.0
            self._peak_tap_conf = 0.0
            self._transition("waiting_bite", ts)
            self.prev_frame = frame
            return self.state

        # -------------------- 2. WAITING BITE --------------------
        if self.state == "waiting_bite":
            bite_roi = self.roi("fishing_bite_icon", frame)
            bobber_roi = self.roi("fishing_bobber", frame)
            thresh = float(cfg.get("template_threshold", 0.72))
            motion_thresh = float(cfg.get("motion_threshold", 24.0))
            timeout_sec = float(cfg.get("bite_timeout_sec", 18.0))
            settle_sec = max(0.0, float(cfg.get("cast_settle_sec", 2.0)))
            bite_mode = str(cfg.get("bite_detect_mode", "auto"))

            # Keep waiting_bite super fast (~15-20 FPS): scan tight ROI first, only run full-screen reel/tap fallback periodically
            full_ui_tick = bool(frame.mock_signals) or (ts - self._last_heavy_ui_ts) >= 0.35
            if full_ui_tick:
                self._last_heavy_ui_ts = ts
            tap_icon = self._match_tap_icon(frame, allow_fullscreen=full_ui_tick)
            reel_icon = self._match_reel_icon(frame, allow_fullscreen=full_ui_tick)
            bite_match = self._match_bite_icon(frame)
            self._peak_bite_conf = max(self._peak_bite_conf, bite_match.confidence)
            self._peak_reel_conf = max(self._peak_reel_conf, reel_icon.confidence)
            self._peak_tap_conf = max(self._peak_tap_conf, tap_icon.confidence)
            motion = self.vision.motion_score(self.prev_frame, frame, roi=bobber_roi)

            # If `[Tab]` tool badge stays visible past settle window, the cast didn't land (retracted/too far) -> recast!
            tab_avail, tab_visible = self._check_tool_tab(frame)
            if tab_avail and elapsed >= max(1.8, settle_sec):
                if tab_visible:
                    self._tab_return_streak += 1
                    if self._tab_return_streak >= 3:
                        self._tab_return_streak = 0
                        self.metrics.last_action = "↩️ Nút [Tab] hiện lại (chưa vào pha câu) -> quăng lại"
                        self.log("info", "Nút [Tab] hiện lại sau khi quăng (có thể quăng hụt/quá xa nước) -> chuẩn bị quăng lại.")
                        self._transition("cooldown", ts)
                        self.prev_frame = frame
                        return self.state
                else:
                    self._tab_return_streak = 0

            ocr_bite = False
            if ("ocr_text" in frame.mock_signals) or (self.vision.has_ocr and (ts - self._last_ocr_ts) >= 0.7):
                self._last_ocr_ts = ts
                txt = self.vision.read_text(frame, roi=bite_roi).lower()
                if txt and any(kw in txt for kw in BITE_OCR_KEYWORDS):
                    ocr_bite = True

            # Guard against false jerks from casting splash & normal ocean waves:
            # - If user has calibrated any bite/reel/tap template and mode is 'auto', trust UI templates & OCR only!
            # - When using splash motion fallback, ALWAYS wait for `cast_settle_sec` so bobber landing splash is ignored,
            #   and require motion to spike significantly above the calm-water rolling baseline for 2 consecutive frames.
            has_ui_templates = any(
                m.source not in ("missing_template", "unavailable") for m in (bite_match, reel_icon, tap_icon)
            )
            allow_motion_bite = (bite_mode == "motion_splash") or (
                bite_mode == "auto" and not has_ui_templates
            )

            motion_bite = False
            effective_motion_thresh = motion_thresh
            if allow_motion_bite:
                if elapsed < settle_sec:
                    # Measure calm water baseline once casting arm swing finishes (second half of settle window)
                    if elapsed >= settle_sec * 0.5:
                        self._calm_samples += 1
                        self._calm_motion_ema = (
                            motion if self._calm_samples == 1 else (self._calm_motion_ema * 0.7 + motion * 0.3)
                        )
                    self._motion_spike_streak = 0
                else:
                    if self._calm_samples > 0:
                        effective_motion_thresh = max(motion_thresh, self._calm_motion_ema * 2.2 + 8.0)
                    if motion >= effective_motion_thresh:
                        self._motion_spike_streak += 1
                        needed_streak = 1 if ("motion" in frame.mock_signals) else 2
                        if self._motion_spike_streak >= needed_streak:
                            motion_bite = True
                    else:
                        self._motion_spike_streak = 0
                        # Slowly track gentle ocean wave baseline
                        self._calm_samples += 1
                        self._calm_motion_ema = (
                            motion if self._calm_samples == 1 else (self._calm_motion_ema * 0.85 + motion * 0.15)
                        )

            if not allow_motion_bite:
                self.metrics.last_detection = (
                    f"Đợi icon cắn: bite={bite_match.confidence:.2f}, reel={reel_icon.confidence:.2f}, tap={tap_icon.confidence:.2f}"
                )
            elif elapsed < settle_sec:
                self.metrics.last_detection = (
                    f"Chờ phao yên ({elapsed:.1f}/{settle_sec:.1f}s) · sóng={motion:.1f}"
                )
            else:
                self.metrics.last_detection = (
                    f"Canh phao: sóng={motion:.1f} / ngưỡng={effective_motion_thresh:.1f}"
                )

            # Instant 1-frame hook once casting animation clears (0.4s) so the short bite window is NEVER missed!
            can_accept_ui = elapsed >= 0.4 or bool(frame.mock_signals)
            if can_accept_ui and tap_icon.found:
                self._enter_reeling(
                    ts, f"biểu tượng nhấp liên tục ({tap_icon.confidence:.2f})", from_reel_icon=True, start_in_mash=True
                )
            elif can_accept_ui and reel_icon.found:
                self._enter_reeling(ts, f"biểu tượng quay cần ({reel_icon.confidence:.2f})", from_reel_icon=True)
            elif can_accept_ui and (bite_match.found or ocr_bite or motion_bite):
                reason = (
                    f"icon cắn câu ({bite_match.confidence:.2f})"
                    if bite_match.found
                    else ("chữ 'got a bite'" if ocr_bite else f"bọt nước phao ({motion:.1f} >= {effective_motion_thresh:.1f})")
                )
                self._enter_reeling(ts, reason, from_reel_icon=False)
            elif elapsed >= timeout_sec:
                self._spot_empty_timeouts += 1
                self.metrics.extra["timeouts"] = self.metrics.extra.get("timeouts", 0) + 1
                empty_limit = max(1, int(cfg.get("empty_spot_timeouts", 2)))
                cast_key = self.keybinds.get("cast_rod", "mouse_left")
                self.input_ctrl.press(cast_key, hold_ms=70)
                self.metrics.actions_performed += 1
                peak_txt = f" [max bite={self._peak_bite_conf:.2f}, reel={self._peak_reel_conf:.2f}, tap={self._peak_tap_conf:.2f}]"
                if self._should_move_spot():
                    self._target_shadow_center = None
                    self.log(
                        "warning",
                        f"Không có cá cắn {self._spot_empty_timeouts}/{empty_limit} lần{peak_txt} -> di chuyển dọc bờ tìm bóng cá mới!",
                    )
                    self._transition("moving_spot", ts)
                else:
                    self.log(
                        "warning",
                        f"Quá {timeout_sec:.0f}s chưa cắn ({self._spot_empty_timeouts}/{empty_limit}){peak_txt} -> thu cần quăng lại.",
                    )
                    self._transition("cooldown", ts)

            self.prev_frame = frame
            return self.state

        # -------------------- 3. REELING (MAAPETIT GEOMETRIC RED-LINE & AI ANALYZER) --------------------
        if self.state == "reeling":
            reel_key = self.keybinds.get("reel", "mouse_left")
            reel_max = float(cfg.get("reel_max_sec", 22.0))
            reel_mode = str(cfg.get("reel_mode", "maapetit_smart"))
            thresh = float(cfg.get("template_threshold", 0.78))

            # Throttle heavy full-screen OpenCV template scans to every 0.22s during active reeling
            # so rapid-clicking stays fast (~10-12 clicks/sec) on laptop CPUs while red-line checks run EVERY tick!
            run_heavy_ui = bool(frame.mock_signals) or (ts - self._last_heavy_ui_ts) >= 0.22
            if run_heavy_ui:
                self._last_heavy_ui_ts = ts
                tap_icon = self._match_tap_icon(frame)
                reel_icon = self._match_reel_icon(frame)
                self._cached_tap_icon = tap_icon
                self._cached_reel_icon = reel_icon
            else:
                tap_icon = self._cached_tap_icon
                reel_icon = self._cached_reel_icon

            any_reel_ui = tap_icon.found or reel_icon.found
            if run_heavy_ui and any_reel_ui:
                self._reel_icon_seen = True
                self._reel_icon_last_seen_ts = ts
            if tap_icon.found and not self._mash_mode_active:
                self._mash_mode_active = True
                self._release_reel()
                self.log("info", f"⚡ Phát hiện biểu tượng nhấp chuột ({tap_icon.confidence:.2f}) -> chuyển sang NHẤP TỐC ĐỘ CAO!")

            # 3a. Catch succeeded popup OR new-species catch dialogue bubble -> release immediately!
            catch_ok = (
                self.vision.match_template(frame, "fishing_catch_ok.png", threshold=thresh)
                if run_heavy_ui
                else MatchResult(found=False, confidence=0.0)
            )
            catch_dialogue = (
                self.vision.match_template(frame, "dialogue_next.png", roi=self.roi("dialogue_area", frame), threshold=thresh)
                if (run_heavy_ui and elapsed >= 1.0)
                else MatchResult(found=False, confidence=0.0)
            )
            if catch_ok.found or catch_dialogue.found:
                self._release_reel()
                self._red_alert = False
                self._caught_in_last_reel = True
                self._spot_fail_retries = 0
                self._target_shadow_center = None
                self.metrics.extra["fish_state"] = "caught"
                why_done = f"câu được cá ({catch_ok.confidence:.2f})" if catch_ok.found else "hộp thoại cá mới"
                self.metrics.last_detection = why_done
                self.log("info", f"🎉 Đã kéo được cá lên bờ ({why_done})!")
                if fmode == "assist_reel_only":
                    self.metrics.cycles_completed += 1
                    self.metrics.extra["catches"] = self.metrics.extra.get("catches", 0) + 1
                    if self._target_is_golden:
                        self.metrics.extra["golden_catches"] = self.metrics.extra.get("golden_catches", 0) + 1
                        self._target_is_golden = False
                    self._transition("watching_reel_icon", ts)
                else:
                    self._transition("collecting", ts)
                self.prev_frame = frame
                return self.state

            # 3a-bis. MaaPetit Tab-badge return detector: `[Tab]` reappearing for 2 frames = catch landed!
            if elapsed >= 1.0:
                tab_avail, tab_visible = self._check_tool_tab(frame)
                if tab_avail:
                    if tab_visible:
                        self._tab_return_streak += 1
                        if self._tab_return_streak >= 2:
                            self._release_reel()
                            self._red_alert = False
                            self._tab_return_streak = 0
                            self._caught_in_last_reel = True
                            self._spot_fail_retries = 0
                            self._target_shadow_center = None
                            self.metrics.cycles_completed += 1
                            self.metrics.extra["catches"] = self.metrics.extra.get("catches", 0) + 1
                            if self._target_is_golden:
                                self.metrics.extra["golden_catches"] = self.metrics.extra.get("golden_catches", 0) + 1
                                self._target_is_golden = False
                            self.metrics.extra["fish_state"] = "caught"
                            self.metrics.last_action = "🎉 Nút [Tab] hiện lại -> hoàn tất kéo cá!"
                            self.log("info", "🎉 Nút [Tab] dụng cụ đã hiện lại -> cá đã lên bờ an toàn!")
                            self._transition("watching_reel_icon" if fmode == "assist_reel_only" else "cooldown", ts)
                            self.prev_frame = frame
                            return self.state
                    else:
                        self._tab_return_streak = 0

            # 3b. Explicit fail / line snap popup
            fail_match = (
                self.vision.match_template(frame, "fishing_fail.png", threshold=thresh)
                if run_heavy_ui
                else MatchResult(found=False, confidence=0.0)
            )
            if fail_match.found:
                self._release_reel()
                self._red_alert = False
                self._caught_in_last_reel = False
                self._spot_fail_retries += 1
                self.metrics.extra["retries"] = self.metrics.extra.get("retries", 0) + 1
                self.metrics.extra["fish_state"] = "failed"
                self.metrics.last_detection = f"đứt dây / tuột cá ({fail_match.confidence:.2f})"
                if fmode == "assist_reel_only":
                    self.log("warning", "Pha kéo kết thúc (tuột cá) -> quay lại canh biểu tượng quay cần.")
                    self._transition("watching_reel_icon", ts)
                else:
                    max_retries = max(1, int(cfg.get("max_retries_per_spot", 4)))
                    if self._spot_fail_retries <= max_retries:
                        self.log(
                            "warning",
                            f"Câu thất bại ({self._spot_fail_retries}/{max_retries}) — bóng cá vẫn còn, thử quăng lại ngay!",
                        )
                        self._transition("cooldown", ts)
                    else:
                        self._spot_fail_retries = 0
                        self._target_shadow_center = None
                        self.log("warning", "Đã thử lại tối đa tại điểm này -> tìm điểm cá mới.")
                        self._transition("moving_spot" if bool(cfg.get("auto_move_spots", True)) else "cooldown", ts)
                self.prev_frame = frame
                return self.state

            # 3c. If reel/tap icon was visible and now vanished for >=1.6s -> reeling ended cleanly!
            if (
                self._reel_icon_seen
                and not any_reel_ui
                and elapsed >= 1.5
                and (ts - self._reel_icon_last_seen_ts) >= 1.6
            ):
                self._release_reel()
                self.metrics.cycles_completed += 1
                self.metrics.extra["catches"] = self.metrics.extra.get("catches", 0) + 1
                if self._target_is_golden:
                    self.metrics.extra["golden_catches"] = self.metrics.extra.get("golden_catches", 0) + 1
                    self._target_is_golden = False
                self.metrics.extra["fish_state"] = "done"
                self.metrics.last_action = "Biểu tượng quay cần biến mất -> hoàn tất kéo cá!"
                self.log("info", "Biểu tượng quay cần đã kết thúc -> nhả chuột an toàn!")
                self._transition("watching_reel_icon" if fmode == "assist_reel_only" else "collecting", ts)
                self.prev_frame = frame
                return self.state

            # 3d. Measure real-time tension & fish struggle signals
            line_roi = self.roi("fishing_line_area", frame)
            water_roi = self.roi("fishing_water_area", frame)
            use_geo_red = bool(cfg.get("use_geometric_red_line", True))
            active_line_roi = self._line_lock.locked_rect or line_roi
            taut_red_seg = self.vision.detect_taut_red_line(frame, roi=active_line_roi) if use_geo_red else None
            if taut_red_seg is not None:
                self._line_lock.observe(taut_red_seg, line_roi)
            red_line = self.vision.detect_red_fishing_line(frame, roi=active_line_roi)
            water_motion = (
                float(frame.mock_signals["water_motion"])
                if "water_motion" in frame.mock_signals
                else self.vision.motion_score(self.prev_frame, frame, roi=water_roi)
            )
            tension_icon = (
                self.vision.match_template(frame, "fishing_tension_high.png", roi=line_roi, threshold=thresh)
                if run_heavy_ui
                else MatchResult(found=False, confidence=0.0)
            )
            tired_icon = (
                self.vision.match_template(
                    frame, "fishing_fish_tired.png", roi=None, threshold=float(cfg.get("reel_icon_threshold", 0.78))
                )
                if run_heavy_ui
                else MatchResult(found=False, confidence=0.0)
            )

            red_thresh = float(cfg.get("red_line_threshold", 0.0022))
            red_safe = float(cfg.get("red_line_safe_ratio", 0.0010))

            if reel_mode == "maapetit_smart":
                # 1:1 MaaPetit `run_reel_loop` behavior:
                # 1. Unconditional continuous LMB hold for `initial_lift_sec` (1.10s) to firmly hook the fish.
                # 2. Pure geometric taut red-line (HSV red + HoughLinesP + thin cross-section + continuity + LineRegionLock):
                #    releases hold immediately, waits 60ms, then sends 45ms anti-snap pulses every 160ms
                #    so tension bleeds safely WITHOUT surrendering reel progress.
                # 3. Requires `red_clear_confirm_frames` (2) consecutive clean frames before resuming continuous hold.
                # 4. NEVER randomly switches to mash clicking on a timer — only mashes if user explicitly chose
                #    `rapid_tap_pull` OR the dedicated `fishing_tap_icon.png` template is actually detected.
                initial_lift_s = max(0.0, float(cfg.get("initial_lift_sec", 1.10)))
                red_tap_interval = max(0.08, float(cfg.get("red_tap_interval_sec", 0.16)))
                red_tap_pulse_ms = max(25, int(cfg.get("red_tap_pulse_ms", 45)))
                clear_needed = max(1, int(cfg.get("red_clear_confirm_frames", 2)))
                pull_style = str(cfg.get("tired_pull_style", "hold_pull"))
                mash_ms = int(cfg.get("mash_tap_hold_ms", 32))
                mash_gap = max(0.03, float(cfg.get("mash_tap_gap_sec", 0.045)))
                burst_n = max(1, int(cfg.get("mash_burst_clicks", 3)))

                if pull_style == "rapid_tap_pull":
                    want_mash = True
                elif pull_style == "hold_pull":
                    want_mash = False
                else:
                    # Only enter mash if `fishing_tap_icon.png` was genuinely matched (no blind timer switch!)
                    want_mash = self._mash_mode_active

                lock_tag = "🔒" if self._line_lock.locked_rect is not None else "🔓"
                # Pure geometric red-line check (identical to MaaPetit `FishingVision.detect_red_line`)
                is_red_now = tension_icon.found or (
                    (taut_red_seg is not None) if use_geo_red else (red_line >= red_thresh)
                )

                if not want_mash and elapsed < initial_lift_s:
                    # Priority 3: Initial hookset lift protection (unconditional continuous hold, ignore early splash)
                    self._start_reel_hold(ts)
                    self._fish_state = "hookset_lift"
                    self.metrics.extra["fish_state"] = "hookset_lift"
                    self.metrics.last_detection = f"Đóng cá chắc ({elapsed:.2f}/{initial_lift_s:.2f}s)"
                    self.metrics.last_action = f"🎣 Giữ chắc đóng lưỡi ({elapsed:.1f}s)"
                elif is_red_now:
                    self._red_clear_streak = 0
                    self.metrics.last_detection = f"🔴 Dây ĐỎ {lock_tag} (Hough)"
                    if not self._red_alert:
                        self._red_alert = True
                        self._release_reel()
                        self._fish_state = "struggling"
                        self.metrics.extra["fish_state"] = "struggling"
                        self.metrics.extra["tension_releases"] = self.metrics.extra.get("tension_releases", 0) + 1
                        self._red_next_tap_ts = ts + 0.06
                        self.metrics.last_action = f"🔴 Dây CĂNG ĐỎ {lock_tag} -> Nhả giữ & nhấp xả lực!"
                        self.log("info", self.metrics.last_action)
                    elif ts >= self._red_next_tap_ts:
                        self.input_ctrl.fast_tap(reel_key, hold_ms=red_tap_pulse_ms, count=1)
                        self._red_next_tap_ts = ts + max(0.05, red_tap_interval - (red_tap_pulse_ms / 1000.0))
                        self.metrics.actions_performed += 1
                        self.metrics.extra["rapid_taps"] = self.metrics.extra.get("rapid_taps", 0) + 1
                        self.metrics.last_action = f"🟡 Nhấp xả lực chống đứt ({red_tap_pulse_ms}ms/{int(red_tap_interval*1000)}ms)"
                else:
                    self.metrics.last_detection = f"🟢 Dây an toàn {lock_tag}"
                    if self._red_alert:
                        self._red_clear_streak += 1
                        if self._red_clear_streak < clear_needed:
                            self._release_reel()
                            self.metrics.last_action = f"🟡 Xác nhận dây sạch ({self._red_clear_streak}/{clear_needed})"
                        else:
                            self._red_alert = False
                            self._red_clear_streak = 0
                            self.log("info", "🟢 Dây câu đã hết đỏ (2 khung sạch) -> giữ kéo liên tục!")
                    if not self._red_alert:
                        if want_mash:
                            self._release_reel()
                            self._fish_state = "mash"
                            self.metrics.extra["fish_state"] = "mash"
                            if (ts - self._last_tap_ts) >= mash_gap:
                                fired = self.input_ctrl.fast_tap(reel_key, hold_ms=mash_ms, count=burst_n, gap_ms=34)
                                self._last_tap_ts = ts
                                self.metrics.actions_performed += fired
                                self.metrics.extra["rapid_taps"] = self.metrics.extra.get("rapid_taps", 0) + fired
                                self.metrics.last_action = f"⚡ NHẤP TỐC ĐỘ CAO ({self.metrics.extra['rapid_taps']} click)"
                        else:
                            self._fish_state = "reeling"
                            self.metrics.extra["fish_state"] = "reeling"
                            if not self._holding_reel:
                                self._start_reel_hold(ts)
                                self.metrics.extra["tired_pulls"] = self.metrics.extra.get("tired_pulls", 0) + 1
                                self.metrics.last_action = f"🟢 Dây TRẮNG {lock_tag} -> Giữ kéo liên tục!"

            elif reel_mode == "ai_tired_reel":
                use_splash = bool(cfg.get("use_splash_analysis", True))
                struggle_m = float(cfg.get("struggle_motion_thresh", 11.5))
                tired_m = float(cfg.get("tired_motion_thresh", 6.0))
                tired_confirm = max(0.05, float(cfg.get("tired_confirm_sec", 0.25)))
                max_hold = max(0.8, float(cfg.get("max_continuous_hold_sec", 2.2)))
                pull_style = str(cfg.get("tired_pull_style", "auto_detect"))
                mash_ms = int(cfg.get("mash_tap_hold_ms", 32))
                mash_gap = max(0.03, float(cfg.get("mash_tap_gap_sec", 0.045)))
                burst_n = max(1, int(cfg.get("mash_burst_clicks", 3)))
                auto_mash_sec = max(1.0, float(cfg.get("auto_switch_to_mash_sec", 1.8)))

                # Decide whether this fish should be reeled via rapid-clicking or continuous hold
                if pull_style == "rapid_tap_pull":
                    want_mash = True
                elif pull_style == "hold_pull":
                    want_mash = False
                else:
                    # auto_detect: mash when tap icon is seen, OR if safe holding for >1.8s hasn't landed fish yet
                    if not self._mash_mode_active and elapsed >= auto_mash_sec and red_line <= red_safe and not reel_icon.found:
                        self._mash_mode_active = True
                        self._release_reel()
                        self.log("info", "⚡ Giữ kéo lâu chưa lên cá -> AI tự chuyển sang NHẤP CHUỘT TỐC ĐỘ CAO!")
                    want_mash = self._mash_mode_active

                is_red_tense = tension_icon.found or (red_line >= red_thresh)
                # During rapid-click mashing, only stop for RED LINE / tension (not normal reeling ripples!)
                is_splash_struggling = use_splash and (water_motion >= struggle_m) and not want_mash and not tap_icon.found
                is_clearly_tired = tired_icon.found or tap_icon.found or (
                    red_line <= red_safe and (want_mash or not use_splash or water_motion <= tired_m)
                )

                self.metrics.last_detection = f"đỏ={red_line*100:.2f}%, sóng={water_motion:.1f}"

                if is_red_tense or is_splash_struggling:
                    # FISH STRUGGLING / LINE TENSE -> RELEASE IMMEDIATELY (even in mash mode!)
                    self._calm_since_ts = 0.0
                    if self._holding_reel or self._fish_state != "struggling":
                        self._release_reel()
                        self._fish_state = "struggling"
                        self.metrics.extra["fish_state"] = "struggling"
                        self.metrics.extra["tension_releases"] = self.metrics.extra.get("tension_releases", 0) + 1
                        why = "dây ĐỎ" if is_red_tense else f"cá quẫy mạnh ({water_motion:.1f})"
                        self.metrics.last_action = f"🔴 CÁ GIẪY ({why}) -> NHẢ DÂY CHỜ MỆT"
                        self.log("info", self.metrics.last_action)
                elif want_mash and is_clearly_tired:
                    # HIGH-SPEED UNTHROTTLED RAPID-CLICK BURST (safe line!)
                    self._release_reel()
                    self._fish_state = "mash"
                    self.metrics.extra["fish_state"] = "mash"
                    if (ts - self._last_tap_ts) >= mash_gap:
                        fired = self.input_ctrl.fast_tap(reel_key, hold_ms=mash_ms, count=burst_n, gap_ms=34)
                        self._last_tap_ts = ts
                        self.metrics.actions_performed += fired
                        self.metrics.extra["rapid_taps"] = self.metrics.extra.get("rapid_taps", 0) + fired
                        self.metrics.last_action = f"⚡ NHẤP TỐC ĐỘ CAO ({self.metrics.extra['rapid_taps']} click)"
                elif ts < self._breather_until:
                    self._release_reel()
                    self.metrics.last_action = "🟡 Xả lực ngắn (0.18s) phòng đứt dây"
                elif is_clearly_tired:
                    if self._calm_since_ts == 0.0:
                        self._calm_since_ts = ts
                    if tired_icon.found or (ts - self._calm_since_ts) >= tired_confirm:
                        if self._holding_reel and self._hold_started_at and (ts - self._hold_started_at) >= max_hold:
                            self._release_reel()
                            self._breather_until = ts + 0.18
                        elif not self._holding_reel:
                            self._fish_state = "tired"
                            self.metrics.extra["fish_state"] = "tired"
                            self.metrics.extra["tired_pulls"] = self.metrics.extra.get("tired_pulls", 0) + 1
                            self._start_reel_hold(ts)
                            self.metrics.last_action = f"🟢 CÁ MỆT (đỏ={red_line*100:.2f}%, sóng={water_motion:.1f}) -> KÉO LÊN!"
                            self.log("info", self.metrics.last_action)
                else:
                    if self._fish_state == "struggling":
                        self._release_reel()
                        self.metrics.last_action = f"🟡 Đợi cá dịu hẳn (đỏ={red_line*100:.2f}%, sóng={water_motion:.1f})"
                    elif want_mash:
                        self._release_reel()
                        if (ts - self._last_tap_ts) >= mash_gap:
                            fired = self.input_ctrl.fast_tap(reel_key, hold_ms=mash_ms, count=burst_n, gap_ms=34)
                            self._last_tap_ts = ts
                            self.metrics.actions_performed += fired
                            self.metrics.extra["rapid_taps"] = self.metrics.extra.get("rapid_taps", 0) + fired
                    elif not self._holding_reel:
                        self._start_reel_hold(ts)

            elif reel_mode == "red_line_tap":
                tap_ms = int(cfg.get("rapid_tap_hold_ms", 38))
                tap_gap = max(0.05, float(cfg.get("rapid_tap_gap_sec", 0.09)))
                self.metrics.last_detection = f"dây đỏ={red_line*100:.2f}% (ngưỡng {red_thresh*100:.2f}%)"

                if tension_icon.found or red_line >= red_thresh:
                    if not self._red_alert:
                        self._release_reel()
                        self._red_alert = True
                        self.metrics.extra["tension_releases"] = self.metrics.extra.get("tension_releases", 0) + 1
                        self.log(
                            "info",
                            f"Dây câu chuyển ĐỎ ({red_line*100:.2f}%) -> nhả giữ & NHẤP NHANH chống đứt dây!",
                        )
                    if (ts - self._last_tap_ts) >= tap_gap:
                        self.input_ctrl.fast_tap(reel_key, hold_ms=tap_ms, count=1)
                        self._last_tap_ts = ts
                        self.metrics.actions_performed += 1
                        self.metrics.extra["rapid_taps"] = self.metrics.extra.get("rapid_taps", 0) + 1
                        self.metrics.last_action = f"Dây ĐỎ -> Nhấp nhanh ({reel_key})"
                elif self._red_alert:
                    if red_line <= red_safe:
                        self._red_alert = False
                        self._start_reel_hold(ts)
                        self.metrics.last_action = f"Dây TRẮNG lại -> Giữ kéo ({reel_key})"
                        self.log("info", "Dây câu đã dịu về trắng -> tiếp tục giữ kéo cá!")
                    elif (ts - self._last_tap_ts) >= tap_gap:
                        self.input_ctrl.fast_tap(reel_key, hold_ms=tap_ms, count=1)
                        self._last_tap_ts = ts
                        self.metrics.actions_performed += 1
                        self.metrics.extra["rapid_taps"] = self.metrics.extra.get("rapid_taps", 0) + 1
                else:
                    if not self._holding_reel:
                        self._start_reel_hold(ts)
                        self.metrics.last_action = f"Dây TRẮNG -> Giữ kéo ({reel_key})"

            else:
                # smart_pulse fallback
                tension_cool = float(cfg.get("tension_cool_sec", 0.85))
                pulse_hold = max(0.25, float(cfg.get("reel_pulse_hold_sec", 0.85)))
                pulse_rest = max(0.15, float(cfg.get("reel_pulse_rest_sec", 0.35)))
                self.metrics.last_detection = f"dây đỏ={red_line*100:.2f}% (nhấp-nhả)"

                if tension_icon.found or red_line >= red_thresh:
                    if self._holding_reel or self._pulse_phase != "cool_tension":
                        self._release_reel()
                        self._pulse_phase = "cool_tension"
                        self._pulse_until = ts + tension_cool
                        self.metrics.extra["tension_releases"] = self.metrics.extra.get("tension_releases", 0) + 1
                        self.metrics.last_action = f"Dây đỏ -> nhả nghỉ {tension_cool:.1f}s"
                elif self._pulse_phase == "cool_tension":
                    if ts >= self._pulse_until and red_line <= red_safe:
                        self._pulse_phase = "hold"
                        self._pulse_until = ts + pulse_hold
                        self._start_reel_hold(ts)
                elif self._pulse_phase == "hold":
                    if not self._holding_reel:
                        self._start_reel_hold(ts)
                    if ts >= self._pulse_until:
                        self._release_reel()
                        self._pulse_phase = "rest"
                        self._pulse_until = ts + pulse_rest
                        self.metrics.last_action = f"Nhả xả lực nhịp ({pulse_rest:.2f}s)"
                else:
                    if ts >= self._pulse_until:
                        self._pulse_phase = "hold"
                        self._pulse_until = ts + pulse_hold
                        self._start_reel_hold(ts)
                        self.metrics.last_action = f"Kéo nhịp ({reel_key})"

            if elapsed >= reel_max:
                self._release_reel()
                self._red_alert = False
                self._spot_fail_retries += 1
                self.metrics.extra["retries"] = self.metrics.extra.get("retries", 0) + 1
                self.log("info", "Hết thời gian pha kéo -> trả trạng thái an toàn.")
                self._transition("watching_reel_icon" if fmode == "assist_reel_only" else "collecting", ts)

            self.prev_frame = frame
            return self.state

        # -------------------- 4. COLLECTING --------------------
        if self.state == "collecting":
            collect_delay = float(cfg.get("collect_delay_sec", 2.0))
            thresh = float(cfg.get("template_threshold", 0.75))
            catch_ok = self.vision.match_template(frame, "fishing_catch_ok.png", threshold=thresh)
            if catch_ok.found and catch_ok.center:
                cx, cy = catch_ok.center
                self.input_ctrl.click_at(frame.origin_x + cx, frame.origin_y + cy)
                self.metrics.actions_performed += 1
                self.metrics.cycles_completed += 1
                self.metrics.extra["catches"] = self.metrics.extra.get("catches", 0) + 1
                if self._target_is_golden:
                    self.metrics.extra["golden_catches"] = self.metrics.extra.get("golden_catches", 0) + 1
                    self._target_is_golden = False
                self._spot_fail_retries = 0
                self._target_shadow_center = None
                self.metrics.last_action = "Nhận cá & đóng bảng kết quả"
                self.log("info", f"Câu thành công lượt #{self.metrics.cycles_completed}! Quét xem còn bóng cá không.")
                self._transition("cooldown", ts)
            elif elapsed >= collect_delay:
                interact_key = self.keybinds.get("interact", "f")
                self.input_ctrl.press(interact_key, hold_ms=70)
                self.metrics.actions_performed += 1
                self.metrics.cycles_completed += 1
                if self._caught_in_last_reel:
                    self.metrics.extra["catches"] = self.metrics.extra.get("catches", 0) + 1
                    if self._target_is_golden:
                        self.metrics.extra["golden_catches"] = self.metrics.extra.get("golden_catches", 0) + 1
                        self._target_is_golden = False
                self.metrics.last_action = f"Xác nhận ({interact_key.upper()})"
                self.log("info", f"Hoàn tất lượt #{self.metrics.cycles_completed} -> kiểm tra bóng cá / câu tiếp.")
                self._transition("cooldown", ts)

            self.prev_frame = frame
            return self.state

        # -------------------- 5. MOVING TO NEXT FISH SPOT --------------------
        if self.state == "moving_spot":
            face_key = str(cfg.get("spot_face_water_key", "")).strip().lower()
            moved_desc = ""

            if bool(cfg.get("use_recorded_route", False)) and self._route_segments:
                budget_ms = max(400, int(cfg.get("spot_move_ms", 1000)))
                spent = 0
                hop_batch: list[dict[str, Any]] = []
                while spent < budget_ms and self._route_segments:
                    seg = self._route_segments[self._route_cursor % len(self._route_segments)]
                    self._route_cursor += 1
                    seg_dur = max(30, int(seg.get("duration_ms", 100)))
                    seg_dx = int(seg.get("dx", 0))
                    seg_dy = int(seg.get("dy", 0))
                    if spent + seg_dur > budget_ms and hop_batch:
                        self._route_cursor -= 1
                        break
                    hop_batch.append(
                        {
                            "keys": list(seg.get("keys", [])),
                            "dx": seg_dx,
                            "dy": seg_dy,
                            "duration_ms": min(seg_dur, budget_ms),
                        }
                    )
                    spent += seg_dur
                if hop_batch:
                    self.input_ctrl.replay_motion_batch(hop_batch)
                    self.metrics.actions_performed += 1
                    total_dx = sum(int(s["dx"]) for s in hop_batch)
                    keys_used = sorted({str(k).upper() for s in hop_batch for k in s["keys"]})
                    cam_txt = f", xoay {total_dx:+d}px" if total_dx else ""
                    moved_desc = f"lộ trình F8 ({'+'.join(keys_used) or 'CAMERA'}, {spent}ms{cam_txt})"
            else:
                axis = str(cfg.get("spot_move_axis", "horizontal")).lower()
                spots_per_side = max(2, int(cfg.get("spots_per_side", 8)))
                move_ms = max(200, int(cfg.get("spot_move_ms", 900)))
                if axis == "vertical":
                    move_key = "w" if self._spot_dir_forward else "s"
                else:
                    move_key = "d" if self._spot_dir_forward else "a"

                self.input_ctrl.press(move_key, hold_ms=move_ms)
                self.metrics.actions_performed += 1
                moved_desc = f"{move_key.upper()}, {move_ms}ms"
                if (self._spot_index + 1) % spots_per_side == 0:
                    self._spot_dir_forward = not self._spot_dir_forward

            if face_key in ("w", "a", "s", "d"):
                self.input_ctrl.press(face_key, hold_ms=140)
                self.metrics.actions_performed += 1

            self._spot_index += 1
            self._spot_empty_timeouts = 0
            self._spot_fail_retries = 0
            self._target_shadow_center = None
            self._aim_adjusts_on_shadow = 0
            self._last_moved_ms = int(cfg.get("spot_move_ms", 900))
            self.metrics.extra["spots_moved"] = self.metrics.extra.get("spots_moved", 0) + 1
            self.metrics.last_action = f"Di chuyển tìm cá ({moved_desc})"
            self.log("info", f"Đã bước dọc bờ ({moved_desc}) sang điểm câu #{self._spot_index + 1} -> quét bóng cá!")
            self._transition("cooldown", ts)
            self.prev_frame = frame
            return self.state

        # -------------------- 6. COOLDOWN --------------------
        if self.state == "cooldown":
            cooldown_sec = float(cfg.get("cooldown_sec", 1.1))
            if elapsed >= cooldown_sec:
                if fmode == "assist_reel_only":
                    self._transition("watching_reel_icon", ts)
                elif self._spot_fail_retries > 0 and self._target_shadow_center is not None:
                    self._transition("casting", ts)
                else:
                    self._transition("scanning_spot", ts)
            self.prev_frame = frame
            return self.state

        self.prev_frame = frame
        return self.state
