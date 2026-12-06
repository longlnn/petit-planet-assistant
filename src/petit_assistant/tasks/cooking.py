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

    def __init__(self, *args: Any, window_manager: Any = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.window_manager = window_manager
        self.state = "idle"
        self.state_entered_at: float = 0.0
        self._cook_xy: tuple[int, int] | None = None
        self._cook_btn_xy: tuple[int, int] | None = None
        self._cook_locked: bool = False
        self._hover_candidate: tuple[int, int] | None = None
        self._hover_since: float = 0.0
        self._dishes_cooked: int = 0
        self._kitchen_f_pressed: bool = False
        self._esc_sent: bool = False
        self._reward_dismiss_retries: int = 0
        self._pre_cook_frame: Frame | None = None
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
        self._esc_sent = False
        self._reward_dismiss_retries = 0
        self._pre_cook_frame = None
        self._max_cook_motion = 0.0
        self._static_cook_streak = 0
        self._last_ocr_ts = 0.0
        self._last_btn_ocr_ts = 0.0
        self._last_esc_scan_ts = 0.0
        self._last_reward_scan_ts = 0.0
        self._last_confirm_scan_ts = 0.0
        self._last_diag_ts = 0.0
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
        }

    def _transition(self, new_state: str, now: float) -> None:
        self.state = new_state
        self.state_entered_at = now
        self.metrics.state = new_state

    def _uses_esc_then_click(self) -> bool:
        mode = str(self.cfg.get("mode", "petit_loop"))
        confirm_action = str(self.cfg.get("confirm_action", "esc_then_click"))
        return mode == "petit_loop" or confirm_action == "esc_then_click"

    @staticmethod
    def _is_inside_frame(pt: tuple[int, int] | None, frame: Frame, margin: int = 4) -> bool:
        if pt is None:
            return False
        x, y = int(pt[0]), int(pt[1])
        return (
            (frame.origin_x + margin) <= x <= (frame.origin_x + frame.width - margin)
            and (frame.origin_y + margin) <= y <= (frame.origin_y + frame.height - margin)
        )

    @staticmethod
    def _clamp_to_frame(pt: tuple[int, int], frame: Frame, margin: int = 6) -> tuple[int, int]:
        x = max(frame.origin_x + margin, min(frame.origin_x + frame.width - margin, int(pt[0])))
        y = max(frame.origin_y + margin, min(frame.origin_y + frame.height - margin, int(pt[1])))
        return (x, y)

    def _check_empty_or_full_ocr(self, frame: Frame, ts: float) -> str | None:
        if not bool(self.cfg.get("stop_on_ocr_empty", True)):
            return None
        has_mock = "ocr_text" in frame.mock_signals
        if not has_mock and (not self.vision.has_ocr or (ts - self._last_ocr_ts) < 0.9):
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

    def _find_template_anywhere(self, frame: Frame, tmpl_name: str, primary_roi_name: str, thresh: float) -> MatchResult:
        """Resolution-agnostic multi-scale search: primary ROI first, then full game window."""
        matcher = getattr(self.vision, "match_template_scaled", self.vision.match_template)
        res = matcher(frame, tmpl_name, roi=self.roi(primary_roi_name, frame), threshold=thresh)
        if res.found or res.source == "missing_template":
            return res
        full_res = matcher(frame, tmpl_name, roi=None, threshold=thresh)
        return full_res if full_res.confidence >= res.confidence else res

    def _find_cook_button_ocr(self, frame: Frame, ts: float, force: bool = False) -> MatchResult:
        has_mock = "ocr_boxes" in frame.mock_signals
        if not has_mock and (not self.vision.has_ocr or (not force and (ts - self._last_btn_ocr_ts) < 0.45)):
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

    def _find_cook_button_any(self, frame: Frame, ts: float, thresh: float, force_ocr: bool = False) -> MatchResult | None:
        """Find the 'Nấu Ăn' / 'Cook' button via multi-scale template OR diacritic-tolerant OCR."""
        if self._has_template(frame, "cook_button.png"):
            cand = self._find_template_anywhere(frame, "cook_button.png", "cooking_area", thresh)
            if cand.found and cand.center:
                return cand
        if self.vision.has_ocr or "ocr_boxes" in frame.mock_signals:
            cand = self._find_cook_button_ocr(frame, ts, force=force_ocr)
            if cand.found and cand.center:
                return cand
        return None

    def _detect_esc_prompt(self, frame: Frame, ts: float, thresh: float) -> tuple[bool, str]:
        """Actively scan for the post-cook 'Esc' prompt via `cook_esc_prompt.png` OR RapidOCR 'Esc'."""
        has_mock_esc = "cook_esc_prompt.png" in frame.mock_signals.get("templates", {})
        if has_mock_esc or self._has_template(frame, "cook_esc_prompt.png"):
            esc_match = self._find_template_anywhere(frame, "cook_esc_prompt.png", "cooking_esc_area", thresh)
            if esc_match.found:
                return True, f"cook_esc_prompt ({esc_match.confidence:.2f})"

        has_mock_ocr = "ocr_text" in frame.mock_signals or "ocr_boxes" in frame.mock_signals
        if has_mock_ocr or (self.vision.has_ocr and (ts - self._last_esc_scan_ts) >= 0.35):
            self._last_esc_scan_ts = ts
            # Check bottom esc bar + center modal (and full screen fallback if needed)
            if "ocr_boxes" in frame.mock_signals:
                box = self.vision.find_text_box(frame, ("esc",), roi=None)
                if box.found:
                    return True, f"OCR {box.template_name}"
            for roi in (
                self.roi("cooking_esc_area", frame),
                self.roi("center_modal", frame),
                None,
            ):
                txt = _norm_vi(self.vision.read_text(frame, roi=roi))
                if txt and re.search(r"(?<![a-z0-9])esc(?![a-z0-9])", txt):
                    return True, "OCR chữ 'Esc'"
                if has_mock_ocr:
                    break
        return False, ""

    def _detect_reward_banner(self, frame: Frame, ts: float, thresh: float) -> tuple[bool, MatchResult | None, str]:
        """Actively scan for the 'Nhận vật phẩm / Ấn bất kỳ vào màn hình để tiếp tục' screen."""
        has_mock_confirm = "cook_confirm.png" in frame.mock_signals.get("templates", {})
        if has_mock_confirm or self._has_template(frame, "cook_confirm.png"):
            cm = self._find_template_anywhere(frame, "cook_confirm.png", "center_modal", thresh)
            if cm.found:
                return True, cm, f"cook_confirm ({cm.confidence:.2f})"

        has_mock_ocr = "ocr_text" in frame.mock_signals or "ocr_boxes" in frame.mock_signals
        if has_mock_ocr or (self.vision.has_ocr and (ts - self._last_reward_scan_ts) >= 0.30):
            self._last_reward_scan_ts = ts
            bottom_band = Rect(
                x=int(frame.width * 0.08),
                y=int(frame.height * 0.52),
                width=int(frame.width * 0.84),
                height=int(frame.height * 0.45),
            )
            if "ocr_boxes" in frame.mock_signals or self.vision.has_ocr:
                for roi in (self.roi("center_modal", frame), bottom_band):
                    box = self.vision.find_text_box(frame, REWARD_CONTINUE_OCR_KEYWORDS, roi=roi)
                    if box.found:
                        return True, box, f"OCR {box.template_name}"
                    if "ocr_boxes" in frame.mock_signals:
                        break
            if "ocr_text" in frame.mock_signals:
                norm = _norm_vi(self.vision.read_text(frame, roi=self.roi("center_modal", frame)))
                for kw in REWARD_CONTINUE_OCR_KEYWORDS:
                    if kw in norm:
                        return True, None, f"OCR '{kw}'"
        return False, None, ""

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
        self._max_cook_motion = 0.0
        self.input_ctrl.click_at(safe_pt[0], safe_pt[1])
        if park_cursor and not self.input_ctrl.dry_run:
            park_y = max(frame.origin_y + 20, safe_pt[1] - 65)
            self.input_ctrl._raw_move(safe_pt[0], park_y)
        self.metrics.actions_performed += 1
        self.metrics.last_action = f"Nấu món #{self._dishes_cooked + 1} ({reason})"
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

        # Safety stop if OCR reports insufficient ingredients or full bag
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
            # If kitchen is already open (selected dish OR Cook button visible), skip pressing F!
            dish_tmpl = self._resolve_target_dish_template(frame)
            if dish_tmpl and self._has_template(frame, dish_tmpl):
                if self._find_template_anywhere(frame, dish_tmpl, "cooking_recipe_area", thresh).found:
                    self.log("info", f"Giao diện bếp đã mở sẵn (thấy {dish_tmpl}) -> chọn món ngay.")
                    self._transition("clicking_cook", ts)
                    self.prev_frame = frame
                    return self.state

            if not self._kitchen_f_pressed:
                interact_key = str(self.keybinds.get("interact", "f"))
                self.input_ctrl.press(interact_key, hold_ms=80)
                self._kitchen_f_pressed = True
                self.metrics.actions_performed += 1
                self.metrics.last_action = f"Nhấn [{interact_key.upper()}] mở bếp nấu ăn..."
                self.log("info", self.metrics.last_action)
                self.state_entered_at = ts
                self.prev_frame = frame
                return self.state

            open_wait = max(0.3, float(cfg.get("open_kitchen_wait_sec", 1.2)))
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
                # On Dish #2+, dish is usually ALREADY selected after closing the reward modal ->
                # click the "Nấu Ăn" button directly (via template, OCR, or remembered _cook_btn_xy)!
                if self._dishes_cooked >= 1:
                    cook_btn = self._find_cook_button_any(frame, ts, thresh)
                    if cook_btn is not None and cook_btn.center is not None:
                        bx = frame.origin_x + cook_btn.center[0]
                        by = frame.origin_y + cook_btn.center[1]
                        self._cook_btn_xy = self._clamp_to_frame((bx, by), frame)
                        self.metrics.last_detection = f"Nút Nấu Ăn ({cook_btn.template_name})"
                        self._click_cook_point(
                            frame,
                            self._cook_btn_xy,
                            reason=f"lặp nút Nấu Ăn ({cook_btn.template_name})",
                            park_cursor=True,
                            save_as_dish=False,
                        )
                        self._transition("waiting_anim", ts)
                        self.prev_frame = frame
                        return self.state
                    if self._cook_btn_xy is not None and self._is_inside_frame(self._cook_btn_xy, frame):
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

                dish_tmpl = self._resolve_target_dish_template(frame)
                explicit_dish = str(cfg.get("target_dish_template", "")).strip()
                has_dish_tmpl = bool(dish_tmpl) and self._has_template(frame, dish_tmpl)
                has_cook_tmpl = self._has_template(frame, "cook_button.png")

                if explicit_dish or has_dish_tmpl:
                    target_name = explicit_dish or dish_tmpl
                    dish_btn = self._find_template_anywhere(frame, target_name, "cooking_recipe_area", thresh)
                    if dish_btn.found and dish_btn.center:
                        cx, cy = dish_btn.center
                        self.metrics.last_detection = f"{target_name}: {dish_btn.confidence:.2f}"
                        self._click_cook_point(
                            frame,
                            (frame.origin_x + cx, frame.origin_y + cy),
                            reason=f"chọn {target_name} ({dish_btn.confidence:.2f})",
                            park_cursor=True,
                        )
                        self._transition("post_select_cook", ts)
                        self.prev_frame = frame
                        return self.state
                    det_txt = (
                        f"{target_name}: {dish_btn.confidence:.2f}/{thresh:.2f} [win {frame.width}x{frame.height}]"
                        if dish_btn.source != "missing_template"
                        else f"Thiếu ảnh món {target_name} trong templates/"
                    )
                    self.metrics.last_detection = det_txt
                    if (ts - self._last_diag_ts) >= 2.0:
                        self._last_diag_ts = ts
                        self.log("info", f"Đang tìm món đã chọn ({det_txt}, chờ {elapsed:.1f}/{miss_timeout:.0f}s)...")
                    if elapsed >= miss_timeout:
                        self.log(
                            "warning",
                            f"Không thấy món '{target_name}' sau {miss_timeout:.0f}s ({det_txt}) — có thể đã hết nguyên liệu món này hoặc đóng bếp.",
                        )
                        self.state = "completed"
                        self.metrics.state = self.state
                        self.prev_frame = frame
                        return "completed"
                    self.prev_frame = frame
                    return self.state

                if has_cook_tmpl and not self._cook_locked:
                    btn = self._find_template_anywhere(frame, "cook_button.png", "cooking_area", thresh)
                    if btn.found and btn.center:
                        cx, cy = btn.center
                        pt = (frame.origin_x + cx, frame.origin_y + cy)
                        self._cook_btn_xy = self._clamp_to_frame(pt, frame)
                        self.metrics.last_detection = f"cook_button: {btn.confidence:.2f}"
                        self._click_cook_point(frame, pt, reason=f"nút Nấu {btn.confidence:.2f}", park_cursor=True)
                        self._transition("waiting_anim", ts)
                        self.prev_frame = frame
                        return self.state

                pt = self._acquire_cursor_point(frame, ts, label="MÓN ĐẦU TIÊN")
                if pt is not None:
                    self._click_cook_point(frame, pt, reason=f"món đầu tại {pt}", park_cursor=False)
                    self._transition("post_select_cook", ts)
                self.prev_frame = frame
                return self.state

            # --- 1B. LEGACY MODES (smart_auto / template_auto / cursor_click) ---
            has_tmpl = self._has_template(frame, "cook_button.png")
            if mode == "template_auto" or (
                mode == "smart_auto" and (has_tmpl or self.vision.has_ocr or "ocr_boxes" in frame.mock_signals)
            ):
                btn = (
                    self._find_template_anywhere(frame, "cook_button.png", "cooking_area", thresh)
                    if has_tmpl or mode == "template_auto"
                    else MatchResult(found=False, confidence=0.0, template_name="cook_button.png", source="missing_template")
                )
                if btn.found and btn.center:
                    cx, cy = btn.center
                    self.metrics.last_detection = f"cook_button: {btn.confidence:.2f} ({btn.source})"
                    self._click_cook_point(
                        frame,
                        (frame.origin_x + cx, frame.origin_y + cy),
                        reason=f"khớp {btn.confidence:.2f}",
                        park_cursor=True,
                    )
                    self._transition("waiting_anim", ts)
                    self.prev_frame = frame
                    return self.state

                if mode == "smart_auto":
                    ocr_btn = self._find_cook_button_ocr(frame, ts)
                    if ocr_btn.found and ocr_btn.center:
                        cx, cy = ocr_btn.center
                        self.metrics.last_detection = f"{ocr_btn.template_name}: {ocr_btn.confidence:.2f}"
                        self._click_cook_point(
                            frame,
                            (frame.origin_x + cx, frame.origin_y + cy),
                            reason=f"OCR {ocr_btn.template_name}",
                            park_cursor=True,
                        )
                        self._transition("waiting_anim", ts)
                        self.prev_frame = frame
                        return self.state

                    if not has_tmpl and (not self.vision.has_ocr or elapsed >= 1.2):
                        pt = self._acquire_cursor_point(frame, ts, label="nút Nấu")
                        if pt is not None:
                            self._click_cook_point(frame, pt, reason=f"tại {pt}", park_cursor=False)
                            self._transition("waiting_anim", ts)
                        self.prev_frame = frame
                        return self.state

                det_txt = (
                    f"cook_button: {btn.confidence:.2f}/{thresh:.2f} [win {frame.width}x{frame.height}]"
                    if btn.source != "missing_template"
                    else f"Chưa cắt cook_button.png [win {frame.width}x{frame.height}]"
                )
                self.metrics.last_detection = det_txt
                if (ts - self._last_diag_ts) >= 2.0:
                    self._last_diag_ts = ts
                    self.log("info", f"Đang tìm nút Nấu ({det_txt}, đã chờ {elapsed:.1f}/{miss_timeout:.0f}s)...")
                if elapsed >= miss_timeout:
                    self.log(
                        "warning",
                        f"Không thấy nút Nấu sau {miss_timeout:.0f}s ({det_txt}) — nếu vừa đổi sang cửa sổ 1280x720, hãy chọn chế độ Chuẩn Petit Planet hoặc cắt lại cook_button.png.",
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
            if elapsed < 0.35:
                self.prev_frame = frame
                return self.state

            extra_btn = self._find_cook_button_any(frame, ts, thresh, force_ocr=True)
            if extra_btn is not None and extra_btn.center is not None:
                bx = frame.origin_x + extra_btn.center[0]
                by = frame.origin_y + extra_btn.center[1]
                dist = (
                    math.hypot(bx - self._cook_xy[0], by - self._cook_xy[1])
                    if self._cook_xy is not None
                    else 999.0
                )
                if dist > 35.0:
                    safe_btn = self._clamp_to_frame((bx, by), frame)
                    self._cook_btn_xy = safe_btn
                    self._pre_cook_frame = frame
                    self._max_cook_motion = 0.0
                    self.input_ctrl.click_at(safe_btn[0], safe_btn[1])
                    if not self.input_ctrl.dry_run:
                        park_y = max(frame.origin_y + 20, safe_btn[1] - 65)
                        self.input_ctrl._raw_move(safe_btn[0], park_y)
                    self.metrics.actions_performed += 1
                    self.metrics.last_action = f"Bấm nút Nấu Ăn ({extra_btn.template_name})"
                    self.log("info", self.metrics.last_action)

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

            early_done = False
            early_reason = ""
            if use_esc_click:
                has_mock_esc = (
                    "cook_esc_prompt.png" in frame.mock_signals.get("templates", {})
                    or "ocr_text" in frame.mock_signals
                    or "ocr_boxes" in frame.mock_signals
                )
                if has_mock_esc or elapsed >= 0.8:
                    found_esc, esc_src = self._detect_esc_prompt(frame, ts, thresh)
                    if found_esc:
                        early_done = True
                        early_reason = esc_src
            else:
                has_mock_confirm = "cook_confirm.png" in frame.mock_signals.get("templates", {})
                if has_mock_confirm or (elapsed >= 0.5 and (ts - self._last_confirm_scan_ts) >= 0.25):
                    self._last_confirm_scan_ts = ts
                    confirm_match = self._find_template_anywhere(frame, "cook_confirm.png", "center_modal", thresh)
                    early_done = confirm_match.found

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

                if use_esc_click:
                    if early_reason:
                        self.metrics.last_detection = f"Thấy {early_reason}"
                        self.log("info", f"Phát hiện bảng thông báo Esc ({early_reason}) -> nhấn Esc để thoát!")
                    self._esc_sent = False
                    self._transition("pressing_esc", ts)
                else:
                    self._transition("confirming", ts)
            self.prev_frame = frame
            return self.state

        # -------------------- 3A. PRESS [ESC] & SCAN FOR REWARD / CONTINUE MODAL --------------------
        if self.state == "pressing_esc":
            if not self._esc_sent:
                self.input_ctrl.press("escape", hold_ms=85)
                self._esc_sent = True
                self.metrics.actions_performed += 1
                self.metrics.last_action = f"Đã nhấn Esc (món #{self._dishes_cooked + 1}) -> đang quét bảng Nhận vật phẩm..."
                self.log("info", self.metrics.last_action)
                self.state_entered_at = ts
                self.prev_frame = frame
                return self.state

            esc_wait = max(0.3, float(cfg.get("esc_to_summary_sec", 1.2)))
            max_reward_wait = max(esc_wait, 3.5) if self.vision.has_ocr else esc_wait
            has_mock_reward = (
                "cook_confirm.png" in frame.mock_signals.get("templates", {})
                or "ocr_text" in frame.mock_signals
                or "ocr_boxes" in frame.mock_signals
            )
            summary_ready = False
            reward_reason = ""
            if has_mock_reward or elapsed >= 0.35:
                found_rw, _, rw_src = self._detect_reward_banner(frame, ts, thresh)
                if found_rw:
                    summary_ready = True
                    reward_reason = rw_src

            if summary_ready or elapsed >= max_reward_wait:
                if reward_reason:
                    self.metrics.last_detection = f"Thấy bảng nhận đồ ({reward_reason})"
                self._reward_dismiss_retries = 0
                self._transition("confirming", ts)
            self.prev_frame = frame
            return self.state

        # -------------------- 3B. CLICK SCREEN TO DISMISS REWARD MODAL -> BACK TO KITCHEN --------------------
        if self.state == "confirming":
            confirm_action = str(cfg.get("confirm_action", "esc_then_click"))
            use_esc_click = self._uses_esc_then_click()
            confirm_match = self._find_template_anywhere(frame, "cook_confirm.png", "center_modal", thresh)

            if confirm_match.found and confirm_match.center:
                cx, cy = confirm_match.center
                pt = self._clamp_to_frame((frame.origin_x + cx, frame.origin_y + cy), frame)
                self.input_ctrl.click_at(pt[0], pt[1])
                self.metrics.last_detection = f"cook_confirm: {confirm_match.confidence:.2f}"
            elif use_esc_click:
                ocr_ok = self._find_confirm_button_ocr(frame)
                if ocr_ok.found and ocr_ok.center:
                    cx, cy = ocr_ok.center
                    pt = self._clamp_to_frame((frame.origin_x + cx, frame.origin_y + cy), frame)
                    self.input_ctrl.click_at(pt[0], pt[1])
                    self.metrics.last_detection = f"Click tiếp tục ({ocr_ok.template_name})"
                else:
                    # Safe center-bottom click strictly inside the game window ("ấn bất kỳ vào màn hình để tiếp tục")
                    dismiss_pt = self._clamp_to_frame(
                        (frame.origin_x + int(frame.width * 0.50), frame.origin_y + int(frame.height * 0.80)),
                        frame,
                    )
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
                    pt = self._clamp_to_frame((frame.origin_x + cx, frame.origin_y + cy), frame)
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
            total_txt = f"/{target_count}" if target_count > 0 else " (đến hết nguyên liệu)"
            self.metrics.last_action = f"Đã nhận món #{self._dishes_cooked}{total_txt} -> quay lại bấm Nấu Ăn tiếp!"
            self.log("info", self.metrics.last_action)
            self._transition("cooldown", ts)
            self.prev_frame = frame
            return self.state

        # -------------------- 4. COOLDOWN BEFORE LOOPING BACK TO "NẤU ĂN" --------------------
        if self.state == "cooldown":
            wait_sec = max(0.3, float(cfg.get("confirm_wait_sec", 1.0)))
            if elapsed >= wait_sec:
                # If the reward "ấn bất kỳ để tiếp tục" banner is STILL up (click happened during fade-in), click once more
                if self._uses_esc_then_click() and self._reward_dismiss_retries < 2 and self.vision.has_ocr:
                    still_up, _, rw_src = self._detect_reward_banner(frame, ts, thresh)
                    if still_up:
                        self._reward_dismiss_retries += 1
                        dismiss_pt = self._clamp_to_frame(
                            (frame.origin_x + int(frame.width * 0.50), frame.origin_y + int(frame.height * 0.80)),
                            frame,
                        )
                        self.input_ctrl.click_at(dismiss_pt[0], dismiss_pt[1])
                        self.log("info", f"Bảng nhận vật phẩm ({rw_src}) vẫn đang mở -> click thêm 1 lần để về bếp.")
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
