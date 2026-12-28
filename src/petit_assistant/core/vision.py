"""Computer Vision Engine: OpenCV template matching, HSV color checks, motion delta & optional OCR.

Automatically falls back to inspecting Frame.mock_signals when OpenCV is absent or when running
synthetic test frames.
"""

from __future__ import annotations

from collections import deque
import math
from pathlib import Path
import re
from typing import Any, Iterable
import unicodedata

from .fishing_cv import (
    CastReticle,
    FishShadowCandidate,
    detect_cast_reticle as _cv_detect_cast_reticle,
    detect_fish_shadows_advanced as _cv_detect_fish_shadows,
    segment_open_water as _cv_segment_open_water,
)
from .maafw_bridge import HAS_MAAFW, MAAFW_VERSION, MaaRecognitionEngine
from .models import Frame, MatchResult, Rect
from .pixel_cv import (
    DialoguePixelState,
    PixelHit,
    build_static_gold_mask as _px_build_static_gold_mask,
    build_static_red_mask as _px_build_static_red_mask,
    detect_bite_badge_pixel as _px_detect_bite_badge,
    detect_cook_button_pixel as _px_detect_cook_button,
    detect_cook_esc_pixel as _px_detect_cook_esc,
    detect_cook_products_screen_pixel as _px_detect_cook_products,
    detect_cook_reward_pixel as _px_detect_cook_reward,
    detect_cook_reward_title_pixel as _px_detect_cook_reward_title,
    detect_dialogue_state_pixel as _px_detect_dialogue_state,
    detect_fishing_rod_status_pixel as _px_detect_fishing_rod_status,
    detect_food_slot_empty_pixel as _px_detect_food_slot_empty,
    detect_hunger_zero_pixel as _px_detect_hunger_zero,
    detect_interact_pickup_pixel as _px_detect_interact_pickup,
    detect_low_stamina_toast_pixel as _px_detect_low_stamina_toast,
    detect_rare_ingredient_slot_pixel as _px_detect_rare_ingredient_slot,
    detect_red_struggle_pixel as _px_detect_red_struggle,
    detect_rod_action_pixel as _px_detect_rod_action,
    detect_wheel_slot_highlighted_pixel as _px_detect_wheel_slot_highlighted,
    run_pixel_diagnostics as _px_run_diagnostics,
    snapshot_cook_esc_baseline as _px_snapshot_cook_esc_baseline,
)

try:
    import cv2  # type: ignore
except ImportError:
    cv2 = None

try:
    import numpy as np  # type: ignore
except ImportError:
    np = None

try:
    from rapidocr_onnxruntime import RapidOCR  # type: ignore
except ImportError:
    RapidOCR = None


class LineRegionLock:
    """Locks a padded search Rect around the active taut fishing line for the current reel round.

    Once two geometrically compatible line segments confirm the fishing line's angle and position,
    restricting subsequent red-line scans to that neighborhood eliminates false pauses caused by
    unrelated red objects (lanterns, flowers, outfits) elsewhere in the water view.
    """

    def __init__(self) -> None:
        self.locked_rect: Rect | None = None
        self._anchor: tuple[int, int, int, int] | None = None
        self._bbox: tuple[int, int, int, int] | None = None
        self._confirmations: int = 0

    def reset(self) -> None:
        self.locked_rect = None
        self._anchor = None
        self._bbox = None
        self._confirmations = 0

    @staticmethod
    def _segments_compatible(
        seg_a: tuple[int, int, int, int],
        seg_b: tuple[int, int, int, int],
        max_angle_deg: float = 18.0,
        max_perp_px: float = 26.0,
    ) -> bool:
        ax1, ay1, ax2, ay2 = seg_a
        bx1, by1, bx2, by2 = seg_b
        avx, avy = float(ax2 - ax1), float(ay2 - ay1)
        bvx, bvy = float(bx2 - bx1), float(by2 - by1)
        alen = math.hypot(avx, avy)
        if alen < 1.0 or math.hypot(bvx, bvy) < 1.0:
            return False
        ang_a = math.atan2(avy, avx)
        ang_b = math.atan2(bvy, bvx)
        diff = abs((ang_b - ang_a + math.pi / 2.0) % math.pi - math.pi / 2.0)
        if diff >= math.radians(max_angle_deg):
            return False
        mx = (bx1 + bx2) * 0.5 - ax1
        my = (by1 + by2) * 0.5 - ay1
        perp = abs(avx * my - avy * mx) / alen
        return perp <= max_perp_px

    def observe(self, segment: tuple[int, int, int, int] | None, bounds: Rect) -> Rect | None:
        if self.locked_rect is not None or segment is None:
            return self.locked_rect
        x1, y1, x2, y2 = segment
        sbox = (min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2))
        if self._anchor is not None and self._segments_compatible(self._anchor, segment):
            bx0, by0, bx1, by1 = self._bbox or sbox
            self._bbox = (min(bx0, sbox[0]), min(by0, sbox[1]), max(bx1, sbox[2]), max(by1, sbox[3]))
            self._confirmations += 1
        else:
            self._anchor = segment
            self._bbox = sbox
            self._confirmations = 1

        if self._confirmations >= 2 and self._bbox is not None:
            pad_x = max(90, int(round(bounds.width * 0.12)))
            pad_y = max(65, int(round(bounds.height * 0.22)))
            rx1 = max(bounds.left, self._bbox[0] - pad_x)
            ry1 = max(bounds.top, self._bbox[1] - pad_y)
            rx2 = min(bounds.right, self._bbox[2] + pad_x)
            ry2 = min(bounds.bottom, self._bbox[3] + pad_y)
            if (rx2 - rx1) >= 120 and (ry2 - ry1) >= 60:
                self.locked_rect = Rect(x=rx1, y=ry1, width=rx2 - rx1, height=ry2 - ry1)
        return self.locked_rect


def segments_match_static_bg(
    seg: tuple[int, int, int, int],
    bg_seg: tuple[int, int, int, int],
    *,
    max_angle_deg: float = 18.0,
    max_perp_px: float = 28.0,
    margin_px: float = 36.0,
) -> bool:
    """Return True when `seg` overlaps a static background segment learned during safe white-line lift."""
    if not LineRegionLock._segments_compatible(
        seg, bg_seg, max_angle_deg=max_angle_deg, max_perp_px=max_perp_px
    ):
        return False
    bx1, by1, bx2, by2 = bg_seg
    bvx, bvy = float(bx2 - bx1), float(by2 - by1)
    blen = math.hypot(bvx, bvy)
    if blen < 1.0:
        return False
    ux, uy = bvx / blen, bvy / blen
    ax1, ay1, ax2, ay2 = seg
    p1 = (ax1 - bx1) * ux + (ay1 - by1) * uy
    p2 = (ax2 - bx1) * ux + (ay2 - by1) * uy
    lo, hi = (p1, p2) if p1 <= p2 else (p2, p1)
    return hi >= -margin_px and lo <= blen + margin_px


