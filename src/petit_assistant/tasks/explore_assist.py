"""Resident Exploration & Auto-Gather Assistant (`explore_assist`).

Merges exploration & around-home gathering into one streamlined mode (toggleable anytime via
Side Mouse Button `Mouse4` or `F9`):
  - **Pick Up EVERYTHING on "Nhặt" icon / text** (`pickup_all=True` default):
      1. Resolution-agnostic multi-scale match for `interact_prompt.png` and optional `pickup_label.png`
         (works across 720p windowed / 768p / 1080p!).
      2. Automatic RapidOCR text detection inside the prompt zone (`Nhặt` / `Nhat` / `Hái` / `Thu hoạch` /
         `Pick` / `Gather` / `Collect` / `Harvest` / `拾取` / `采集` / `捡起`) with Vietnamese
         diacritic-tolerant normalization so even unaccented OCR reads (`Nhat`, `Nhật`, `Nhăt`) still pick up!
  - Optional Blacklist / Whitelist filtering when `pickup_all=False`.
  - Optional recorded route replay (`mode="explore_route"`, using the saved `home_gather` F8 route)
    so around-home / island route gathering stays available without cluttering the sidebar.
  - Auto-Dialogue advance (`dialogue_next.png`) & optional Stamina auto-eat.
"""

from __future__ import annotations

import re
import time
import unicodedata
from typing import Any

from ..core.models import Frame, Rect
from .base import BaseTask

DEFAULT_PICKUP_KEYWORDS = (
    "nhặt",
    "nhat",
    "hái",
    "thu hoạch",
    "lượm",
    "pick",
    "gather",
    "collect",
    "harvest",
    "拾取",
    "采集",
    "捡起",
    "捡",
)


def _normalize_vi(text: str) -> str:
    """Lowercase and strip Vietnamese/Latin combining diacritics so OCR 'Nhặt'/'Nhat', 'Hái'/'Hai' all match."""
    low = text.strip().lower().replace("đ", "d")
    decomposed = unicodedata.normalize("NFD", low)
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")


def _keyword_in_text(norm_kw: str, norm_txt: str) -> bool:
    """Match short ASCII/Vietnamese words (like 'hai', 'nhat') on word boundaries to avoid false hits like 'phai'."""
    if not norm_kw:
        return False
    if norm_kw.isascii() and len(norm_kw) <= 4 and norm_kw.isalpha():
        return re.search(rf"(?<![a-z0-9]){re.escape(norm_kw)}(?![a-z0-9])", norm_txt) is not None
    return norm_kw in norm_txt


