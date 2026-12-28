"""Auto-Cooking automation module for Petit Planet (Cooking Pot, Blender, Oven).

Supports 4 modes (windowed 1280x720, fullscreen 1366x768/1920x1080, and multi-monitor safe):
  1. `petit_loop`    : Exact verified Petit Planet kitchen cycle:
                         [Optional F to enter kitchen]
                         -> Dish #1: Select dish (`target_dish_template` / `cook_first_recipe.png`
                            or locked cursor) + click "Nấu Ăn" (`cook_button.png` / OCR)
                         -> Cooking: Actively scan for "Esc" (`cook_esc_prompt.png` + OCR "Esc")
                            -> Press `Esc` immediately when seen
                         -> Reward Screen: Actively scan for "Nhận vật phẩm / Ấn bất kỳ vào màn hình
                            để tiếp tục" (`cook_confirm.png` + Vietnamese diacritic-tolerant OCR)
                            -> Click inside game window to return to kitchen
                         -> Dish #2..N: Loop clicking "Nấu Ăn" directly (or re-selecting dish if needed)
                            until ingredients are insufficient (OCR / template / static-screen stop)!
  2. `smart_auto`    : Resolution-agnostic multi-scale `cook_button.png` match + automatic RapidOCR
                       button-text finder, falling back to safe inside-window cursor lock.
  3. `template_auto` : Resolution-agnostic multi-scale OpenCV match for `cook_button.png` &
                       optional `cook_confirm.png` across 720p/768p/900p/1080p.
  4. `cursor_click`  : Clicks the pinned point inside the game window (with windowed 1280x720 safe
                       0.55s hover-lock if started from Chrome Dashboard outside the game window).
"""

from __future__ import annotations

import math
import re
import time
import unicodedata
from typing import Any

from ..core.models import Frame, MatchResult, Rect
from .base import BaseTask

STOP_COOK_OCR_KEYWORDS = (
    "insufficient",
    "not enough",
    "no ingredients",
    "bag full",
    "inventory full",
    "nguyen lieu khong du",
    "khong du nguyen lieu",
    "het nguyen lieu",
    "khong co nguyen lieu",
    "khong du",
    "thieu nguyen lieu",
    "tui day",
    "材料不足",
    "食材不足",
    "背包已满",
)

COOK_BUTTON_OCR_KEYWORDS = (
    "start cooking",
    "cook",
    "bat dau nau",
    "nau an",
    "nau",
    "开始烹饪",
    "烹饪",
    "开始制作",
    "制作",
)

REWARD_CONTINUE_OCR_KEYWORDS = (
    "nhan vat pham",
    "an bat ky",
    "nhan bat ky",
    "cham bat ky",
    "bam bat ky",
    "vao man hinh",
    "de tiep tuc",
    "tiep tuc",
    "nhan duoc",
    "thu duoc",
    "tap anywhere",
    "click anywhere",
    "press anywhere",
    "item received",
    "obtained",
    "received",
    "continue",
    "confirm",
    "collect",
    "xac nhan",
    "点击任意",
    "点击空白",
    "点击继续",
    "获得物品",
    "获得",
    "确认",
    "确定",
    "继续",
    "收下",
)


def _norm_vi(text: str) -> str:
    low = str(text or "").strip().lower().replace("đ", "d")
    decomposed = unicodedata.normalize("NFD", low)
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")


