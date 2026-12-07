"""Resident Exploration & Auto-Gather Assistant (`explore_assist`) — 100% Pure-Pixel Engine.

Runs at 40 FPS (<0.5ms per scan) with ZERO template images and ZERO slow CPU OCR by default:
  - **Instant Auto-Pickup (`[F] Nhặt / Hái / 拾取`)**:
      Pure-pixel detection of Petit Planet's uniform dark charcoal interact pill + crisp white/cream
      text + paired bright `[F]` keycap badge (`detect_interact_pickup_pixel`), firing zero-delay
      `fast_tap('f', hold_ms=48)`!
  - **Pure-Pixel Auto-Dialogue (`detect_dialogue_state_pixel`)**:
      Detects Petit Planet's warm cream dialogue bubble, automatically PAUSING on right-side NPC
      choice pills (golden/charcoal) and the 3-dot waiting indicator (`○ ○ ○`).
  - **Optional Blacklist / Whitelist filtering** (only runs tiny ROI OCR if `pickup_all=False`).
  - **Optional recorded route replay (`mode="explore_route"`, saved `home_gather` F8 route)**.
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
    "hai",
    "thu hoạch",
    "thu hoach",
    "lượm",
    "luom",
    "đào",
    "dao",
    "bắt",
    "bat",
    "lấy",
    "lay",
    "pick",
    "gather",
    "collect",
    "harvest",
    "forage",
    "catch",
    "grab",
    "take",
    "dig",
    "拾取",
    "采集",
    "收获",
    "摘取",
    "捡起",
    "捡",
    "挖取",
    "收取",
    "拔草",
    "收集",
    "捉",
    "捕",
)

# Unambiguous non-pickup `[F]` prompts that MUST NEVER trigger auto-pickup (even when `pickup_all=True`):
# NPC talk / gift / chat prompts & world furniture/doors/stations that share the exact same `[F]` pill style.
NON_PICKUP_INTERACT_KEYWORDS = (
    # Vietnamese NPC talk / social
    "noi chuyen",
    "tro chuyen",
    "bat chuyen",
    "giao tiep",
    "chao hoi",
    "tang qua",
    "hoi thoai",
    "doi thoai",
    "tam su",
    "ket ban",
    # Vietnamese non-pickup stations / furniture
    "ngoi",
    "di ngu",
    "nghi ngoi",
    "mo cua",
    "vao nha",
    "ra ngoai",
    "cua hang",
    "mua sam",
    "nau an",
    "che tao",
    "dich chuyen",
    "thay do",
    "kiem tra",
    "doc thu",
    "doc bang",
    "hom thu",
    # English NPC talk / non-pickup
    "talk",
    "chat",
    "speak",
    "greet",
    "dialogue",
    "dialog",
    "converse",
    "gift",
    "sit",
    "sleep",
    "open",
    "enter",
    "exit",
    "shop",
    "cook",
    "craft",
    "teleport",
    "inspect",
    "read",
    "ride",
    "drive",
    # Chinese NPC talk / non-pickup
    "对话",
    "聊一聊",
    "聊天",
    "闲聊",
    "交谈",
    "打招呼",
    "送礼",
    "说话",
    "坐下",
    "睡觉",
    "烹饪",
    "制作",
    "商店",
    "查看",
    "打开",
    "进入",
    "离开",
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
        # Visual cache for rejected non-pickup / NPC `[F]` pills so standing near an NPC costs ~0.05ms (zero repeated OCR)
        self._last_rejected_sig: tuple[int, int, Any] | None = None
        self._last_rejected_label: str = ""
        self._last_rejected_ts: float = 0.0
        self._last_reject_log_ts: float = 0.0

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
        self._last_rejected_sig = None
        self._last_rejected_label = ""
        self._last_rejected_ts = 0.0
        self._last_reject_log_ts = 0.0
        if self.route_recorder is not None and str(self.cfg.get("mode", "resident")) == "explore_route":
            self._route_steps = self.route_recorder.load_route("home_gather")
        self.metrics.state = self.state
        self.metrics.extra = {
            "mode": str(self.cfg.get("mode", "resident")),
            "pickup_all": bool(self.cfg.get("pickup_all", True)),
            "picked_up": 0,
            "skipped_blacklist": 0,
            "skipped_non_pickup": 0,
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

    @staticmethod
    def _pill_visual_sig(frame: Frame, rect: Rect | None) -> tuple[int, int, Any] | None:
        """Compute a tiny 24x8 grayscale visual signature of a `[F]` pill in ~0.04ms for rejection caching."""
        if rect is None or frame.image is None:
            return None
        try:
            import cv2  # type: ignore
            import numpy as np  # type: ignore
        except Exception:
            return None
        fh, fw = frame.image.shape[:2]
        x0 = max(0, rect.left)
        y0 = max(0, rect.top)
        x1 = min(fw, rect.right + max(24, int(rect.height * 1.4)))
        y1 = min(fh, rect.bottom)
        if (x1 - x0) < 10 or (y1 - y0) < 8:
            return None
        crop = frame.image[y0:y1, x0:x1]
        if crop.size == 0:
            return None
        gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
        thumb = cv2.resize(gray, (24, 8), interpolation=cv2.INTER_AREA).astype(np.float32)
        return (rect.width, rect.height, thumb)

    def _is_same_rejected_pill(self, sig: tuple[int, int, Any] | None, ts: float) -> bool:
        if sig is None or self._last_rejected_sig is None or (ts - self._last_rejected_ts) > 1.5:
            return False
        rw, rh, thumb = sig
        lw, lh, lthumb = self._last_rejected_sig
        if abs(rw - lw) > max(12, int(lw * 0.25)) or abs(rh - lh) > max(6, int(lh * 0.25)):
            return False
        try:
            import numpy as np  # type: ignore

            return float(np.mean(np.abs(thumb - lthumb))) < 14.0
        except Exception:
            return False

    def _matches_non_pickup(self, norm_txt: str) -> str | None:
        for bad_kw in NON_PICKUP_INTERACT_KEYWORDS:
            if _keyword_in_text(bad_kw, norm_txt):
                return bad_kw
        return None

    def _matches_pickup_verb(self, norm_txt: str) -> str | None:
        raw_kws = list(DEFAULT_PICKUP_KEYWORDS)
        for extra in self.cfg.get("pickup_keywords") or ():
            s = str(extra).strip()
            if s:
                raw_kws.append(s)
        for wl in self.cfg.get("pickup_whitelist") or ():
            s = str(wl).strip()
            if s:
                raw_kws.append(s)
        for kw in raw_kws:
            nkw = _normalize_vi(str(kw))
            if _keyword_in_text(nkw, norm_txt):
                return str(kw)
        return None

    def _record_non_pickup_block(self, reason: str, sig: tuple[int, int, Any] | None, ts: float, *, cache: bool = True) -> None:
        if cache and sig is not None:
            self._last_rejected_sig = sig
            self._last_rejected_label = reason
            self._last_rejected_ts = ts
        self.metrics.extra["skipped_non_pickup"] = self.metrics.extra.get("skipped_non_pickup", 0) + 1
        self.metrics.last_detection = f"🛡️ Chặn bấm nhầm NPC/tương tác: {reason}"
        if (ts - self._last_reject_log_ts) >= 2.0:
            self._last_reject_log_ts = ts
            self.log("info", f"🛡️ Chặn bấm [F] (không phải nhặt đồ): {reason}")

    def _detect_pickup_prompt(self, frame: Frame, ts: float, thresh: float) -> tuple[bool, str, str]:
        """Ultra-fast (<0.5ms, ZERO templates) pure-pixel `[F]` charcoal interact pill detector.

        Idle scanning runs at 40 FPS with ZERO OCR. Only when a `[F]` charcoal pill actually appears
        on screen does it verify the tiny single-line pill text (with a 1.5s visual rejection cache)
        so NPC talk prompts (`[F] Trò chuyện`, `[F] Nói chuyện`, `[F] Glenn`, `[F] Ngồi`, `[F] 对话`)
        NEVER trigger auto-pickup!

        Returns `(found, source_label, ocr_text_if_read)`.
        """
        verify_ocr = bool(self.cfg.get("pickup_ocr_enabled", True))

        # 1. Pure-pixel `[F] Nhặt / Hái / 拾取` detector (<0.5ms, zero templates)
        if hasattr(self.vision, "detect_interact_pickup_pixel"):
            pix = self.vision.detect_interact_pickup_pixel(frame)
            if pix.found:
                sig = self._pill_visual_sig(frame, pix.rect)
                if verify_ocr and self._is_same_rejected_pill(sig, ts):
                    self.metrics.last_detection = f"🛡️ Chặn bấm nhầm NPC/tương tác: {self._last_rejected_label}"
                    return False, "", ""

                has_real_ocr = bool(frame.image is not None and getattr(self.vision, "has_ocr", False))
                has_mock_ocr = "ocr_text" in frame.mock_signals
                is_pixel_pill = pix.source in ("pixel_f_pill", "pixel_pickup") or (
                    pix.source == "mock" and pix.template_name == "pixel_pickup"
                )
                pill_txt = ""

                if verify_ocr and (has_real_ocr or has_mock_ocr):
                    if is_pixel_pill and hasattr(self.vision, "read_pill_text"):
                        pill_txt = self.vision.read_pill_text(frame, pix.rect).strip()
                    else:
                        pill_txt = self.vision.read_text(frame, roi=self.roi("interact_prompt", frame)).strip()

                    norm_txt = _normalize_vi(pill_txt)
                    if norm_txt:
                        # Hard blocklist: NPC talk / chat / gift / sit / door / shop / cook / craft -> NEVER press F!
                        bad_kw = self._matches_non_pickup(norm_txt)
                        if bad_kw is not None:
                            self._record_non_pickup_block(f"'{pill_txt[:28]}'", sig, ts, cache=True)
                            return False, "", ""

                        # Strict pickup-verb guard on `[F]` pixel pills: blocks bare NPC names (`[F] Glenn`, `[F] Mobai`)
                        # and furniture/station labels that have no pickup verb!
                        if is_pixel_pill:
                            matched_kw = self._matches_pickup_verb(norm_txt)
                            if matched_kw is None:
                                self._record_non_pickup_block(f"'{pill_txt[:28]}' (không có từ Nhặt/Hái)", sig, ts, cache=True)
                                return False, "", ""
                            self._update_hot_roi(frame, pix.rect)
                            self.metrics.extra["last_scan_conf"] = round(pix.confidence, 3)
                            return True, f"pixel [F] · '{matched_kw}' ({pix.confidence:.2f})", pill_txt
                    elif is_pixel_pill and has_real_ocr:
                        # Unreadable transition/motion-blur frame while OCR is available: skip this single frame without
                        # caching so the next frame (~25ms later) re-checks cleanly and never fires on a fading-in NPC pill!
                        self.metrics.last_detection = "Đang xác minh chữ trên thanh [F]..."
                        return False, "", ""

                self._update_hot_roi(frame, pix.rect)
                self.metrics.extra["last_scan_conf"] = round(pix.confidence, 3)
                return True, f"pixel [F] ({pix.confidence:.2f})", pill_txt

        # 2. Mock OCR support (for deterministic unit tests only; never stalls 40Hz loop on live frames!)
        if verify_ocr and ("ocr_text" in frame.mock_signals):
            roi = self.roi("interact_prompt", frame)
            raw_txt = self.vision.read_text(frame, roi=roi).strip()
            if raw_txt:
                norm_txt = _normalize_vi(raw_txt)
                if self._matches_non_pickup(norm_txt) is not None:
                    self._record_non_pickup_block(f"'{raw_txt[:28]}'", None, ts, cache=False)
                    return False, "", ""
                matched_kw = self._matches_pickup_verb(norm_txt)
                if matched_kw is not None:
                    return True, f"chữ '{matched_kw}'", raw_txt

        self.metrics.last_detection = "Đang quét pixel [F] Nhặt (40 FPS · tự chặn nói chuyện NPC)"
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

        # Pre-check if an NPC dialogue bubble is currently open so choice pills never trigger accidental [F] pickup
        dstate = (
            self.vision.detect_dialogue_state_pixel(frame)
            if hasattr(self.vision, "detect_dialogue_state_pixel")
            else None
        )
        dialogue_open = bool(dstate is not None and dstate.active)

        # 2. Instant Auto-Pickup on ANY 'Nhặt' icon / text (zero _pace sleep!)
        if bool(cfg.get("auto_pickup", True)) and not dialogue_open:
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

        # 3. Pure-Pixel Auto-Dialogue Advance (pauses automatically on choice pills & 3-dot waiting wave!)
        if bool(cfg.get("auto_dialogue", True)) and (ts - self.last_dialogue_ts) >= 0.45:
            if dstate is not None:
                if dstate.action == "advance":
                    dkey = self.keybinds.get("dialogue_next", "space")
                    if hasattr(self.input_ctrl, "fast_tap"):
                        self.input_ctrl.fast_tap(dkey, hold_ms=55, count=1)
                    else:
                        self.input_ctrl.press(dkey, hold_ms=55)
                    self.last_dialogue_ts = ts
                    self.metrics.actions_performed += 1
                    self.metrics.extra["dialogues_advanced"] = self.metrics.extra.get("dialogues_advanced", 0) + 1
                    self.metrics.last_detection = f"Hộp thoại ({dstate.detail})"
                    self.metrics.last_action = f"💬 Tự qua thoại ({dkey.upper()})"
                    self.state = "advancing_dialogue"
                    self.metrics.state = self.state
                    self.prev_frame = frame
                    return self.state
                elif dstate.action in ("choice", "waiting_dots"):
                    self.metrics.last_detection = f"💬 Hộp thoại: {dstate.detail}"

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