class ReelBackgroundModel:
    """Camera-aligned dual-snapshot static redness baseline for ocean & shore reeling.

    Tracks recent safe (non-red) frames via 1/4-res phase correlation and builds a dilated
    pixel-wise `min(aligned_old, latest)` static redness floor across a >=0.30s span:
    - Static red shore clutter (piers, buoys, sunset pink sand, red outfits) stays red
      across both snapshots -> preserved in baseline -> suppressed pixel-wise.
    - A taut fishing line turning red over ocean water is non-red in at least one safe
      snapshot -> `min ≈ 0` -> full delta signal.
    - Fails open (`None`) on low correlation or large camera jumps so real tension is never missed.
    """

    _SUBSAMPLE = 4
    _OBSERVE_INTERVAL_S = 0.16
    _MIN_SPAN_S = 0.30
    _DILATE_KSIZE = 9
    _MIN_PHASE_RESPONSE = 0.15
    _MAX_SHIFT_X = 120
    _MAX_SHIFT_Y = 90
    MIN_DELTA_RED = 28

    def __init__(self) -> None:
        self.bounds: Rect | None = None
        self._sw: int = 16
        self._sh: int = 16
        self._hann: Any = None
        self._kernel: Any = None
        self._history: deque[tuple[float, Any, Any, Any]] = deque(maxlen=16)
        self._locked_bg: tuple[Any, Any, Any] | None = None
        self._last_observe_ts: float = -1e9
        self._cached_frame_id: int | None = None
        self._cached_aligned: tuple[Any, Any, Rect] | None = None

    def reset(self) -> None:
        self.bounds = None
        self._hann = None
        self._history.clear()
        self._locked_bg = None
        self._last_observe_ts = -1e9
        self._cached_frame_id = None
        self._cached_aligned = None

    def _valid_image(self, image: Any, bounds: Rect) -> bool:
        if cv2 is None or np is None or image is None:
            return False
        if not hasattr(image, "ndim") or image.ndim != 3 or image.shape[2] < 3:
            return False
        fh, fw = image.shape[:2]
        return (
            bounds.left >= 0
            and bounds.top >= 0
            and bounds.width >= 32
            and bounds.height >= 32
            and bounds.right <= fw
            and bounds.bottom <= fh
        )

    def _small_gray(self, image: Any, bounds: Rect) -> Any:
        sub = image[bounds.top : bounds.bottom : self._SUBSAMPLE, bounds.left : bounds.right : self._SUBSAMPLE]
        gray = cv2.cvtColor(sub, cv2.COLOR_BGR2GRAY)
        if gray.shape[1] != self._sw or gray.shape[0] != self._sh:
            gray = cv2.resize(gray, (self._sw, self._sh), interpolation=cv2.INTER_AREA)
        return gray.astype(np.float32)

    @staticmethod
    def _extract_red_maps(image: Any, bounds: Rect) -> tuple[Any, Any]:
        roi = image[bounds.top : bounds.bottom, bounds.left : bounds.right]
        b_u8 = roi[:, :, 0]
        g_u8 = roi[:, :, 1]
        r_u8 = roi[:, :, 2]
        red_pos = cv2.subtract(r_u8, cv2.max(g_u8, b_u8))
        rg_pos = cv2.subtract(r_u8, g_u8)
        return red_pos, rg_pos

    @staticmethod
    def _shift_u8(img: Any, dx: int, dy: int) -> Any:
        if dx == 0 and dy == 0:
            return img
        h, w = img.shape[:2]
        out = np.zeros_like(img)
        sx0, sx1 = max(0, -dx), min(w, w - dx)
        sy0, sy1 = max(0, -dy), min(h, h - dy)
        dx0, dx1 = max(0, dx), min(w, w + dx)
        dy0, dy1 = max(0, dy), min(h, h + dy)
        if sx1 > sx0 and sy1 > sy0:
            out[dy0:dy1, dx0:dx1] = img[sy0:sy1, sx0:sx1]
        return out

    def _align_shift(self, src_small: Any, dst_small: Any) -> tuple[int, int, float, bool]:
        if self._hann is None:
            self._hann = cv2.createHanningWindow((self._sw, self._sh), cv2.CV_32F)
        (dx_s, dy_s), resp = cv2.phaseCorrelate(src_small, dst_small, self._hann)
        dx_f, dy_f, resp_f = float(dx_s), float(dy_s), float(resp)
        if not (math.isfinite(dx_f) and math.isfinite(dy_f) and math.isfinite(resp_f)):
            return 0, 0, 0.0, False
        dx = int(round(dx_f * self._SUBSAMPLE))
        dy = int(round(dy_f * self._SUBSAMPLE))
        ok = (
            resp_f >= self._MIN_PHASE_RESPONSE
            and abs(dx) <= self._MAX_SHIFT_X
            and abs(dy) <= self._MAX_SHIFT_Y
        )
        return dx, dy, resp_f, ok

    def observe_safe(self, ts: float, frame: Frame, bounds: Rect) -> bool:
        """Record a non-red frame and update the camera-aligned static redness baseline."""
        if (ts - self._last_observe_ts) < self._OBSERVE_INTERVAL_S:
            return False
        image = frame.image
        if not self._valid_image(image, bounds):
            return False
        if self.bounds != bounds:
            self.reset()
            self.bounds = bounds
            self._sw = max(16, bounds.width // self._SUBSAMPLE)
            self._sh = max(16, bounds.height // self._SUBSAMPLE)
        self._last_observe_ts = ts
        small = self._small_gray(image, bounds)
        red_pos, rg_pos = self._extract_red_maps(image, bounds)
        self._history.append((ts, small, red_pos, rg_pos))

        old = self._history[0]
        for item in self._history:
            if (ts - item[0]) >= self._MIN_SPAN_S:
                old = item
        if old is self._history[-1]:
            min_red, min_rg = red_pos, rg_pos
        else:
            dx, dy, _, ok = self._align_shift(old[1], small)
            if ok:
                min_red = np.minimum(self._shift_u8(old[2], dx, dy), red_pos)
                min_rg = np.minimum(self._shift_u8(old[3], dx, dy), rg_pos)
            else:
                min_red, min_rg = red_pos, rg_pos

        if self._kernel is None:
            self._kernel = cv2.getStructuringElement(
                cv2.MORPH_ELLIPSE, (self._DILATE_KSIZE, self._DILATE_KSIZE)
            )
        self._locked_bg = (
            small,
            cv2.dilate(min_red, self._kernel),
            cv2.dilate(min_rg, self._kernel),
        )
        self._cached_frame_id = None
        self._cached_aligned = None
        return True

    def aligned_bg(self, frame: Frame) -> tuple[Any, Any, Rect] | None:
        if self._locked_bg is None or self.bounds is None:
            return None
        image = frame.image
        if not self._valid_image(image, self.bounds):
            return None
        fid = id(frame)
        if self._cached_frame_id == fid:
            return self._cached_aligned
        ref_small, dil_red, dil_rg = self._locked_bg
        small_cur = self._small_gray(image, self.bounds)
        dx, dy, _, ok = self._align_shift(ref_small, small_cur)
        if not ok:
            self._cached_frame_id = fid
            self._cached_aligned = None
            return None
        aligned = (
            self._shift_u8(dil_red, dx, dy),
            self._shift_u8(dil_rg, dx, dy),
            self.bounds,
        )
        self._cached_frame_id = fid
        self._cached_aligned = aligned
        return aligned


class VisionEngine:
    """Provides template matching, color mask ratios, motion detection, and OCR."""

    def __init__(
        self,
        templates_dir: Path,
        reference_width: int = 1920,
        reference_height: int = 1080,
        enable_ocr: bool = True,
        maafw_enabled: bool = True,
        maafw_resource_dir: Path | None = None,
        maafw_log_dir: Path | None = None,
    ) -> None:
        self.templates_dir = Path(templates_dir)
        self.reference_width = max(1, int(reference_width))
        self.reference_height = max(1, int(reference_height))
        self._template_cache: dict[str, Any] = {}
        self._alpha_template_cache: dict[str, tuple[Any, Any]] = {}
        self._scaled_template_cache: dict[tuple[str, int, int], Any] = {}
        self._preferred_scale_cache: dict[tuple[str, int, int], tuple[str, float]] = {}
        self._ocr_engine: Any = None
        if enable_ocr and RapidOCR is not None:
            try:
                self._ocr_engine = RapidOCR()
            except Exception:
                self._ocr_engine = None
        self.maafw = MaaRecognitionEngine(
            resource_dir=maafw_resource_dir,
            templates_dir=self.templates_dir,
            log_dir=maafw_log_dir,
            enabled=bool(maafw_enabled),
        )

    @property
    def has_opencv(self) -> bool:
        return cv2 is not None and np is not None

    @property
    def has_ocr(self) -> bool:
        return self._ocr_engine is not None or bool(self.maafw.available and self.maafw._has_ocr_model)

    @property
    def has_maafw(self) -> bool:
        return bool(self.maafw.available)

    @property
    def maafw_version(self) -> str:
        return MAAFW_VERSION

    def maafw_color_match(
        self,
        frame: Frame,
        *,
        lower: list[list[int]],
        upper: list[list[int]],
        roi: Rect | None = None,
        method: int = 40,
        count: int = 1,
        connected: bool = True,
        name: str = "maafw_color",
    ) -> MatchResult:
        """Run MaaFramework native C++ ColorMatch on `frame` (falls back cleanly when MaaFw is absent)."""
        return self.maafw.color_match(
            frame,
            lower=lower,
            upper=upper,
            roi=roi,
            method=method,
            count=count,
            connected=connected,
            name=name,
        )

    def maafw_feature_match(
        self,
        frame: Frame,
        template_name: str,
        *,
        roi: Rect | None = None,
        detector: str = "SIFT",
        count: int = 4,
        ratio: float = 0.6,
    ) -> MatchResult:
        """Run MaaFramework native C++ SIFT/ORB FeatureMatch on `frame`."""
        return self.maafw.feature_match(
            frame,
            template_name,
            roi=roi,
            detector=detector,
            count=count,
            ratio=ratio,
        )

    def clear_cache(self) -> None:
        self._template_cache.clear()
        self._alpha_template_cache.clear()
        self._scaled_template_cache.clear()
        self._preferred_scale_cache.clear()

    def set_reference_size(self, width: int, height: int) -> None:
        self.reference_width = max(1, int(width))
        self.reference_height = max(1, int(height))
        self._template_cache.clear()
        self._alpha_template_cache.clear()
        self._scaled_template_cache.clear()
        self._preferred_scale_cache.clear()

    def list_templates(self) -> list[str]:
        if not self.templates_dir.exists():
            return []
        return sorted(p.name for p in self.templates_dir.glob("*.png"))

    def _load_template(self, template_name: str) -> Any:
        if not self.has_opencv:
            return None
        if template_name in self._template_cache:
            return self._template_cache[template_name]
        path = self.templates_dir / template_name
        if not path.exists():
            return None
        # Unicode-safe OpenCV load (cv2.imread fails on Vietnamese/non-ASCII Windows paths!)
        img = None
        try:
            buf = np.fromfile(str(path), dtype=np.uint8)
            if buf.size > 0:
                img = cv2.imdecode(buf, cv2.IMREAD_COLOR)
        except Exception:
            img = None
        if img is None:
            img = cv2.imread(str(path), cv2.IMREAD_COLOR)
        if img is not None:
            self._template_cache[template_name] = img
        return img

    def _load_template_alpha(self, template_name: str) -> tuple[Any, Any]:
        """Load template preserving alpha channel (for RGBA HUD icons like `cook_skip_icon.png`)."""
        if not self.has_opencv:
            return None, None
        if template_name in self._alpha_template_cache:
            return self._alpha_template_cache[template_name]
        path = self.templates_dir / template_name
        if not path.exists():
            return None, None
        raw = None
        try:
            buf = np.fromfile(str(path), dtype=np.uint8)
            if buf.size > 0:
                raw = cv2.imdecode(buf, cv2.IMREAD_UNCHANGED)
        except Exception:
            raw = None
        if raw is None:
            raw = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
        if raw is None:
            return None, None
        if raw.ndim == 3 and raw.shape[2] == 4:
            bgr = raw[:, :, :3].copy()
            alpha = raw[:, :, 3].copy()
            if int(np.min(alpha)) >= 250:
                alpha = None
        elif raw.ndim == 2:
            bgr = cv2.cvtColor(raw, cv2.COLOR_GRAY2BGR)
            alpha = None
        else:
            bgr = raw[:, :, :3].copy()
            alpha = None
        self._alpha_template_cache[template_name] = (bgr, alpha)
        return bgr, alpha

    def match_template_alpha(
        self,
        frame: Frame,
        template_name: str,
        roi: Rect | None = None,
        threshold: float = 0.74,
        require_contrast: bool = False,
    ) -> MatchResult:
        """Fast (<1ms on HUD ROI) RGBA/RGB template matcher supporting 1:1 user crops & 720p-scaled HUD icons."""
        mock_templates = frame.mock_signals.get("templates", {})
        if template_name in mock_templates:
            return self.match_template(frame, template_name, roi=roi, threshold=threshold)

        if not self.has_opencv or frame.image is None:
            return MatchResult(found=False, confidence=0.0, template_name=template_name, source="unavailable")

        bgr0, alpha0 = self._load_template_alpha(template_name)
        if bgr0 is None:
            return MatchResult(found=False, confidence=0.0, template_name=template_name, source="missing_template")

        sub, ox, oy = self._crop(frame.image, roi)
        sh, sw = sub.shape[:2]
        if sh < 8 or sw < 8:
            return MatchResult(found=False, confidence=0.0, template_name=template_name, source="roi_too_small")

        # Try 1.0 first (exact 1:1 match for user-cropped templates at ANY resolution & 720p built-ins),
        # then height/720 scaling for built-in 720p icons on 768p/900p/1080p/1440p screens.
        scales: list[float] = [1.0]
        h_scale = frame.height / 720.0
        if abs(h_scale - 1.0) > 0.04:
            scales.append(h_scale)
        w_scale = frame.width / 1280.0
        if abs(w_scale - 1.0) > 0.04 and abs(w_scale - h_scale) > 0.04:
            scales.append(w_scale)

        sub_gray = cv2.cvtColor(sub, cv2.COLOR_BGR2GRAY) if alpha0 is not None else None
        best_conf = 0.0
        th0, tw0 = bgr0.shape[:2]

        for sc in scales:
            tw = max(6, int(round(tw0 * sc)))
            th = max(6, int(round(th0 * sc)))
            if sh < th or sw < tw:
                continue
            interp = cv2.INTER_AREA if sc < 1.0 else cv2.INTER_CUBIC
            t_bgr = bgr0 if (tw == tw0 and th == th0) else cv2.resize(bgr0, (tw, th), interpolation=interp)

            if alpha0 is not None and sub_gray is not None:
                t_alpha = alpha0 if (tw == tw0 and th == th0) else cv2.resize(alpha0, (tw, th), interpolation=cv2.INTER_NEAREST)
                t_gray = cv2.cvtColor(t_bgr, cv2.COLOR_BGR2GRAY)
                mask = (t_alpha >= 128).astype(np.uint8) * 255
                if int(np.count_nonzero(mask)) < 16:
                    continue
                res = cv2.matchTemplate(sub_gray, t_gray, cv2.TM_CCOEFF_NORMED, mask=mask)
                res = np.nan_to_num(res, nan=-1.0, posinf=-1.0, neginf=-1.0)
                _, max_val, _, max_loc = cv2.minMaxLoc(res)
                conf = float(max_val)
                if conf > best_conf:
                    best_conf = conf
                if conf < threshold:
                    continue
                mx, my = int(max_loc[0]), int(max_loc[1])
                if require_contrast:
                    patch_g = sub_gray[my : my + th, mx : mx + tw]
                    fill_m = (t_gray >= 175) & (mask > 0)
                    out_m = (t_gray <= 95) & (mask > 0)
                    if int(np.count_nonzero(fill_m)) >= 8 and int(np.count_nonzero(out_m)) >= 8:
                        if float(patch_g[fill_m].mean() - patch_g[out_m].mean()) < 26.0:
                            continue
                rect = Rect(x=ox + mx, y=oy + my, width=tw, height=th)
                return MatchResult(
                    found=True,
                    confidence=round(conf, 3),
                    rect=rect,
                    template_name=template_name,
                    source="opencv_alpha",
                )
            else:
                res = cv2.matchTemplate(sub, t_bgr, cv2.TM_CCOEFF_NORMED)
                res = np.nan_to_num(res, nan=-1.0, posinf=-1.0, neginf=-1.0)
                _, max_val, _, max_loc = cv2.minMaxLoc(res)
                conf = float(max_val)
                if conf > best_conf:
                    best_conf = conf
                if conf < threshold:
                    continue
                mx, my = int(max_loc[0]), int(max_loc[1])
                # For compact built-in badges (e.g. 27x14 `[Esc]`), confirm color fidelity via SQDIFF_NORMED
                if tw0 <= 36 and th0 <= 22 and conf < 0.84:
                    patch_bgr = sub[my : my + th, mx : mx + tw]
                    sq_res = cv2.matchTemplate(patch_bgr, t_bgr, cv2.TM_SQDIFF_NORMED)
                    sq_score = 1.0 - float(np.nan_to_num(sq_res[0, 0], nan=1.0, posinf=1.0, neginf=1.0))
                    if sq_score < 0.56:
                        continue
                rect = Rect(x=ox + mx, y=oy + my, width=tw, height=th)
                return MatchResult(
                    found=True,
                    confidence=round(conf, 3),
                    rect=rect,
                    template_name=template_name,
                    source="opencv_exact",
                )

        return MatchResult(found=False, confidence=round(best_conf, 3), template_name=template_name, source="opencv_alpha")

    @staticmethod
    def _crop(image: Any, roi: Rect | None) -> tuple[Any, int, int]:
        if roi is None:
            return image, 0, 0
        h, w = image.shape[:2]
        x1 = max(0, min(w - 1, roi.left))
        y1 = max(0, min(h - 1, roi.top))
        x2 = max(x1 + 1, min(w, roi.right))
        y2 = max(y1 + 1, min(h, roi.bottom))
        return image[y1:y2, x1:x2], x1, y1

    def match_template(
        self,
        frame: Frame,
        template_name: str,
        roi: Rect | None = None,
        threshold: float = 0.78,
    ) -> MatchResult:
        # 1. Mock signal pathway for unit tests / headless dry-run
        mock_templates = frame.mock_signals.get("templates", {})
        if template_name in mock_templates:
            info = mock_templates[template_name]
            if isinstance(info, dict):
                conf = float(info.get("confidence", 0.95))
                rect_raw = info.get("rect")
                rect = (
                    Rect(*rect_raw)
                    if isinstance(rect_raw, (list, tuple)) and len(rect_raw) == 4
                    else (roi or Rect(frame.width // 2 - 20, frame.height // 2 - 20, 40, 40))
                )
            else:
                conf = float(info) if isinstance(info, (int, float)) else (0.95 if info else 0.0)
                rect = roi or Rect(frame.width // 2 - 20, frame.height // 2 - 20, 40, 40)
            return MatchResult(
                found=conf >= threshold,
                confidence=conf,
                rect=rect if conf >= threshold else None,
                template_name=template_name,
                source="mock",
            )

        # 2. Real OpenCV template matching
        if not self.has_opencv or frame.image is None:
            return MatchResult(found=False, confidence=0.0, template_name=template_name, source="unavailable")

        tmpl = self._load_template(template_name)
        if tmpl is None:
            return MatchResult(found=False, confidence=0.0, template_name=template_name, source="missing_template")

        # Scale template if window resolution differs from reference
        scale_x = frame.width / float(self.reference_width)
        scale_y = frame.height / float(self.reference_height)
        if abs(scale_x - 1.0) > 0.03 or abs(scale_y - 1.0) > 0.03:
            new_w = max(4, int(round(tmpl.shape[1] * scale_x)))
            new_h = max(4, int(round(tmpl.shape[0] * scale_y)))
            tmpl = cv2.resize(tmpl, (new_w, new_h), interpolation=cv2.INTER_AREA)

        sub, ox, oy = self._crop(frame.image, roi)
        th, tw = tmpl.shape[:2]
        sh, sw = sub.shape[:2]
        if sh < th or sw < tw:
            return MatchResult(found=False, confidence=0.0, template_name=template_name, source="roi_too_small")

        res = cv2.matchTemplate(sub, tmpl, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, max_loc = cv2.minMaxLoc(res)
        conf = float(max_val)
        if conf >= threshold:
            rect = Rect(x=ox + int(max_loc[0]), y=oy + int(max_loc[1]), width=tw, height=th)
            return MatchResult(found=True, confidence=conf, rect=rect, template_name=template_name, source="opencv")
        return MatchResult(found=False, confidence=conf, template_name=template_name, source="opencv")

    def _match_glyph_at_scale(
        self,
        sub_gray: Any,
        ox: int,
        oy: int,
        tmpl_gray0: Any,
        template_name: str,
        scale: float,
        glyph_thresh: float,
    ) -> MatchResult:
        sh, sw = sub_gray.shape[:2]
        th0, tw0 = tmpl_gray0.shape[:2]
        tw = max(8, int(round(tw0 * scale)))
        th = max(8, int(round(th0 * scale)))
        if sh < th or sw < tw:
            return MatchResult(found=False, confidence=0.0, template_name=template_name, source="opencv_glyph")

        gkey = (f"gray:{template_name}", tw, th)
        tgray = self._scaled_template_cache.get(gkey)
        if tgray is None:
            if tw == tw0 and th == th0:
                tgray = tmpl_gray0
            else:
                interp = cv2.INTER_AREA if (tw < tw0 or th < th0) else cv2.INTER_CUBIC
                tgray = cv2.resize(tmpl_gray0, (tw, th), interpolation=interp)
            self._scaled_template_cache[gkey] = tgray

        res = cv2.matchTemplate(sub_gray, tgray, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, max_loc = cv2.minMaxLoc(res)
        conf = float(max_val)
        if conf < glyph_thresh:
            return MatchResult(found=False, confidence=conf, template_name=template_name, source="opencv_glyph")

        mx, my = int(max_loc[0]), int(max_loc[1])
        patch = sub_gray[my : my + th, mx : mx + tw]
        fg_cut = max(145, int(np.percentile(tgray, 72)))
        fg_mask = tgray >= fg_cut
        fg_ratio = float(np.mean(fg_mask))
        if 0.06 <= fg_ratio <= 0.65:
            fg_mean = float(np.mean(patch[fg_mask]))
            bg_mean = float(np.mean(patch[~fg_mask]))
            if fg_mean >= 145.0 and (fg_mean - bg_mean) >= 35.0:
                rect = Rect(x=ox + mx, y=oy + my, width=tw, height=th)
                return MatchResult(
                    found=True,
                    confidence=conf,
                    rect=rect,
                    template_name=template_name,
                    source="opencv_glyph",
                )
        return MatchResult(found=False, confidence=conf, template_name=template_name, source="opencv_glyph")

    def match_template_scaled(
        self,
        frame: Frame,
        template_name: str,
        roi: Rect | None = None,
        threshold: float = 0.65,
        raw_scales: tuple[float, ...] = (1.0, 0.937, 1.067, 0.88, 1.14, 0.80, 0.72, 0.667, 0.58, 1.25, 1.33, 1.50),
        allow_glyph_match: bool = False,
        fast_mode: bool = False,
    ) -> MatchResult:
        """Resolution-agnostic template matcher with per-resolution scale locking for <5ms latency.

        - When `fast_mode=True` (used by real-time auto-pickup), checks ONLY the locked scale (or 1-2
          most likely scales) in a single grayscale/BGR pass (<3-5ms) instead of sweeping 24 scales every tick!
        - Full multi-scale sweep runs automatically on cache miss or when `fast_mode=False`, and locks the
          winning scale into `_preferred_scale_cache` for instant subsequent hits.
        """
        # 1. Mock / unavailable / missing fast-exit
        mock_templates = frame.mock_signals.get("templates", {})
        if template_name in mock_templates or not self.has_opencv or frame.image is None:
            return self.match_template(frame, template_name, roi=roi, threshold=threshold)

        tmpl = self._load_template(template_name)
        if tmpl is None:
            return MatchResult(found=False, confidence=0.0, template_name=template_name, source="missing_template")

        sub, ox, oy = self._crop(frame.image, roi)
        sh, sw = sub.shape[:2]
        th0, tw0 = tmpl.shape[:2]
        pref_key = (template_name, frame.width, frame.height)
        pref = self._preferred_scale_cache.get(pref_key)
        glyph_thresh = max(0.54, threshold - 0.06)

        # 2. Ultra-fast locked-scale path (1 single matchTemplate call = ~1-4ms!)
        if pref is not None:
            pmode, pscale = pref
            if pmode == "glyph" and allow_glyph_match:
                sub_gray = cv2.cvtColor(sub, cv2.COLOR_BGR2GRAY)
                tmpl_gray0 = self._scaled_template_cache.get((f"gray0:{template_name}", tw0, th0))
                if tmpl_gray0 is None:
                    tmpl_gray0 = cv2.cvtColor(tmpl, cv2.COLOR_BGR2GRAY)
                    self._scaled_template_cache[(f"gray0:{template_name}", tw0, th0)] = tmpl_gray0
                hit = self._match_glyph_at_scale(sub_gray, ox, oy, tmpl_gray0, template_name, pscale, glyph_thresh)
                if hit.found or fast_mode:
                    return hit
            else:
                tw = max(8, int(round(tw0 * pscale)))
                th = max(8, int(round(th0 * pscale)))
                if sh >= th and sw >= tw:
                    ckey = (f"raw:{template_name}", tw, th)
                    scaled = self._scaled_template_cache.get(ckey)
                    if scaled is None:
                        scaled = tmpl if (tw == tw0 and th == th0) else cv2.resize(
                            tmpl, (tw, th), interpolation=cv2.INTER_AREA if tw < tw0 else cv2.INTER_CUBIC
                        )
                        self._scaled_template_cache[ckey] = scaled
                    res = cv2.matchTemplate(sub, scaled, cv2.TM_CCOEFF_NORMED)
                    _, max_val, _, max_loc = cv2.minMaxLoc(res)
                    conf = float(max_val)
                    if conf >= threshold:
                        rect = Rect(x=ox + int(max_loc[0]), y=oy + int(max_loc[1]), width=tw, height=th)
                        return MatchResult(found=True, confidence=conf, rect=rect, template_name=template_name, source="opencv_locked")
                    if fast_mode and not allow_glyph_match:
                        return MatchResult(found=False, confidence=conf, template_name=template_name, source="opencv_locked")
                    if fast_mode and allow_glyph_match:
                        sub_gray = cv2.cvtColor(sub, cv2.COLOR_BGR2GRAY)
                        tmpl_gray0 = self._scaled_template_cache.get((f"gray0:{template_name}", tw0, th0))
                        if tmpl_gray0 is None:
                            tmpl_gray0 = cv2.cvtColor(tmpl, cv2.COLOR_BGR2GRAY)
                            self._scaled_template_cache[(f"gray0:{template_name}", tw0, th0)] = tmpl_gray0
                        ghit = self._match_glyph_at_scale(sub_gray, ox, oy, tmpl_gray0, template_name, pscale, glyph_thresh)
                        if ghit.found:
                            self._preferred_scale_cache[pref_key] = ("glyph", pscale)
                        return ghit

        # 3. In fast_mode without a locked scale yet, check only 1-2 most probable scales (native 1.0 + reference ratio)
        if fast_mode:
            ref_s = round(frame.width / float(self.reference_width), 3)
            quick_scales = (1.0,) if abs(ref_s - 1.0) <= 0.03 else (1.0, ref_s)
            if allow_glyph_match:
                sub_gray = cv2.cvtColor(sub, cv2.COLOR_BGR2GRAY)
                tmpl_gray0 = self._scaled_template_cache.get((f"gray0:{template_name}", tw0, th0))
                if tmpl_gray0 is None:
                    tmpl_gray0 = cv2.cvtColor(tmpl, cv2.COLOR_BGR2GRAY)
                    self._scaled_template_cache[(f"gray0:{template_name}", tw0, th0)] = tmpl_gray0
                best_g = MatchResult(found=False, confidence=0.0, template_name=template_name, source="opencv_glyph")
                for s in quick_scales:
                    ghit = self._match_glyph_at_scale(sub_gray, ox, oy, tmpl_gray0, template_name, s, glyph_thresh)
                    if ghit.found:
                        self._preferred_scale_cache[pref_key] = ("glyph", s)
                        return ghit
                    if ghit.confidence > best_g.confidence:
                        best_g = ghit
                return best_g
            return self.match_template(frame, template_name, roi=roi, threshold=threshold)

        # 4. Full multi-scale sweep (runs only on periodic calibration or non-fast tasks)
        fast = self.match_template(frame, template_name, roi=roi, threshold=threshold)
        if fast.found:
            ref_s = round(frame.width / float(self.reference_width), 3)
            self._preferred_scale_cache[pref_key] = ("bgr", ref_s)
            return fast

        best = fast
        for s in raw_scales:
            tw = max(8, int(round(tw0 * s)))
            th = max(8, int(round(th0 * s)))
            if sh < th or sw < tw:
                continue
            cache_key = (f"raw:{template_name}", tw, th)
            scaled = self._scaled_template_cache.get(cache_key)
            if scaled is None:
                if tw == tw0 and th == th0:
                    scaled = tmpl
                else:
                    interp = cv2.INTER_AREA if (tw < tw0 or th < th0) else cv2.INTER_CUBIC
                    scaled = cv2.resize(tmpl, (tw, th), interpolation=interp)
                self._scaled_template_cache[cache_key] = scaled

            res = cv2.matchTemplate(sub, scaled, cv2.TM_CCOEFF_NORMED)
            _, max_val, _, max_loc = cv2.minMaxLoc(res)
            conf = float(max_val)
            if conf >= threshold and conf > best.confidence:
                rect = Rect(x=ox + int(max_loc[0]), y=oy + int(max_loc[1]), width=tw, height=th)
                best = MatchResult(found=True, confidence=conf, rect=rect, template_name=template_name, source="opencv_multiscale")
                self._preferred_scale_cache[pref_key] = ("bgr", s)
                if conf >= min(0.86, threshold + 0.16):
                    return best
            elif not best.found and conf > best.confidence:
                best = MatchResult(found=False, confidence=conf, template_name=template_name, source="opencv_multiscale")

        if best.found or not allow_glyph_match:
            return best

        # Background-invariant bright-glyph grayscale sweep across compact scales
        sub_gray = cv2.cvtColor(sub, cv2.COLOR_BGR2GRAY)
        tmpl_gray0 = self._scaled_template_cache.get((f"gray0:{template_name}", tw0, th0))
        if tmpl_gray0 is None:
            tmpl_gray0 = cv2.cvtColor(tmpl, cv2.COLOR_BGR2GRAY)
            self._scaled_template_cache[(f"gray0:{template_name}", tw0, th0)] = tmpl_gray0
        for s in (1.0, 0.88, 0.75, 0.667, 1.15, 1.33, 0.58, 1.50):
            ghit = self._match_glyph_at_scale(sub_gray, ox, oy, tmpl_gray0, template_name, s, glyph_thresh)
            if ghit.found:
                self._preferred_scale_cache[pref_key] = ("glyph", s)
                return ghit
            if ghit.confidence > best.confidence:
                best = ghit
        return best

    def match_template_multiscale(
        self,
        frame: Frame,
        template_name: str,
        roi: Rect | None = None,
        scales: tuple[float, ...] = (0.85, 1.00, 1.15),
        cc_threshold: float = 0.72,
        sq_threshold: float = 0.45,
    ) -> MatchResult:
        """Multi-scale dual-metric template match (shape CCOEFF_NORMED + color SQDIFF_NORMED).

        Eliminates single-scale zoom misses and rejects monochrome/wrong-color false matches
        on dynamic icons such as the golden fishing bite hook or Tab tool badge.
        """
        mock_templates = frame.mock_signals.get("templates", {})
        if template_name in mock_templates:
            info = mock_templates[template_name]
            if isinstance(info, dict):
                cc = float(info.get("confidence", info.get("cc", 0.95)))
                sq = float(info.get("sq", cc))
                rect_raw = info.get("rect")
                rect = (
                    Rect(*rect_raw)
                    if isinstance(rect_raw, (list, tuple)) and len(rect_raw) == 4
                    else (roi or Rect(frame.width // 2 - 20, frame.height // 2 - 20, 40, 40))
                )
            else:
                cc = float(info) if isinstance(info, (int, float)) else (0.95 if info else 0.0)
                sq = cc
                rect = roi or Rect(frame.width // 2 - 20, frame.height // 2 - 20, 40, 40)
            ok = cc >= cc_threshold and sq >= sq_threshold
            return MatchResult(
                found=ok,
                confidence=cc,
                rect=rect if ok else None,
                template_name=template_name,
                source="mock",
            )

        if not self.has_opencv or frame.image is None:
            return MatchResult(found=False, confidence=0.0, template_name=template_name, source="unavailable")

        tmpl = self._load_template(template_name)
        if tmpl is None:
            return MatchResult(found=False, confidence=0.0, template_name=template_name, source="missing_template")

        sub, ox, oy = self._crop(frame.image, roi)
        sh, sw = sub.shape[:2]
        base_scale_x = frame.width / float(self.reference_width)
        base_scale_y = frame.height / float(self.reference_height)
        th0, tw0 = tmpl.shape[:2]

        best_found: MatchResult | None = None
        best_cc_any = 0.0

        for s in scales:
            tw = max(8, int(round(tw0 * base_scale_x * s)))
            th = max(8, int(round(th0 * base_scale_y * s)))
            if sh < th or sw < tw:
                continue
            cache_key = (template_name, tw, th)
            scaled = self._scaled_template_cache.get(cache_key)
            if scaled is None:
                if tw == tw0 and th == th0:
                    scaled = tmpl
                else:
                    interp = cv2.INTER_AREA if (tw < tw0 or th < th0) else cv2.INTER_CUBIC
                    scaled = cv2.resize(tmpl, (tw, th), interpolation=interp)
                self._scaled_template_cache[cache_key] = scaled

            cc_map = cv2.matchTemplate(sub, scaled, cv2.TM_CCOEFF_NORMED)
            _, max_val, _, max_loc = cv2.minMaxLoc(cc_map)
            cc_score = float(max_val)
            if cc_score > best_cc_any:
                best_cc_any = cc_score
            if cc_score < cc_threshold:
                continue

            lx, ly = int(max_loc[0]), int(max_loc[1])
            patch = sub[ly : ly + th, lx : lx + tw]
            sq_val = float(cv2.matchTemplate(patch, scaled, cv2.TM_SQDIFF_NORMED)[0, 0])
            sq_score = 1.0 - sq_val
            if sq_score < sq_threshold:
                continue

            if best_found is None or cc_score > best_found.confidence:
                best_found = MatchResult(
                    found=True,
                    confidence=cc_score,
                    rect=Rect(x=ox + lx, y=oy + ly, width=tw, height=th),
                    template_name=template_name,
                    source="opencv",
                )

        if best_found is not None:
            return best_found
        return MatchResult(found=False, confidence=best_cc_any, template_name=template_name, source="opencv")

    def detect_bite_fast(
        self,
        frame: Frame,
        template_name: str = "fishing_bite.png",
        roi: Rect | None = None,
        scales: tuple[float, ...] = (0.72, 0.80, 0.88, 0.96, 1.00, 1.08, 1.18, 1.30),
        cc_threshold: float = 0.72,
        sq_threshold: float = 0.58,
    ) -> MatchResult:
        """0.5ms half-res gold pre-filter + 8-scale exact dual-metric bite detector.

        1. Subsamples ROI at 0.5x and filters bright golden hook pixels (`R>=200, G>=150, R-B>=65, G-B>=35`).
           Returns immediately in ~0.5ms on empty water frames with zero template matching!
        2. Runs exact 8-scale CCOEFF_NORMED + SQDIFF_NORMED matching ONLY inside compact merged gold boxes,
           falling back to a 0.5x coarse-to-fine pyramid if bright sunlit sand fills >20% of ROI.
        """
        mock_templates = frame.mock_signals.get("templates", {})
        if template_name in mock_templates:
            return self.match_template_multiscale(
                frame,
                template_name,
                roi=roi,
                scales=scales,
                cc_threshold=cc_threshold,
                sq_threshold=sq_threshold,
            )

        if not self.has_opencv or frame.image is None:
            return MatchResult(found=False, confidence=0.0, template_name=template_name, source="unavailable")

        tmpl = self._load_template(template_name)
        if tmpl is None:
            return MatchResult(found=False, confidence=0.0, template_name=template_name, source="missing_template")

        crop, ox, oy = self._crop(frame.image, roi)
        ch, cw = crop.shape[:2]
        if ch < 16 or cw < 16:
            return MatchResult(found=False, confidence=0.0, template_name=template_name, source="roi_too_small")

        # 1. 0.5ms half-resolution luminous-gold pre-filter
        half_crop = crop[::2, ::2]
        hb = half_crop[:, :, 0].astype(np.int16)
        hg = half_crop[:, :, 1].astype(np.int16)
        hr = half_crop[:, :, 2].astype(np.int16)
        gold_half = (
            (hr >= 200)
            & (hg >= 150)
            & ((hr - hb) >= 65)
            & ((hg - hb) >= 35)
        ).astype(np.uint8) * 255

        if int(cv2.countNonZero(gold_half)) < 8:
            return MatchResult(found=False, confidence=0.0, template_name=template_name, source="opencv_gold_skip")

        base_sx = frame.width / float(self.reference_width)
        base_sy = frame.height / float(self.reference_height)
        th0, tw0 = tmpl.shape[:2]

        # Build & cache all 8 scaled templates + half-res pyramid templates
        scaled_list: list[tuple[float, Any, Any]] = []
        max_dim = 32
        for s in scales:
            tw = max(8, int(round(tw0 * base_sx * s)))
            th = max(8, int(round(th0 * base_sy * s)))
            ckey = (f"bite:{template_name}", tw, th)
            tpl_s = self._scaled_template_cache.get(ckey)
            if tpl_s is None:
                if tw == tw0 and th == th0:
                    tpl_s = np.ascontiguousarray(tmpl)
                else:
                    interp = cv2.INTER_AREA if (tw < tw0 or th < th0) else cv2.INTER_CUBIC
                    tpl_s = np.ascontiguousarray(cv2.resize(tmpl, (tw, th), interpolation=interp))
                self._scaled_template_cache[ckey] = tpl_s
            hkey = (f"bite_h:{template_name}", max(5, tw // 2), max(5, th // 2))
            tpl_h = self._scaled_template_cache.get(hkey)
            if tpl_h is None:
                tpl_h = np.ascontiguousarray(
                    cv2.resize(tpl_s, (max(5, tw // 2), max(5, th // 2)), interpolation=cv2.INTER_AREA)
                )
                self._scaled_template_cache[hkey] = tpl_h
            max_dim = max(max_dim, tw, th)
            scaled_list.append((s, tpl_s, tpl_h))

        def _match_in_sub(sub_img: Any, sx: int, sy: int, best_hit: MatchResult | None, best_cc: float) -> tuple[MatchResult | None, float]:
            sh, sw = sub_img.shape[:2]
            for _, tpl_s, _ in scaled_list:
                th, tw = tpl_s.shape[:2]
                if sh < th or sw < tw:
                    continue
                cc_map = cv2.matchTemplate(sub_img, tpl_s, cv2.TM_CCOEFF_NORMED)
                _, max_val, _, max_loc = cv2.minMaxLoc(cc_map)
                cc_score = float(max_val)
                if cc_score > best_cc:
                    best_cc = cc_score
                if cc_score < cc_threshold:
                    continue
                lx, ly = int(max_loc[0]), int(max_loc[1])
                patch = sub_img[ly : ly + th, lx : lx + tw]
                sq_val = float(cv2.matchTemplate(patch, tpl_s, cv2.TM_SQDIFF_NORMED)[0, 0])
                sq_score = 1.0 - sq_val
                if sq_score < sq_threshold:
                    continue
                if best_hit is None or cc_score > best_hit.confidence:
                    best_hit = MatchResult(
                        found=True,
                        confidence=cc_score,
                        rect=Rect(x=sx + lx, y=sy + ly, width=tw, height=th),
                        template_name=template_name,
                        source="opencv_gold_fast",
                    )
            return best_hit, best_cc

        gold_dil = cv2.dilate(gold_half, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (15, 15)))
        num_g, _, stats_g, _ = cv2.connectedComponentsWithStats(gold_dil)
        pad = max_dim + 12
        boxes: list[tuple[int, int, int, int]] = []
        for lbl in range(1, num_g):
            gx, gy, gw, gh = int(stats_g[lbl, 0]), int(stats_g[lbl, 1]), int(stats_g[lbl, 2]), int(stats_g[lbl, 3])
            if int(cv2.countNonZero(gold_half[gy : gy + gh, gx : gx + gw])) < 8:
                continue
            x0 = max(0, gx * 2 - pad)
            y0 = max(0, gy * 2 - pad)
            x1 = min(cw, (gx + gw) * 2 + pad)
            y1 = min(ch, (gy + gh) * 2 + pad)
            boxes.append((x0, y0, x1, y1))

        if not boxes:
            return MatchResult(found=False, confidence=0.0, template_name=template_name, source="opencv_gold_skip")

        merged: list[list[int]] = []
        for x0, y0, x1, y1 in sorted(boxes):
            placed = False
            for mb in merged:
                if x0 <= mb[2] and x1 >= mb[0] and y0 <= mb[3] and y1 >= mb[1]:
                    mb[0] = min(mb[0], x0)
                    mb[1] = min(mb[1], y0)
                    mb[2] = max(mb[2], x1)
                    mb[3] = max(mb[3], y1)
                    placed = True
                    break
            if not placed:
                merged.append([x0, y0, x1, y1])

        total_area = sum((b[2] - b[0]) * (b[3] - b[1]) for b in merged)
        best_hit: MatchResult | None = None
        best_cc = 0.0
        if total_area <= int(cw * ch * 0.22) and len(merged) <= 10:
            for x0, y0, x1, y1 in merged:
                best_hit, best_cc = _match_in_sub(crop[y0:y1, x0:x1], ox + x0, oy + y0, best_hit, best_cc)
            if best_hit is not None:
                return best_hit
            return MatchResult(found=False, confidence=best_cc, template_name=template_name, source="opencv_gold_fast")

        # 2. Coarse-to-fine 0.5x pyramid fallback when bright golden sand covers >22% of ROI
        crop_half = cv2.resize(crop, (max(8, cw // 2), max(8, ch // 2)), interpolation=cv2.INTER_AREA)
        peaks: list[tuple[float, int, int]] = []
        coarse_thresh = cc_threshold - 0.16
        for _, _, tpl_h in scaled_list:
            th, tw = tpl_h.shape[:2]
            if crop_half.shape[0] < th or crop_half.shape[1] < tw:
                continue
            cc_h = cv2.matchTemplate(crop_half, tpl_h, cv2.TM_CCOEFF_NORMED)
            _, mv, _, ml = cv2.minMaxLoc(cc_h)
            if float(mv) >= coarse_thresh:
                peaks.append((float(mv), int(ml[0]) * 2, int(ml[1]) * 2))
        peaks.sort(key=lambda item: item[0], reverse=True)
        chosen: list[tuple[int, int]] = []
        for _, px, py in peaks:
            if all(abs(px - cx0) > 24 or abs(py - cy0) > 24 for cx0, cy0 in chosen):
                chosen.append((px, py))
                if len(chosen) >= 4:
                    break
        for px, py in chosen:
            x0 = max(0, px - pad)
            y0 = max(0, py - pad)
            x1 = min(cw, px + max_dim + pad)
            y1 = min(ch, py + max_dim + pad)
            best_hit, best_cc = _match_in_sub(crop[y0:y1, x0:x1], ox + x0, oy + y0, best_hit, best_cc)
        if best_hit is not None:
            return best_hit
        return MatchResult(found=False, confidence=best_cc, template_name=template_name, source="opencv_gold_coarse")

    def snapshot_hud_patch(self, frame: Frame, roi: Rect) -> Any:
        """Capture a grayscale reference snapshot of a HUD strip (e.g. bottom-right idle tool bar)."""
        if not self.has_opencv or frame.image is None:
            return None
        sub, _, _ = self._crop(frame.image, roi)
        if sub.size == 0 or sub.shape[0] < 12 or sub.shape[1] < 12:
            return None
        return np.ascontiguousarray(cv2.cvtColor(sub, cv2.COLOR_BGR2GRAY))

    def compare_hud_patch(self, frame: Frame, roi: Rect, ref_patch: Any) -> float:
        """Return normalized correlation [0..1] between current HUD ROI and a saved idle HUD snapshot."""
        if ref_patch is None or not self.has_opencv or frame.image is None:
            return 0.0
        sub, _, _ = self._crop(frame.image, roi)
        if sub.size == 0:
            return 0.0
        gray = cv2.cvtColor(sub, cv2.COLOR_BGR2GRAY)
        if gray.shape != ref_patch.shape:
            gray = cv2.resize(gray, (ref_patch.shape[1], ref_patch.shape[0]), interpolation=cv2.INTER_AREA)
        res = cv2.matchTemplate(gray, ref_patch, cv2.TM_CCOEFF_NORMED)
        return float(res[0, 0])

    def detect_catch_dialogue_bubble(self, frame: Frame) -> bool:
        """Zero-template detector for Petit Planet's warm cream new-fish catch dialogue bubble."""
        if "catch_dialogue" in frame.mock_signals:
            return bool(frame.mock_signals["catch_dialogue"])
        if not self.has_opencv or frame.image is None:
            return False
        h, w = frame.image.shape[:2]
        if w < 320 or h < 240:
            return False
        x1, y1 = int(w * 0.30), int(h * 0.76)
        x2, y2 = int(w * 0.70), int(h * 0.92)
        sub = frame.image[y1:y2, x1:x2]
        if sub.size == 0:
            return False
        b = sub[:, :, 0].astype(np.int16)
        g = sub[:, :, 1].astype(np.int16)
        r = sub[:, :, 2].astype(np.int16)
        cream = (r >= 215) & (g >= 200) & (b >= 165) & ((r - b) >= 12) & ((r - b) <= 75)
        return float(np.mean(cream)) >= 0.42

    def detect_taut_red_line(
        self,
        frame: Frame,
        roi: Rect | None = None,
        *,
        ignore_segments: Iterable[tuple[int, int, int, int]] = (),
        bg_model: ReelBackgroundModel | None = None,
    ) -> tuple[int, int, int, int] | None:
        """3-Tier ocean-calibrated geometric detector for Petit Planet's taut thin red fishing line.

        - Tier 1 (Vivid red: day/sunset/night): High H[166..179], Pure H[0..2], Warm ACES H[3..8].
        - Tier 2 (Bright AA red over sunlit teal water & sea foam): lower S[75..110], high V>=165.
        - Tier 3 (Cool cyan-ocean-blended crimson/magenta): H[146..165], S>=85, V>=165, R-G>=50.
        - Continuous redness Top-Hat (`R - max(G,B)`, 11x11 ellipse) strips 2D sunset pink beach
          & red outfit blobs BEFORE HoughLinesP so real ocean lines are never starved out.
        - Evaluates top 12 Hough candidates with peak-centered cross-section thinness, two-sided
          continuous redness-ridge contrast (>=45), flank isolation, 9-bin continuity, optional
          camera-aligned `ReelBackgroundModel` subtraction, and static white-lift segment exclusion.
        """
        if "taut_red_line" in frame.mock_signals:
            sig = frame.mock_signals["taut_red_line"]
            if not sig:
                return None
            if isinstance(sig, (list, tuple)) and len(sig) == 4:
                return (int(sig[0]), int(sig[1]), int(sig[2]), int(sig[3]))
            return (
                int(frame.width * 0.34),
                int(frame.height * 0.36),
                int(frame.width * 0.56),
                int(frame.height * 0.48),
            )
        if "red_line_ratio" in frame.mock_signals:
            ratio = float(frame.mock_signals["red_line_ratio"])
            if ratio >= 0.0022:
                return (
                    int(frame.width * 0.34),
                    int(frame.height * 0.36),
                    int(frame.width * 0.56),
                    int(frame.height * 0.48),
                )
            return None

        if not self.has_opencv or frame.image is None:
            return None

        sub, ox, oy = self._crop(frame.image, roi)
        rh, rw = sub.shape[:2]
        if rw < 40 or rh < 40:
            return None

        hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
        # Tier 1: Vivid red (day/sunset/night, including Unity URP ACES warm H=3..8)
        mask_high_vivid = cv2.inRange(hsv, np.array((166, 110, 140), dtype=np.uint8), np.array((179, 255, 255), dtype=np.uint8))
        mask_pure_vivid = cv2.inRange(hsv, np.array((0, 130, 150), dtype=np.uint8), np.array((2, 255, 255), dtype=np.uint8))
        mask_warm_vivid = cv2.inRange(hsv, np.array((3, 185, 180), dtype=np.uint8), np.array((8, 255, 255), dtype=np.uint8))
        # Tier 2: Thin anti-aliased bright red over sunlit teal water & white surf foam
        mask_high_aa = cv2.inRange(hsv, np.array((170, 75, 165), dtype=np.uint8), np.array((179, 255, 255), dtype=np.uint8))
        mask_pure_aa = cv2.inRange(hsv, np.array((0, 95, 180), dtype=np.uint8), np.array((2, 255, 255), dtype=np.uint8))
        # Tier 3: Thin crimson/magenta line alpha-blended over cyan-blue ocean water
        mask_cool_hsv = cv2.inRange(hsv, np.array((146, 85, 165), dtype=np.uint8), np.array((165, 255, 255), dtype=np.uint8))

        raw_core_mask = cv2.bitwise_or(cv2.bitwise_or(mask_high_vivid, mask_pure_vivid), mask_warm_vivid)
        raw_core_mask = cv2.bitwise_or(raw_core_mask, cv2.bitwise_or(mask_high_aa, mask_pure_aa))

        scale = frame.width / 1280.0
        min_pixels = max(50, int(round(60 * scale * scale)))
        if int(cv2.countNonZero(cv2.bitwise_or(raw_core_mask, mask_cool_hsv))) < min_pixels:
            return None

        b_ch = sub[:, :, 0].astype(np.int16)
        g_ch = sub[:, :, 1].astype(np.int16)
        r_ch = sub[:, :, 2].astype(np.int16)
        mask_cool_crimson = cv2.bitwise_and(mask_cool_hsv, ((r_ch - g_ch) >= 50).astype(np.uint8) * 255)
        raw_red_mask = cv2.bitwise_or(raw_core_mask, mask_cool_crimson)
        if int(cv2.countNonZero(raw_red_mask)) < min_pixels:
            return None

        # Optional camera-aligned static redness baseline subtraction
        if bg_model is not None:
            aligned_bg = bg_model.aligned_bg(frame)
            if aligned_bg is not None:
                bg_red, bg_rg, b_rect = aligned_bg
                bx_off = ox - b_rect.left
                by_off = oy - b_rect.top
                if bx_off >= 0 and by_off >= 0 and (bx_off + rw) <= b_rect.width and (by_off + rh) <= b_rect.height:
                    r_u8, g_u8, b_u8 = sub[:, :, 2], sub[:, :, 1], sub[:, :, 0]
                    red_pos_u8 = cv2.subtract(r_u8, cv2.max(g_u8, b_u8))
                    delta_red = cv2.subtract(red_pos_u8, bg_red[by_off : by_off + rh, bx_off : bx_off + rw])
                    delta_ok = delta_red >= bg_model.MIN_DELTA_RED
                    if int(cv2.countNonZero(mask_cool_crimson)) > 0:
                        rg_pos_u8 = cv2.subtract(r_u8, g_u8)
                        delta_rg = cv2.subtract(rg_pos_u8, bg_rg[by_off : by_off + rh, bx_off : bx_off + rw])
                        delta_ok = delta_ok | ((mask_cool_crimson > 0) & (delta_rg >= bg_model.MIN_DELTA_RED))
                    raw_red_mask = cv2.bitwise_and(raw_red_mask, delta_ok.astype(np.uint8) * 255)
                    if int(cv2.countNonZero(raw_red_mask)) < min_pixels:
                        return None

        # Continuous redness Top-Hat strips large solid 2D pink/red sand, roofs, and outfits!
        redness = r_ch - np.maximum(g_ch, b_ch)
        redness_u8 = np.clip(redness + 128, 0, 255).astype(np.uint8)
        th_sz = max(9, int(round(11 * scale)) | 1)
        tophat_kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (th_sz, th_sz))
        red_tophat = cv2.morphologyEx(redness_u8, cv2.MORPH_TOPHAT, tophat_kernel)
        red_mask = cv2.bitwise_and(raw_red_mask, (red_tophat >= 28).astype(np.uint8) * 255)
        if int(cv2.countNonZero(red_mask)) < min_pixels:
            return None

        # Chebyshev-safe minLineLength=55*scale so 45-degree close-range lines (75..113px) are kept!
        hough_min_len = max(42, int(round(55.0 * scale)))
        min_euclid_len = max(58.0, 75.0 * scale)
        max_gap = max(12, int(round(16.0 * scale)))
        dilated = cv2.dilate(red_mask, np.ones((3, 3), dtype=np.uint8), iterations=1)
        lines = cv2.HoughLinesP(
            dilated,
            rho=1,
            theta=math.pi / 180.0,
            threshold=max(18, int(round(22 * scale))),
            minLineLength=hough_min_len,
            maxLineGap=max_gap,
        )
        if lines is None or len(lines) == 0:
            return None

        candidates = sorted(
            (
                (math.hypot(int(seg[2]) - int(seg[0]), int(seg[3]) - int(seg[1])), (int(seg[0]), int(seg[1]), int(seg[2]), int(seg[3])))
                for seg in np.asarray(lines).reshape(-1, 4)
            ),
            reverse=True,
        )
        ignored = tuple(ignore_segments)
        ys: Any = None
        xs: Any = None
        checked = 0
        max_probe = max(8, int(round(11 * scale)))
        max_median_width = max(5.5, 6.5 * scale)
        flank_ds = tuple(max(4, int(round(d * scale))) for d in (7, 9, 12))

        for best_len, (x1, y1, x2, y2) in candidates:
            if best_len < min_euclid_len or checked >= 12:
                break
            global_seg = (int(ox + x1), int(oy + y1), int(ox + x2), int(oy + y2))
            if ignored and any(segments_match_static_bg(global_seg, bg) for bg in ignored):
                continue
            checked += 1

            ux = (x2 - x1) / best_len
            uy = (y2 - y1) / best_len
            nx, ny = -uy, ux

            sample_n = 40
            widths: list[int] = []
            ridges: list[float] = []
            hits = 0
            flank_red_hits = 0
            for i in range(sample_n):
                frac = (i + 0.5) / sample_n
                cx = x1 + (x2 - x1) * frac
                cy = y1 + (y2 - y1) * frac
                if not (0 <= int(round(cx)) < rw and 0 <= int(round(cy)) < rh):
                    continue
                found_pt = False
                center_red = -999
                peak_d = 0
                for d in (0, -1, 1, -2, 2):
                    px = int(round(cx + nx * d))
                    py = int(round(cy + ny * d))
                    if 0 <= px < rw and 0 <= py < rh:
                        rv = int(redness[py, px])
                        if rv > center_red:
                            center_red = rv
                            peak_d = d
                        if red_mask[py, px] > 0:
                            found_pt = True
                if not found_pt:
                    continue
                hits += 1
                pcx = cx + nx * peak_d
                pcy = cy + ny * peak_d
                w_count = 1
                for sign in (1, -1):
                    for step in range(1, max_probe):
                        px = int(round(pcx + nx * step * sign))
                        py = int(round(pcy + ny * step * sign))
                        if 0 <= px < rw and 0 <= py < rh and red_mask[py, px] > 0:
                            w_count += 1
                        else:
                            break
                widths.append(w_count)

                pos_flank: list[int] = []
                neg_flank: list[int] = []
                for fd in flank_ds:
                    px = int(round(pcx + nx * fd))
                    py = int(round(pcy + ny * fd))
                    if 0 <= px < rw and 0 <= py < rh:
                        if red_mask[py, px] > 0:
                            flank_red_hits += 1
                        pos_flank.append(int(redness[py, px]))
                    px = int(round(pcx - nx * fd))
                    py = int(round(pcy - ny * fd))
                    if 0 <= px < rw and 0 <= py < rh:
                        if red_mask[py, px] > 0:
                            flank_red_hits += 1
                        neg_flank.append(int(redness[py, px]))
                if pos_flank and neg_flank:
                    ridges.append(
                        min(center_red - float(np.median(pos_flank)), center_red - float(np.median(neg_flank)))
                    )

            if hits < 26 or not widths or not ridges:
                continue
            if float(np.median(widths)) > max_median_width:
                continue
            if (flank_red_hits / max(1, hits * 6)) > 0.18:
                continue
            if float(np.median(ridges)) < 45.0:
                continue

            if ys is None or xs is None:
                ys, xs = np.nonzero(red_mask)
            if xs.size == 0:
                return None
            dx = xs.astype(np.float32) - float(x1)
            dy = ys.astype(np.float32) - float(y1)
            proj = dx * ux + dy * uy
            perp = np.abs(dx * nx + dy * ny)
            near = (perp <= max(5.5, 6.0 * scale)) & (proj >= 0.0) & (proj <= best_len)
            near_proj = proj[near]
            if near_proj.size < 25:
                continue
            bin_idx = np.clip((near_proj / best_len * 9).astype(np.intp), 0, 8)
            counts = np.bincount(bin_idx, minlength=9)
            short_seg = best_len < (130.0 * scale)
            min_bin_px = 4 if short_seg else 5
            min_active_bins = 6 if short_seg else 4
            if int(np.sum(counts >= min_bin_px)) < min_active_bins:
                continue
            return global_seg

        return None

    def hsv_color_ratio(
        self,
        frame: Frame,
        roi: Rect | None,
        lower_hsv: tuple[int, int, int],
        upper_hsv: tuple[int, int, int],
        signal_key: str | None = None,
    ) -> float:
        """Compute fraction [0.0..1.0] of pixels inside ROI matching an HSV color band."""
        if signal_key and signal_key in frame.mock_signals:
            return float(frame.mock_signals[signal_key])
        if not self.has_opencv or frame.image is None:
            return 0.0
        sub, _, _ = self._crop(frame.image, roi)
        hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
        mask = cv2.inRange(hsv, np.array(lower_hsv, dtype=np.uint8), np.array(upper_hsv, dtype=np.uint8))
        total = mask.size
        if total <= 0:
            return 0.0
        return float(np.count_nonzero(mask)) / float(total)

    def motion_score(
        self,
        prev_frame: Frame | None,
        curr_frame: Frame,
        roi: Rect | None = None,
    ) -> float:
        """Compute mean absolute grayscale pixel delta between two frames inside ROI."""
        if "motion_score" in curr_frame.mock_signals:
            return float(curr_frame.mock_signals["motion_score"])
        if (
            prev_frame is None
            or not self.has_opencv
            or prev_frame.image is None
            or curr_frame.image is None
        ):
            return 0.0
        sub_prev, _, _ = self._crop(prev_frame.image, roi)
        sub_curr, _, _ = self._crop(curr_frame.image, roi)
        if sub_prev.shape != sub_curr.shape:
            return 0.0
        g_prev = cv2.cvtColor(sub_prev, cv2.COLOR_BGR2GRAY)
        g_curr = cv2.cvtColor(sub_curr, cv2.COLOR_BGR2GRAY)
        diff = cv2.absdiff(g_prev, g_curr)
        return float(np.mean(diff))

    def read_text(self, frame: Frame, roi: Rect | None = None) -> str:
        """Read text via RapidOCR (if installed) or Frame.mock_signals['ocr_text']."""
        if "ocr_text" in frame.mock_signals:
            return str(frame.mock_signals["ocr_text"])
        if not self.has_opencv or self._ocr_engine is None or frame.image is None:
            return ""
        sub, _, _ = self._crop(frame.image, roi)
        try:
            result, _ = self._ocr_engine(sub)
            if not result:
                return ""
            return " ".join(str(item[1]) for item in result if len(item) >= 2)
        except Exception:
            return ""

    @staticmethod
    def _norm_ocr_text(text: str) -> str:
        low = str(text or "").strip().lower().replace("đ", "d")
        decomposed = unicodedata.normalize("NFD", low)
        return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")

    def find_text_box(
        self,
        frame: Frame,
        keywords: tuple[str, ...] | list[str],
        roi: Rect | None = None,
        exact_only: bool = False,
        min_score: float = 0.55,
    ) -> MatchResult:
        """Locate an on-screen UI button/banner by OCR text (Vietnamese diacritic-tolerant)."""
        clean_kws = [self._norm_ocr_text(k) for k in keywords if str(k).strip()]
        if not clean_kws:
            return MatchResult(found=False, confidence=0.0, template_name="ocr_box", source="empty")

        def _matches_kw(norm_txt: str, kw: str) -> bool:
            if not kw:
                return False
            if exact_only:
                return norm_txt == kw
            if kw.isascii() and len(kw) <= 3 and kw.isalpha():
                return re.search(rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z0-9])", norm_txt) is not None
            return norm_txt == kw or (kw in norm_txt and len(norm_txt) <= len(kw) + 28)

        # 1. Mock signal pathway for tests
        mock_boxes = frame.mock_signals.get("ocr_boxes")
        if isinstance(mock_boxes, list):
            for entry in mock_boxes:
                if not isinstance(entry, dict):
                    continue
                raw_txt = str(entry.get("text", "")).strip()
                norm_txt = self._norm_ocr_text(raw_txt)
                score = float(entry.get("confidence", 0.92))
                rect_raw = entry.get("rect")
                if not norm_txt or score < min_score or not (isinstance(rect_raw, (list, tuple)) and len(rect_raw) == 4):
                    continue
                if any(_matches_kw(norm_txt, kw) for kw in clean_kws):
                    return MatchResult(
                        found=True,
                        confidence=score,
                        rect=Rect(*rect_raw),
                        template_name=f"ocr:{raw_txt}",
                        source="mock_ocr",
                    )
            return MatchResult(found=False, confidence=0.0, template_name="ocr_box", source="mock_ocr")

        if not self.has_opencv or self._ocr_engine is None or frame.image is None:
            return MatchResult(found=False, confidence=0.0, template_name="ocr_box", source="unavailable")

        sub, ox, oy = self._crop(frame.image, roi)
        if sub.size == 0:
            return MatchResult(found=False, confidence=0.0, template_name="ocr_box", source="roi_too_small")

        try:
            result, _ = self._ocr_engine(sub)
        except Exception:
            return MatchResult(found=False, confidence=0.0, template_name="ocr_box", source="ocr_error")
        if not result:
            return MatchResult(found=False, confidence=0.0, template_name="ocr_box", source="ocr")

        best: MatchResult | None = None
        for item in result:
            if len(item) < 2:
                continue
            poly, raw_text = item[0], str(item[1]).strip()
            score = float(item[2]) if len(item) >= 3 else 0.85
            norm_txt = self._norm_ocr_text(raw_text)
            if not norm_txt or score < min_score:
                continue
            if not any(_matches_kw(norm_txt, kw) for kw in clean_kws):
                continue
            try:
                xs = [int(round(float(p[0]))) for p in poly]
                ys = [int(round(float(p[1]))) for p in poly]
                x1, x2 = min(xs), max(xs)
                y1, y2 = min(ys), max(ys)
                bw, bh = max(8, x2 - x1), max(8, y2 - y1)
                rect = Rect(x=ox + x1, y=oy + y1, width=bw, height=bh)
            except Exception:
                continue
            rank_score = score + (0.15 if any(norm_txt == kw for kw in clean_kws) else 0.0)
            if best is None or rank_score > best.confidence:
                best = MatchResult(
                    found=True,
                    confidence=min(0.99, rank_score),
                    rect=rect,
                    template_name=f"ocr:{raw_text}",
                    source="ocr",
                )
        if best is not None:
            return best
        return MatchResult(found=False, confidence=0.0, template_name="ocr_box", source="ocr")

    def detect_red_fishing_line(
        self,
        frame: Frame,
        roi: Rect | None = None,
    ) -> float:
        """Detect glowing red fishing line tension in Petit Planet (thin bright-red line over water).

        Checks both HSV red wrap-around bands (H: 0..10 and 170..179) with high saturation & value
        to ignore dull brown/pink scenery while catching the bright red warning line accurately.
        """
        if "red_line_ratio" in frame.mock_signals:
            return float(frame.mock_signals["red_line_ratio"])
        if "tension_ratio" in frame.mock_signals:
            return float(frame.mock_signals["tension_ratio"])
        if not self.has_opencv or frame.image is None:
            return 0.0
        sub, _, _ = self._crop(frame.image, roi)
        if sub.size == 0:
            return 0.0
        hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
        mask1 = cv2.inRange(hsv, np.array((0, 165, 165), dtype=np.uint8), np.array((10, 255, 255), dtype=np.uint8))
        mask2 = cv2.inRange(hsv, np.array((170, 165, 165), dtype=np.uint8), np.array((179, 255, 255), dtype=np.uint8))
        mask = cv2.bitwise_or(mask1, mask2)
        # Remove isolated 1px speckles while preserving thin glowing line segments
        kernel = np.ones((2, 2), dtype=np.uint8)
        cleaned = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel)
        return float(np.count_nonzero(cleaned)) / float(cleaned.size)

    def detect_fish_shadow(
        self,
        frame: Frame,
        roi: Rect | None = None,
        min_area_ratio: float = 0.00025,
        max_area_ratio: float = 0.055,
    ) -> MatchResult:
        """Detect a dark fish silhouette inside the water ROI.

        Uses local brightness contrast (water background minus smoothed luminance) so it adapts
        to daytime, sunset, and night lighting on Petit Planet.
        """
        if "fish_shadow" in frame.mock_signals:
            info = frame.mock_signals["fish_shadow"]
            if not info:
                return MatchResult(found=False, confidence=0.0, template_name="fish_shadow", source="mock")
            if isinstance(info, dict):
                rect_raw = info.get("rect", [640, 360, 70, 32])
                conf = float(info.get("confidence", 0.9))
                return MatchResult(
                    found=True,
                    confidence=conf,
                    rect=Rect(*rect_raw),
                    template_name="fish_shadow",
                    source="mock",
                )
            cx = frame.width // 2
            cy = int(frame.height * 0.42)
            return MatchResult(
                found=True,
                confidence=0.9,
                rect=Rect(cx - 35, cy - 16, 70, 32),
                template_name="fish_shadow",
                source="mock",
            )

        if not self.has_opencv or frame.image is None:
            return MatchResult(found=False, confidence=0.0, template_name="fish_shadow", source="unavailable")

        # Try 4-branch all-lighting ocean/fish-shadow detector first (noon, teal, gold, dusk, night-rim)
        adv = _cv_detect_fish_shadows(frame.image, target_quality="all")
        if adv:
            top = adv[0]
            bx, by, bw, bh = top.box
            return MatchResult(
                found=True,
                confidence=round(min(0.99, 0.72 + min(top.peak_contrast, 40.0) / 150.0), 3),
                rect=Rect(x=bx, y=by, width=bw, height=bh),
                template_name="fish_shadow",
                source=f"opencv_{top.source}",
            )

        sub, ox, oy = self._crop(frame.image, roi)
        h, w = sub.shape[:2]
        roi_area = float(h * w)
        if roi_area < 400:
            return MatchResult(found=False, confidence=0.0, template_name="fish_shadow", source="roi_too_small")

        # Keep only water-like pixels (blue/cyan/teal/shallow-aqua hues, moderate brightness) to exclude land/grass
        hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
        water_mask = cv2.inRange(hsv, np.array((62, 18, 35), dtype=np.uint8), np.array((140, 255, 255), dtype=np.uint8))

        gray = cv2.cvtColor(sub, cv2.COLOR_BGR2GRAY)
        blurred = cv2.GaussianBlur(gray, (5, 5), 0)
        # Local background brightness (large blur) minus pixel brightness highlights dark silhouettes
        local_bg = cv2.GaussianBlur(gray, (51, 51), 0)
        dark_diff = cv2.subtract(local_bg, blurred)
        _, dark_mask = cv2.threshold(dark_diff, 15, 255, cv2.THRESH_BINARY)

        # Restrict shadow candidates to pixels surrounded by water
        dilated_water = cv2.dilate(water_mask, np.ones((15, 15), dtype=np.uint8), iterations=1)
        candidates = cv2.bitwise_and(dark_mask, dilated_water)
        candidates = cv2.morphologyEx(candidates, cv2.MORPH_CLOSE, np.ones((5, 5), dtype=np.uint8))
        candidates = cv2.morphologyEx(candidates, cv2.MORPH_OPEN, np.ones((3, 3), dtype=np.uint8))

        contours, _ = cv2.findContours(candidates, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        best_score = 0.0
        best_rect: Rect | None = None
        center_x, center_y = w / 2.0, h / 2.0

        for cnt in contours:
            area = float(cv2.contourArea(cnt))
            area_ratio = area / roi_area
            if area_ratio < min_area_ratio or area_ratio > max_area_ratio:
                continue
            bx, by, bw, bh = cv2.boundingRect(cnt)
            aspect = max(bw, bh) / float(max(1, min(bw, bh)))
            if aspect > 5.5:
                continue
            # Prefer prominent silhouettes nearer the center of the water view
            dist = (((bx + bw / 2.0) - center_x) ** 2 + ((by + bh / 2.0) - center_y) ** 2) ** 0.5
            max_dist = (center_x**2 + center_y**2) ** 0.5 or 1.0
            centrality = max(0.2, 1.0 - (dist / max_dist))
            score = min(0.99, (area_ratio / max_area_ratio) * 3.0 + centrality * 0.65)
            if score > best_score:
                best_score = score
                best_rect = Rect(x=ox + int(bx), y=oy + int(by), width=int(bw), height=int(bh))

        if best_rect is not None:
            return MatchResult(
                found=True,
                confidence=round(best_score, 3),
                rect=best_rect,
                template_name="fish_shadow",
                source="opencv",
            )
        return MatchResult(found=False, confidence=0.0, template_name="fish_shadow", source="opencv")

    def segment_open_water(self, frame: Frame) -> Any:
        """Segment open ocean/pond water mask (cacheable across locked aiming frames)."""
        if not self.has_opencv or frame.image is None:
            return None
        return _cv_segment_open_water(frame.image)

    def detect_fish_shadows_full(
        self,
        frame: Frame,
        *,
        ocean_mask: Any | None = None,
        exclude_xy: tuple[float, float] | None = None,
        target_quality: str = "gold_priority",
    ) -> list[FishShadowCandidate]:
        """Return ranked all-lighting fish shadow candidates (`is_gold` prioritized per policy)."""
        out: list[FishShadowCandidate] = []
        if "golden_fish_shadow" in frame.mock_signals:
            info = frame.mock_signals["golden_fish_shadow"]
            if info:
                rect_raw = info.get("rect", [640, 340, 72, 34]) if isinstance(info, dict) else [640, 340, 72, 34]
                x, y, bw, bh = [int(v) for v in rect_raw]
                out.append(
                    FishShadowCandidate(
                        cx=x + bw / 2.0, cy=y + bh / 2.0, area_px=bw * bh,
                        peak_contrast=35.0, box=(x, y, bw, bh),
                        dist_to_player=math.hypot((x + bw / 2.0) - frame.width * 0.5, (y + bh / 2.0) - frame.height * 0.58),
                        is_gold=True, source="mock_gold",
                    )
                )
        if "fish_shadow" in frame.mock_signals:
            info = frame.mock_signals["fish_shadow"]
            if info:
                rect_raw = info.get("rect", [640, 360, 70, 32]) if isinstance(info, dict) else [640, 360, 70, 32]
                x, y, bw, bh = [int(v) for v in rect_raw]
                out.append(
                    FishShadowCandidate(
                        cx=x + bw / 2.0, cy=y + bh / 2.0, area_px=bw * bh,
                        peak_contrast=22.0, box=(x, y, bw, bh),
                        dist_to_player=math.hypot((x + bw / 2.0) - frame.width * 0.5, (y + bh / 2.0) - frame.height * 0.58),
                        is_gold=False, source="mock",
                    )
                )
        if out or ("fish_shadow" in frame.mock_signals) or ("golden_fish_shadow" in frame.mock_signals):
            from .fishing_cv import select_fish_candidates

            return select_fish_candidates(out, target_quality)

        if not self.has_opencv or frame.image is None:
            return []
        return _cv_detect_fish_shadows(
            frame.image,
            ocean_mask=ocean_mask,
            exclude_xy=exclude_xy,
            target_quality=target_quality,
        )

    def detect_cast_reticle(
        self,
        frame: Frame,
        *,
        hint_xy: tuple[int, int] | None = None,
    ) -> CastReticle | None:
        """Detect Petit Planet's held-LMB aiming ring ('hit' solid / 'miss' dashed / 'red' dry land)."""
        if "cast_reticle" in frame.mock_signals:
            sig = frame.mock_signals["cast_reticle"]
            if not sig:
                return None
            if isinstance(sig, dict):
                return CastReticle(
                    state=str(sig.get("state", "miss")),
                    cx=int(sig.get("cx", frame.width // 2)),
                    cy=int(sig.get("cy", int(frame.height * 0.45))),
                    score=float(sig.get("score", 0.9)),
                    coverage=float(sig.get("coverage", 0.92 if sig.get("state") == "hit" else 0.55)),
                    transitions=int(sig.get("transitions", 2 if sig.get("state") == "hit" else 18)),
                    inner_bright=int(sig.get("inner_bright", 200)),
                )
            return None
        if not self.has_opencv or frame.image is None:
            return None
        return _cv_detect_cast_reticle(frame.image, hint_xy=hint_xy)

    def detect_collectible_target(
        self,
        frame: Frame,
        roi: Rect | None = None,
        min_area_ratio: float = 0.00025,
        max_area_ratio: float = 0.015,
    ) -> MatchResult:
        """Detect prominent bright sparkle / glowing collectible highlights on the ground ahead.

        Used by Beachcombing and HomeGather to gently steer toward nearby shells, drifting stars,
        or glowing drops that sit slightly left/right of the recorded path.
        """
        if "collectible_target" in frame.mock_signals:
            info = frame.mock_signals["collectible_target"]
            if not info:
                return MatchResult(found=False, confidence=0.0, template_name="collectible", source="mock")
            if isinstance(info, dict):
                rect_raw = info.get("rect", [900, 420, 36, 36])
                conf = float(info.get("confidence", 0.85))
                return MatchResult(
                    found=True,
                    confidence=conf,
                    rect=Rect(*rect_raw),
                    template_name="collectible",
                    source="mock",
                )
            return MatchResult(
                found=True,
                confidence=0.85,
                rect=Rect(int(frame.width * 0.68), int(frame.height * 0.48), 36, 36),
                template_name="collectible",
                source="mock",
            )

        if not self.has_opencv or frame.image is None:
            return MatchResult(found=False, confidence=0.0, template_name="collectible", source="unavailable")

        sub, ox, oy = self._crop(frame.image, roi)
        h, w = sub.shape[:2]
        roi_area = float(h * w)
        if roi_area < 400:
            return MatchResult(found=False, confidence=0.0, template_name="collectible", source="roi_too_small")

        hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
        # Bright golden/warm sparkles OR bright cyan/star glints
        gold_mask = cv2.inRange(hsv, np.array((16, 85, 215), dtype=np.uint8), np.array((42, 255, 255), dtype=np.uint8))
        star_mask = cv2.inRange(hsv, np.array((85, 90, 220), dtype=np.uint8), np.array((125, 255, 255), dtype=np.uint8))
        mask = cv2.bitwise_or(gold_mask, star_mask)
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), dtype=np.uint8))
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((5, 5), dtype=np.uint8))

        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        best_score = 0.0
        best_rect: Rect | None = None
        cx, cy = w / 2.0, h / 2.0

        for cnt in contours:
            area = float(cv2.contourArea(cnt))
            ratio = area / roi_area
            if ratio < min_area_ratio or ratio > max_area_ratio:
                continue
            bx, by, bw, bh = cv2.boundingRect(cnt)
            # Ignore character center zone right at bottom-middle
            tcx, tcy = bx + bw / 2.0, by + bh / 2.0
            if abs(tcx - cx) < w * 0.08 and tcy > h * 0.65:
                continue
            dist = (((tcx - cx) ** 2) + ((tcy - cy) ** 2)) ** 0.5
            max_dist = (cx**2 + cy**2) ** 0.5 or 1.0
            score = min(0.98, 0.45 + (1.0 - dist / max_dist) * 0.40 + min(0.15, ratio * 15.0))
            if score > best_score:
                best_score = score
                best_rect = Rect(x=ox + int(bx), y=oy + int(by), width=int(bw), height=int(bh))

        if best_rect is not None and best_score >= 0.55:
            return MatchResult(
                found=True,
                confidence=round(best_score, 3),
                rect=best_rect,
                template_name="collectible",
                source="opencv",
            )
        return MatchResult(found=False, confidence=0.0, template_name="collectible", source="opencv")

    def detect_golden_fish_shadow(self, frame: Frame, roi: Rect | None = None) -> MatchResult:
        """Detect rare/stellar golden-rimmed fish shadows in the water ROI (priority filter)."""
        if "golden_fish_shadow" in frame.mock_signals:
            info = frame.mock_signals["golden_fish_shadow"]
            if not info:
                return MatchResult(found=False, confidence=0.0, template_name="golden_fish_shadow", source="mock")
            rect_raw = info.get("rect", [660, 340, 72, 34]) if isinstance(info, dict) else [660, 340, 72, 34]
            conf = float(info.get("confidence", 0.94)) if isinstance(info, dict) else 0.94
            return MatchResult(
                found=True, confidence=conf, rect=Rect(*rect_raw), template_name="golden_fish_shadow", source="mock"
            )
        if not self.has_opencv or frame.image is None:
            return MatchResult(found=False, confidence=0.0, template_name="golden_fish_shadow", source="unavailable")

        sub, ox, oy = self._crop(frame.image, roi)
        h, w = sub.shape[:2]
        roi_area = float(h * w)
        if roi_area < 400:
            return MatchResult(found=False, confidence=0.0, template_name="golden_fish_shadow", source="roi_too_small")

        hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
        # Golden/amber glowing aura rim around rare fish shadows in water
        gold_aura = cv2.inRange(hsv, np.array((16, 130, 175), dtype=np.uint8), np.array((34, 255, 255), dtype=np.uint8))
        gold_aura = cv2.morphologyEx(gold_aura, cv2.MORPH_CLOSE, np.ones((7, 7), dtype=np.uint8))
        gold_aura = cv2.morphologyEx(gold_aura, cv2.MORPH_OPEN, np.ones((3, 3), dtype=np.uint8))
        contours, _ = cv2.findContours(gold_aura, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        best_area = 0.0
        best_rect: Rect | None = None
        for cnt in contours:
            area = float(cv2.contourArea(cnt))
            ratio = area / roi_area
            if 0.0005 <= ratio <= 0.05 and area > best_area:
                bx, by, bw, bh = cv2.boundingRect(cnt)
                best_area = area
                best_rect = Rect(x=ox + int(bx), y=oy + int(by), width=int(bw), height=int(bh))
        if best_rect is not None:
            return MatchResult(found=True, confidence=0.92, rect=best_rect, template_name="golden_fish_shadow", source="opencv")
        return MatchResult(found=False, confidence=0.0, template_name="golden_fish_shadow", source="opencv")

    def detect_stamina_ratio(self, frame: Frame, roi: Rect | None = None) -> float | None:
        """Estimate remaining stamina/strength bar fill [0.0..1.0] via green/yellow/cyan bar pixels."""
        if "stamina_ratio" in frame.mock_signals:
            return float(frame.mock_signals["stamina_ratio"])
        if not self.has_opencv or frame.image is None:
            return None
        sub, _, _ = self._crop(frame.image, roi)
        if sub.size == 0:
            return None
        hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
        # Green/lime/yellow active stamina bar pixels
        bar_mask = cv2.inRange(hsv, np.array((22, 95, 130), dtype=np.uint8), np.array((92, 255, 255), dtype=np.uint8))
        # Estimate horizontal bar fill by counting columns with active stamina pixels
        col_active = np.any(bar_mask > 0, axis=0)
        if col_active.size == 0:
            return None
        return float(np.count_nonzero(col_active)) / float(col_active.size)

    @staticmethod
    def _pixel_hit_to_match(hit: PixelHit, name: str) -> MatchResult:
        return MatchResult(
            found=hit.found,
            confidence=hit.confidence,
            rect=hit.rect,
            template_name=hit.detail or name,
            source=hit.source,
        )

    def build_static_gold_mask(self, frame: Frame, roi: Rect | None = None) -> Any:
        if not self.has_opencv or frame.image is None:
            return None
        return _px_build_static_gold_mask(frame.image, roi=roi)

    def build_static_red_mask(self, frame: Frame, roi: Rect | None = None) -> Any:
        if not self.has_opencv or frame.image is None:
            return None
        return _px_build_static_red_mask(frame.image, roi=roi)

    def detect_red_struggle_pixel(
        self,
        frame: Frame,
        roi: Rect | None = None,
        static_red_mask: Any = None,
    ) -> MatchResult:
        """Pure-pixel (<0.4ms) vivid danger-red struggle detector with static-scenery suppression."""
        if "pixel_red_struggle" in frame.mock_signals:
            val = frame.mock_signals["pixel_red_struggle"]
            if not val:
                return MatchResult(found=False, confidence=0.0, template_name="pixel_red_struggle", source="mock")
            conf = float(val.get("confidence", 0.94)) if isinstance(val, dict) else 0.94
            rect_raw = val.get("rect", [480, 260, 120, 40]) if isinstance(val, dict) else [480, 260, 120, 40]
            return MatchResult(
                found=True, confidence=conf, rect=Rect(*rect_raw), template_name="pixel_red_struggle", source="mock"
            )
        if not self.has_opencv or frame.image is None:
            return MatchResult(found=False, confidence=0.0, template_name="pixel_red_struggle", source="unavailable")
        hit = _px_detect_red_struggle(frame.image, roi=roi, static_red_mask=static_red_mask)
        return self._pixel_hit_to_match(hit, "pixel_red_struggle")

    def detect_bite_pixel(
        self,
        frame: Frame,
        roi: Rect | None = None,
        static_gold_mask: Any = None,
    ) -> MatchResult:
        """Pure-pixel (<0.6ms, ZERO templates) golden fish-bite hook icon detector."""
        if "pixel_bite" in frame.mock_signals:
            val = frame.mock_signals["pixel_bite"]
            if not val:
                return MatchResult(found=False, confidence=0.0, template_name="pixel_bite", source="mock")
            conf = float(val.get("confidence", 0.92)) if isinstance(val, dict) else 0.92
            rect_raw = val.get("rect", [620, 320, 32, 32]) if isinstance(val, dict) else [620, 320, 32, 32]
            return MatchResult(found=True, confidence=conf, rect=Rect(*rect_raw), template_name="pixel_bite", source="mock")
        if "fishing_bite.png" in frame.mock_signals.get("templates", {}):
            return self.match_template_multiscale(
                frame, "fishing_bite.png", roi=roi, cc_threshold=0.72, sq_threshold=0.58
            )
        if not self.has_opencv or frame.image is None:
            return MatchResult(found=False, confidence=0.0, template_name="pixel_bite", source="unavailable")
        hit = _px_detect_bite_badge(frame.image, roi=roi, static_gold_mask=static_gold_mask)
        if hit.found:
            return self._pixel_hit_to_match(hit, "pixel_bite")
        # Fast (<0.8ms) coarse-to-fine fallback on the bundled `fishing_bite.png` ONLY when gold peaks exist
        # (catches bite badges over sunset glare or unusual scale with zero user template setup!)
        if hasattr(self, "match_template_gold_coarse") and self._load_template("fishing_bite.png") is not None:
            coarse = self.match_template_gold_coarse(
                frame,
                "fishing_bite.png",
                roi=roi,
                scales=(0.75, 0.90, 1.00, 1.15, 1.35, 1.50),
                cc_threshold=0.66,
                sq_threshold=0.48,
            )
            if coarse.found:
                # Honor static_gold_mask so a pre-existing static yellow lamp never false-triggers
                suppressed = False
                if static_gold_mask is not None and coarse.rect is not None:
                    sub_roi = roi or Rect(0, 0, frame.width, frame.height)
                    hx = max(0, min(static_gold_mask.shape[1] - 1, (coarse.rect.center[0] - sub_roi.x) // 2))
                    hy = max(0, min(static_gold_mask.shape[0] - 1, (coarse.rect.center[1] - sub_roi.y) // 2))
                    if int(static_gold_mask[hy, hx]) > 0:
                        suppressed = True
                if not suppressed:
                    return coarse
        return self._pixel_hit_to_match(hit, "pixel_bite")

    def detect_rod_action_pixel(self, frame: Frame) -> str:
        """Pure-pixel bottom-right fishing-rod action state: `'idle'`, `'active'`, or `'unknown'`."""
        if "rod_action" in frame.mock_signals:
            return str(frame.mock_signals["rod_action"])
        if not self.has_opencv or frame.image is None:
            return "unknown"
        return _px_detect_rod_action(frame.image)

    def detect_fishing_rod_status_pixel(self, frame: Frame) -> str:
        """Pure-pixel check if Fishing Rod is equipped: `'equipped'`, `'active'`, `'not_equipped'`, or `'unavailable'`."""
        if "rod_equipped" in frame.mock_signals:
            val = frame.mock_signals["rod_equipped"]
            if isinstance(val, str):
                return val
            return "equipped" if bool(val) else "not_equipped"
        if "rod_action" in frame.mock_signals and str(frame.mock_signals["rod_action"]) == "active":
            return "active"
        if not self.has_opencv or frame.image is None:
            return "unavailable"
        return _px_detect_fishing_rod_status(frame.image)

    def detect_wheel_slot_highlighted_pixel(self, frame: Frame) -> MatchResult:
        """Pure-pixel check if the 12-o'clock Fishing Rod slot on the `[Tab]` wheel is golden-highlighted."""
        if "wheel_rod_highlighted" in frame.mock_signals:
            val = bool(frame.mock_signals["wheel_rod_highlighted"])
            return MatchResult(found=val, confidence=0.95 if val else 0.0, template_name="wheel_rod", source="mock")
        if not self.has_opencv or frame.image is None:
            return MatchResult(found=False, confidence=0.0, template_name="wheel_rod", source="unavailable")
        hit = _px_detect_wheel_slot_highlighted(frame.image)
        return self._pixel_hit_to_match(hit, "wheel_rod")

    def detect_interact_pickup_pixel(self, frame: Frame, roi: Rect | None = None) -> MatchResult:
        """Pure-pixel (<0.5ms, ZERO templates) `[F] Nhặt / Hái / 拾取` charcoal pill + `[F]` detector."""
        if "pixel_pickup" in frame.mock_signals:
            val = frame.mock_signals["pixel_pickup"]
            if not val:
                return MatchResult(found=False, confidence=0.0, template_name="pixel_pickup", source="mock")
            conf = float(val.get("confidence", 0.92)) if isinstance(val, dict) else 0.92
            rect_raw = val.get("rect", [865, 420, 96, 34]) if isinstance(val, dict) else [865, 420, 96, 34]
            return MatchResult(found=True, confidence=conf, rect=Rect(*rect_raw), template_name="pixel_pickup", source="mock")
        mock_tmpls = frame.mock_signals.get("templates", {})
        for t in ("pickup_label.png", "harvest_label.png", "interact_prompt.png"):
            if t in mock_tmpls:
                return self.match_template(frame, t, roi=roi, threshold=0.60)
        if not self.has_opencv or frame.image is None:
            return MatchResult(found=False, confidence=0.0, template_name="pixel_pickup", source="unavailable")
        hit = _px_detect_interact_pickup(frame.image, roi=roi)
        return self._pixel_hit_to_match(hit, "pixel_pickup")

    def detect_dialogue_state_pixel(self, frame: Frame) -> DialoguePixelState:
        """Pure-pixel (<0.4ms, ZERO templates) dialogue bubble + choice-pill & 3-dot guard."""
        if "dialogue_state" in frame.mock_signals:
            raw = frame.mock_signals["dialogue_state"]
            if isinstance(raw, str):
                return DialoguePixelState(active=(raw != "none"), action=raw, cream_ratio=0.8 if raw != "none" else 0.0, detail=raw)
            if isinstance(raw, dict):
                return DialoguePixelState(
                    active=bool(raw.get("active", True)),
                    action=str(raw.get("action", "advance")),
                    choice_count=int(raw.get("choice_count", 0)),
                    cream_ratio=float(raw.get("cream_ratio", 0.8)),
                    detail=str(raw.get("detail", "mock")),
                )
        if "dialogue_next.png" in frame.mock_signals.get("templates", {}):
            res = self.match_template(frame, "dialogue_next.png", threshold=0.60)
            if res.found:
                return DialoguePixelState(active=True, action="advance", cream_ratio=0.85, detail="mock_dialogue")
        if not self.has_opencv or frame.image is None:
            return DialoguePixelState(active=False, action="none")
        return _px_detect_dialogue_state(frame.image)

    def detect_cook_button_pixel(self, frame: Frame, roi: Rect | None = None) -> MatchResult:
        """Pure-pixel (<0.4ms, ZERO templates) golden-amber `'Nấu Ăn' / 'Cook'` button detector."""
        if "pixel_cook_btn" in frame.mock_signals:
            val = frame.mock_signals["pixel_cook_btn"]
            if not val:
                return MatchResult(found=False, confidence=0.0, template_name="pixel_cook_btn", source="mock")
            conf = float(val.get("confidence", 0.94)) if isinstance(val, dict) else 0.94
            rect_raw = val.get("rect", [960, 610, 168, 41]) if isinstance(val, dict) else [960, 610, 168, 41]
            return MatchResult(found=True, confidence=conf, rect=Rect(*rect_raw), template_name="pixel_cook_btn", source="mock")
        if "cook_button.png" in frame.mock_signals.get("templates", {}):
            return self.match_template(frame, "cook_button.png", roi=roi, threshold=0.65)
        if not self.has_opencv or frame.image is None:
            return MatchResult(found=False, confidence=0.0, template_name="pixel_cook_btn", source="unavailable")
        hit = _px_detect_cook_button(frame.image, roi=roi)
        return self._pixel_hit_to_match(hit, "pixel_cook_btn")

    def detect_rare_ingredient_slot_pixel(self, frame: Frame) -> MatchResult:
        """Safe Cooking (<0.3ms): detect Epic Purple / Legendary Gold ingredient cards."""
        if "pixel_rare_ingredient" in frame.mock_signals:
            val = frame.mock_signals["pixel_rare_ingredient"]
            if not val:
                return MatchResult(found=False, confidence=0.0, template_name="pixel_rare_ingredient", source="mock")
            detail = str(val) if isinstance(val, str) else "nguyên liệu hiếm Tím/Vàng"
            return MatchResult(
                found=True,
                confidence=0.92,
                rect=Rect(820, 400, 64, 64),
                template_name=detail,
                source="mock",
            )
        if not self.has_opencv or frame.image is None:
            return MatchResult(found=False, confidence=0.0, template_name="pixel_rare_ingredient", source="unavailable")
        hit = _px_detect_rare_ingredient_slot(frame.image)
        return self._pixel_hit_to_match(hit, hit.detail or "pixel_rare_ingredient")

    def snapshot_cook_esc_baseline(self, frame: Frame) -> Any:
        if not self.has_opencv or frame.image is None:
            return None
        return _px_snapshot_cook_esc_baseline(frame.image)

    def detect_cook_esc_pixel(self, frame: Frame, baseline_gray: Any = None) -> MatchResult:
        """Pure-pixel (<0.3ms, ZERO templates) top-right `[Esc] Bỏ qua ⏭` cooking skip detector."""
        if "pixel_cook_esc" in frame.mock_signals:
            val = bool(frame.mock_signals["pixel_cook_esc"])
            return MatchResult(
                found=val,
                confidence=0.92 if val else 0.0,
                rect=Rect(1100, 16, 140, 36) if val else None,
                template_name="pixel_cook_esc",
                source="mock",
            )
        if "cook_esc_prompt.png" in frame.mock_signals.get("templates", {}):
            return self.match_template(frame, "cook_esc_prompt.png", threshold=0.65)
        if not self.has_opencv or frame.image is None:
            return MatchResult(found=False, confidence=0.0, template_name="pixel_cook_esc", source="unavailable")
        hit = _px_detect_cook_esc(frame.image, baseline_gray=baseline_gray)
        return self._pixel_hit_to_match(hit, "pixel_cook_esc")

    def detect_cook_reward_pixel(self, frame: Frame) -> MatchResult:
        """Pure-pixel (<0.4ms, ZERO templates) `'Nhận vật phẩm / Ấn bất kỳ để tiếp tục'` detector."""
        if "pixel_cook_reward" in frame.mock_signals:
            val = bool(frame.mock_signals["pixel_cook_reward"])
            return MatchResult(
                found=val,
                confidence=0.92 if val else 0.0,
                rect=Rect(480, 620, 320, 60) if val else None,
                template_name="pixel_cook_reward",
                source="mock",
            )
        if "cook_confirm.png" in frame.mock_signals.get("templates", {}):
            return self.match_template(frame, "cook_confirm.png", threshold=0.65)
        if not self.has_opencv or frame.image is None:
            return MatchResult(found=False, confidence=0.0, template_name="pixel_cook_reward", source="unavailable")
        hit = _px_detect_cook_reward(frame.image)
        return self._pixel_hit_to_match(hit, "pixel_cook_reward")

    def detect_cook_reward_title_pixel(self, frame: Frame) -> MatchResult:
        """Pure-pixel (<0.15ms) top-center golden reward title fade-in detector."""
        if "pixel_cook_reward_title" in frame.mock_signals:
            val = bool(frame.mock_signals["pixel_cook_reward_title"])
            return MatchResult(
                found=val,
                confidence=0.90 if val else 0.0,
                rect=Rect(500, 120, 280, 90) if val else None,
                template_name="pixel_cook_reward_title",
                source="mock",
            )
        if not self.has_opencv or frame.image is None:
            return MatchResult(found=False, confidence=0.0, template_name="pixel_cook_reward_title", source="unavailable")
        hit = _px_detect_cook_reward_title(frame.image)
        return self._pixel_hit_to_match(hit, "pixel_cook_reward_title")

    def detect_cook_products_screen_pixel(self, frame: Frame) -> MatchResult:
        """Pure-pixel (<0.35ms) post-Esc cooked products screen detector (dimmed scrim + dish cards + continue prompt)."""
        if "pixel_cook_products" in frame.mock_signals:
            val = bool(frame.mock_signals["pixel_cook_products"])
            return MatchResult(
                found=val,
                confidence=0.93 if val else 0.0,
                rect=Rect(400, 600, 480, 90) if val else None,
                template_name="pixel_cook_products",
                source="mock",
            )
        if not self.has_opencv or frame.image is None:
            return MatchResult(found=False, confidence=0.0, template_name="pixel_cook_products", source="unavailable")
        hit = _px_detect_cook_products(frame.image)
        return self._pixel_hit_to_match(hit, "pixel_cook_products")

    def detect_low_stamina_toast_pixel(self, frame: Frame) -> MatchResult:
        """Pure-pixel (<0.2ms, ZERO templates) top-center dark low-stamina toast pill detector."""
        if "low_stamina_toast" in frame.mock_signals:
            val = bool(frame.mock_signals["low_stamina_toast"])
            return MatchResult(
                found=val,
                confidence=0.92 if val else 0.0,
                rect=Rect(420, 160, 440, 42) if val else None,
                template_name="pixel_stamina_toast",
                source="mock",
            )
        if not self.has_opencv or frame.image is None:
            return MatchResult(found=False, confidence=0.0, template_name="pixel_stamina_toast", source="unavailable")
        hit = _px_detect_low_stamina_toast(frame.image)
        return self._pixel_hit_to_match(hit, "pixel_stamina_toast")

    def detect_food_slot_empty_pixel(self, frame: Frame, roi: Rect | None = None) -> MatchResult:
        """Pure-pixel (<0.1ms, ZERO templates) empty `[Z]` food slot detector (0% bright food color)."""
        if "food_slot_empty" in frame.mock_signals:
            val = bool(frame.mock_signals["food_slot_empty"])
            return MatchResult(
                found=val,
                confidence=0.92 if val else 0.0,
                template_name="pixel_food_empty",
                source="mock",
            )
        if "food_empty.png" in frame.mock_signals.get("templates", {}):
            return self.match_template(frame, "food_empty.png", roi=roi, threshold=0.76)
        if not self.has_opencv or frame.image is None:
            return MatchResult(found=False, confidence=0.0, template_name="pixel_food_empty", source="unavailable")
        hit = _px_detect_food_slot_empty(frame.image, roi=roi)
        return self._pixel_hit_to_match(hit, "pixel_food_empty")

    def run_pixel_diagnostics(self, frame: Frame) -> dict[str, Any]:
        """Benchmark all pure-pixel detectors + MaaFramework C++ recognition probe on the given frame."""
        if not self.has_opencv or frame.image is None:
            return {
                "ok": False,
                "error": "Chưa có khung hình game OpenCV (đang chạy chế độ Mock hoặc chưa mở game).",
                "checks": [],
                "maafw": self.maafw.get_info(),
            }
        report = _px_run_diagnostics(frame.image)
        if report.get("ok") and isinstance(report.get("checks"), list):
            maa_probe = self.maafw.benchmark_on_frame(frame)
            report["checks"].insert(0, maa_probe)
            report["total_ms"] = round(float(report.get("total_ms", 0.0)) + float(maa_probe.get("ms", 0.0)), 2)
        report["maafw"] = self.maafw.get_info()
        return report

    def detect_hunger_zero(
        self,
        frame: Frame,
        roi: Rect | None = None,
        template_threshold: float = 0.74,
        check_orange_zero: bool = True,
    ) -> tuple[bool, str]:
        """Pure-pixel (<0.2ms, ZERO templates) zero-hunger / low-stamina detector.

        Detects either:
          1. Bottom-right bright orange hollow `"0"` hunger digit (`detect_hunger_zero_pixel`), OR
          2. Top-center dark charcoal `"Không đủ thể lực / 没有力气..."` toast pill (`detect_low_stamina_toast_pixel`).
        """
        if "hunger_zero" in frame.mock_signals:
            val = bool(frame.mock_signals["hunger_zero"])
            return (val, "mock_hunger_zero" if val else "")

        if "hunger_zero.png" in frame.mock_signals.get("templates", {}):
            tmpl = self.match_template(frame, "hunger_zero.png", roi=roi, threshold=template_threshold)
            if tmpl.found:
                return True, f"mock hunger_zero ({tmpl.confidence:.2f})"

        if not self.has_opencv or frame.image is None:
            toast_mock = self.detect_low_stamina_toast_pixel(frame)
            if toast_mock.found:
                return True, toast_mock.template_name
            return False, ""

        if check_orange_zero:
            zero_hit = _px_detect_hunger_zero(frame.image, roi=roi)
            if zero_hit.found:
                return True, zero_hit.detail or "số 0 cam đói"

        toast_hit = _px_detect_low_stamina_toast(frame.image)
        if toast_hit.found:
            return True, toast_hit.detail or "thanh báo hết thể lực"
        return False, ""

    def detect_map_beacon(self, frame: Frame, roi: Rect | None = None, threshold: float = 0.68) -> MatchResult:
        """Detect a 3D map waypoint beacon icon on screen (template `map_beacon.png` OR glowing cyan/gold pin)."""
        if "map_beacon" in frame.mock_signals:
            info = frame.mock_signals["map_beacon"]
            if not info:
                return MatchResult(found=False, confidence=0.0, template_name="map_beacon", source="mock")
            rect_raw = info.get("rect", [660, 140, 32, 40]) if isinstance(info, dict) else [660, 140, 32, 40]
            conf = float(info.get("confidence", 0.90)) if isinstance(info, dict) else 0.90
            return MatchResult(
                found=True, confidence=conf, rect=Rect(*rect_raw), template_name="map_beacon", source="mock"
            )
        # 1. Try user-calibrated template first
        tmpl_res = self.match_template(frame, "map_beacon.png", roi=roi, threshold=threshold)
        if tmpl_res.found:
            return tmpl_res
        if not self.has_opencv or frame.image is None:
            return MatchResult(found=False, confidence=0.0, template_name="map_beacon", source="unavailable")

        # 2. Fallback: bright cyan/teal or golden diamond waypoint marker in upper viewport
        sub, ox, oy = self._crop(frame.image, roi)
        h, w = sub.shape[:2]
        roi_area = float(h * w)
        if roi_area < 400:
            return MatchResult(found=False, confidence=0.0, template_name="map_beacon", source="roi_too_small")
        hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
        cyan = cv2.inRange(hsv, np.array((85, 160, 210), dtype=np.uint8), np.array((108, 255, 255), dtype=np.uint8))
        gold = cv2.inRange(hsv, np.array((18, 175, 215), dtype=np.uint8), np.array((32, 255, 255), dtype=np.uint8))
        mask = cv2.morphologyEx(cv2.bitwise_or(cyan, gold), cv2.MORPH_OPEN, np.ones((3, 3), dtype=np.uint8))
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        best_area = 0.0
        best_rect: Rect | None = None
        for cnt in contours:
            area = float(cv2.contourArea(cnt))
            ratio = area / roi_area
            if 0.00025 <= ratio <= 0.012:
                bx, by, bw, bh = cv2.boundingRect(cnt)
                aspect = max(bw, bh) / float(max(1, min(bw, bh)))
                if aspect <= 2.4 and area > best_area:
                    best_area = area
                    best_rect = Rect(x=ox + int(bx), y=oy + int(by), width=int(bw), height=int(bh))
        if best_rect is not None:
            return MatchResult(found=True, confidence=0.78, rect=best_rect, template_name="map_beacon", source="opencv")
        return MatchResult(found=False, confidence=0.0, template_name="map_beacon", source="opencv")