class CookingTask(BaseTask):
    name = "cooking"
    display_name = "Tự động Nấu ăn (Cooking)"

    def __init__(
        self,
        *args: Any,
        window_manager: Any = None,
        adaptive_ai: Any = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self.window_manager = window_manager
        self.adaptive_ai = adaptive_ai
        self.state = "idle"
        self.state_entered_at: float = 0.0
        self._cook_xy: tuple[int, int] | None = None
        self._cook_btn_xy: tuple[int, int] | None = None
        self._cook_locked: bool = False
        self._hover_candidate: tuple[int, int] | None = None
        self._hover_since: float = 0.0
        self._dishes_cooked: int = 0
        self._kitchen_f_pressed: bool = False
        self._dish_selected: bool = False
        self._dish_reselect_tried: bool = False
        self._esc_sent: bool = False
        self._esc_press_count: int = 0
        self._last_esc_press_ts: float = 0.0
        self._esc_hit_center: tuple[int, int] | None = None
        self._last_esc_ocr_ts: float = 0.0
        self._last_reward_ocr_ts: float = 0.0
        self._post_esc_settle_streak: int = 0
        self._stage3_seen: bool = False
        self._last_showcase_click_ts: float = 0.0
        self._showcase_clicks: int = 0
        self._reward_dismiss_retries: int = 0
        self._reward_fade_since: float = 0.0
        self._dish_cycle_start_ts: float = 0.0
        self._esc_detected_delay_sec: float | None = None
        self._showcase_observed_this_dish: bool = False
        self._gemini_consulted_this_dish: bool = False
        self._pre_cook_frame: Frame | None = None
        self._esc_baseline: Any = None
        self._found_pixel_btn_once: bool = False
        self._max_cook_motion: float = 0.0
        self._static_cook_streak: int = 0
        self._last_ocr_ts: float = 0.0
        self._last_btn_ocr_ts: float = 0.0
        self._last_esc_scan_ts: float = 0.0
        self._last_reward_scan_ts: float = 0.0
        self._last_confirm_scan_ts: float = 0.0
        self._last_diag_ts: float = 0.0

    def reset(self) -> None:
        super().reset()
        mode = str(self.cfg.get("mode", "petit_loop"))
        open_with_f = bool(self.cfg.get("open_kitchen_with_f", True)) and mode == "petit_loop"
        self.state = "opening_kitchen" if open_with_f else "clicking_cook"
        self.state_entered_at = 0.0
        self._dishes_cooked = 0
        self._kitchen_f_pressed = False
        self._dish_selected = False
        self._dish_reselect_tried = False
        self._cook_click_retried = False
        self._esc_sent = False
        self._esc_press_count = 0
        self._last_esc_press_ts = 0.0
        self._esc_hit_center = None
        self._last_esc_ocr_ts = 0.0
        self._last_reward_ocr_ts = 0.0
        self._post_esc_settle_streak = 0
        self._stage3_seen = False
        self._last_showcase_click_ts = 0.0
        self._showcase_clicks = 0
        self._reward_dismiss_retries = 0
        self._reward_fade_since = 0.0
        self._dish_cycle_start_ts = 0.0
        self._esc_detected_delay_sec = None
        self._showcase_observed_this_dish = False
        self._gemini_consulted_this_dish = False
        self._pre_cook_frame = None
        self._esc_baseline = None
        self._found_pixel_btn_once = False
        self._max_cook_motion = 0.0
        self._static_cook_streak = 0
        self._last_ocr_ts = 0.0
        self._last_btn_ocr_ts = 0.0
        self._last_esc_scan_ts = 0.0
        self._last_reward_scan_ts = 0.0
        self._last_confirm_scan_ts = 0.0
        self._last_diag_ts = 0.0
        self._last_multiscale_ts: dict[str, float] = {}
        self._rare_slot_streak = 0
        self._cook_xy = None
        self._cook_btn_xy = None
        self._cook_locked = False
        self._hover_candidate = None
        self._hover_since = 0.0
        # Only snapshot initial cursor if we are NOT about to open the kitchen from outside with F
        if not open_with_f and self.window_manager is not None and hasattr(self.window_manager, "get_cursor_pos"):
            self._cook_xy = self.window_manager.get_cursor_pos()

        target = int(self.cfg.get("target_count", 0))
        target_dish = str(self.cfg.get("target_dish_template", "")).strip()
        tmpls = self.vision.list_templates()
        self.metrics.state = self.state
        self.metrics.extra = {
            "mode": mode,
            "target_dish_template": target_dish,
            "has_first_recipe_template": "cook_first_recipe.png" in tmpls,
            "has_cook_template": "cook_button.png" in tmpls,
            "dishes_cooked": 0,
            "target_count": target,
            "cook_point": list(self._cook_xy) if self._cook_xy else None,
            "ai_cooking": self._cooking_ai().get_summary() if self._cooking_ai() is not None else None,
        }

    def _cooking_ai(self) -> Any:
        if self.adaptive_ai is None or not bool(self.cfg.get("ai_adaptive_enabled", True)):
            return None
        return getattr(self.adaptive_ai, "cooking", None)

    def _finish_dish_and_learn(self, ts: float, reward_fade_sec: float | None = None) -> None:
        """Record completed dish cycle timing into self-learning `CookingAdaptiveAI`."""
        cai = self._cooking_ai()
        if cai is not None and self._dish_cycle_start_ts > 0.0:
            total_sec = max(0.0, ts - self._dish_cycle_start_ts)
            cai.record_cycle_timing(
                total_cycle_sec=total_sec,
                esc_delay_sec=self._esc_detected_delay_sec,
                reward_fade_sec=reward_fade_sec,
                esc_retries=self._esc_press_count,
                showcase_pulses=self._showcase_clicks,
            )
            if hasattr(self.adaptive_ai, "save"):
                self.adaptive_ai.save()
            self.metrics.extra["ai_cooking"] = cai.get_summary()
        self._dish_cycle_start_ts = 0.0
        self._esc_detected_delay_sec = None
        self._showcase_observed_this_dish = False
        self._gemini_consulted_this_dish = False
        self._reward_fade_since = 0.0

    def _transition(self, new_state: str, now: float) -> None:
        self.state = new_state
        self.state_entered_at = now
        self.metrics.state = new_state

    def _uses_esc_then_click(self) -> bool:
        mode = str(self.cfg.get("mode", "petit_loop"))
        confirm_action = str(self.cfg.get("confirm_action", "esc_then_click"))
        return mode == "petit_loop" or confirm_action == "esc_then_click"

    def _safe_continue_point(self, frame: Frame) -> tuple[int, int]:
        """Neutral empty-floor coordinate (SAFE_CONTINUE_CLICK: 590,660 on 1280x720).

        Safely advances Stage 2 Dish Showcase / Proficiency / Perfect / Miracle Feast & Stage 3
        'Ấn bất kỳ để tiếp tục' without ever hitting recipe cards, sliders, or closing the kitchen!
        """
        return self._clamp_to_frame(
            frame.to_screen(frame.width * 0.461, frame.height * 0.917),
            frame,
        )

    def _is_kitchen_menu_back(self, frame: Frame, ts: float, thresh: float) -> bool:
        """Check whether the kitchen screen has returned (Nấu Ăn button or selected dish photo visible)."""
        if self._find_cook_button_any(frame, ts, thresh) is not None:
            return True
        explicit_dish = str(self.cfg.get("target_dish_template", "")).strip()
        if explicit_dish and self._has_template(frame, explicit_dish):
            dish_thresh = max(0.55, thresh - 0.05)
            if self._find_template_anywhere(frame, explicit_dish, "cooking_recipe_area", dish_thresh, ts=ts).found:
                return True
        return False

    @staticmethod
    def _is_inside_frame(pt: tuple[int, int] | None, frame: Frame, margin: int = 4) -> bool:
        if pt is None:
            return False
        x, y = int(pt[0]), int(pt[1])
        sw = getattr(frame, "screen_width", 0) or frame.width
        sh = getattr(frame, "screen_height", 0) or frame.height
        return (
            (frame.origin_x + margin) <= x <= (frame.origin_x + sw - margin)
            and (frame.origin_y + margin) <= y <= (frame.origin_y + sh - margin)
        )

    @staticmethod
    def _clamp_to_frame(pt: tuple[int, int], frame: Frame, margin: int = 6) -> tuple[int, int]:
        sw = getattr(frame, "screen_width", 0) or frame.width
        sh = getattr(frame, "screen_height", 0) or frame.height
        x = max(frame.origin_x + margin, min(frame.origin_x + sw - margin, int(pt[0])))
        y = max(frame.origin_y + margin, min(frame.origin_y + sh - margin, int(pt[1])))
        return (x, y)

    def _check_empty_or_full_ocr(self, frame: Frame, ts: float) -> str | None:
        if not bool(self.cfg.get("stop_on_ocr_empty", True)):
            return None
        has_mock = "ocr_text" in frame.mock_signals
        if not has_mock and (not self.vision.has_ocr or (ts - self._last_ocr_ts) < 2.5):
            return None
        self._last_ocr_ts = ts
        # Check center modal first, then bottom-right cooking area (where "Nguyên liệu không đủ" often appears!)
        rois = [self.roi("center_modal", frame)]
        if not has_mock:
            rois.append(self.roi("cooking_area", frame))
        for roi in rois:
            raw_txt = self.vision.read_text(frame, roi=roi)
            if not raw_txt:
                continue
            norm = _norm_vi(raw_txt)
            for kw in STOP_COOK_OCR_KEYWORDS:
                if kw in norm:
                    return kw
        return None

    def _check_rare_ingredient_guard(self, frame: Frame) -> str | None:
        """Safe Cooking: dual-frame Epic Purple / Legendary Gold ingredient protection (<0.3ms)."""
        if not bool(self.cfg.get("protect_rare_ingredients", False)):
            self._rare_slot_streak = 0
            return None
        if not hasattr(self.vision, "detect_rare_ingredient_slot_pixel"):
            return None
        hit = self.vision.detect_rare_ingredient_slot_pixel(frame)
        if hit.found:
            self._rare_slot_streak += 1
            needed = 1 if "pixel_rare_ingredient" in frame.mock_signals else 2
            if self._rare_slot_streak >= needed:
                return hit.template_name or "nguyên liệu hiếm Tím/Vàng"
            return "pending"
        self._rare_slot_streak = 0
        return None

    def _find_template_anywhere(
        self,
        frame: Frame,
        tmpl_name: str,
        primary_roi_name: str,
        thresh: float,
        ts: float = 0.0,
    ) -> MatchResult:
        """Ultra-fast (<4ms) scale-locked template search: primary ROI -> full screen -> throttled multi-scale."""
        matcher = getattr(self.vision, "match_template_scaled", self.vision.match_template)
        primary_roi = self.roi(primary_roi_name, frame)

        # Pass 1: Fast single/locked-scale pass (~1-4ms — 50x faster than sweeping 24 scales every tick!)
        try:
            res = matcher(frame, tmpl_name, roi=primary_roi, threshold=thresh, fast_mode=True)
        except TypeError:
            res = matcher(frame, tmpl_name, roi=primary_roi, threshold=thresh)
        if res.found or res.source == "missing_template":
            return res

        try:
            full_fast = matcher(frame, tmpl_name, roi=None, threshold=thresh, fast_mode=True)
        except TypeError:
            full_fast = matcher(frame, tmpl_name, roi=None, threshold=thresh)
        if full_fast.found:
            return full_fast

        best = full_fast if full_fast.confidence >= res.confidence else res

        # Pass 2: Heavy 12-scale fallback ONLY once every 1.2s (or first call) so resolution scaling still works
        # seamlessly without stalling the 40 FPS scan loop!
        now_ts = ts if ts > 0.0 else time.monotonic()
        last_ms = self._last_multiscale_ts.get(tmpl_name, 0.0)
        if (now_ts - last_ms) >= 1.2:
            self._last_multiscale_ts[tmpl_name] = now_ts
            ms_roi = matcher(frame, tmpl_name, roi=primary_roi, threshold=thresh)
            if ms_roi.found:
                return ms_roi
            ms_full = matcher(frame, tmpl_name, roi=None, threshold=thresh)
            if ms_full.found:
                return ms_full
            for cand in (ms_roi, ms_full):
                if cand.confidence > best.confidence:
                    best = cand
        return best

    def _find_cook_button_ocr(self, frame: Frame, ts: float, force: bool = False) -> MatchResult:
        has_mock = "ocr_boxes" in frame.mock_signals
        if not has_mock and (not self.vision.has_ocr or (not force and (ts - self._last_btn_ocr_ts) < 0.75)):
            return MatchResult(found=False, confidence=0.0, template_name="ocr_cook", source="throttled")
        self._last_btn_ocr_ts = ts
        res = self.vision.find_text_box(frame, COOK_BUTTON_OCR_KEYWORDS, roi=self.roi("cooking_area", frame))
        if res.found:
            return res
        bottom_half = Rect(
            x=int(frame.width * 0.06),
            y=int(frame.height * 0.48),
            width=int(frame.width * 0.90),
            height=int(frame.height * 0.50),
        )
        return self.vision.find_text_box(frame, COOK_BUTTON_OCR_KEYWORDS, roi=bottom_half)

    @staticmethod
    def _is_patch_golden(frame: Frame, rect: Rect | None, pad_px: int = 8) -> bool:
        """Verify a candidate 'Nấu Ăn' button patch is genuinely golden/yellow (NOT grayed out!)."""
        if frame.image is None or rect is None:
            return True
        try:
            import cv2  # type: ignore
            import numpy as np  # type: ignore
        except Exception:
            return True
        fh, fw = frame.image.shape[:2]
        x0 = max(0, rect.left - pad_px)
        y0 = max(0, rect.top - pad_px)
        x1 = min(fw, rect.right + pad_px)
        y1 = min(fh, rect.bottom + pad_px)
        if (x1 - x0) < 10 or (y1 - y0) < 8:
            return False
        patch = frame.image[y0:y1, x0:x1]
        hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
        b = patch[:, :, 0].astype(np.int16)
        g = patch[:, :, 1].astype(np.int16)
        r = patch[:, :, 2].astype(np.int16)
        vivid_gold = (
            (hsv[:, :, 0] >= 12)
            & (hsv[:, :, 0] <= 36)
            & (hsv[:, :, 1] >= 80)
            & (hsv[:, :, 2] >= 150)
            & ((r - b) >= 50)
            & ((g - b) >= 24)
        )
        pastel_cream = (
            (hsv[:, :, 0] >= 12)
            & (hsv[:, :, 0] <= 46)
            & (hsv[:, :, 1] >= 22)
            & (hsv[:, :, 2] >= 182)
            & ((r - b) >= 16)
            & ((g - b) >= 12)
        )
        return float(np.mean(vivid_gold | pastel_cream)) >= 0.18

    @staticmethod
    def _is_cook_button_active(frame: Frame, rect: Rect | None) -> bool:
        """Verify a template-matched 'Nấu Ăn' button interior is active (golden OR pastel lemon-cream, NOT grayed-out)."""
        if frame.image is None or rect is None:
            return True
        try:
            import cv2  # type: ignore
            import numpy as np  # type: ignore
        except Exception:
            return True
        fh, fw = frame.image.shape[:2]
        inset_x = min(4, max(0, rect.width // 10))
        inset_y = min(3, max(0, rect.height // 10))
        x0 = max(0, rect.left + inset_x)
        y0 = max(0, rect.top + inset_y)
        x1 = min(fw, rect.right - inset_x)
        y1 = min(fh, rect.bottom - inset_y)
        if (x1 - x0) < 8 or (y1 - y0) < 6:
            return False
        inner_rect = Rect(x=x0, y=y0, width=x1 - x0, height=y1 - y0)
        if CookingTask._is_patch_golden(frame, inner_rect, pad_px=0):
            return True
        patch = frame.image[y0:y1, x0:x1]
        hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
        b = patch[:, :, 0].astype(np.int16)
        r = patch[:, :, 2].astype(np.int16)
        colored = (hsv[:, :, 1] >= 48) & (hsv[:, :, 2] >= 115)
        warm_bright = (hsv[:, :, 2] >= 185) & (hsv[:, :, 1] >= 20) & ((r - b) >= 14)
        return float(np.mean(colored | warm_bright)) >= 0.24

    @staticmethod
    def _describe_cook_btn(hit: MatchResult) -> str:
        if hit.source == "adaptive_ai_fast_btn":
            return f"🧠 AI tốc độ cao ({hit.confidence:.2f})"
        if hit.template_name == "cook_button.png":
            return f"ảnh mẫu nút Nấu Ăn ({hit.confidence:.2f})"
        if "ocr" in (hit.source or "").lower() or (hit.template_name or "").startswith("ocr"):
            return f"OCR {hit.template_name} ({hit.confidence:.2f})"
        return f"quét pixel ({hit.confidence:.2f})"

    def _step_delay_sec(self, frame: Frame) -> float:
        """Inter-step delay for game UI animations/lag (configurable via `step_delay_sec`)."""
        raw = float(self.cfg.get("step_delay_sec", 0.25))
        if frame.image is None and "step_delay_sec" not in self.cfg:
            return 0.25
        return max(0.08, min(6.0, raw))

    def _find_cook_button_any(self, frame: Frame, ts: float, thresh: float, force_ocr: bool = False) -> MatchResult | None:
        """Find the 'Nấu Ăn' / 'Cook' button via 3 exact-priority layers:
        1. ALWAYS FIRST: `cook_button.png` exact image match (first in tight <0.4ms AI-learned ROI, then full area!)
           + active-color interior check (NEVER bypassed by a color-only box!)
        2. <0.4ms pure-pixel yellow/amber pill detector
        3. RapidOCR fallback + golden patch check
        """
        cai = self._cooking_ai()

        # Layer 1 (HIGHEST PRIORITY): User-captured or bundled `cook_button.png` exact template match!
        # Checks AI-learned tight ROI first (<0.4ms!) for instant accuracy + zero false clicks on dishes!
        has_mock_tmpl = "cook_button.png" in frame.mock_signals.get("templates", {})
        if (frame.image is not None or has_mock_tmpl) and self._has_template(frame, "cook_button.png"):
            btn_thresh = max(0.60, thresh - 0.04)
            if frame.image is not None and cai is not None:
                tight_roi = cai.learned_button_search_roi(frame, pad_px=28)
                if tight_roi is not None:
                    matcher = getattr(self.vision, "match_template_scaled", self.vision.match_template)
                    try:
                        tight_hit = matcher(frame, "cook_button.png", roi=tight_roi, threshold=btn_thresh, fast_mode=True)
                    except TypeError:
                        tight_hit = matcher(frame, "cook_button.png", roi=tight_roi, threshold=btn_thresh)
                    if tight_hit.found and tight_hit.center and self._is_cook_button_active(frame, tight_hit.rect):
                        self._found_pixel_btn_once = True
                        cai.fast_hits += 1
                        cai.record_cook_button_rect(frame, tight_hit.rect)
                        return tight_hit

            tmpl_hit = self._find_template_anywhere(
                frame,
                "cook_button.png",
                "cooking_area",
                btn_thresh,
                ts=ts,
            )
            if tmpl_hit.found and tmpl_hit.center and self._is_cook_button_active(frame, tmpl_hit.rect):
                self._found_pixel_btn_once = True
                if cai is not None:
                    cai.record_cook_button_rect(frame, tmpl_hit.rect)
                    cai.observe_state("kitchen_ready", frame)
                return tmpl_hit

        # Layer 2: Fast (<0.4ms) upgraded pure-pixel yellow/amber pill detector (bottom-screen prioritized!)
        if hasattr(self.vision, "detect_cook_button_pixel"):
            pix = self.vision.detect_cook_button_pixel(frame, roi=self.roi("cooking_area", frame))
            if pix.found and pix.center:
                self._found_pixel_btn_once = True
                if cai is not None:
                    cai.record_cook_button_rect(frame, pix.rect)
                    cai.observe_state("kitchen_ready", frame)
                return pix
            # Wide bottom-half pure-pixel fallback (covers bottom-center AND bottom-right layouts!)
            pix_wide = self.vision.detect_cook_button_pixel(frame, roi=None)
            if pix_wide.found and pix_wide.center:
                self._found_pixel_btn_once = True
                if cai is not None:
                    cai.record_cook_button_rect(frame, pix_wide.rect)
                    cai.observe_state("kitchen_ready", frame)
                return pix_wide

        # Layer 3: RapidOCR "Nấu Ăn" / "Cook" text finder on lower half + yellow-color check (immune to button shape changes!)
        if "ocr_boxes" in frame.mock_signals or (frame.image is not None and self.vision.has_ocr):
            cand = self._find_cook_button_ocr(frame, ts, force=force_ocr)
            if cand.found and cand.center:
                if frame.image is None or self._is_patch_golden(frame, cand.rect, pad_px=14):
                    self._found_pixel_btn_once = True
                    if cai is not None:
                        cai.record_cook_button_rect(frame, cand.rect)
                        cai.observe_state("kitchen_ready", frame)
                    return cand
        return None

    def _esc_roi(self, frame: Frame) -> Rect:
        """Top-right ROI where Petit Planet renders `[Esc] Bỏ qua ⏭` (auto-guards stale bottom ROI configs)."""
        r = self.roi("cooking_esc_area", frame)
        if r.top > int(frame.height * 0.45):
            return Rect(
                x=int(frame.width * 0.72),
                y=0,
                width=max(40, frame.width - int(frame.width * 0.72)),
                height=max(32, int(frame.height * 0.18)),
            )
        return r

    def _esc_roi_changed_from_baseline(self, frame: Frame) -> bool:
        """Reject static pre-cutscene kitchen top-right frames before cutscene begins."""
        if frame.image is None or self._esc_baseline is None:
            return True
        if not hasattr(self.vision, "snapshot_cook_esc_baseline"):
            return True
        try:
            import cv2  # type: ignore
            import numpy as np  # type: ignore
        except Exception:
            return True
        cur_gray = self.vision.snapshot_cook_esc_baseline(frame)
        if cur_gray is None or getattr(cur_gray, "shape", None) != getattr(self._esc_baseline, "shape", None):
            return True
        return float(np.mean(cv2.absdiff(cur_gray, self._esc_baseline))) >= 2.0

    def _press_esc_now(self, ts: float, reason: str, hit_center: tuple[int, int] | None = None) -> None:
        """Fire `Esc` IMMEDIATELY on the exact tick `[Esc] Bỏ qua` is detected (zero extra tick delay!)."""
        try:
            self.input_ctrl.press("escape", hold_ms=45, fast=True)
        except TypeError:
            self.input_ctrl.press("escape", hold_ms=45)
        self._esc_sent = True
        self._esc_press_count += 1
        self._last_esc_press_ts = ts
        if hit_center is not None:
            self._esc_hit_center = hit_center
        self.metrics.actions_performed += 1
        self.metrics.last_action = f"⚡ Bấm Esc ngay ({reason} · món #{self._dishes_cooked + 1})"
        self.log("info", self.metrics.last_action)

    def _detect_esc_prompt(self, frame: Frame, ts: float, thresh: float) -> tuple[bool, str, tuple[int, int] | None]:
        """Actively scan top-right `[Esc] Bỏ qua ⏭` via 4 fast layers:
        1. Exact image match on `cook_esc_prompt.png` (user-cropped `Esc Bỏ qua` or bundled `[Esc]`).
        2. Alpha-masked match on Petit Planet skip chevron icon `cook_skip_icon.png` (`⏭`, language-independent!).
        3. Pure-pixel `<0.3ms` `detect_cook_esc_pixel` fallback.
        4. Throttled tiny-ROI RapidOCR (`Esc` / `Bỏ qua` / `Skip` / `跳过`).
        """
        esc_roi = self._esc_roi(frame)
        alpha_matcher = getattr(self.vision, "match_template_alpha", self.vision.match_template)
        baseline_changed = self._esc_roi_changed_from_baseline(frame)

        # Layer 1: Exact `cook_esc_prompt.png` match in top-right ROI (user crop OR bundled real Petit Planet badge!)
        has_mock_esc_tmpl = "cook_esc_prompt.png" in frame.mock_signals.get("templates", {})
        if has_mock_esc_tmpl or (frame.image is not None and baseline_changed and self._has_template(frame, "cook_esc_prompt.png")):
            esc_hit = alpha_matcher(frame, "cook_esc_prompt.png", roi=esc_roi, threshold=max(0.68, min(0.76, thresh + 0.07)))
            if esc_hit.found:
                return True, f"ảnh Esc Bỏ qua ({esc_hit.confidence:.2f})", esc_hit.center

        # Layer 2: Alpha-masked Petit Planet skip chevron icon `cook_skip_icon.png` (`⏭`, immune to UI language!)
        has_mock_skip_tmpl = "cook_skip_icon.png" in frame.mock_signals.get("templates", {})
        if has_mock_skip_tmpl or (frame.image is not None and baseline_changed and self._has_template(frame, "cook_skip_icon.png")):
            try:
                ico_hit = alpha_matcher(
                    frame,
                    "cook_skip_icon.png",
                    roi=esc_roi,
                    threshold=0.68,
                    require_contrast=False,
                )
            except TypeError:
                ico_hit = alpha_matcher(frame, "cook_skip_icon.png", roi=esc_roi, threshold=0.68)
            if ico_hit.found:
                return True, f"icon Bỏ qua ⏭ ({ico_hit.confidence:.2f})", ico_hit.center

        # Layer 3: Pure-pixel `<0.3ms` detector fallback (works over BOTH bright skies AND dark night trees!)
        if hasattr(self.vision, "detect_cook_esc_pixel"):
            pix = self.vision.detect_cook_esc_pixel(frame, baseline_gray=self._esc_baseline)
            if pix.found:
                return True, f"pixel Esc ({pix.confidence:.2f})", pix.center

        # Layer 4: Mock OCR OR fast tiny top-right ROI RapidOCR ("Esc" / "Bỏ qua" / "Skip" / "跳过")
        has_mock_ocr = "ocr_text" in frame.mock_signals or "ocr_boxes" in frame.mock_signals
        if has_mock_ocr:
            if "ocr_boxes" in frame.mock_signals:
                box = self.vision.find_text_box(frame, ("esc", "bo qua", "skip", "跳过"), roi=None)
                if box.found:
                    return True, f"OCR {box.template_name}", box.center
            txt = _norm_vi(self.vision.read_text(frame, roi=esc_roi))
            if txt and (
                re.search(r"(?<![a-z0-9])esc(?![a-z0-9])", txt)
                or "bo qua" in txt
                or "skip" in txt
                or "跳过" in txt
            ):
                return True, "OCR chữ 'Esc Bỏ qua'", None
        elif frame.image is not None and baseline_changed and self.vision.has_ocr and (ts - self._last_esc_ocr_ts) >= 0.15:
            self._last_esc_ocr_ts = ts
            txt = _norm_vi(self.vision.read_text(frame, roi=esc_roi))
            if txt and (
                re.search(r"(?<![a-z0-9])esc(?![a-z0-9])", txt)
                or "bo qua" in txt
                or "skip" in txt
                or "跳过" in txt
            ):
                return True, "OCR góc phải 'Esc Bỏ qua'", None

        return False, "", None

    def _products_bottom_roi(self, frame: Frame) -> Rect:
        """Bottom-center ROI where Petit Planet renders `'Nhấn vào màn hình để tiếp tục'`."""
        return Rect(
            x=int(frame.width * 0.20),
            y=int(frame.height * 0.72),
            width=max(80, int(frame.width * 0.60)),
            height=max(48, frame.height - int(frame.height * 0.72)),
        )

    def _detect_reward_banner(self, frame: Frame, ts: float, thresh: float) -> tuple[bool, MatchResult | None, str]:
        """Ultra-fast 5-layer detector for the post-Esc Cooked Products / `'Nhấn vào màn hình để tiếp tục'` screen:
        1. Fast scale-locked match on `cook_confirm.png` (built-in Vietnamese banner OR user crop, <1.2ms)
        2. Pure-pixel `<0.35ms` Cooked Products Screen detector (dimmed scrim + dish cards + bottom prompt)
        3. Pure-pixel `<0.30ms` Reward Overlay detector (golden/cream title + bottom prompt)
        4. Self-learning AI `products_screen` / `reward` visual prototype (<0.25ms)
        5. Throttled tiny bottom-strip RapidOCR (`Nhấn vào màn hình`, `Ấn bất kỳ`, `tiếp tục`, `Nhận vật phẩm`)
        """
        # Layer 1: Exact `cook_confirm.png` match (real built-in Vietnamese `"Nhấn vào màn hình để tiếp tục"` or user crop!)
        has_mock_confirm = "cook_confirm.png" in frame.mock_signals.get("templates", {})
        if has_mock_confirm or (frame.image is not None and self._has_template(frame, "cook_confirm.png")):
            matcher = getattr(self.vision, "match_template_scaled", self.vision.match_template)
            bot_roi = self._products_bottom_roi(frame)
            confirm_thresh = max(0.62, min(0.74, thresh + 0.02))
            try:
                hit = matcher(frame, "cook_confirm.png", roi=bot_roi, threshold=confirm_thresh, fast_mode=True)
            except TypeError:
                hit = matcher(frame, "cook_confirm.png", roi=bot_roi, threshold=confirm_thresh)
            if hit.found:
                return True, hit, f"ảnh màn sản phẩm ({hit.confidence:.2f})"
            if not has_mock_confirm:
                # Also allow user crops taken from the upper/middle cooked-products panel
                try:
                    hit_mid = matcher(
                        frame,
                        "cook_confirm.png",
                        roi=self.roi("center_modal", frame),
                        threshold=max(0.66, confirm_thresh),
                        fast_mode=True,
                    )
                except TypeError:
                    hit_mid = matcher(frame, "cook_confirm.png", roi=self.roi("center_modal", frame), threshold=max(0.66, confirm_thresh))
                if hit_mid.found:
                    return True, hit_mid, f"ảnh màn sản phẩm ({hit_mid.confidence:.2f})"

        # Layer 2: Pure-pixel `<0.35ms` Cooked Products Screen detector (dimmed scrim + dish cards + continue text)
        if hasattr(self.vision, "detect_cook_products_screen_pixel"):
            prod = self.vision.detect_cook_products_screen_pixel(frame)
            if prod.found:
                return True, prod, f"màn hình sản phẩm ({prod.confidence:.2f})"

        # Layer 3: Pure-pixel `<0.30ms` Reward Overlay detector (golden/cream title + bottom strip)
        if hasattr(self.vision, "detect_cook_reward_pixel"):
            pix = self.vision.detect_cook_reward_pixel(frame)
            if pix.found:
                return True, pix, f"pixel nhận món ({pix.confidence:.2f})"

        # Layer 4: On-device AI learned `products_screen` / `reward` prototype (<0.25ms)
        cai = self._cooking_ai()
        if cai is not None and (frame.image is not None or "ai_cook_signature" in frame.mock_signals):
            ai_lbl, ai_conf = cai.classify_frame(frame, min_confidence=0.83)
            if ai_lbl in ("products_screen", "reward"):
                return True, None, f"🧠 AI màn sản phẩm ({ai_conf:.2f})"

        # Layer 5: Mock OCR OR throttled tiny bottom-strip RapidOCR
        has_mock_ocr = "ocr_text" in frame.mock_signals or "ocr_boxes" in frame.mock_signals
        if has_mock_ocr:
            if "ocr_boxes" in frame.mock_signals:
                box = self.vision.find_text_box(frame, REWARD_CONTINUE_OCR_KEYWORDS, roi=self.roi("center_modal", frame))
                if box.found:
                    return True, box, f"OCR {box.template_name}"
            if "ocr_text" in frame.mock_signals:
                norm = _norm_vi(self.vision.read_text(frame, roi=self.roi("center_modal", frame)))
                for kw in REWARD_CONTINUE_OCR_KEYWORDS:
                    if kw in norm:
                        return True, None, f"OCR '{kw}'"
        elif frame.image is not None and self.vision.has_ocr and (ts - self._last_reward_ocr_ts) >= 0.22:
            self._last_reward_ocr_ts = ts
            strip_roi = Rect(
                x=int(frame.width * 0.24),
                y=int(frame.height * 0.78),
                width=max(80, int(frame.width * 0.52)),
                height=max(36, frame.height - int(frame.height * 0.78)),
            )
            norm = _norm_vi(self.vision.read_text(frame, roi=strip_roi))
            if norm:
                for kw in REWARD_CONTINUE_OCR_KEYWORDS:
                    if kw in norm:
                        return True, None, f"OCR '{kw}'"
        return False, None, ""

    def _dismiss_products_screen_now(
        self,
        frame: Frame,
        ts: float,
        reason: str,
        target_count: int,
        confirm_match: MatchResult | None = None,
    ) -> None:
        """Click IMMEDIATELY on the exact tick the Cooked Products / Continue screen is detected (0ms wait!)."""
        cai = self._cooking_ai()
        if cai is not None:
            cai.observe_state("products_screen", frame)
            cai.observe_state("reward", frame)
        if confirm_match is not None and confirm_match.center:
            cx, cy = confirm_match.center
            pt = self._clamp_to_frame(frame.to_screen(cx, cy), frame)
        else:
            pt = self._safe_continue_point(frame)
        try:
            self.input_ctrl.click_at(pt[0], pt[1], fast=True)
        except TypeError:
            self.input_ctrl.click_at(pt[0], pt[1])
        self._dishes_cooked += 1
        self.metrics.actions_performed += 1
        self.metrics.cycles_completed += 1
        self.metrics.extra["dishes_cooked"] = self._dishes_cooked
        fade_sec = (ts - self._reward_fade_since) if self._reward_fade_since > 0.0 else None
        self._finish_dish_and_learn(ts, reward_fade_sec=fade_sec)
        total_txt = f"/{target_count}" if target_count > 0 else " (đến hết nguyên liệu)"
        self.metrics.last_detection = f"🎁 {reason}"
        self.metrics.last_action = f"⚡ Đóng ngay màn sản phẩm #{self._dishes_cooked}{total_txt} ({reason})!"
        self.log("info", self.metrics.last_action)
        self._reward_dismiss_retries = 0
        self._post_esc_settle_streak = 0
        self._transition("cooldown", ts)

    def _find_confirm_button_ocr(self, frame: Frame) -> MatchResult:
        if "ocr_boxes" not in frame.mock_signals and not self.vision.has_ocr:
            return MatchResult(found=False, confidence=0.0, template_name="ocr_confirm", source="unavailable")
        res = self.vision.find_text_box(frame, REWARD_CONTINUE_OCR_KEYWORDS, roi=self.roi("center_modal", frame))
        if res.found:
            return res
        return self.vision.find_text_box(frame, REWARD_CONTINUE_OCR_KEYWORDS, roi=self.roi("cooking_area", frame))

    def _has_template(self, frame: Frame, name: str) -> bool:
        if not name:
            return False
        if name in frame.mock_signals.get("templates", {}):
            return True
        return name in self.vision.list_templates()

    def _resolve_target_dish_template(self, frame: Frame) -> str:
        """Return user-selected dish image template (e.g. `dish_sup_nam.png`) or fallback `cook_first_recipe.png`."""
        chosen = str(self.cfg.get("target_dish_template", "")).strip()
        if chosen:
            return chosen
        if self._has_template(frame, "cook_first_recipe.png"):
            return "cook_first_recipe.png"
        return ""

    def _acquire_cursor_point(self, frame: Frame, ts: float, label: str = "nút Nấu") -> tuple[int, int] | None:
        """Ensure cursor click coordinate is strictly inside the game window (windowed 1280x720 safe)."""
        if self._cook_locked and self._is_inside_frame(self._cook_xy, frame):
            return self._cook_xy

        if self._cook_xy is not None and self._is_inside_frame(self._cook_xy, frame):
            self._cook_locked = True
            self.metrics.extra["cook_point"] = list(self._cook_xy)
            return self._cook_xy

        self._cook_xy = None
        if self.window_manager is None or not hasattr(self.window_manager, "get_cursor_pos"):
            fallback = (
                frame.origin_x + int(frame.width * 0.25),
                frame.origin_y + int(frame.height * 0.36),
            )
            self._cook_xy = fallback
            self._cook_locked = True
            return fallback

        cur = self.window_manager.get_cursor_pos()
        if self._is_inside_frame(cur, frame):
            assert cur is not None
            if (
                self._hover_candidate is not None
                and abs(cur[0] - self._hover_candidate[0]) <= 12
                and abs(cur[1] - self._hover_candidate[1]) <= 12
            ):
                if (ts - self._hover_since) >= 0.55:
                    self._cook_xy = cur
                    self._cook_locked = True
                    self.metrics.extra["cook_point"] = list(cur)
                    self.log("info", f"Đã khóa vị trí {label} trong cửa sổ game tại {cur}!")
                    return cur
            else:
                self._hover_candidate = cur
                self._hover_since = ts
            self.metrics.last_detection = f"Giữ yên chuột tại {cur} để khóa {label}..."
        else:
            self._hover_candidate = None
            self._hover_since = ts
            self.metrics.last_detection = (
                f"Di chuột vào {label} trong cửa sổ game {frame.width}x{frame.height}!"
            )

        if (ts - self._last_diag_ts) >= 2.2:
            self._last_diag_ts = ts
            self.log(
                "info",
                f"Cửa sổ {frame.width}x{frame.height}: hãy di chuột lên {label} trong game và giữ yên 0.6s để bot khóa tọa độ rồi nấu liên tục!",
            )
        return None

    def _click_cook_point(
        self,
        frame: Frame,
        pt: tuple[int, int],
        reason: str,
        park_cursor: bool,
        save_as_dish: bool = True,
    ) -> None:
        safe_pt = self._clamp_to_frame(pt, frame)
        if save_as_dish:
            self._cook_xy = safe_pt
            self._cook_locked = True
            self.metrics.extra["cook_point"] = list(safe_pt)
        self._pre_cook_frame = frame
        if hasattr(self.vision, "snapshot_cook_esc_baseline"):
            self._esc_baseline = self.vision.snapshot_cook_esc_baseline(frame)
        self._max_cook_motion = 0.0
        self._cook_click_retried = False
        try:
            self.input_ctrl.click_at(safe_pt[0], safe_pt[1], fast=True)
        except TypeError:
            self.input_ctrl.click_at(safe_pt[0], safe_pt[1])
        if park_cursor and not self.input_ctrl.dry_run:
            # Wait 70ms (4+ frames at 60 FPS) after mouse-up so Unity UI commits OnPointerClick
            # before cursor moves off the button!
            time.sleep(0.07)
            park_y = max(frame.origin_y + 20, safe_pt[1] - 65)
            self.input_ctrl._raw_move(safe_pt[0], park_y)
        self.metrics.actions_performed += 1
        self.metrics.last_action = f"Nấu món #{self._dishes_cooked + 1} ({reason}) tại {safe_pt}"
        self.log("info", self.metrics.last_action)

    def step(self, frame: Frame, now: float | None = None) -> str:
        ts = time.monotonic() if now is None else now
        cfg = self.cfg
        mode = str(cfg.get("mode", "petit_loop"))
        if self.state == "idle":
            open_with_f = bool(cfg.get("open_kitchen_with_f", True)) and mode == "petit_loop"
            self._transition("opening_kitchen" if open_with_f else "clicking_cook", ts)
        if self.state_entered_at == 0.0:
            self.state_entered_at = ts

        elapsed = ts - self.state_entered_at
        target_count = max(0, int(cfg.get("target_count", 0)))
        thresh = float(cfg.get("template_threshold", 0.65))
        miss_timeout = max(3.0, float(cfg.get("miss_timeout_sec", 8.0)))

        # Safety stop if mock OCR reports insufficient ingredients or full bag immediately
        # (On live frames, defer slow CPU RapidOCR until after fast <4ms template/pixel scans miss!)
        if "ocr_text" in frame.mock_signals:
            stop_kw = self._check_empty_or_full_ocr(frame, ts)
            if stop_kw:
                self.log("warning", f"Phát hiện thông báo '{stop_kw}' -> tự dừng nấu ăn an toàn ({self._dishes_cooked} món).")
                self.metrics.last_detection = f"dừng: {stop_kw}"
                self.state = "completed"
                self.metrics.state = self.state
                self.prev_frame = frame
                return "completed"

        # -------------------- 0. OPEN KITCHEN WITH [F] --------------------
        if self.state == "opening_kitchen":
            # Check if kitchen UI is ALREADY open (or just finished opening after pressing F!)
            explicit_dish = str(cfg.get("target_dish_template", "")).strip()
            dish_thresh = max(0.55, thresh - 0.05)
            can_scan_ready = (not self._kitchen_f_pressed) or (frame.image is not None and elapsed >= 0.20)
            if can_scan_ready:
                if explicit_dish and self._has_template(frame, explicit_dish):
                    if self._find_template_anywhere(frame, explicit_dish, "cooking_recipe_area", dish_thresh, ts=ts).found:
                        self.log("info", f"🍳 Giao diện bếp đã sẵn sàng (thấy ảnh món '{explicit_dish}') -> chọn món ngay.")
                        self._transition("clicking_cook", ts)
                        self.prev_frame = frame
                        return self.state

                if self._find_cook_button_any(frame, ts, thresh) is not None:
                    self.log("info", "🍳 Giao diện bếp đã sẵn sàng (thấy nút Nấu Ăn) -> bắt đầu tìm món & nấu ngay.")
                    self._transition("clicking_cook", ts)
                    self.prev_frame = frame
                    return self.state

            if not self._kitchen_f_pressed:
                interact_key = str(self.keybinds.get("interact", "f"))
                self.input_ctrl.press(interact_key, hold_ms=65)
                self._kitchen_f_pressed = True
                self.metrics.actions_performed += 1
                self.metrics.last_action = f"Nhấn [{interact_key.upper()}] vào bếp nấu ăn..."
                self.log("info", self.metrics.last_action)
                self.state_entered_at = ts
                self.prev_frame = frame
                return self.state

            open_wait = max(0.3, float(cfg.get("open_kitchen_wait_sec", 0.8)))
            if frame.image is not None:
                open_wait = max(open_wait, self._step_delay_sec(frame))
            if elapsed >= open_wait:
                self._transition("clicking_cook", ts)
            self.prev_frame = frame
            return self.state

        # -------------------- 1. SELECT DISH & CLICK "NẤU ĂN" --------------------
        if self.state == "clicking_cook":
            if target_count > 0 and self._dishes_cooked >= target_count:
                self.log("info", f"Hoàn tất nấu đủ {self._dishes_cooked}/{target_count} món ăn!")
                self.state = "completed"
                self.metrics.state = self.state
                self.prev_frame = frame
                return "completed"

            # --- 1A. PETIT PLANET VERIFIED LOOP ---
            if mode == "petit_loop":
                explicit_dish = str(cfg.get("target_dish_template", "")).strip()
                dish_thresh = max(0.55, thresh - 0.05)

                # Step 1: If user captured/selected a target dish photo, ALWAYS find & click that exact dish FIRST!
                if explicit_dish and not self._dish_selected:
                    if not self._has_template(frame, explicit_dish):
                        self.log("warning", f"⚠️ Không tìm thấy file ảnh món ăn '{explicit_dish}' trong thư mục templates/ -> dừng an toàn.")
                        self.state = "completed"
                        self.metrics.state = self.state
                        self.prev_frame = frame
                        return "completed"

                    dish_btn = self._find_template_anywhere(frame, explicit_dish, "cooking_recipe_area", dish_thresh, ts=ts)
                    if dish_btn.found and dish_btn.center:
                        cx, cy = dish_btn.center
                        self._dish_selected = True
                        self._dish_reselect_tried = False
                        self.metrics.last_detection = f"🍲 Tìm thấy {explicit_dish} ({dish_btn.confidence:.2f})"
                        self._click_cook_point(
                            frame,
                            frame.to_screen(cx, cy),
                            reason=f"chọn món theo ảnh {explicit_dish} ({dish_btn.confidence:.2f})",
                            park_cursor=False,
                        )
                        self._transition("post_select_cook", ts)
                        self.prev_frame = frame
                        return self.state

                    self.metrics.last_detection = (
                        f"🔍 Đang đối chiếu ảnh món '{explicit_dish}' ({elapsed:.1f}/{miss_timeout:.0f}s · khớp={dish_btn.confidence:.2f})"
                    )
                    if (ts - self._last_diag_ts) >= 2.0:
                        self._last_diag_ts = ts
                        self.log("info", f"🔍 Đang tìm món '{explicit_dish}' trong danh sách bếp (khớp={dish_btn.confidence:.2f})...")
                    if elapsed >= miss_timeout:
                        self.log(
                            "warning",
                            f"⚠️ Không tìm thấy ảnh món '{explicit_dish}' trong bếp sau {miss_timeout:.0f}s (khớp={dish_btn.confidence:.2f}) -> tự dừng để tránh nấu nhầm món.",
                        )
                        self.state = "completed"
                        self.metrics.state = self.state
                        self.prev_frame = frame
                        return "completed"
                    self.prev_frame = frame
                    return self.state

                # Step 2: Rare Ingredient Guard + Direct detection of active "Nấu Ăn" button!
                rare_hit = self._check_rare_ingredient_guard(frame)
                if rare_hit == "pending":
                    self.prev_frame = frame
                    return self.state
                if rare_hit:
                    self.log(
                        "warning",
                        f"🛡️ [Bảo vệ NL hiếm] Phát hiện {rare_hit} trong ô nấu -> tự dừng an toàn tránh đốt nguyên liệu hiếm ({self._dishes_cooked} món)!",
                    )
                    self.metrics.last_detection = f"🛡️ Chặn: {rare_hit}"
                    self.state = "completed"
                    self.metrics.state = self.state
                    self.prev_frame = frame
                    return "completed"

                cook_btn = self._find_cook_button_any(frame, ts, thresh)
                if cook_btn is not None and cook_btn.center is not None:
                    bx, by = frame.to_screen(cook_btn.center[0], cook_btn.center[1])
                    self._cook_btn_xy = self._clamp_to_frame((bx, by), frame)
                    self._dish_reselect_tried = False
                    desc = self._describe_cook_btn(cook_btn)
                    self.metrics.last_detection = f"Nút Nấu Ăn [{desc}]"
                    self._click_cook_point(
                        frame,
                        self._cook_btn_xy,
                        reason=f"nút Nấu Ăn ({desc})",
                        park_cursor=True,
                        save_as_dish=False,
                    )
                    self._dish_cycle_start_ts = ts
                    self._esc_detected_delay_sec = None
                    self._showcase_observed_this_dish = False
                    self._gemini_consulted_this_dish = False
                    self._transition("waiting_anim", ts)
                    self.prev_frame = frame
                    return self.state

                # Deferred live OCR check (only when fast scan missed -> zero latency impact on fast clicks!)
                stop_kw = self._check_empty_or_full_ocr(frame, ts)
                if stop_kw:
                    self.log("warning", f"Phát hiện thông báo '{stop_kw}' -> tự dừng nấu ăn an toàn ({self._dishes_cooked} món).")
                    self.metrics.last_detection = f"dừng: {stop_kw}"
                    self.state = "completed"
                    self.metrics.state = self.state
                    self.prev_frame = frame
                    return "completed"

                # If a captured dish was selected and golden "Nấu Ăn" isn't showing on Loop #2+, try re-selecting the dish once
                if (
                    explicit_dish
                    and self._dishes_cooked >= 1
                    and not self._dish_reselect_tried
                    and elapsed >= 0.45
                    and self._has_template(frame, explicit_dish)
                ):
                    self._dish_reselect_tried = True
                    dish_btn = self._find_template_anywhere(frame, explicit_dish, "cooking_recipe_area", dish_thresh, ts=ts)
                    if dish_btn.found and dish_btn.center:
                        cx, cy = dish_btn.center
                        self.log("info", f"🍲 Chọn lại món '{explicit_dish}' để kiểm tra nút Nấu Ăn...")
                        self._click_cook_point(
                            frame,
                            frame.to_screen(cx, cy),
                            reason=f"chọn lại {explicit_dish} ({dish_btn.confidence:.2f})",
                            park_cursor=False,
                        )
                        self._transition("post_select_cook", ts)
                        self.prev_frame = frame
                        return self.state

                # On Dish #2+, if we previously saw the golden pixel button and now it disappeared (grayed out),
                # wait up to 2.5s then stop cleanly (ingredients exhausted!)
                if self._dishes_cooked >= 1 and (self._found_pixel_btn_once or explicit_dish) and frame.image is not None:
                    self.metrics.last_detection = f"Đợi nút Nấu Ăn sáng vàng ({elapsed:.1f}/2.5s)..."
                    if elapsed >= 2.5:
                        self.log(
                            "warning",
                            f"🚫 Nút Nấu Ăn không còn sáng vàng (hết nguyên liệu) -> tự dừng an toàn sau {self._dishes_cooked} món!",
                        )
                        self.state = "completed"
                        self.metrics.state = self.state
                        self.prev_frame = frame
                        return "completed"
                    self.prev_frame = frame
                    return self.state

                if self._dishes_cooked >= 1 and self._cook_btn_xy is not None and self._is_inside_frame(self._cook_btn_xy, frame):
                    self.metrics.last_detection = f"Lặp nút Nấu Ăn tại {self._cook_btn_xy}"
                    self._click_cook_point(
                        frame,
                        self._cook_btn_xy,
                        reason=f"lặp nút Nấu Ăn tại {self._cook_btn_xy}",
                        park_cursor=True,
                        save_as_dish=False,
                    )
                    self._transition("waiting_anim", ts)
                    self.prev_frame = frame
                    return self.state

                pt = self._acquire_cursor_point(frame, ts, label="MÓN CẦN NẤU")
                if pt is not None:
                    self._click_cook_point(frame, pt, reason=f"chọn món tại {pt}", park_cursor=False)
                    self._transition("post_select_cook", ts)
                self.prev_frame = frame
                return self.state

            # --- 1B. PURE-PIXEL SMART / CURSOR MODES ---
            if mode in ("smart_auto", "template_auto"):
                btn = self._find_cook_button_any(frame, ts, thresh)
                if btn is not None and btn.found and btn.center:
                    cx, cy = btn.center
                    desc = self._describe_cook_btn(btn)
                    self.metrics.last_detection = f"nút Nấu Ăn [{desc}]"
                    self._click_cook_point(
                        frame,
                        frame.to_screen(cx, cy),
                        reason=desc,
                        park_cursor=True,
                    )
                    self._transition("waiting_anim", ts)
                    self.prev_frame = frame
                    return self.state

                if mode == "smart_auto" and elapsed >= 1.2:
                    pt = self._acquire_cursor_point(frame, ts, label="nút Nấu")
                    if pt is not None:
                        self._click_cook_point(frame, pt, reason=f"tại {pt}", park_cursor=False)
                        self._transition("waiting_anim", ts)
                    self.prev_frame = frame
                    return self.state

                det_txt = f"Quét pixel nút Nấu Ăn [win {frame.width}x{frame.height}]"
                self.metrics.last_detection = det_txt
                if (ts - self._last_diag_ts) >= 2.0:
                    self._last_diag_ts = ts
                    self.log("info", f"Đang quét pixel nút Nấu Ăn ({elapsed:.1f}/{miss_timeout:.0f}s)...")
                if elapsed >= miss_timeout:
                    self.log(
                        "warning",
                        f"Không thấy nút Nấu Ăn màu vàng sau {miss_timeout:.0f}s — có thể đã hết nguyên liệu hoặc chưa chọn món.",
                    )
                    self.state = "completed"
                    self.metrics.state = self.state
                    self.prev_frame = frame
                    return "completed"
            else:
                pt = self._acquire_cursor_point(frame, ts, label="nút Nấu")
                if pt is not None:
                    self._click_cook_point(frame, pt, reason=f"tại {pt}", park_cursor=False)
                    self._transition("waiting_anim", ts)

            self.prev_frame = frame
            return self.state

        # -------------------- 1C. POST-SELECT: CLICK "NẤU ĂN" BUTTON --------------------
        if self.state == "post_select_cook":
            step_wait = self._step_delay_sec(frame) if frame.image is not None else 0.35
            if elapsed < step_wait:
                self.metrics.last_detection = f"⏳ Chờ game tải nút Nấu Ăn ({elapsed:.1f}/{step_wait:.1f}s)..."
                self.prev_frame = frame
                return self.state

            # Rare Ingredient Guard before clicking "Nấu Ăn"
            rare_hit = self._check_rare_ingredient_guard(frame)
            if rare_hit == "pending":
                self.prev_frame = frame
                return self.state
            if rare_hit:
                self.log(
                    "warning",
                    f"🛡️ [Bảo vệ NL hiếm] Phát hiện {rare_hit} sau khi chọn món -> tự dừng an toàn tránh đốt nguyên liệu hiếm!",
                )
                self.metrics.last_detection = f"🛡️ Chặn: {rare_hit}"
                self.state = "completed"
                self.metrics.state = self.state
                self.prev_frame = frame
                return "completed"

            extra_btn = self._find_cook_button_any(frame, ts, thresh, force_ocr=False)
            if extra_btn is not None and extra_btn.center is not None:
                bx, by = frame.to_screen(extra_btn.center[0], extra_btn.center[1])
                dist = (
                    math.hypot(bx - self._cook_xy[0], by - self._cook_xy[1])
                    if self._cook_xy is not None
                    else 999.0
                )
                if dist > 35.0:
                    safe_btn = self._clamp_to_frame((bx, by), frame)
                    self._cook_btn_xy = safe_btn
                    self._pre_cook_frame = frame
                    if hasattr(self.vision, "snapshot_cook_esc_baseline"):
                        self._esc_baseline = self.vision.snapshot_cook_esc_baseline(frame)
                    self._max_cook_motion = 0.0
                    self._cook_click_retried = False
                    try:
                        self.input_ctrl.click_at(safe_btn[0], safe_btn[1], fast=True)
                    except TypeError:
                        self.input_ctrl.click_at(safe_btn[0], safe_btn[1])
                    if not self.input_ctrl.dry_run:
                        time.sleep(0.07)
                        park_y = max(frame.origin_y + 20, safe_btn[1] - 65)
                        self.input_ctrl._raw_move(safe_btn[0], park_y)
                    self.metrics.actions_performed += 1
                    self.metrics.last_action = (
                        f"🔥 Bấm nút Nấu Ăn ({self._describe_cook_btn(extra_btn)}) tại {safe_btn} "
                        f"[client {extra_btn.center[0]},{extra_btn.center[1]}]"
                    )
                    self.log("info", self.metrics.last_action)
                self._dish_cycle_start_ts = ts
                self._esc_detected_delay_sec = None
                self._showcase_observed_this_dish = False
                self._gemini_consulted_this_dish = False
                self._transition("waiting_anim", ts)
                self.prev_frame = frame
                return self.state

            # When a captured dish was selected on a real frame, wait up to step_wait + 2.5s for golden "Nấu Ăn" button;
            # if it stays gray (missing), ingredients are insufficient -> stop safely!
            explicit_dish = str(cfg.get("target_dish_template", "")).strip()
            if explicit_dish and frame.image is not None:
                max_btn_wait = step_wait + 2.5
                self.metrics.last_detection = f"Đợi nút Nấu Ăn sáng vàng cho '{explicit_dish}' ({elapsed:.1f}/{max_btn_wait:.1f}s)..."
                if elapsed >= max_btn_wait:
                    self.log(
                        "warning",
                        f"🚫 Món '{explicit_dish}' không đủ nguyên liệu (nút Nấu Ăn không sáng vàng) -> tự dừng an toàn sau {self._dishes_cooked} món!",
                    )
                    self.state = "completed"
                    self.metrics.state = self.state
                    self.prev_frame = frame
                    return "completed"
                self.prev_frame = frame
                return self.state

            self._transition("waiting_anim", ts)
            self.prev_frame = frame
            return self.state

        # -------------------- 2. WAIT COOKING & ACTIVELY SCAN FOR "ESC" --------------------
        if self.state == "waiting_anim":
            anim_sec = max(1.0, float(cfg.get("cook_anim_sec", 6.0)))
            use_esc_click = self._uses_esc_then_click()

            if self._pre_cook_frame is not None and frame.image is not None and self._pre_cook_frame.image is not None:
                diff = self.vision.motion_score(self._pre_cook_frame, frame)
                if diff > self._max_cook_motion:
                    self._max_cook_motion = diff
                # If 1.2s after clicking "Nấu Ăn" the kitchen hasn't started animating AND the active
                # button is STILL visible on screen, retry clicking it ONCE cleanly!
                if elapsed >= 0.85 and self._max_cook_motion < 1.2 and not self._cook_click_retried:
                    still_btn = self._find_cook_button_any(frame, ts, thresh)
                    if still_btn is not None and still_btn.center is not None:
                        self._cook_click_retried = True
                        rx, ry = frame.to_screen(still_btn.center[0], still_btn.center[1])
                        safe_retry = self._clamp_to_frame((rx, ry), frame)
                        self._cook_btn_xy = safe_retry
                        self._pre_cook_frame = frame
                        self._max_cook_motion = 0.0
                        try:
                            self.input_ctrl.click_at(safe_retry[0], safe_retry[1], fast=True)
                        except TypeError:
                            self.input_ctrl.click_at(safe_retry[0], safe_retry[1])
                        if not self.input_ctrl.dry_run:
                            time.sleep(0.07)
                            park_y = max(frame.origin_y + 20, safe_retry[1] - 65)
                            self.input_ctrl._raw_move(safe_retry[0], park_y)
                        self.metrics.actions_performed += 1
                        self.metrics.last_action = f"🔁 Bấm lại nút Nấu Ăn tại {safe_retry} (chưa thấy bếp bắt đầu nấu)"
                        self.log("info", self.metrics.last_action)
                        self.state_entered_at = ts
                        self.prev_frame = frame
                        return self.state

            early_done = False
            early_reward_direct = False
            early_reason = ""
            esc_hit_center: tuple[int, int] | None = None
            fast_skip = bool(cfg.get("fast_skip_showcase", True))
            cai = self._cooking_ai()
            if use_esc_click:
                has_mock_esc = (
                    "cook_esc_prompt.png" in frame.mock_signals.get("templates", {})
                    or "cook_skip_icon.png" in frame.mock_signals.get("templates", {})
                    or "pixel_cook_esc" in frame.mock_signals
                    or "ocr_text" in frame.mock_signals
                    or "ocr_boxes" in frame.mock_signals
                )
                if has_mock_esc or elapsed >= 0.04:
                    found_esc, esc_src, esc_hit_center = self._detect_esc_prompt(frame, ts, thresh)
                    if found_esc:
                        early_done = True
                        early_reason = esc_src
                        self._esc_detected_delay_sec = elapsed
                        if cai is not None:
                            cai.observe_state("cutscene", frame)
                # If the "Nhận vật phẩm / Ấn bất kỳ vào màn hình để tiếp tục" banner appears directly WITHOUT Esc
                # (ONLY when the kitchen "Nấu Ăn" button is GONE so it can NEVER false-fire on the kitchen!),
                # jump straight to confirming (click screen to continue) without pressing Esc unnecessarily!
                if not early_done and (elapsed >= 0.30 or "pixel_cook_reward" in frame.mock_signals):
                    kitchen_still_up = (
                        frame.image is not None and self._find_cook_button_any(frame, ts, thresh) is not None
                    )
                    if not kitchen_still_up:
                        found_rw, _, rw_src = self._detect_reward_banner(frame, ts, thresh)
                        if found_rw:
                            early_done = True
                            early_reward_direct = True
                            early_reason = rw_src
                            if cai is not None:
                                cai.observe_state("reward", frame)
                # AI Cutscene Trigger (SAFE): only fire fallback Esc once the kitchen button is GONE
                # AND real animation motion >= 1.2 (or learned cutscene match) is confirmed!
                if not early_done and fast_skip and (frame.image is not None or "ai_cook_signature" in frame.mock_signals):
                    min_wait = max(0.65, cai.learned_esc_delay_sec) if (frame.image is not None and cai is not None) else (cai.learned_esc_delay_sec if cai is not None else 0.75)
                    if elapsed >= min_wait:
                        btn_gone = self._find_cook_button_any(frame, ts, thresh) is None
                        if btn_gone:
                            ai_lbl, ai_conf = cai.classify_frame(frame) if cai is not None else ("unknown", 0.0)
                            if ai_lbl in ("cutscene", "showcase") and (frame.image is None or self._max_cook_motion >= 1.0):
                                early_done = True
                                early_reason = f"🧠 AI nhận diện {ai_lbl} ({ai_conf:.2f})"
                                self._esc_detected_delay_sec = elapsed
                            elif frame.image is not None and self._max_cook_motion >= 1.2 and elapsed >= 0.75:
                                early_done = True
                                early_reason = f"đã vào hoạt ảnh nấu ({elapsed:.2f}s)"
                                self._esc_detected_delay_sec = elapsed
                                if cai is not None:
                                    cai.observe_state("cutscene", frame)
            else:
                has_mock_confirm = "cook_confirm.png" in frame.mock_signals.get("templates", {})
                if has_mock_confirm or (elapsed >= 0.4 and (ts - self._last_confirm_scan_ts) >= 0.14):
                    self._last_confirm_scan_ts = ts
                    early_done, _, early_reason = self._detect_reward_banner(frame, ts, thresh)

            if early_done or elapsed >= anim_sec:
                if (
                    mode == "petit_loop"
                    and bool(cfg.get("stop_on_static_screen", True))
                    and self._pre_cook_frame is not None
                    and frame.image is not None
                    and self._pre_cook_frame.image is not None
                    and not early_done
                ):
                    if self._max_cook_motion < 1.2:
                        self._static_cook_streak += 1
                        if self._static_cook_streak >= 2:
                            self.log(
                                "warning",
                                f"Màn hình bếp không đổi sau 2 lượt bấm Nấu liên tiếp (motion={self._max_cook_motion:.2f}) -> nguyên liệu không đủ! Tự dừng an toàn ({self._dishes_cooked} món).",
                            )
                            self.state = "completed"
                            self.metrics.state = self.state
                            self.prev_frame = frame
                            return "completed"
                    else:
                        self._static_cook_streak = 0

                if early_reward_direct:
                    self.metrics.last_detection = f"Thấy {early_reason}"
                    self.log("info", f"🎁 Hiện bảng nhận món trực tiếp ({early_reason}) -> bấm vào màn hình tiếp tục!")
                    self._reward_dismiss_retries = 0
                    self._transition("confirming", ts)
                elif use_esc_click:
                    why_esc = early_reason or "hết chờ hoạt ảnh nấu"
                    self.metrics.last_detection = f"⚡ Thấy {why_esc} -> bấm Esc ngay!"
                    self._esc_sent = False
                    self._esc_press_count = 0
                    self._last_esc_press_ts = 0.0
                    self._esc_hit_center = esc_hit_center
                    self._last_showcase_click_ts = ts
                    self._showcase_clicks = 0
                    self._post_esc_settle_streak = 0
                    self._stage3_seen = False
                    # Press Esc IMMEDIATELY on this exact tick (0ms wasted waiting for next frame!)
                    self._press_esc_now(ts, why_esc, hit_center=esc_hit_center)
                    self._transition("pressing_esc", ts)
                else:
                    self._transition("confirming", ts)
            self.prev_frame = frame
            return self.state

        # -------------------- 3A. STAGE 1 ESC + STAGE 2 SHOWCASE (Đại Tiệc Kỳ Tích) -> STAGE 3 (Nhận Vật Phẩm) --------------------
        if self.state == "pressing_esc":
            fast_skip = bool(cfg.get("fast_skip_showcase", True))
            # Stage 2 (`Đại Tiệc Kỳ Tích!` / `Hoàn Hảo!` / `Thần Bếp`) ONLY skips via `Esc` (clicks do NOT skip it!).
            # Strictly locked OFF as soon as `_is_kitchen_menu_back` OR `_stage3_seen` (`Nhận Vật Phẩm`) fires!
            stage2_rapid_esc = bool(cfg.get("stage2_rapid_esc", True))
            cai = self._cooking_ai()
            if not self._esc_sent:
                self._esc_press_count = 0
                self._last_showcase_click_ts = ts
                self._showcase_clicks = 0
                self._reward_fade_since = 0.0
                self._stage3_seen = False
                self._press_esc_now(ts, "bỏ qua hoạt ảnh nấu", hit_center=self._esc_hit_center)
                self.state_entered_at = ts
                self.prev_frame = frame
                return self.state

            # 1. ZERO-WAIT KITCHEN RETURN (CHECKED FIRST!): as soon as the kitchen menu ("Nấu Ăn" / dish photo)
            # returns, finish this dish IMMEDIATELY and loop — NEVER press Esc or click over the kitchen!
            if fast_skip and (frame.image is not None or "pixel_cook_btn" in frame.mock_signals) and elapsed >= 0.08:
                if self._is_kitchen_menu_back(frame, ts, thresh):
                    self._dishes_cooked += 1
                    self.metrics.cycles_completed += 1
                    self.metrics.extra["dishes_cooked"] = self._dishes_cooked
                    self._finish_dish_and_learn(ts)
                    total_txt = f"/{target_count}" if target_count > 0 else ""
                    self.metrics.last_action = f"⚡ Đã skip xong thành phẩm (#{self._dishes_cooked}{total_txt}) -> quay lại nấu ngay!"
                    self.log("info", self.metrics.last_action)
                    if target_count > 0 and self._dishes_cooked >= target_count:
                        self.state = "completed"
                        self.metrics.state = self.state
                        self.prev_frame = frame
                        return "completed"
                    self._transition("clicking_cook", ts)
                    self.prev_frame = frame
                    return self.state

            # 2. If `[Esc] Bỏ qua` is STILL visible (1st Esc fired during fade-in), press Esc immediately again
            # (up to 4 total presses; on retry #3+ also click the detected `[Esc] Bỏ qua` coordinates directly!)
            if self._esc_press_count < 4 and (ts - self._last_esc_press_ts) >= 0.22:
                still_esc, esc_src, esc_pt = self._detect_esc_prompt(frame, ts, thresh)
                if still_esc:
                    self._press_esc_now(ts, f"bấm lại · {esc_src}", hit_center=esc_pt)
                    click_target = esc_pt or self._esc_hit_center
                    if self._esc_press_count >= 3 and click_target is not None:
                        sx, sy = self._clamp_to_frame(frame.to_screen(click_target[0], click_target[1]), frame)
                        try:
                            self.input_ctrl.click_at(sx, sy, fast=True)
                        except TypeError:
                            self.input_ctrl.click_at(sx, sy)
                        self.log("info", f"🖱️ Click dự phòng trực tiếp vào nút Esc Bỏ qua tại ({sx}, {sy})")
                    self.metrics.last_detection = f"⚡ Bấm lại Esc ({esc_src})"
                    self.prev_frame = frame
                    return self.state

            # 3. ZERO-DELAY STAGE 3 `Nhận Vật Phẩm` / COOKED PRODUCTS SCREEN DETECTION:
            # Locks `_stage3_seen = True` so NO further Stage 2 Esc can ever fire, then clicks IMMEDIATELY!
            esc_wait = max(0.18, float(cfg.get("esc_to_summary_sec", 0.30)))
            has_mock_products = "pixel_cook_products" in frame.mock_signals
            found_rw, rw_match, rw_src = self._detect_reward_banner(frame, ts, thresh)
            if found_rw:
                self._stage3_seen = True
                if cai is not None:
                    cai.observe_state("products_screen", frame)
                    cai.observe_state("reward", frame)
                # Instant zero-delay dismiss on live frames OR explicit `pixel_cook_products` frames!
                if (frame.image is not None or has_mock_products) and self._uses_esc_then_click():
                    self._dismiss_products_screen_now(frame, ts, rw_src, target_count, confirm_match=rw_match)
                    self.prev_frame = frame
                    return self.state
                self.metrics.last_detection = f"🎁 Thấy màn sản phẩm ({rw_src})"
                self._reward_dismiss_retries = 0
                self._transition("confirming", ts)
                self.prev_frame = frame
                return self.state

            # 3B. Stage 3 Reward Title Fade-In Guard (<0.15ms):
            # When top-center `★ Nhận Vật Phẩm ★` begins fading in, IMMEDIATELY lock `_stage3_seen = True`
            # (pausing Stage 2 Esc so a stray Esc NEVER closes the kitchen!), then dismiss cleanly!
            if fast_skip and hasattr(self.vision, "detect_cook_reward_title_pixel"):
                title_hit = self.vision.detect_cook_reward_title_pixel(frame)
                if title_hit.found:
                    self._stage3_seen = True
                    if self._reward_fade_since <= 0.0:
                        self._reward_fade_since = ts
                    fade_hold = min(0.14, cai.learned_reward_fade_sec if cai is not None else 0.12)
                    if (ts - self._reward_fade_since) >= fade_hold:
                        if frame.image is not None and self._uses_esc_then_click():
                            self._dismiss_products_screen_now(
                                frame,
                                ts,
                                f"tiêu đề nhận món ({ts - self._reward_fade_since:.2f}s)",
                                target_count,
                            )
                            self.prev_frame = frame
                            return self.state
                        self.metrics.last_detection = f"🎁 Bảng nhận đồ hiện xong ({ts - self._reward_fade_since:.2f}s)"
                        self._reward_dismiss_retries = 0
                        self._transition("confirming", ts)
                        self.prev_frame = frame
                        return self.state
                    self.metrics.last_detection = "⏳ Đang đợi bảng sản phẩm hiện rõ..."
                    self.prev_frame = frame
                    return self.state
                self._reward_fade_since = 0.0

            # 4. Stage 2 Showcase Accelerator (`Đại Tiệc Kỳ Tích!` / `Hoàn Hảo!` / `Thần Bếp`):
            # In Petit Planet, Stage 2 skips cleanly on rapid `Esc` (strictly locked OFF if kitchen returned
            # OR `_stage3_seen` is True!). Once `_stage3_seen` is True, only safe screen clicks are ever used.
            pulse_gap = cai.learned_stage2_pulse_sec if cai is not None else 0.085
            if (
                fast_skip
                and (frame.image is not None or frame.mock_signals.get("showcase_screen"))
                and elapsed >= 0.14
                and (ts - self._last_showcase_click_ts) >= (max(0.08, pulse_gap) if (stage2_rapid_esc and not self._stage3_seen) else 0.13)
                and self._showcase_clicks < 14
            ):
                if cai is not None and not self._showcase_observed_this_dish:
                    cai.observe_state("showcase", frame)
                    self._showcase_observed_this_dish = True
                if stage2_rapid_esc and not self._stage3_seen:
                    try:
                        self.input_ctrl.press("escape", hold_ms=30, fast=True)
                    except TypeError:
                        self.input_ctrl.press("escape", hold_ms=30)
                    self._last_showcase_click_ts = ts
                    self._showcase_clicks += 1
                    self.metrics.actions_performed += 1
                    self.metrics.last_detection = f"⚡ Skip Stage 2 (Đại Tiệc/Thành phẩm · Esc #{self._showcase_clicks})"
                else:
                    safe_pt = self._safe_continue_point(frame)
                    try:
                        self.input_ctrl.click_at(safe_pt[0], safe_pt[1], fast=True)
                    except TypeError:
                        self.input_ctrl.click_at(safe_pt[0], safe_pt[1])
                    self._last_showcase_click_ts = ts
                    self._showcase_clicks += 1
                    self.metrics.actions_performed += 1
                    self.metrics.last_detection = f"⚡ Click nhanh qua màn sản phẩm (#{self._showcase_clicks})..."
                self.prev_frame = frame
                return self.state

            # 5. Optional Gemini Vision rescue ONLY if an unknown live screen stalls > 3.6s
            if (
                cai is not None
                and frame.image is not None
                and elapsed >= 3.6
                and not self._gemini_consulted_this_dish
            ):
                uno_cfg = self.config_manager.data.get("tasks", {}).get("uno_auto", {})
                music_cfg = self.config_manager.data.get("tasks", {}).get("music_player", {})
                gkey = str(cfg.get("gemini_api_key") or uno_cfg.get("gemini_api_key") or music_cfg.get("gemini_api_key") or "").strip()
                if gkey:
                    self._gemini_consulted_this_dish = True
                    g_state, g_act = cai.classify_stuck_screen_with_gemini(frame, gkey)
                    if g_state != "unknown":
                        self.log("info", f"🧠 Gemini Vision đã học màn hình '{g_state}' (hành động: {g_act}) -> lưu bộ nhớ cục bộ!")
                        if hasattr(self.adaptive_ai, "save"):
                            self.adaptive_ai.save(force=True)
                        if g_state == "out_of_ingredients":
                            self.state = "completed"
                            self.metrics.state = self.state
                            self.prev_frame = frame
                            return "completed"
                        if g_state == "reward":
                            self._reward_dismiss_retries = 0
                            self._transition("confirming", ts)
                            self.prev_frame = frame
                            return self.state

            max_reward_wait = 2.6 if (fast_skip and frame.image is not None) else max(esc_wait, 1.4 if self.vision.has_ocr else esc_wait)
            if elapsed >= max_reward_wait:
                self._reward_dismiss_retries = 0
                self._transition("confirming", ts)
            self.prev_frame = frame
            return self.state

        # -------------------- 3B. CLICK SCREEN TO DISMISS REWARD MODAL -> BACK TO KITCHEN --------------------
        if self.state == "confirming":
            confirm_action = str(cfg.get("confirm_action", "esc_then_click"))
            use_esc_click = self._uses_esc_then_click()
            found_rw, confirm_match, rw_src = self._detect_reward_banner(frame, ts, thresh)

            if found_rw and confirm_match is not None and confirm_match.center:
                cx, cy = confirm_match.center
                pt = self._clamp_to_frame(frame.to_screen(cx, cy), frame)
                try:
                    self.input_ctrl.click_at(pt[0], pt[1], fast=True)
                except TypeError:
                    self.input_ctrl.click_at(pt[0], pt[1])
                self.metrics.last_detection = f"{rw_src}"
            elif use_esc_click:
                dismiss_pt = self._safe_continue_point(frame)
                try:
                    self.input_ctrl.click_at(dismiss_pt[0], dismiss_pt[1], fast=True)
                except TypeError:
                    self.input_ctrl.click_at(dismiss_pt[0], dismiss_pt[1])
                self.metrics.last_detection = f"Click màn hình tiếp tục tại {dismiss_pt}"
            elif confirm_action == "space":
                self.input_ctrl.press("space", hold_ms=75)
            elif confirm_action == "f":
                self.input_ctrl.press("f", hold_ms=75)
            elif confirm_action == "escape":
                self.input_ctrl.press("escape", hold_ms=75)
            else:
                ocr_ok = self._find_confirm_button_ocr(frame)
                if ocr_ok.found and ocr_ok.center:
                    cx, cy = ocr_ok.center
                    pt = self._clamp_to_frame(frame.to_screen(cx, cy), frame)
                    self.input_ctrl.click_at(pt[0], pt[1])
                    self.metrics.last_detection = f"{ocr_ok.template_name}: {ocr_ok.confidence:.2f}"
                elif self._cook_xy is not None and self._is_inside_frame(self._cook_xy, frame):
                    pt = self._clamp_to_frame(self._cook_xy, frame)
                    self.input_ctrl.click_at(pt[0], pt[1])
                else:
                    self.input_ctrl.press("space", hold_ms=75)

            self._dishes_cooked += 1
            self.metrics.actions_performed += 1
            self.metrics.cycles_completed += 1
            self.metrics.extra["dishes_cooked"] = self._dishes_cooked
            fade_sec = (ts - self._reward_fade_since) if self._reward_fade_since > 0.0 else None
            self._finish_dish_and_learn(ts, reward_fade_sec=fade_sec)
            total_txt = f"/{target_count}" if target_count > 0 else " (đến hết nguyên liệu)"
            self.metrics.last_action = f"Đã nhận món #{self._dishes_cooked}{total_txt} -> quay lại bấm Nấu Ăn tiếp!"
            self.log("info", self.metrics.last_action)
            self._transition("cooldown", ts)
            self.prev_frame = frame
            return self.state

        # -------------------- 4. ZERO-WAIT COOLDOWN BEFORE LOOPING BACK TO "NẤU ĂN" --------------------
        if self.state == "cooldown":
            fast_skip = bool(cfg.get("fast_skip_showcase", True))
            wait_sec = max(0.12, float(cfg.get("confirm_wait_sec", 0.25))) if frame.image is None else (0.12 if fast_skip else max(0.18, self._step_delay_sec(frame)))
            # Fast-path on live frames: as soon as the kitchen "Nấu Ăn" button is visible again
            # (>= 0.04s via <0.4ms exact template check!), IMMEDIATELY cook next dish!
            early_kitchen_ready = False
            if (frame.image is not None or "pixel_cook_btn" in frame.mock_signals) and elapsed >= 0.04:
                if self._is_kitchen_menu_back(frame, ts, thresh):
                    early_kitchen_ready = True

            if early_kitchen_ready or elapsed >= wait_sec:
                # If the cooked-products / reward screen is STILL up (e.g. first click landed during fade-in),
                # re-click rapidly every 90ms (up to 8 tries) until the kitchen returns!
                max_dismiss = 8 if fast_skip else 2
                if not early_kitchen_ready and self._uses_esc_then_click() and self._reward_dismiss_retries < max_dismiss:
                    still_up, rw_match, rw_src = self._detect_reward_banner(frame, ts, thresh)
                    kitchen_still_gone = (
                        fast_skip
                        and frame.image is not None
                        and not self._is_kitchen_menu_back(frame, ts, thresh)
                    )
                    if still_up or kitchen_still_gone:
                        self._reward_dismiss_retries += 1
                        if still_up and rw_match is not None and rw_match.center:
                            dismiss_pt = self._clamp_to_frame(frame.to_screen(rw_match.center[0], rw_match.center[1]), frame)
                        else:
                            dismiss_pt = self._safe_continue_point(frame)
                        try:
                            self.input_ctrl.click_at(dismiss_pt[0], dismiss_pt[1], fast=True)
                        except TypeError:
                            self.input_ctrl.click_at(dismiss_pt[0], dismiss_pt[1])
                        why = rw_src if still_up else "màn hình sản phẩm chưa đóng"
                        self.log("info", f"⚡ Click bỏ qua ngay ({why}, lần {self._reward_dismiss_retries}/{max_dismiss}) -> về bếp!")
                        self.state_entered_at = ts
                        self.prev_frame = frame
                        return self.state

                if target_count > 0 and self._dishes_cooked >= target_count:
                    self.log("info", f"Hoàn tất nấu đủ {self._dishes_cooked}/{target_count} món ăn!")
                    self.state = "completed"
                    self.metrics.state = self.state
                    self.prev_frame = frame
                    return "completed"
                self._transition("clicking_cook", ts)
            self.prev_frame = frame
            return self.state

        self.prev_frame = frame
        return self.state