class ExploreAssistTask(BaseTask):
    name = "explore_assist"
    display_name = "Thám hiểm & Tự nhặt đồ (Mouse4)"

    def __init__(self, *args: Any, route_recorder: Any = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.route_recorder = route_recorder
        self.state = "idle"
        self.last_pickup_ts: float = 0.0
        self.last_ocr_scan_ts: float = 0.0
        self.last_wide_scan_ts: float = 0.0
        self.last_full_scale_ts: float = 0.0
        self._hot_roi: Rect | None = None
        self.last_dialogue_ts: float = 0.0
        self.last_eat_ts: float = 0.0
        self._route_steps: list[dict[str, Any]] = []
        self._route_index: int = 0
        self._route_round: int = 0

    def reset(self) -> None:
        super().reset()
        self.state = "resident_active"
        self.last_pickup_ts = 0.0
        self.last_ocr_scan_ts = 0.0
        self.last_wide_scan_ts = 0.0
        self.last_full_scale_ts = 0.0
        self._hot_roi = None
        self.last_dialogue_ts = 0.0
        self.last_eat_ts = 0.0
        self._route_steps = []
        self._route_index = 0
        self._route_round = 0
        if self.route_recorder is not None and str(self.cfg.get("mode", "resident")) == "explore_route":
            self._route_steps = self.route_recorder.load_route("home_gather")
        self.metrics.state = self.state
        self.metrics.extra = {
            "mode": str(self.cfg.get("mode", "resident")),
            "pickup_all": bool(self.cfg.get("pickup_all", True)),
            "picked_up": 0,
            "skipped_blacklist": 0,
            "dialogues_advanced": 0,
            "foods_eaten": 0,
            "stamina_pct": None,
            "route_steps": len(self._route_steps),
        }

    def _match_pickup_tmpl(
        self, frame: Frame, tmpl_name: str, roi: Rect, thresh: float, *, fast_mode: bool = True
    ) -> Any:
        if hasattr(self.vision, "match_template_scaled"):
            try:
                return self.vision.match_template_scaled(
                    frame, tmpl_name, roi=roi, threshold=thresh, allow_glyph_match=True, fast_mode=fast_mode
                )
            except TypeError:
                return self.vision.match_template_scaled(frame, tmpl_name, roi=roi, threshold=thresh)
        return self.vision.match_template(frame, tmpl_name, roi=roi, threshold=thresh)

    def _update_hot_roi(self, frame: Frame, hit_rect: Rect | None) -> None:
        if hit_rect is None or frame.width < 320 or frame.height < 240:
            return
        pad_x = max(90, int(frame.width * 0.09))
        pad_y = max(65, int(frame.height * 0.09))
        x1 = max(0, hit_rect.left - pad_x)
        y1 = max(0, hit_rect.top - pad_y)
        x2 = min(frame.width, hit_rect.right + pad_x)
        y2 = min(frame.height, hit_rect.bottom + pad_y)
        self._hot_roi = Rect(x=x1, y=y1, width=max(40, x2 - x1), height=max(40, y2 - y1))

    def _detect_pickup_prompt(self, frame: Frame, ts: float, thresh: float) -> tuple[bool, str, str]:
        """Ultra-fast (<5ms) pickup prompt detector using hot-zone + locked-scale glyph matching.

        Returns `(found, source_label, ocr_text_if_read)`.
        """
        roi = self.roi("interact_prompt", frame)
        installed = set(self.vision.list_templates())
        active_tmpls = [
            t
            for t in ("pickup_label.png", "harvest_label.png", "interact_prompt.png")
            if (t in frame.mock_signals.get("templates", {})) or (t in installed)
        ]
        best_conf = 0.0
        best_name = ""

        # 0. Instant hot-zone check (~1.5ms!) right where "Nhặt" last appeared on screen
        if self._hot_roi is not None and active_tmpls:
            for tmpl_name in active_tmpls:
                res = self._match_pickup_tmpl(frame, tmpl_name, roi=self._hot_roi, thresh=thresh, fast_mode=True)
                if res.confidence > best_conf:
                    best_conf = res.confidence
                    best_name = tmpl_name
                if res.found:
                    self._update_hot_roi(frame, res.rect)
                    return True, f"{tmpl_name} ({res.confidence:.2f})", ""

        # 1. Fast locked-scale check on interact_prompt ROI (~3-5ms); periodic full multi-scale sweep every 1.6s
        do_full_sweep = (ts - self.last_full_scale_ts) >= 1.60
        if do_full_sweep:
            self.last_full_scale_ts = ts
        for tmpl_name in active_tmpls:
            res = self._match_pickup_tmpl(
                frame, tmpl_name, roi=roi, thresh=thresh, fast_mode=(not do_full_sweep)
            )
            if res.confidence > best_conf:
                best_conf = res.confidence
                best_name = tmpl_name
            if res.found:
                self._update_hot_roi(frame, res.rect)
                return True, f"{tmpl_name} ({res.confidence:.2f})", ""

        # 1b. Wide-screen fallback every 1.8s (only if older user_config.json has a narrow interact_prompt ROI)
        if active_tmpls and (ts - self.last_wide_scan_ts) >= 1.80 and frame.width >= 320 and frame.height >= 240:
            self.last_wide_scan_ts = ts
            wide_roi = Rect(
                x=int(frame.width * 0.14),
                y=int(frame.height * 0.16),
                width=int(frame.width * 0.78),
                height=int(frame.height * 0.74),
            )
            for tmpl_name in ("pickup_label.png", "harvest_label.png"):
                if tmpl_name in installed:
                    res = self._match_pickup_tmpl(frame, tmpl_name, roi=wide_roi, thresh=thresh, fast_mode=False)
                    if res.confidence > best_conf:
                        best_conf = res.confidence
                        best_name = tmpl_name
                    if res.found:
                        self._update_hot_roi(frame, res.rect)
                        return True, f"{tmpl_name} ({res.confidence:.2f})", ""

        # 2. OCR fallback (heavily throttled to 2.2s when pickup_label.png exists so CPU OCR never lags 40Hz scanning!)
        if bool(self.cfg.get("pickup_ocr_enabled", True)):
            has_mock_ocr = "ocr_text" in frame.mock_signals
            ocr_gap = 2.20 if "pickup_label.png" in installed else 0.45
            if has_mock_ocr or (self.vision.has_ocr and (ts - self.last_ocr_scan_ts) >= ocr_gap):
                self.last_ocr_scan_ts = ts
                raw_txt = self.vision.read_text(frame, roi=roi).strip()
                if raw_txt:
                    norm_txt = _normalize_vi(raw_txt)
                    raw_kws = self.cfg.get("pickup_keywords") or DEFAULT_PICKUP_KEYWORDS
                    for kw in raw_kws:
                        nkw = _normalize_vi(str(kw))
                        if _keyword_in_text(nkw, norm_txt):
                            return True, f"chữ '{kw}'", raw_txt

        if best_name:
            self.metrics.extra["last_scan_conf"] = round(best_conf, 3)
            self.metrics.last_detection = f"Đang quét {best_name}: {best_conf:.2f} / ngưỡng {thresh:.2f}"
        return False, "", ""

    def _is_pickup_allowed(self, frame: Frame, cached_ocr_text: str = "") -> tuple[bool, str]:
        cfg = self.cfg
        # Default `pickup_all=True`: pick up EVERYTHING whenever the 'Nhặt' icon/text appears!
        if bool(cfg.get("pickup_all", True)):
            return True, cached_ocr_text[:24] if cached_ocr_text else ""

        blacklist = [_normalize_vi(str(w)) for w in cfg.get("pickup_blacklist", []) if str(w).strip()]
        whitelist = [_normalize_vi(str(w)) for w in cfg.get("pickup_whitelist", []) if str(w).strip()]
        if not blacklist and not whitelist:
            return True, ""

        txt = cached_ocr_text
        if not txt:
            roi = self.roi("interact_prompt", frame)
            txt = self.vision.read_text(frame, roi=roi).strip()
        if not txt:
            return (len(whitelist) == 0), ""

        norm = _normalize_vi(txt)
        for bad in blacklist:
            if bad in norm:
                return False, f"chặn theo Blacklist ('{bad}')"
        if whitelist and not any(good in norm for good in whitelist):
            return False, f"không nằm trong Whitelist ('{txt[:24]}')"
        return True, txt[:24]

    def step(self, frame: Frame, now: float | None = None) -> str:
        ts = time.monotonic() if now is None else now
        cfg = self.cfg
        thresh = float(cfg.get("template_threshold", 0.60))

        # 1. Auto-Eat Food when Strength / Stamina is low
        if bool(cfg.get("auto_eat_stamina", False)) and (ts - self.last_eat_ts) >= 8.0:
            stam_roi = self.roi("stamina_bar_area", frame)
            stam = self.vision.detect_stamina_ratio(frame, roi=stam_roi)
            if stam is not None:
                self.metrics.extra["stamina_pct"] = round(stam * 100.0, 1)
                low_thresh = float(cfg.get("stamina_low_threshold", 0.18))
                if stam <= low_thresh:
                    food_key = str(cfg.get("food_hotkey", "z")).strip() or "z"
                    self.input_ctrl.press(food_key, hold_ms=80)
                    self.last_eat_ts = ts
                    self.metrics.actions_performed += 1
                    self.metrics.extra["foods_eaten"] = self.metrics.extra.get("foods_eaten", 0) + 1
                    self.metrics.last_action = f"🍱 Thể lực thấp ({stam*100:.0f}%) -> ăn hồi lực ({food_key.upper()})"
                    self.log("info", self.metrics.last_action)
                    self.state = "ate_food"
                    self.metrics.state = self.state
                    self.prev_frame = frame
                    return self.state

        # 2. Instant Auto-Pickup on ANY 'Nhặt' icon / text (zero _pace sleep!)
        if bool(cfg.get("auto_pickup", True)):
            gap = max(0.08, float(cfg.get("pickup_cooldown_sec", 0.09)))
            if (ts - self.last_pickup_ts) >= gap:
                found, source_note, cached_txt = self._detect_pickup_prompt(frame, ts, thresh)
                if found:
                    allowed, filter_note = self._is_pickup_allowed(frame, cached_ocr_text=cached_txt)
                    if allowed:
                        ikey = self.keybinds.get("interact", "f")
                        # Use fast_tap (0ms pre-delay instead of 180-270ms menu _pace sleep!)
                        if hasattr(self.input_ctrl, "fast_tap"):
                            self.input_ctrl.fast_tap(ikey, hold_ms=48, count=1)
                        else:
                            self.input_ctrl.press(ikey, hold_ms=48)
                        self.last_pickup_ts = ts
                        self.metrics.actions_performed += 1
                        self.metrics.cycles_completed += 1
                        self.metrics.extra["picked_up"] = self.metrics.extra.get("picked_up", 0) + 1
                        detail = filter_note or source_note
                        self.metrics.last_detection = source_note
                        self.metrics.last_action = f"✨ Tự nhặt ({ikey.upper()}) [{detail}]"
                        self.log("info", self.metrics.last_action)
                        self.state = "picked"
                        self.metrics.state = self.state
                        self.prev_frame = frame
                        return self.state
                    else:
                        self.last_pickup_ts = ts
                        self.metrics.extra["skipped_blacklist"] = self.metrics.extra.get("skipped_blacklist", 0) + 1
                        self.metrics.last_detection = f"Bỏ qua: {filter_note}"
                        self.log("info", f"🚫 Bỏ qua vật phẩm ({filter_note}).")
                        self.state = "skipped_item"
                        self.metrics.state = self.state
                        self.prev_frame = frame
                        return self.state

        # 3. Auto-Dialogue Advance
        if bool(cfg.get("auto_dialogue", True)) and (ts - self.last_dialogue_ts) >= 0.85:
            matcher = getattr(self.vision, "match_template_scaled", self.vision.match_template)
            dlg = matcher(frame, "dialogue_next.png", roi=self.roi("dialogue_area", frame), threshold=thresh)
            if dlg.found:
                dkey = self.keybinds.get("dialogue_next", "space")
                self.input_ctrl.press(dkey, hold_ms=65)
                self.last_dialogue_ts = ts
                self.metrics.actions_performed += 1
                self.metrics.extra["dialogues_advanced"] = self.metrics.extra.get("dialogues_advanced", 0) + 1
                self.metrics.last_action = f"💬 Tự qua thoại ({dkey.upper()})"
                self.state = "advancing_dialogue"
                self.metrics.state = self.state
                self.prev_frame = frame
                return self.state

        # 4. Optional recorded route replay (merged from around-home gather when user picks `explore_route`)
        if str(cfg.get("mode", "resident")) == "explore_route" and self._route_steps:
            if self._route_index >= len(self._route_steps):
                self._route_round += 1
                if bool(cfg.get("route_loop", False)):
                    self._route_index = 0
                else:
                    self.log("info", f"Hoàn tất đi hết lộ trình Thám hiểm ({self.metrics.extra.get('picked_up', 0)} đồ đã nhặt).")
                    self.state = "completed"
                    self.metrics.state = self.state
                    self.prev_frame = frame
                    return "completed"
            batch = self._route_steps[self._route_index : self._route_index + 3]
            self._route_index += len(batch)
            self.input_ctrl.replay_motion_batch(batch)
            self.metrics.actions_performed += 1
            self.metrics.last_action = f"🗺️ Đang đi lộ trình ({self._route_index}/{len(self._route_steps)})"
            self.state = "route_walking"
            self.metrics.state = self.state
            self.prev_frame = frame
            return self.state

        self.state = "resident_active"
        self.metrics.state = self.state
        self.prev_frame = frame
        return self.state
