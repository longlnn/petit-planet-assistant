"""Computer Vision Engine: OpenCV template matching, HSV color checks, motion delta & optional OCR.

Automatically falls back to inspecting Frame.mock_signals when OpenCV is absent or when running
synthetic test frames.
"""

from __future__ import annotations

import math
from pathlib import Path
import re
from typing import Any
import unicodedata

from .models import Frame, MatchResult, Rect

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


class VisionEngine:
    """Provides template matching, color mask ratios, motion detection, and OCR."""

    def __init__(
        self,
        templates_dir: Path,
        reference_width: int = 1920,
        reference_height: int = 1080,
        enable_ocr: bool = True,
    ) -> None:
        self.templates_dir = Path(templates_dir)
        self.reference_width = max(1, int(reference_width))
        self.reference_height = max(1, int(reference_height))
        self._template_cache: dict[str, Any] = {}
        self._scaled_template_cache: dict[tuple[str, int, int], Any] = {}
        self._preferred_scale_cache: dict[tuple[str, int, int], tuple[str, float]] = {}
        self._ocr_engine: Any = None
        if enable_ocr and RapidOCR is not None:
            try:
                self._ocr_engine = RapidOCR()
            except Exception:
                self._ocr_engine = None

    @property
    def has_opencv(self) -> bool:
        return cv2 is not None and np is not None

    @property
    def has_ocr(self) -> bool:
        return self._ocr_engine is not None

    def clear_cache(self) -> None:
        self._template_cache.clear()
        self._scaled_template_cache.clear()
        self._preferred_scale_cache.clear()

    def set_reference_size(self, width: int, height: int) -> None:
        self.reference_width = max(1, int(width))
        self.reference_height = max(1, int(height))
        self._template_cache.clear()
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

    def detect_taut_red_line(
        self,
        frame: Frame,
        roi: Rect | None = None,
    ) -> tuple[int, int, int, int] | None:
        """Geometric detector for Petit Planet's taut thin red fishing line.

        Combines dual-band HSV red filtering + HoughLinesP straight-segment extraction +
        perpendicular cross-section thinness verification + longitudinal bin continuity so
        red flowers, lanterns, sunset reflections, or NPC outfits never trigger false pauses.
        Returns `(x1, y1, x2, y2)` in full-frame coordinates when detected, else `None`.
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
        mask_hi = cv2.inRange(hsv, np.array((150, 60, 100), dtype=np.uint8), np.array((179, 255, 255), dtype=np.uint8))
        mask_lo = cv2.inRange(hsv, np.array((0, 190, 150), dtype=np.uint8), np.array((8, 255, 255), dtype=np.uint8))
        red_mask = cv2.bitwise_or(mask_hi, mask_lo)

        scale = frame.width / 1280.0
        min_pixels = max(65, int(round(90 * scale * scale)))
        if int(cv2.countNonZero(red_mask)) < min_pixels:
            return None

        min_len = max(75, int(round(130.0 * scale)))
        max_gap = max(12, int(round(18.0 * scale)))
        dilated = cv2.dilate(red_mask, np.ones((3, 3), dtype=np.uint8), iterations=1)
        lines = cv2.HoughLinesP(
            dilated,
            rho=1,
            theta=math.pi / 180.0,
            threshold=max(24, int(round(30 * scale))),
            minLineLength=min_len,
            maxLineGap=max_gap,
        )
        if lines is None or len(lines) == 0:
            return None

        best_seg: tuple[int, int, int, int] | None = None
        best_len = 0.0
        for item in lines:
            lx1, ly1, lx2, ly2 = (int(v) for v in item[0])
            seg_len = math.hypot(lx2 - lx1, ly2 - ly1)
            if seg_len > best_len:
                best_len = seg_len
                best_seg = (lx1, ly1, lx2, ly2)

        if best_seg is None or best_len < float(min_len):
            return None

        x1, y1, x2, y2 = best_seg
        ux = (x2 - x1) / best_len
        uy = (y2 - y1) / best_len
        nx, ny = -uy, ux

        # Measure cross-section thinness along 36 evenly spaced points
        sample_n = 36
        max_probe = max(8, int(round(11 * scale)))
        widths: list[int] = []
        hits = 0
        for i in range(sample_n):
            frac = (i + 0.5) / sample_n
            cx = x1 + (x2 - x1) * frac
            cy = y1 + (y2 - y1) * frac
            found_pt = False
            for d in (0, -1, 1, -2, 2):
                px = int(round(cx + nx * d))
                py = int(round(cy + ny * d))
                if 0 <= px < rw and 0 <= py < rh and red_mask[py, px] > 0:
                    found_pt = True
                    break
            if not found_pt:
                continue
            hits += 1
            w_count = 1
            for sign in (1, -1):
                for step in range(1, max_probe):
                    px = int(round(cx + nx * step * sign))
                    py = int(round(cy + ny * step * sign))
                    if 0 <= px < rw and 0 <= py < rh and red_mask[py, px] > 0:
                        w_count += 1
                    else:
                        break
            widths.append(w_count)

        if hits < 22 or not widths:
            return None
        max_median_width = max(5.5, 6.8 * scale)
        if float(np.median(widths)) > max_median_width:
            return None

        # Verify longitudinal continuity across 9 length bins
        ys, xs = np.nonzero(red_mask)
        if xs.size == 0:
            return None
        dx = xs.astype(np.float32) - float(x1)
        dy = ys.astype(np.float32) - float(y1)
        proj = dx * ux + dy * uy
        perp = np.abs(dx * nx + dy * ny)
        near = (perp <= max(5.5, 6.5 * scale)) & (proj >= 0.0) & (proj <= best_len)
        near_proj = proj[near]
        if near_proj.size < 24:
            return None
        bin_idx = np.clip((near_proj / best_len * 9).astype(np.int32), 0, 8)
        counts = np.bincount(bin_idx, minlength=9)
        if int(np.sum(counts >= 4)) < 4:
            return None

        return (ox + x1, oy + y1, ox + x2, oy + y2)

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
        min_area_ratio: float = 0.0007,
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

        sub, ox, oy = self._crop(frame.image, roi)
        h, w = sub.shape[:2]
        roi_area = float(h * w)
        if roi_area < 400:
            return MatchResult(found=False, confidence=0.0, template_name="fish_shadow", source="roi_too_small")

        # Keep only water-like pixels (blue/cyan/teal/slate hues, moderate brightness) to exclude land/grass
        hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
        water_mask = cv2.inRange(hsv, np.array((75, 25, 45), dtype=np.uint8), np.array((140, 255, 255), dtype=np.uint8))

        gray = cv2.cvtColor(sub, cv2.COLOR_BGR2GRAY)
        blurred = cv2.GaussianBlur(gray, (5, 5), 0)
        # Local background brightness (large blur) minus pixel brightness highlights dark silhouettes
        local_bg = cv2.GaussianBlur(gray, (51, 51), 0)
        dark_diff = cv2.subtract(local_bg, blurred)
        _, dark_mask = cv2.threshold(dark_diff, 22, 255, cv2.THRESH_BINARY)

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
        """Detect rare/stellar golden-rimmed fish shadows in the water ROI (MaaPetit-style priority filter)."""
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

    def detect_hunger_zero(
        self,
        frame: Frame,
        roi: Rect | None = None,
        template_threshold: float = 0.74,
        check_orange_zero: bool = True,
    ) -> tuple[bool, str]:
        """Detect Petit Planet's zero-hunger / hungry state near the bottom-right `[Z]` quick-food slot.

        Works via:
          1. `mock_signals["hunger_zero"]` for deterministic tests,
          2. Optional calibrated `hunger_zero.png` template,
          3. Built-in zero-template OpenCV detector for the bright orange hollow `"0"` digit.
        """
        if "hunger_zero" in frame.mock_signals:
            val = bool(frame.mock_signals["hunger_zero"])
            return (val, "mock_hunger_zero" if val else "")

        tmpl = self.match_template(frame, "hunger_zero.png", roi=roi, threshold=template_threshold)
        if tmpl.found:
            return True, f"template hunger_zero ({tmpl.confidence:.2f})"

        if not check_orange_zero or not self.has_opencv or frame.image is None:
            return False, ""

        sub, _, _ = self._crop(frame.image, roi)
        if sub.size == 0 or sub.shape[0] < 16 or sub.shape[1] < 16:
            return False, ""

        hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
        orange = (
            (hsv[:, :, 0] >= 4)
            & (hsv[:, :, 0] <= 22)
            & (hsv[:, :, 1] >= 135)
            & (hsv[:, :, 2] >= 135)
        )
        px_count = int(np.count_nonzero(orange))
        scale = frame.width / 1280.0
        min_px = max(28, int(round(45 * scale * scale)))
        max_px = max(140, int(round(160 * scale * scale)))
        if not (min_px <= px_count <= max_px):
            return False, ""

        ys, xs = np.nonzero(orange)
        x0, x1 = int(xs.min()), int(xs.max())
        y0, y1 = int(ys.min()), int(ys.max())
        bw, bh = x1 - x0 + 1, y1 - y0 + 1
        min_w, max_w = max(5, int(round(7 * scale))), max(17, int(round(17 * scale)))
        min_h, max_h = max(9, int(round(11 * scale))), max(22, int(round(22 * scale)))
        if not (min_w <= bw <= max_w and min_h <= bh <= max_h):
            return False, ""

        # Confirm hollow center characteristic of the digit "0"
        cx0 = x0 + max(1, bw // 3)
        cx1 = x1 - max(1, bw // 3) + 1
        cy0 = y0 + max(2, bh // 3)
        cy1 = y1 - max(2, bh // 3) + 1
        if cx1 > cx0 and cy1 > cy0 and float(np.mean(orange[cy0:cy1, cx0:cx1])) > 0.36:
            return False, ""
        return True, f"số 0 cam đói ({bw}x{bh}px)"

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
