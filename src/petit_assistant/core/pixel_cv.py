"""Ultra-fast (<1ms), 100% ZERO-TEMPLATE Pure-Pixel Computer Vision Engine for Petit Planet.

Replaces slow template matching & CPU OCR across ALL active assistant features with
direct HSV/BGR color-space + geometric + morphological pixel analysis, calibrated from
both standard 1280x720 Petit Planet UI geometry and real Vietnamese client frames.

Resolution-independent: all ROIs and pixel size bounds scale proportionally from the
1280x720 reference layout to any window size (720p, 768p, 900p, 1080p, 1440p).

Detectors included:
  1. Fishing Bite Badge (`detect_bite_badge_pixel`):
       Half-res luminous-gold pre-filter + compact circular badge geometry + outer halo
       rejection + internal hook stroke contrast + static scenery baseline suppression.
  2. Fishing Idle / Active Rod HUD (`detect_rod_action_pixel`):
       Bottom-right white fishing-rod silhouette shift between idle `(1118,632)` and
       active-cast `(1188,632)` (+70px active shift).
  3. Auto-Pickup `[F] Nhặt / Hái / 拾取` (`detect_interact_pickup_pixel`):
       Dark uniform charcoal interact pill with crisp white/cream text paired with the
       bright `[F]` keycap badge on its left (zero templates, zero OCR, <0.5ms).
  4. Auto-Dialogue (`detect_dialogue_state_pixel`):
       Warm cream dialogue bubble body + right-side golden/charcoal Choice Pill guard +
       bottom-center 3-dot waiting wave (`○ ○ ○`) guard.
  5. Auto-Cooking Suite (`detect_cook_button_pixel`, `detect_cook_esc_pixel`,
       `detect_cook_reward_pixel`):
       - Golden-amber `"Nấu Ăn" / "Cook"` rounded button pill (disappears when grayed out).
       - Top-right `[Esc] Bỏ qua / 跳过 ⏭` skip prompt (with pre-cook baseline diff guard).
       - `"Nhận vật phẩm / Ấn bất kỳ vào màn hình để tiếp tục"` golden title + dimmed
         bottom prompt overlay.
  6. Auto-Eat / Hunger Suite (`detect_hunger_zero_pixel`, `detect_low_stamina_toast_pixel`,
       `detect_food_slot_empty_pixel`):
       - Bright orange hollow `"0"` hunger digit at bottom-right.
       - Top-center dark charcoal `"Không đủ thể lực / 没有力气..."` toast pill.
       - Monochrome crossed spoon-and-fork empty `[Z]` food slot (0% bright saturated pixels).
"""

from __future__ import annotations

from dataclasses import dataclass
import time
from typing import Any

from .models import Rect

try:
    import cv2  # type: ignore
    import numpy as np  # type: ignore

    HAS_CV2 = True
except Exception:  # pragma: no cover - headless fallback without OpenCV
    cv2 = None
    np = None
    HAS_CV2 = False


REF_W = 1280.0
REF_H = 720.0

# Calibrated 1280x720 ROIs (normalized on demand to any frame resolution).
BITE_ROI_720 = (36, 32, 1208, 646)
RED_STRUGGLE_ROI_720 = (64, 72, 1152, 576)
ROD_IDLE_ROI_720 = (1118, 632, 70, 80)
ROD_ACTIVE_ROI_720 = (1190, 632, 70, 80)
WHEEL_CENTER_720 = (640, 360)
WHEEL_ROD_SLOT_720 = (642, 206)

# Interact `[F] Nhặt / 拾取` scan region (covers calibrated (830..1085, 340..520) + generous margin for 16:9/16:10/21:9).
INTERACT_SCAN_ROI_720 = (680, 240, 520, 340)
INTERACT_CORE_X_MIN = 790
INTERACT_CORE_X_MAX = 1140
INTERACT_CORE_Y_MIN = 290
INTERACT_CORE_Y_MAX = 560

# Dialogue bubble, choice pills, and 3-dot wait indicator (calibrated 1280x720).
DIALOGUE_BUBBLE_ROI_720 = (360, 535, 560, 145)
DIALOGUE_CHOICE_ROI_720 = (820, 60, 420, 430)
DIALOGUE_DOTS_ROI_720 = (610, 666, 62, 22)

# Cooking UI ROIs (calibrated 1280x720; wide lower band covers both bottom-center and bottom-right buttons).
COOK_BUTTON_ROI_720 = (320, 380, 940, 332)
COOK_ESC_ROI_720 = (1030, 6, 245, 86)
COOK_REWARD_TITLE_ROI_720 = (430, 88, 420, 128)
COOK_REWARD_CONT_ROI_720 = (340, 588, 600, 122)
COOK_PRODUCTS_CENTER_ROI_720 = (230, 210, 820, 360)

# Auto-Eat / Hunger ROIs (calibrated 1280x720).
HUNGER_ZERO_ROI_720 = (990, 550, 72, 50)
LOW_STAMINA_TOAST_ROI_720 = (360, 145, 560, 82)
FOOD_SLOT_ROI_720 = (1066, 554, 52, 46)


@dataclass(frozen=True)
class PixelHit:
    found: bool
    confidence: float = 0.0
    center: tuple[int, int] | None = None
    rect: Rect | None = None
    source: str = "pixel"
    detail: str = ""


@dataclass(frozen=True)
class DialoguePixelState:
    active: bool
    action: str = "none"  # "advance" | "choice" | "waiting_dots" | "none"
    choice_count: int = 0
    cream_ratio: float = 0.0
    detail: str = ""


def _scale_roi(roi_720: tuple[int, int, int, int], fw: int, fh: int) -> tuple[int, int, int, int]:
    sx = fw / REF_W
    sy = fh / REF_H
    rx = max(0, min(fw - 1, int(round(roi_720[0] * sx))))
    ry = max(0, min(fh - 1, int(round(roi_720[1] * sy))))
    rw = max(1, min(fw - rx, int(round(roi_720[2] * sx))))
    rh = max(1, min(fh - ry, int(round(roi_720[3] * sy))))
    return rx, ry, rw, rh


def _roi_tuple(frame_bgr: Any, roi: Rect | tuple[int, int, int, int] | None, default_720: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    fh, fw = frame_bgr.shape[:2]
    if roi is None:
        return _scale_roi(default_720, fw, fh)
    if isinstance(roi, Rect):
        rx, ry, rw, rh = roi.x, roi.y, roi.width, roi.height
    else:
        rx, ry, rw, rh = int(roi[0]), int(roi[1]), int(roi[2]), int(roi[3])
    rx = max(0, min(fw - 1, rx))
    ry = max(0, min(fh - 1, ry))
    rw = max(1, min(fw - rx, rw))
    rh = max(1, min(fh - ry, rh))
    return rx, ry, rw, rh


def _valid_bgr(frame_bgr: Any) -> bool:
    return bool(HAS_CV2 and frame_bgr is not None and getattr(frame_bgr, "ndim", 0) == 3 and frame_bgr.shape[0] >= 120 and frame_bgr.shape[1] >= 160)


# =============================================================================
# 1. FISHING: PURE-PIXEL GOLDEN BITE BADGE & ROD ACTION SHIFT
# =============================================================================


def build_static_gold_mask(frame_bgr: Any, roi: Rect | tuple[int, int, int, int] | None = None) -> Any:
    """Capture a half-res mask of pre-existing golden pixels in the bite search band right after cast."""
    if not _valid_bgr(frame_bgr):
        return None
    rx, ry, rw, rh = _roi_tuple(frame_bgr, roi, BITE_ROI_720)
    half = frame_bgr[ry : ry + rh : 2, rx : rx + rw : 2]
    if half.size == 0:
        return None
    hb = half[:, :, 0].astype(np.int16)
    hg = half[:, :, 1].astype(np.int16)
    hr = half[:, :, 2].astype(np.int16)
    gold = ((hr >= 170) & (hg >= 125) & ((hr - hb) >= 45) & ((hg - hb) >= 22)).astype(np.uint8) * 255
    return cv2.dilate(gold, np.ones((5, 5), dtype=np.uint8))


def detect_bite_badge_pixel(
    frame_bgr: Any,
    *,
    roi: Rect | tuple[int, int, int, int] | None = None,
    static_gold_mask: Any = None,
) -> PixelHit:
    """Detect Petit Planet's bright golden fish-bite hook icon in <0.6ms using pure pixel geometry.

    Calibrated on real `fishing_bite.png` (32x32, R=243, G=213, B=104, H=23.5, S=146) across
    720p/1080p/1440p, bright daylight, sunset, night, and Windows HDR:
      - Luminous warm gold body: H in [11..36], S >= 68, V >= 155, R >= 170, R-B >= 42
      - Compact square/circular floating badge (14..92px @ 720p scaled, aspect 0.55..1.82)
      - Surrounded by non-gold background halo (outer ring gold <= 48%) so sunlit sand never triggers
      - Internal hook/outline contrast (gray std >= 11 or interior dark/white stroke >= 6%)
    """
    if not _valid_bgr(frame_bgr):
        return PixelHit(found=False, source="pixel_bite_gold")

    fh, fw = frame_bgr.shape[:2]
    scale = fw / REF_W
    rx, ry, rw, rh = _roi_tuple(frame_bgr, roi, BITE_ROI_720)
    crop = frame_bgr[ry : ry + rh, rx : rx + rw]
    ch, cw = crop.shape[:2]
    if ch < 24 or cw < 24:
        return PixelHit(found=False, source="pixel_bite_gold")

    # 1. Half-res luminous-gold pre-filter (~0.25ms on 720p ROI; supports daylight, dusk, night & HDR)
    half = crop[::2, ::2]
    hb = half[:, :, 0].astype(np.int16)
    hg = half[:, :, 1].astype(np.int16)
    hr = half[:, :, 2].astype(np.int16)
    gold_half = (
        (hr >= 170)
        & (hg >= 125)
        & ((hr - hb) >= 45)
        & ((hg - hb) >= 22)
    ).astype(np.uint8) * 255

    # Suppress any golden objects that were already sitting at the exact same location before bite
    if static_gold_mask is not None and getattr(static_gold_mask, "shape", None) == gold_half.shape:
        gold_half = cv2.bitwise_and(gold_half, cv2.bitwise_not(static_gold_mask))

    min_half_px = max(8, int(round(12 * scale * scale)))
    if int(cv2.countNonZero(gold_half)) < min_half_px:
        return PixelHit(found=False, source="pixel_bite_gold")

    # Bridge the narrow internal hook stroke so the whole bite badge merges into 1 compact blob
    k_sz = max(3, int(round(5 * scale)) | 1)
    closed = cv2.morphologyEx(gold_half, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k_sz, k_sz)))
    num_lbl, _, stats, _ = cv2.connectedComponentsWithStats(closed)

    min_dim = max(12, int(round(14 * scale)))
    max_dim = max(64, int(round(92 * scale)))
    best_hit: PixelHit | None = None

    for lbl in range(1, num_lbl):
        gx, gy, gw_h, gh_h = int(stats[lbl, 0]), int(stats[lbl, 1]), int(stats[lbl, 2]), int(stats[lbl, 3])
        bw = gw_h * 2
        bh = gh_h * 2
        if not (min_dim <= bw <= max_dim and min_dim <= bh <= max_dim):
            continue
        aspect = bw / float(max(1, bh))
        if not (0.55 <= aspect <= 1.82):
            continue

        x0 = max(0, int(gx) * 2)
        y0 = max(0, int(gy) * 2)
        x1 = min(cw, x0 + bw)
        y1 = min(ch, y0 + bh)
        patch = crop[y0:y1, x0:x1]
        if patch.size == 0:
            continue

        hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
        pb = patch[:, :, 0].astype(np.int16)
        pg = patch[:, :, 1].astype(np.int16)
        pr = patch[:, :, 2].astype(np.int16)
        gold_mask = (
            (hsv[:, :, 0] >= 11)
            & (hsv[:, :, 0] <= 36)
            & (hsv[:, :, 1] >= 68)
            & (hsv[:, :, 2] >= 155)
            & ((pr - pb) >= 42)
            & ((pg - pb) >= 20)
        )
        gold_fill = float(np.mean(gold_mask))
        if gold_fill < 0.24:
            continue

        # Internal hook/exclamation contrast check (rejects uniform flat yellow panels/glare)
        gray = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY)
        gray_std = float(gray.std())
        non_gold_ratio = 1.0 - gold_fill
        if gray_std < 11.0 and non_gold_ratio < 0.06:
            continue

        # Outer halo check: a floating UI badge sits over water/scenery, NOT inside a giant gold slab
        ring = max(6, int(round(10 * scale)))
        ox0 = max(0, x0 - ring)
        oy0 = max(0, y0 - ring)
        ox1 = min(cw, x1 + ring)
        oy1 = min(ch, y1 + ring)
        outer = crop[oy0:oy1, ox0:ox1]
        ob = outer[:, :, 0].astype(np.int16)
        og = outer[:, :, 1].astype(np.int16)
        or_ = outer[:, :, 2].astype(np.int16)
        outer_gold = (or_ >= 175) & (og >= 130) & ((or_ - ob) >= 48)
        outer_gold_px = int(np.count_nonzero(outer_gold))
        inner_gold_px = int(np.count_nonzero(gold_mask))
        ring_area = max(1, (ox1 - ox0) * (oy1 - oy0) - (x1 - x0) * (y1 - y0))
        ring_gold_ratio = max(0, outer_gold_px - inner_gold_px) / float(ring_area)
        if ring_gold_ratio > 0.48:
            continue

        # Score favors compact floating high-gold badges with clean halo & crisp inner detail
        ideal_dim = 32.0 * scale
        size_score = max(0.0, 1.0 - abs(((bw + bh) * 0.5) - ideal_dim) / max(28.0, ideal_dim * 1.85))
        aspect_score = max(0.0, 1.0 - abs(aspect - 1.0) * 0.72)
        halo_score = max(0.0, 1.0 - ring_gold_ratio * 1.65)
        conf = min(0.99, 0.44 * min(1.0, gold_fill / 0.58) + 0.24 * halo_score + 0.20 * aspect_score + 0.12 * size_score)
        if conf < 0.48:
            continue

        rect = Rect(x=rx + x0, y=ry + y0, width=x1 - x0, height=y1 - y0)
        cand = PixelHit(
            found=True,
            confidence=round(conf, 3),
            center=rect.center,
            rect=rect,
            source="pixel_bite_gold",
            detail=f"gold={gold_fill:.2f}, std={gray_std:.0f}, {bw}x{bh}",
        )
        if best_hit is None or cand.confidence > best_hit.confidence:
            best_hit = cand

    return best_hit if best_hit is not None else PixelHit(found=False, source="pixel_bite_gold")


def detect_rod_action_pixel(frame_bgr: Any) -> str:
    """Detect bottom-right white fishing-rod icon position: `'idle'`, `'active'`, or `'unknown'`.

    In Petit Planet, casting or aiming shifts the bottom-right white fishing-rod silhouette
    +70px to the right (`(1118,632)` -> `(1188,632)` at 720p) while hiding `[Tab]`.
    Strictly validates centered compact icon geometry (low outer-border white & thin stroke fill)
    so bright sunlit beach sand or ocean foam NEVER causes false `'active'` detections!
    """
    if not _valid_bgr(frame_bgr):
        return "unknown"
    fh, fw = frame_bgr.shape[:2]
    scale = fw / REF_W
    min_px = max(40, int(round(85 * scale * scale)))
    max_px = max(420, int(round(950 * scale * scale)))

    def _icon_white_score(roi_720: tuple[int, int, int, int]) -> int:
        rx, ry, rw, rh = _scale_roi(roi_720, fw, fh)
        crop = frame_bgr[ry : ry + rh, rx : rx + rw]
        if crop.size == 0 or crop.shape[0] < 16 or crop.shape[1] < 16:
            return 0
        hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
        mask = (hsv[:, :, 2] >= 198) & (hsv[:, :, 1] <= 55)
        cnt = int(np.count_nonzero(mask))
        if not (min_px <= cnt <= max_px):
            return 0
        # Reject bright sunlit sand / ocean foam spilling across the ROI edges
        b = max(2, int(round(4 * scale)))
        border = (
            int(np.count_nonzero(mask[:b, :]))
            + int(np.count_nonzero(mask[-b:, :]))
            + int(np.count_nonzero(mask[:, :b]))
            + int(np.count_nonzero(mask[:, -b:]))
        )
        border_area = max(1, 2 * b * crop.shape[1] + 2 * b * crop.shape[0])
        if (border / float(border_area)) > 0.32:
            return 0
        # Real tool action icons are thin linework inside a compact central box
        ys, xs = np.nonzero(mask)
        bw = int(xs.max()) - int(xs.min()) + 1
        bh = int(ys.max()) - int(ys.min()) + 1
        if bw < max(12, int(round(18 * scale))) or bh < max(12, int(round(18 * scale))):
            return 0
        if (cnt / float(max(1, bw * bh))) > 0.48:
            return 0
        return cnt

    idle_w = _icon_white_score(ROD_IDLE_ROI_720)
    act_w = _icon_white_score(ROD_ACTIVE_ROI_720)
    if act_w > 0 and idle_w == 0:
        return "active"
    if idle_w > 0 and act_w == 0:
        return "idle"
    if act_w > 0 and idle_w > 0:
        return "active" if act_w > idle_w * 1.45 else ("idle" if idle_w > act_w * 1.45 else "unknown")
    return "unknown"


def detect_fishing_rod_status_pixel(frame_bgr: Any) -> str:
    """Pure-pixel check of whether the Fishing Rod is equipped on the bottom-right HUD.

    Returns:
      - `'active'`       : rod is already aiming or cast in water (shifted +70px right).
      - `'equipped'`     : thin curved diagonal fishing-rod silhouette visible in idle action slot.
      - `'not_equipped'` : empty hands (no white tool icon) or a chunky/solid non-rod tool.
      - `'unknown'`      : frame unavailable.
    """
    if not _valid_bgr(frame_bgr):
        return "unknown"

    fh, fw = frame_bgr.shape[:2]
    scale = fw / REF_W
    sx = fw / REF_W
    sy = fh / REF_H

    # 1. Check active-cast shifted slot first (`ROD_ACTIVE_ROI_720`)
    if detect_rod_action_pixel(frame_bgr) == "active":
        return "active"

    # 2. Inspect idle tool action icon (`ROD_IDLE_ROI_720`) white silhouette geometry
    rx, ry, rw, rh = _scale_roi(ROD_IDLE_ROI_720, fw, fh)
    crop = frame_bgr[ry : ry + rh, rx : rx + rw]
    if crop.size == 0:
        return "unknown"

    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    white = ((hsv[:, :, 2] >= 195) & (hsv[:, :, 1] <= 62)).astype(np.uint8)
    white_px = int(np.count_nonzero(white))

    # Empty hands -> very few white pixels in action circle
    min_px = max(35, int(round(85 * scale * scale)))
    max_px = max(380, int(round(920 * scale * scale)))
    if white_px < min_px:
        return "not_equipped"
    if white_px > max_px:
        # Too solid/chunky to be a thin fishing rod (e.g. bright UI overlay or solid tool block)
        return "not_equipped"

    ys, xs = np.nonzero(white)
    bw = int(xs.max()) - int(xs.min()) + 1
    bh = int(ys.max()) - int(ys.min()) + 1
    if bw < max(16, int(round(24 * sx))) or bh < max(18, int(round(26 * sy))):
        return "not_equipped"

    # Fishing rod silhouette is thin linework (diagonal curved shaft + dangling hook line):
    # low bounding-box fill ratio (0.08..0.38) compared to chunky solid tools (watering can/shovel/axe >0.42).
    fill_ratio = white_px / float(max(1, bw * bh))
    if not (0.08 <= fill_ratio <= 0.39):
        return "not_equipped"

    # Verify both diagonal rod body (lower-left / upper-right) and hook line presence
    sub = white[int(ys.min()) : int(ys.max()) + 1, int(xs.min()) : int(xs.max()) + 1]
    sh, sw = sub.shape[:2]
    upper_right = int(np.count_nonzero(sub[: max(1, sh // 2), sw // 2 :]))
    lower_half = int(np.count_nonzero(sub[sh // 2 :, :]))
    if upper_right < max(6, int(round(12 * scale * scale))) or lower_half < max(10, int(round(18 * scale * scale))):
        return "not_equipped"

    return "equipped"


def detect_wheel_slot_highlighted_pixel(
    frame_bgr: Any,
    slot_xy_720: tuple[int, int] = WHEEL_ROD_SLOT_720,
) -> PixelHit:
    """Detect whether the radial `[Tab]` tool-wheel slot at `slot_xy_720` has the bright golden selection fill."""
    if not _valid_bgr(frame_bgr):
        return PixelHit(found=False, source="pixel_wheel_gold")
    fh, fw = frame_bgr.shape[:2]
    sx = fw / REF_W
    sy = fh / REF_H
    cx = int(round(slot_xy_720[0] * sx))
    cy = int(round(slot_xy_720[1] * sy))
    half_x = max(24, int(round(48 * sx)))
    half_y = max(24, int(round(48 * sy)))
    x0, y0 = max(0, cx - half_x), max(0, cy - half_y)
    x1, y1 = min(fw, cx + half_x), min(fh, cy + half_y)
    if x1 <= x0 or y1 <= y0:
        return PixelHit(found=False, source="pixel_wheel_gold")
    hsv = cv2.cvtColor(frame_bgr[y0:y1, x0:x1], cv2.COLOR_BGR2HSV)
    gold = (
        (hsv[:, :, 0] >= 14)
        & (hsv[:, :, 0] <= 36)
        & (hsv[:, :, 1] >= 95)
        & (hsv[:, :, 2] >= 185)
    )
    cnt = int(np.count_nonzero(gold))
    min_gold = max(220, int(round(850 * sx * sy)))
    if cnt >= min_gold:
        rect = Rect(x=x0, y=y0, width=x1 - x0, height=y1 - y0)
        return PixelHit(
            found=True,
            confidence=round(min(0.99, cnt / float(max(1, min_gold * 2))), 3),
            center=(cx, cy),
            rect=rect,
            source="pixel_wheel_gold",
            detail=f"ô cần câu đang sáng vàng ({cnt}px)",
        )
    return PixelHit(found=False, source="pixel_wheel_gold")


def _vivid_danger_red_mask(crop_bgr: Any) -> Any:
    """Return binary uint8 mask (0/255) of Petit Planet's danger-red ocean & shore struggle pixels.

    Covers vivid red, bright AA red over sunlit sea foam, and cool cyan-ocean-blended crimson
    (`H 146..165, R-G >= 52`) while rejecting sunset orange, brown wood, and warm beach sand.
    """
    hsv = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2HSV)
    b = crop_bgr[:, :, 0].astype(np.int16)
    g = crop_bgr[:, :, 1].astype(np.int16)
    r = crop_bgr[:, :, 2].astype(np.int16)
    max_gb = np.maximum(g, b)
    rgb_red = (r >= 165) & ((r - max_gb) >= 52)

    h = hsv[:, :, 0]
    s = hsv[:, :, 1]
    v = hsv[:, :, 2]
    band_hi = (h >= 166) & (s >= 110) & (v >= 140)
    band_pure = (h <= 2) & (s >= 130) & (v >= 150)
    band_warm = (h >= 3) & (h <= 8) & (s >= 185) & (v >= 180)
    band_aa = (((h >= 170) & (s >= 75) & (v >= 165)) | ((h <= 2) & (s >= 95) & (v >= 180)))
    band_cool_ocean = (h >= 146) & (h <= 165) & (s >= 85) & (v >= 165) & ((r - g) >= 52)
    return ((((band_hi | band_pure | band_warm | band_aa) & rgb_red) | band_cool_ocean)).astype(np.uint8) * 255


def build_static_red_mask(
    frame_bgr: Any,
    roi: Rect | tuple[int, int, int, int] | None = None,
) -> Any:
    """Capture dilated mask of any pre-existing red scenery (lanterns/flowers/roofs) before fish fight."""
    if not _valid_bgr(frame_bgr):
        return None
    rx, ry, rw, rh = _roi_tuple(frame_bgr, roi, RED_STRUGGLE_ROI_720)
    crop = frame_bgr[ry : ry + rh, rx : rx + rw]
    if crop.size == 0:
        return None
    red_mask = _vivid_danger_red_mask(crop)
    return cv2.dilate(red_mask, np.ones((11, 11), dtype=np.uint8))


def detect_red_struggle_pixel(
    frame_bgr: Any,
    *,
    roi: Rect | tuple[int, int, int, int] | None = None,
    static_red_mask: Any = None,
) -> PixelHit:
    """Detect ANY vivid danger-red fish-struggle pixels (red line, curved/short line, or red tension glow) in <0.4ms.

    Subtracts `static_red_mask` captured before hooking so static shore flowers/lanterns NEVER pause reeling,
    while reacting on the very first frame when danger red appears (and clearing instantly when red vanishes).
    """
    if not _valid_bgr(frame_bgr):
        return PixelHit(found=False, source="pixel_red_struggle")

    fh, fw = frame_bgr.shape[:2]
    scale = fw / REF_W
    rx, ry, rw, rh = _roi_tuple(frame_bgr, roi, RED_STRUGGLE_ROI_720)
    crop = frame_bgr[ry : ry + rh, rx : rx + rw]
    if crop.size == 0:
        return PixelHit(found=False, source="pixel_red_struggle")

    red_mask = _vivid_danger_red_mask(crop)
    if static_red_mask is not None and getattr(static_red_mask, "shape", None) == red_mask.shape:
        red_mask = cv2.bitwise_and(red_mask, cv2.bitwise_not(static_red_mask))

    total_red = int(cv2.countNonZero(red_mask))
    min_total_px = max(18, int(round(28 * scale * scale)))
    if total_red < min_total_px:
        return PixelHit(found=False, source="pixel_red_struggle")

    # Bridge tiny foam breaks along thin red line / warning arc and check coherent cluster size
    bridged = cv2.dilate(red_mask, np.ones((5, 5), dtype=np.uint8))
    num_lbl, _, stats, _ = cv2.connectedComponentsWithStats(bridged)
    min_cluster_raw = max(14, int(round(22 * scale * scale)))
    best_raw = 0
    best_rect: Rect | None = None
    for lbl in range(1, num_lbl):
        bx, by, bw, bh = int(stats[lbl, 0]), int(stats[lbl, 1]), int(stats[lbl, 2]), int(stats[lbl, 3])
        raw_px = int(cv2.countNonZero(red_mask[by : by + bh, bx : bx + bw]))
        if raw_px >= min_cluster_raw and raw_px > best_raw:
            best_raw = raw_px
            best_rect = Rect(x=rx + bx, y=ry + by, width=bw, height=bh)

    if best_rect is None:
        return PixelHit(found=False, source="pixel_red_struggle")

    conf = min(0.99, 0.72 + min(0.27, best_raw / max(120.0, 260.0 * scale * scale)))
    return PixelHit(
        found=True,
        confidence=round(conf, 3),
        center=best_rect.center,
        rect=best_rect,
        source="pixel_red_struggle",
        detail=f"đỏ vùng vẫy ({best_raw}px)",
    )


# =============================================================================
# 2. EXPLORE ASSIST: PURE-PIXEL `[F] NHẶT / HÁI` & DIALOGUE DETECTOR
# =============================================================================


def detect_interact_pickup_pixel(
    frame_bgr: Any,
    *,
    roi: Rect | tuple[int, int, int, int] | None = None,
) -> PixelHit:
    """Detect Petit Planet's `[F] Nhặt / Hái / 拾取` interact prompt in <0.5ms (ZERO templates, ZERO OCR).

    Calibrated directly from real Petit Planet assets:
      - `pickup_label.png` (Vietnamese `Nhặt`, 64x33) & `pickup_text.png` (80x34):
          * Espresso-charcoal pill fill: `BGR ≈ (43, 46, 54)` (`V ≈ 53..55`, `S ≈ 51`)
          * Warm-cream bold text:        `BGR ≈ (215, 247, 251)` (`V ≈ 240..255`, `S ≈ 26..53`)
      - `interact_f.png` (17x14 at 720p):
          * Dark olive-charcoal `[F]` keycap (`RGB ≈ (81, 72, 57)`, `V ≈ 85`) with bright cream `'F'` glyph (`V ≈ 240`)!

    Uses a 2-pass Word-First + Pill-Union architecture so it works reliably across:
      - Dark backgrounds (trees, shadows, night sky — word anchoring never merges into dark scenery!)
      - Bright sunlit sand/grass (handles semi-transparent alpha-blended pill edges)
      - All resolutions (720p, 768p, 900p, 1080p, 1440p, 4K) and both dark & light `[F]` keycap styles.
    """
    if not _valid_bgr(frame_bgr):
        return PixelHit(found=False, source="pixel_f_pill")

    fh, fw = frame_bgr.shape[:2]
    sx = fw / REF_W
    sy = fh / REF_H
    rx, ry, rw, rh = _roi_tuple(frame_bgr, roi, INTERACT_SCAN_ROI_720)
    crop = frame_bgr[ry : ry + rh, rx : rx + rw]
    ch, cw = crop.shape[:2]
    if ch < 24 or cw < 60:
        return PixelHit(found=False, source="pixel_f_pill")

    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    b = crop[:, :, 0].astype(np.int16)
    g = crop[:, :, 1].astype(np.int16)
    r = crop[:, :, 2].astype(np.int16)
    s = hsv[:, :, 1]
    v = hsv[:, :, 2]

    # 1. Dark warm-charcoal pill mask (covers exact `#362E2B` AND alpha-blended charcoal over sunlit terrain)
    charcoal = (
        (v >= 18)
        & (v <= 132)
        & (s <= 96)
        & (np.abs(r - b) <= 42)
        & (np.abs(g - b) <= 34)
    )
    # Exact Petit Planet espresso-charcoal `#362E2B` (BGR ~ [43, 46, 54])
    exact_espresso = (
        (np.abs(b - 43) <= 24)
        & (np.abs(g - 46) <= 24)
        & (np.abs(r - 54) <= 26)
        & (r >= b - 8)
    )
    # 2. Bright crisp warm-cream / white UI text (`Nhặt`, `Hái`, `拾取`, `F`)
    cream_ink = (v >= 165) & (s <= 88) & (r >= 160) & (g >= 158) & (b >= 135)

    core_x0 = int(round(INTERACT_CORE_X_MIN * sx))
    core_x1 = int(round(INTERACT_CORE_X_MAX * sx))
    core_y0 = int(round(INTERACT_CORE_Y_MIN * sy))
    core_y1 = int(round(INTERACT_CORE_Y_MAX * sy))

    def _check_f_keycap_left(abs_x: int, abs_y: int, pill_h: int) -> tuple[bool, str]:
        """Verify paired `[F]` keycap directly to the left of the interact pill (dark OR light keycap)."""
        f_w = max(20, int(round(56 * sx)))
        f_pad_y = max(4, int(round(8 * sy)))
        fx0 = max(0, abs_x - f_w - max(2, int(round(6 * sx))))
        fx1 = max(fx0 + 4, min(fw, abs_x + max(2, int(round(4 * sx)))))
        fy0 = max(0, abs_y - f_pad_y)
        fy1 = min(fh, abs_y + pill_h + f_pad_y)
        f_patch = frame_bgr[fy0:fy1, fx0:fx1]
        if f_patch.size == 0 or f_patch.shape[0] < 10 or f_patch.shape[1] < 10:
            return False, ""
        fhsv = cv2.cvtColor(f_patch, cv2.COLOR_BGR2HSV)
        fv = fhsv[:, :, 2]
        fs = fhsv[:, :, 1]
        f_bright = (fv >= 165) & (fs <= 95)
        f_dark = (fv >= 24) & (fv <= 135) & (fs <= 105)
        bright_ratio = float(np.mean(f_bright))
        dark_ratio = float(np.mean(f_dark))

        # Style A (Real Petit Planet `interact_f.png`): dark olive/charcoal keycap + compact bright cream `'F'` glyph!
        # Mask bright pixels by closed dark keycap interior so sunlit beach/snow around the keycap never obscures `'F'`!
        fk = max(5, int(round(7 * sx)) | 1)
        f_dark_filled = cv2.morphologyEx(f_dark.astype(np.uint8), cv2.MORPH_CLOSE, np.ones((fk, fk), dtype=np.uint8)) > 0
        f_inner_glyph = f_bright & f_dark_filled
        inner_glyph_ratio = float(np.mean(f_inner_glyph))
        if 0.010 <= inner_glyph_ratio <= 0.42 and dark_ratio >= 0.16:
            g_num, _, g_st, _ = cv2.connectedComponentsWithStats(
                cv2.dilate(f_inner_glyph.astype(np.uint8), np.ones((3, 3), dtype=np.uint8))
            )
            min_gh = max(6, int(round(8 * sy)))
            max_gh = max(20, int(round(32 * sy)))
            min_gw = max(4, int(round(5 * sx)))
            max_gw = max(18, int(round(28 * sx)))
            for gi in range(1, g_num):
                gw = int(g_st[gi, 2])
                gh = int(g_st[gi, 3])
                if min_gw <= gw <= max_gw and min_gh <= gh <= max_gh:
                    return True, "dark_F"

        # Style B (Light/inverted keycap): bright cream/white square with dark `'F'` inside
        if bright_ratio >= 0.16 and float(np.mean(fv <= 125)) >= 0.08:
            return True, "light_F"
        return False, ""

    best_hit: PixelHit | None = None

    # ---- PASS 1: WORD-FIRST ANCHORING (immune to BOTH dark forest/night AND bright sunlit beach/snow!) ----
    # Keep horizontal closing tight (~7px@720p, ~11px@1080p) so it closes letter strokes inside the pill
    # WITHOUT ever bridging the ~14-18px gap between the dark `[F]` keycap and the `Nhặt` pill!
    ck_y = max(5, int(round(9 * sy)) | 1)
    ck_x = max(5, int(round(7 * sx)) | 1)
    charcoal_filled = cv2.morphologyEx(charcoal.astype(np.uint8), cv2.MORPH_CLOSE, np.ones((ck_y, ck_x), dtype=np.uint8))
    in_pill_ink = cream_ink & (charcoal_filled > 0)

    kw_x = max(5, int(round(7 * sx)) | 1)
    kw_y = max(3, int(round(3 * sy)) | 1)
    word_blobs = cv2.dilate(in_pill_ink.astype(np.uint8), np.ones((kw_y, kw_x), dtype=np.uint8))
    w_num, _, w_stats, _ = cv2.connectedComponentsWithStats(word_blobs)

    min_ww = max(14, int(round(20 * sx)))
    max_ww = max(140, int(round(250 * sx)))
    min_wh = max(8, int(round(10 * sy)))
    max_wh = max(28, int(round(44 * sy)))

    for lbl in range(1, w_num):
        wx, wy, ww, wh = int(w_stats[lbl, 0]), int(w_stats[lbl, 1]), int(w_stats[lbl, 2]), int(w_stats[lbl, 3])
        if not (min_ww <= ww <= max_ww and min_wh <= wh <= max_wh):
            continue
        if (ww / float(max(1, wh))) < 1.05:
            continue

        # Dilated word box already includes ~(kw_y//2, kw_x//2) margin; add tight padding so box stays inside the pill
        pad_y = max(2, int(round(2.5 * sy)))
        pad_x = max(3, int(round(4 * sx)))
        px0 = max(0, wx - pad_x)
        px1 = min(cw, wx + ww + pad_x)
        py0 = max(0, wy - pad_y)
        py1 = min(ch, wy + wh + pad_y)
        pw = px1 - px0
        ph = py1 - py0
        if pw < max(26, int(round(34 * sx))) or ph < max(14, int(round(17 * sy))):
            continue

        band_h = max(2, min(4, max(2, ph // 8)))
        top_dark = float(np.mean(charcoal[py0 : min(ch, py0 + band_h), px0:px1]))
        bot_dark = float(np.mean(charcoal[max(0, py1 - band_h) : py1, px0:px1]))
        if top_dark < 0.50 or bot_dark < 0.50:
            continue

        p_white = float(np.mean(in_pill_ink[py0:py1, px0:px1]))
        p_dark = float(np.mean(charcoal[py0:py1, px0:px1]))
        p_esp = float(np.mean(exact_espresso[py0:py1, px0:px1]))
        if not (0.032 <= p_white <= 0.52 and p_dark >= 0.36):
            continue

        p_s = s[py0:py1, px0:px1]
        p_v = v[py0:py1, px0:px1]
        if float(np.mean((p_s >= 95) & (p_v >= 125))) > 0.16:
            continue

        contrast = float(np.percentile(p_v.ravel(), 96) - np.percentile(p_v.ravel(), 30))
        if contrast < 78.0:
            continue

        abs_x = rx + px0
        abs_y = ry + py0
        has_f_badge, f_style = _check_f_keycap_left(abs_x, abs_y, ph)
        in_core_col = (core_x0 <= abs_x <= core_x1) and (core_y0 <= (abs_y + ph // 2) <= core_y1)
        exact_core_pill = in_core_col and p_esp >= 0.42 and top_dark >= 0.72 and bot_dark >= 0.72 and contrast >= 105.0

        if not has_f_badge and not exact_core_pill:
            continue

        conf = min(
            0.99,
            0.54
            + (0.24 if has_f_badge else 0.0)
            + (0.12 if in_core_col else 0.0)
            + 0.10 * min(1.0, p_esp / 0.60),
        )
        rect = Rect(x=abs_x, y=abs_y, width=pw, height=ph)
        cand = PixelHit(
            found=True,
            confidence=round(conf, 3),
            center=rect.center,
            rect=rect,
            source="pixel_f_pill",
            detail=f"F={f_style or 'core'}, esp={p_esp:.2f}, ink={p_white:.2f}, {pw}x{ph}",
        )
        if best_hit is None or cand.confidence > best_hit.confidence:
            best_hit = cand

    if best_hit is not None:
        return best_hit

    # ---- PASS 2: CLOSED-CHARCOAL PILL FALLBACK (immune to bright beach/snow outside pill!) ----
    num_lbl, _, stats, _ = cv2.connectedComponentsWithStats(charcoal_filled)

    min_w = max(28, int(round(36 * sx)))
    max_w = max(140, int(round(270 * sx)))
    min_h = max(14, int(round(17 * sy)))
    max_h = max(36, int(round(54 * sy)))

    for lbl in range(1, num_lbl):
        px, py, pw, ph, area = int(stats[lbl, 0]), int(stats[lbl, 1]), int(stats[lbl, 2]), int(stats[lbl, 3]), int(stats[lbl, 4])
        if not (min_w <= pw <= max_w and min_h <= ph <= max_h):
            continue
        aspect = pw / float(max(1, ph))
        if aspect < 1.25 or aspect > 8.5:
            continue
        if (area / float(max(1, pw * ph))) < 0.58:
            continue

        band_h = max(2, min(4, ph // 6))
        top_dark = float(np.mean(charcoal[py : py + band_h, px : px + pw]))
        bot_dark = float(np.mean(charcoal[py + ph - band_h : py + ph, px : px + pw]))
        if top_dark < 0.55 or bot_dark < 0.55:
            continue

        my0 = py + max(2, int(round(ph * 0.14)))
        my1 = py + max(my0 - py + 2, int(round(ph * 0.86)))
        mx0 = px + max(2, int(round(pw * 0.04)))
        mx1 = px + max(mx0 - px + 4, int(round(pw * 0.96)))
        white_ratio = float(np.mean(cream_ink[my0:my1, mx0:mx1]))
        dark_ratio = float(np.mean(charcoal[my0:my1, mx0:mx1]))
        if not (0.032 <= white_ratio <= 0.48 and dark_ratio >= 0.36):
            continue

        mid_s = s[my0:my1, mx0:mx1]
        mid_v = v[my0:my1, mx0:mx1]
        if float(np.mean((mid_s >= 95) & (mid_v >= 125))) > 0.16:
            continue
        contrast = float(np.percentile(mid_v.ravel(), 96) - np.percentile(mid_v.ravel(), 30))
        if contrast < 78.0:
            continue

        abs_x = rx + px
        abs_y = ry + py
        has_f_badge, f_style = _check_f_keycap_left(abs_x, abs_y, ph)
        in_core_col = (core_x0 <= abs_x <= core_x1) and (core_y0 <= (abs_y + ph // 2) <= core_y1)
        if not has_f_badge and not (in_core_col and top_dark >= 0.74 and bot_dark >= 0.74 and contrast >= 105.0):
            continue

        conf = min(
            0.99,
            0.52
            + (0.24 if has_f_badge else 0.0)
            + (0.12 if in_core_col else 0.0)
            + 0.12 * min(1.0, (top_dark + bot_dark) * 0.5),
        )
        rect = Rect(x=abs_x, y=abs_y, width=pw, height=ph)
        cand = PixelHit(
            found=True,
            confidence=round(conf, 3),
            center=rect.center,
            rect=rect,
            source="pixel_f_pill",
            detail=f"F={f_style or 'core'}, ink={white_ratio:.2f}, dark={dark_ratio:.2f}, {pw}x{ph}",
        )
        if best_hit is None or cand.confidence > best_hit.confidence:
            best_hit = cand

    return best_hit if best_hit is not None else PixelHit(found=False, source="pixel_f_pill")


def detect_dialogue_state_pixel(frame_bgr: Any) -> DialoguePixelState:
    """Pure-pixel DialogueDetector (ZERO templates, <0.4ms).

    - Checks warm cream dialogue bubble body (`BGR ~ [212, 234, 236]` >= 60% + text ink >= 0.3%).
    - Pauses cleanly (`action='choice'`) if right-side golden/charcoal choice pills are visible.
    - Pauses cleanly (`action='waiting_dots'`) if the bottom 3-dot waiting wave (`○ ○ ○`) is visible.
    - Otherwise returns `action='advance'` so ExploreAssist can advance dialogue safely.
    """
    if not _valid_bgr(frame_bgr):
        return DialoguePixelState(active=False, action="none")

    fh, fw = frame_bgr.shape[:2]
    sx = fw / REF_W
    sy = fh / REF_H

    bx, by, bw, bh = _scale_roi(DIALOGUE_BUBBLE_ROI_720, fw, fh)
    box = frame_bgr[by : by + bh, bx : bx + bw]
    if box.size == 0:
        return DialoguePixelState(active=False, action="none")

    b = box[:, :, 0].astype(np.int16)
    g = box[:, :, 1].astype(np.int16)
    r = box[:, :, 2].astype(np.int16)
    cream = (
        (b >= 188) & (b <= 240)
        & (g >= 212) & (g <= 253)
        & (r >= 218) & (r <= 255)
        & (r >= b + 8)
    )
    cream_ratio = float(np.mean(cream))
    if cream_ratio < 0.60:
        return DialoguePixelState(active=False, action="none", cream_ratio=round(cream_ratio, 3))

    ink = np.maximum(np.maximum(np.abs(b - 212), np.abs(g - 234)), np.abs(r - 236)) > 35
    if float(np.mean(ink)) < 0.003:
        return DialoguePixelState(active=False, action="none", cream_ratio=round(cream_ratio, 3))

    # 1. Choice pill guard (right column: golden quest pills or charcoal option pills)
    cx, cy, cw, ch = _scale_roi(DIALOGUE_CHOICE_ROI_720, fw, fh)
    croi = frame_bgr[cy : cy + ch, cx : cx + cw]
    cb = croi[:, :, 0].astype(np.int16)
    cg = croi[:, :, 1].astype(np.int16)
    cr = croi[:, :, 2].astype(np.int16)
    min_cw = max(55, int(round(85 * sx)))
    min_ch = max(20, int(round(30 * sy)))
    max_ch = max(65, int(round(96 * sy)))

    choice_count = 0
    gold_pill = (np.abs(cb - 106) <= 10) & (np.abs(cg - 211) <= 10) & (np.abs(cr - 244) <= 10)
    cnt_g, _, st_g, _ = cv2.connectedComponentsWithStats(gold_pill.astype(np.uint8))
    for i in range(1, cnt_g):
        x, y, w, h, area = int(st_g[i, 0]), int(st_g[i, 1]), int(st_g[i, 2]), int(st_g[i, 3]), int(st_g[i, 4])
        if w >= min_cw and min_ch <= h <= max_ch and (area / float(max(1, w * h))) >= 0.48:
            patch = croi[y : y + h, x : x + w]
            if float(np.mean((patch[:, :, 0] < 120) & (patch[:, :, 1] < 120) & (patch[:, :, 2] < 130))) >= 0.015:
                choice_count += 1

    char_pill = (np.abs(cb - 42) <= 16) & (np.abs(cg - 46) <= 16) & (np.abs(cr - 53) <= 16)
    cnt_c, _, st_c, _ = cv2.connectedComponentsWithStats(char_pill.astype(np.uint8))
    for i in range(1, cnt_c):
        x, y, w, h, area = int(st_c[i, 0]), int(st_c[i, 1]), int(st_c[i, 2]), int(st_c[i, 3]), int(st_c[i, 4])
        if w >= min_cw and min_ch <= h <= max_ch and (area / float(max(1, w * h))) >= 0.48:
            patch = croi[y : y + h, x : x + w]
            if float(np.mean((patch[:, :, 0] > 185) & (patch[:, :, 1] > 185) & (patch[:, :, 2] > 185))) >= 0.015:
                choice_count += 1

    if choice_count > 0:
        return DialoguePixelState(
            active=True,
            action="choice",
            choice_count=choice_count,
            cream_ratio=round(cream_ratio, 3),
            detail=f"tạm dừng ({choice_count} lựa chọn NPC)",
        )

    # 2. 3-dot waiting wave guard (`○ ○ ○` at bottom-center of bubble)
    dx, dy, dw, dh = _scale_roi(DIALOGUE_DOTS_ROI_720, fw, fh)
    dcrop = frame_bgr[dy : dy + dh, dx : dx + dw]
    if dcrop.size > 0:
        db = dcrop[:, :, 0].astype(np.int16)
        dg = dcrop[:, :, 1].astype(np.int16)
        dr = dcrop[:, :, 2].astype(np.int16)
        ddiff = np.maximum(np.maximum(np.abs(db - 212), np.abs(dg - 234)), np.abs(dr - 236))
        cnt_d, _, st_d, _ = cv2.connectedComponentsWithStats((ddiff > 25).astype(np.uint8))
        dmin = max(5, int(round(7 * sx)))
        dmax = max(14, int(round(20 * sx)))
        darea = max(25, int(round(45 * sx * sy)))
        dots = [
            int(st_d[i, 1])
            for i in range(1, cnt_d)
            if dmin <= int(st_d[i, 2]) <= dmax and dmin <= int(st_d[i, 3]) <= dmax and int(st_d[i, 4]) >= darea
        ]
        if len(dots) >= 3 and (max(dots) - min(dots)) <= max(4, int(round(5 * sy))):
            return DialoguePixelState(
                active=True,
                action="waiting_dots",
                cream_ratio=round(cream_ratio, 3),
                detail="đang chờ dấu 3 chấm",
            )

    return DialoguePixelState(
        active=True,
        action="advance",
        cream_ratio=round(cream_ratio, 3),
        detail=f"hộp thoại kem ({cream_ratio:.2f})",
    )


# =============================================================================
# 3. COOKING: PURE-PIXEL BUTTON, ESC SKIP PROMPT & REWARD SCREEN
# =============================================================================


def detect_cook_button_pixel(
    frame_bgr: Any,
    *,
    roi: Rect | tuple[int, int, int, int] | None = None,
) -> PixelHit:
    """Detect Petit Planet's golden-amber `"Nấu Ăn" / "Cook"` pill button in <0.4ms (ZERO templates).

    Calibrated on real `cook_button.png` (`168x41`, H_p50=21, S_p50=178, V_p50=237, R-B_p50=164,
    88.1% solid warm gold-amber pill). Automatically returns `found=False` when ingredients run out
    because the game grays out the button.
    """
    if not _valid_bgr(frame_bgr):
        return PixelHit(found=False, source="pixel_cook_btn")

    fh, fw = frame_bgr.shape[:2]
    sx = fw / REF_W
    sy = fh / REF_H
    rx, ry, rw, rh = _roi_tuple(frame_bgr, roi, COOK_BUTTON_ROI_720)
    crop = frame_bgr[ry : ry + rh, rx : rx + rw]
    if crop.size == 0:
        return PixelHit(found=False, source="pixel_cook_btn")

    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    b = crop[:, :, 0].astype(np.int16)
    g = crop[:, :, 1].astype(np.int16)
    r = crop[:, :, 2].astype(np.int16)

    # Accept BOTH vivid golden-amber AND Petit Planet's soft pastel lemon-cream active "Nấu Ăn" button
    # (neutral gray disabled buttons have S < 18 or R-B < 12 or V < 170 and are still strictly rejected!)
    vivid_gold = (
        (hsv[:, :, 0] >= 12)
        & (hsv[:, :, 0] <= 36)
        & (hsv[:, :, 1] >= 80)
        & (hsv[:, :, 2] >= 150)
        & ((r - b) >= 50)
        & ((g - b) >= 24)
    )
    # Pastel lemon-cream pill ONLY allowed in the bottom cooking bar (y >= 0.72 of frame)
    row_ys = (np.arange(rh, dtype=np.float32) + float(ry)) / float(max(1, fh))
    lower_bar_mask = (row_ys >= 0.72)[:, None]
    pastel_cream = (
        lower_bar_mask
        & (hsv[:, :, 0] >= 12)
        & (hsv[:, :, 0] <= 46)
        & (hsv[:, :, 1] >= 22)
        & (hsv[:, :, 2] >= 182)
        & ((r - b) >= 16)
        & ((g - b) >= 12)
    )
    gold = (vivid_gold | pastel_cream).astype(np.uint8)
    # Close thin letter cutouts inside the pill button (scales cleanly across 720p/1080p/1440p)
    ky = max(5, int(round(7 * sy)) | 1)
    kx = max(9, int(round(13 * sx)) | 1)
    closed = cv2.morphologyEx(gold, cv2.MORPH_CLOSE, np.ones((ky, kx), dtype=np.uint8))
    num_lbl, _, stats, _ = cv2.connectedComponentsWithStats(closed)

    min_w = max(55, int(round(68 * sx)))
    max_w = max(260, int(round(420 * sx)))
    min_h = max(16, int(round(20 * sy)))
    max_h = max(56, int(round(92 * sy)))

    best_hit: PixelHit | None = None
    for lbl in range(1, num_lbl):
        bx, by, bw, bh, area = int(stats[lbl, 0]), int(stats[lbl, 1]), int(stats[lbl, 2]), int(stats[lbl, 3]), int(stats[lbl, 4])
        if not (min_w <= bw <= max_w and min_h <= bh <= max_h):
            continue
        aspect = bw / float(max(1, bh))
        if not (1.7 <= aspect <= 8.5):
            continue
        fill = area / float(max(1, bw * bh))
        if fill < 0.55:
            continue

        raw_gold_ratio = float(np.mean(gold[by : by + bh, bx : bx + bw] > 0))
        if raw_gold_ratio < 0.45:
            continue

        # Verify crisp text strokes inside button (white or dark brown text over amber fill)
        patch = crop[by : by + bh, bx : bx + bw]
        non_gold_ratio = 1.0 - raw_gold_ratio
        gray_std = float(cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY).std())
        if non_gold_ratio < 0.015 and gray_std < 9.0:
            continue

        # Prefer lower-screen horizontal pill matching Petit Planet's bottom "Nấu Ăn" button (~4:1 aspect)
        cy_norm = (ry + by + bh * 0.5) / float(max(1, fh))
        y_score = max(0.0, min(1.0, (cy_norm - 0.50) / 0.40))
        aspect_score = max(0.0, 1.0 - abs(aspect - 4.1) / 4.2)
        conf = min(
            0.99,
            0.40 * min(1.0, raw_gold_ratio / 0.78)
            + 0.24 * fill
            + 0.16 * aspect_score
            + 0.20 * y_score,
        )
        rect = Rect(x=rx + bx, y=ry + by, width=bw, height=bh)
        cand = PixelHit(
            found=True,
            confidence=round(conf, 3),
            center=rect.center,
            rect=rect,
            source="pixel_cook_btn",
            detail=f"gold={raw_gold_ratio:.2f}, y={cy_norm:.2f}, {bw}x{bh}",
        )
        if best_hit is None or cand.confidence > best_hit.confidence:
            best_hit = cand

    return best_hit if best_hit is not None else PixelHit(found=False, source="pixel_cook_btn")


def snapshot_cook_esc_baseline(frame_bgr: Any) -> Any:
    """Capture top-right baseline grayscale patch before cooking starts."""
    if not _valid_bgr(frame_bgr):
        return None
    fh, fw = frame_bgr.shape[:2]
    rx, ry, rw, rh = _scale_roi(COOK_ESC_ROI_720, fw, fh)
    crop = frame_bgr[ry : ry + rh, rx : rx + rw]
    if crop.size == 0:
        return None
    return cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)


def detect_cook_esc_pixel(
    frame_bgr: Any,
    *,
    baseline_gray: Any = None,
) -> PixelHit:
    """Detect the top-right `[Esc] Bỏ qua / 跳过 ⏭` cooking cutscene skip prompt via pure pixels."""
    if not _valid_bgr(frame_bgr):
        return PixelHit(found=False, source="pixel_cook_esc")

    fh, fw = frame_bgr.shape[:2]
    sx = fw / REF_W
    sy = fh / REF_H
    rx, ry, rw, rh = _scale_roi(COOK_ESC_ROI_720, fw, fh)
    crop = frame_bgr[ry : ry + rh, rx : rx + rw]
    if crop.size == 0:
        return PixelHit(found=False, source="pixel_cook_esc")

    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    if baseline_gray is not None and getattr(baseline_gray, "shape", None) == gray.shape:
        if float(np.mean(cv2.absdiff(gray, baseline_gray))) < 3.5:
            return PixelHit(found=False, source="pixel_cook_esc")

    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    dark = (hsv[:, :, 2] <= 122) & (hsv[:, :, 1] <= 105)
    bright = (hsv[:, :, 2] >= 165) & (hsv[:, :, 1] <= 95)

    # Compact dark `[Esc]` keycap badge (real `cook_esc_prompt.png` = 27x14, dark=53%, white=11%)
    closed = cv2.morphologyEx(dark.astype(np.uint8), cv2.MORPH_CLOSE, np.ones((3, 5), dtype=np.uint8))
    num_lbl, _, stats, _ = cv2.connectedComponentsWithStats(closed)

    min_w = max(14, int(round(18 * sx)))
    max_w = max(46, int(round(68 * sx)))
    min_h = max(9, int(round(11 * sy)))
    max_h = max(24, int(round(36 * sy)))

    for lbl in range(1, num_lbl):
        ex, ey, ew, eh, area = int(stats[lbl, 0]), int(stats[lbl, 1]), int(stats[lbl, 2]), int(stats[lbl, 3]), int(stats[lbl, 4])
        if not (min_w <= ew <= max_w and min_h <= eh <= max_h):
            continue
        aspect = ew / float(max(1, eh))
        if not (1.15 <= aspect <= 3.6):
            continue
        if (area / float(max(1, ew * eh))) < 0.55:
            continue

        # White "Esc" text inside the dark keycap
        esc_white = float(np.mean(bright[ey : ey + eh, ex : ex + ew]))
        if not (0.04 <= esc_white <= 0.45):
            continue

        # Paired bright cream/white `Bỏ qua / 跳过 / ⏭` text + skip icon aligned to the right of `[Esc]`
        sx0 = min(crop.shape[1] - 1, ex + ew + max(2, int(round(4 * sx))))
        sx1 = min(crop.shape[1], ex + ew + max(45, int(round(150 * sx))))
        sy0 = max(0, ey - max(4, int(round(8 * sy))))
        sy1 = min(crop.shape[0], ey + eh + max(4, int(round(8 * sy))))
        if sx1 - sx0 < 12 or sy1 - sy0 < 8:
            continue
        right_bright = int(np.count_nonzero(bright[sy0:sy1, sx0:sx1]))
        min_right_px = max(16, int(round(24 * sx * sy)))
        if right_bright >= min_right_px:
            rect = Rect(x=rx + ex, y=ry + ey, width=sx1 - ex, height=eh)
            return PixelHit(
                found=True,
                confidence=0.90,
                center=rect.center,
                rect=rect,
                source="pixel_cook_esc",
                detail=f"esc={ew}x{eh}, right_px={right_bright}",
            )

    # Fallback 2 (Night Sky / Dark Trees safe!):
    # When the background behind `[Esc] Bỏ Qua ⏭` is dark night sky/trees, the dark `[Esc]` box
    # merges into the background. Detect the crisp horizontal bright white `[Esc] Bỏ Qua ⏭` text+icon strip!
    white_txt = (hsv[:, :, 2] >= 182) & (hsv[:, :, 1] <= 75)
    # Close horizontal letter gaps across "Esc   Bỏ Qua ⏭" into a single crisp horizontal pill
    h_close_k = max(13, int(round(26 * sx)) | 1)
    v_close_k = max(3, int(round(5 * sy)) | 1)
    merged_w = cv2.morphologyEx(white_txt.astype(np.uint8), cv2.MORPH_CLOSE, np.ones((v_close_k, h_close_k), dtype=np.uint8))
    w_lbl, _, w_stats, _ = cv2.connectedComponentsWithStats(merged_w)
    min_tw = max(55, int(round(78 * sx)))
    max_tw = max(180, int(round(235 * sx)))
    min_th = max(8, int(round(10 * sy)))
    max_th = max(24, int(round(36 * sy)))
    for lbl in range(1, w_lbl):
        wx, wy, ww, wh, _ = int(w_stats[lbl, 0]), int(w_stats[lbl, 1]), int(w_stats[lbl, 2]), int(w_stats[lbl, 3]), int(w_stats[lbl, 4])
        if not (min_tw <= ww <= max_tw and min_th <= wh <= max_th):
            continue
        if (ww / float(max(1, wh))) < 3.2:
            continue
        patch_w = white_txt[wy : wy + wh, wx : wx + ww]
        w_ratio = float(np.mean(patch_w))
        if not (0.08 <= w_ratio <= 0.58):
            continue
        # Must sit over a darker local backdrop (high contrast white-on-dark `[Esc] Bỏ Qua ⏭`!)
        pad_y0 = max(0, wy - 4)
        pad_y1 = min(crop.shape[0], wy + wh + 4)
        pad_x0 = max(0, wx - 4)
        pad_x1 = min(crop.shape[1], wx + ww + 4)
        bg_v = hsv[pad_y0:pad_y1, pad_x0:pad_x1, 2]
        bg_dark = float(np.mean(bg_v <= 145))
        contrast = float(np.percentile(bg_v.ravel(), 98) - np.percentile(bg_v.ravel(), 25))
        if bg_dark >= 0.40 and contrast >= 58.0:
            rect = Rect(x=rx + wx, y=ry + wy, width=ww, height=wh)
            return PixelHit(
                found=True,
                confidence=0.88,
                center=rect.center,
                rect=rect,
                source="pixel_cook_esc",
                detail=f"night_esc={ww}x{wh}, w={w_ratio:.2f}, c={contrast:.0f}",
            )

    return PixelHit(found=False, source="pixel_cook_esc")


def detect_cook_reward_pixel(frame_bgr: Any) -> PixelHit:
    """Detect Petit Planet's `"★ Nhận Vật Phẩm ★" + "Nhấn vào màn hình để tiếp tục"` overlay (<0.4ms).

    Works on BOTH dark night floors AND bright snowy/daylight floors (bottom strip does NOT require
    a dark floor backdrop — uses the invariant dark top vignette + golden/cream title + crisp bottom text!).
    """
    if not _valid_bgr(frame_bgr):
        return PixelHit(found=False, source="pixel_cook_reward")

    fh, fw = frame_bgr.shape[:2]
    tx, ty, tw, th = _scale_roi(COOK_REWARD_TITLE_ROI_720, fw, fh)
    cx, cy, cw, ch = _scale_roi(COOK_REWARD_CONT_ROI_720, fw, fh)
    title_bgr = frame_bgr[ty : ty + th, tx : tx + tw]
    cont_bgr = frame_bgr[cy : cy + ch, cx : cx + cw]
    if title_bgr.size == 0 or cont_bgr.size == 0:
        return PixelHit(found=False, source="pixel_cook_reward")

    # 1. Top-center golden OR pale-gold/cream `★ Nhận Vật Phẩm ★` + gift-box icon over dark top vignette
    thsv = cv2.cvtColor(title_bgr, cv2.COLOR_BGR2HSV)
    gold_title = (
        (thsv[:, :, 0] >= 12)
        & (thsv[:, :, 0] <= 42)
        & (thsv[:, :, 1] >= 42)
        & (thsv[:, :, 2] >= 150)
    )
    cream_title = (thsv[:, :, 2] >= 195) & (thsv[:, :, 1] <= 75)
    title_gold_ratio = float(np.mean(gold_title))
    title_cream_ratio = float(np.mean(cream_title))
    title_ink_ratio = max(title_gold_ratio, title_cream_ratio * 0.85)
    title_dark_ratio = float(np.mean(thsv[:, :, 2] <= 158))
    if title_ink_ratio < 0.016 or title_dark_ratio < 0.32:
        return PixelHit(found=False, source="pixel_cook_reward")

    # 2. Bottom-center `"Nhấn vào màn hình để tiếp tục"` text check (works on dark floors AND bright snow!)
    chsv = cv2.cvtColor(cont_bgr, cv2.COLOR_BGR2HSV)
    cont_dark_ratio = float(np.mean(chsv[:, :, 2] <= 152))
    cont_bright = (chsv[:, :, 2] >= 165) & (chsv[:, :, 1] <= 95)
    cont_bright_ratio = float(np.mean(cont_bright))
    v_flat = chsv[:, :, 2].ravel()
    cont_contrast = float(np.percentile(v_flat, 99) - np.percentile(v_flat, 25))

    dark_floor_ok = cont_dark_ratio >= 0.34 and (0.006 <= cont_bright_ratio <= 0.38) and cont_contrast >= 40.0
    # Bright snow/daylight floor: white/cream text stands out sharply against mid-bright frosted overlay (V 140..205)
    cgray = cv2.cvtColor(cont_bgr, cv2.COLOR_BGR2GRAY)
    white_stroke = (chsv[:, :, 2] >= 210) & (chsv[:, :, 1] <= 55)
    white_stroke_ratio = float(np.mean(white_stroke))
    edge_ratio = float(np.mean(cv2.Canny(cgray, 55, 140) > 0))
    # Also verify dark top-left & top-right vignette corners (always dark on Nhận Vật Phẩm even over snow!)
    tl_v = cv2.cvtColor(frame_bgr[int(fh * 0.04) : int(fh * 0.24), int(fw * 0.04) : int(fw * 0.28)], cv2.COLOR_BGR2HSV)[:, :, 2]
    tr_v = cv2.cvtColor(frame_bgr[int(fh * 0.04) : int(fh * 0.24), int(fw * 0.72) : int(fw * 0.96)], cv2.COLOR_BGR2HSV)[:, :, 2]
    top_vignette_dark = 0.5 * (float(np.mean(tl_v <= 135)) + float(np.mean(tr_v <= 135)))
    snow_floor_ok = (
        top_vignette_dark >= 0.65
        and (0.004 <= white_stroke_ratio <= 0.30)
        and edge_ratio >= 0.008
        and cont_contrast >= 22.0
    )
    if not (dark_floor_ok or snow_floor_ok):
        return PixelHit(found=False, source="pixel_cook_reward")

    # Never confuse an active Kitchen Menu with the Reward modal
    if detect_cook_button_pixel(frame_bgr).found:
        return PixelHit(found=False, source="pixel_cook_reward")

    click_pt = (cx + cw // 2, cy + ch // 2)
    return PixelHit(
        found=True,
        confidence=round(min(0.98, 0.66 + title_ink_ratio * 2.0 + max(cont_dark_ratio, top_vignette_dark) * 0.18), 3),
        center=click_pt,
        rect=Rect(x=cx, y=cy, width=cw, height=ch),
        source="pixel_cook_reward",
        detail=f"title={title_ink_ratio:.2f}, top_dark={top_vignette_dark:.2f}, snow={snow_floor_ok}",
    )


def detect_cook_products_screen_pixel(frame_bgr: Any) -> PixelHit:
    """Detect Petit Planet's post-Esc cooked products display screen (`Nhận Vật Phẩm`) in <0.35ms.

    Calibrated directly on live Vietnamese Petit Planet frames (both dark night AND bright snowy floors!):
      - Invariant dark top gradient vignette (`y = 4%..26%`, left & right corners dark `V <= 135 >= 65%`)
      - Center horizontal product showcase row with bright colorful circular dish badges
      - Bottom-center `"Nhấn vào màn hình để tiếp tục"` text (dark-floor OR snow-floor safe)
      - Strictly excluded whenever the kitchen `"Nấu Ăn"` button is visible!
    """
    if not _valid_bgr(frame_bgr):
        return PixelHit(found=False, source="pixel_cook_products")

    fh, fw = frame_bgr.shape[:2]
    cx, cy, cw, ch = _scale_roi(COOK_REWARD_CONT_ROI_720, fw, fh)
    cont_bgr = frame_bgr[cy : cy + ch, cx : cx + cw]
    if cont_bgr.size == 0:
        return PixelHit(found=False, source="pixel_cook_products")

    # 1. Invariant dark top gradient vignette across left & right upper corners (always dark on Nhận Vật Phẩm!)
    y_t0, y_t1 = int(round(fh * 0.04)), int(round(fh * 0.26))
    tl = frame_bgr[y_t0:y_t1, int(round(fw * 0.04)) : int(round(fw * 0.28))]
    tr = frame_bgr[y_t0:y_t1, int(round(fw * 0.72)) : int(round(fw * 0.96))]
    if tl.size == 0 or tr.size == 0:
        return PixelHit(found=False, source="pixel_cook_products")
    tlv = cv2.cvtColor(tl, cv2.COLOR_BGR2HSV)[:, :, 2]
    trv = cv2.cvtColor(tr, cv2.COLOR_BGR2HSV)[:, :, 2]
    top_dark = 0.5 * (float(np.mean(tlv <= 135)) + float(np.mean(trv <= 135)))
    top_v_mean = 0.5 * (float(np.mean(tlv)) + float(np.mean(trv)))
    if top_dark < 0.65 or top_v_mean > 125.0:
        return PixelHit(found=False, source="pixel_cook_products")

    # 2. Kitchen-screen guard: if "Nấu Ăn" pill is visible -> KITCHEN MENU, NOT cooked-products modal!
    if detect_cook_button_pixel(frame_bgr).found:
        return PixelHit(found=False, source="pixel_cook_products")

    # 3. Bottom-center `"Nhấn vào màn hình để tiếp tục"` text check (dark floor OR bright snow floor!)
    chsv = cv2.cvtColor(cont_bgr, cv2.COLOR_BGR2HSV)
    cont_dark_ratio = float(np.mean(chsv[:, :, 2] <= 155))
    cont_bright_ratio = float(np.mean((chsv[:, :, 2] >= 152) & (chsv[:, :, 1] <= 108)))
    v_flat = chsv[:, :, 2].ravel()
    cont_contrast = float(np.percentile(v_flat, 99) - np.percentile(v_flat, 25))
    cgray = cv2.cvtColor(cont_bgr, cv2.COLOR_BGR2GRAY)
    edge_ratio = float(np.mean(cv2.Canny(cgray, 50, 135) > 0))
    white_stroke_ratio = float(np.mean((chsv[:, :, 2] >= 205) & (chsv[:, :, 1] <= 60)))
    bottom_ok = (
        (cont_dark_ratio >= 0.34 and (0.006 <= cont_bright_ratio <= 0.40) and cont_contrast >= 40.0)
        or (edge_ratio >= 0.008 and (0.004 <= white_stroke_ratio <= 0.35) and cont_contrast >= 20.0)
    )
    if not bottom_ok:
        return PixelHit(found=False, source="pixel_cook_products")

    # 4. Center cooked-products row must contain bright colorful circular dish badges
    px, py, pw, ph = _scale_roi(COOK_PRODUCTS_CENTER_ROI_720, fw, fh)
    prod_bgr = frame_bgr[py : py + ph, px : px + pw]
    if prod_bgr.size == 0:
        return PixelHit(found=False, source="pixel_cook_products")
    phsv = cv2.cvtColor(prod_bgr, cv2.COLOR_BGR2HSV)
    prod_bright = float(np.mean(phsv[:, :, 2] >= 165))
    prod_color = float(np.mean((phsv[:, :, 1] >= 60) & (phsv[:, :, 2] >= 135)))
    prod_v_p95 = float(np.percentile(phsv[:, :, 2].ravel(), 95))
    if prod_bright < 0.04 or (prod_color < 0.025 and (prod_v_p95 - top_v_mean) < 55.0):
        return PixelHit(found=False, source="pixel_cook_products")

    click_pt = (cx + cw // 2, cy + ch // 2)
    conf = min(0.97, 0.65 + 0.16 * top_dark + 0.12 * min(1.0, prod_bright / 0.20) + 0.07 * min(1.0, cont_contrast / 75.0))
    return PixelHit(
        found=True,
        confidence=round(conf, 3),
        center=click_pt,
        rect=Rect(x=cx, y=cy, width=cw, height=ch),
        source="pixel_cook_products",
        detail=f"top_dark={top_dark:.2f}, dishes={prod_bright:.2f}, edge={edge_ratio:.3f}",
    )


def detect_cook_reward_title_pixel(frame_bgr: Any) -> PixelHit:
    """Detect top-center golden `"Nhận vật phẩm"` banner alone during fade-in (<0.15ms).

    Allows Stage 2 rapid Esc skipping to pause immediately the instant the Stage 3 reward
    overlay begins fading in, preventing a stray Esc from closing the kitchen menu.
    """
    if not _valid_bgr(frame_bgr):
        return PixelHit(found=False, source="pixel_cook_reward_title")

    fh, fw = frame_bgr.shape[:2]
    tx, ty, tw, th = _scale_roi(COOK_REWARD_TITLE_ROI_720, fw, fh)
    title_bgr = frame_bgr[ty : ty + th, tx : tx + tw]
    if title_bgr.size == 0:
        return PixelHit(found=False, source="pixel_cook_reward_title")

    thsv = cv2.cvtColor(title_bgr, cv2.COLOR_BGR2HSV)
    gold_title = (
        (thsv[:, :, 0] >= 14)
        & (thsv[:, :, 0] <= 38)
        & (thsv[:, :, 1] >= 65)
        & (thsv[:, :, 2] >= 150)
    )
    title_gold_ratio = float(np.mean(gold_title))
    title_dark_ratio = float(np.mean(thsv[:, :, 2] <= 155))
    if title_gold_ratio < 0.028 or title_dark_ratio < 0.34:
        return PixelHit(found=False, source="pixel_cook_reward_title")

    rect = Rect(x=tx, y=ty, width=tw, height=th)
    return PixelHit(
        found=True,
        confidence=round(min(0.96, 0.62 + title_gold_ratio * 2.2), 3),
        center=rect.center,
        rect=rect,
        source="pixel_cook_reward_title",
        detail=f"fade_title gold={title_gold_ratio:.2f}, dark={title_dark_ratio:.2f}",
    )


# =============================================================================
# 4. AUTO-EAT: PURE-PIXEL HUNGER "0", LOW-STAMINA TOAST & EMPTY FOOD SLOT
# =============================================================================


def detect_hunger_zero_pixel(
    frame_bgr: Any,
    *,
    roi: Rect | tuple[int, int, int, int] | None = None,
) -> PixelHit:
    """Detect bottom-right bright orange hollow `"0"` hunger digit in <0.05ms."""
    if not _valid_bgr(frame_bgr):
        return PixelHit(found=False, source="pixel_hunger_zero")

    fh, fw = frame_bgr.shape[:2]
    scale = fw / REF_W
    rx, ry, rw, rh = _roi_tuple(frame_bgr, roi, HUNGER_ZERO_ROI_720)
    sub = frame_bgr[ry : ry + rh, rx : rx + rw]
    if sub.size == 0 or sub.shape[0] < 14 or sub.shape[1] < 14:
        return PixelHit(found=False, source="pixel_hunger_zero")

    hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
    orange = (
        (hsv[:, :, 0] >= 4)
        & (hsv[:, :, 0] <= 22)
        & (hsv[:, :, 1] >= 135)
        & (hsv[:, :, 2] >= 135)
    )
    px_count = int(np.count_nonzero(orange))
    min_px = max(24, int(round(42 * scale * scale)))
    max_px = max(145, int(round(165 * scale * scale)))
    if not (min_px <= px_count <= max_px):
        return PixelHit(found=False, source="pixel_hunger_zero")

    ys, xs = np.nonzero(orange)
    x0, x1 = int(xs.min()), int(xs.max())
    y0, y1 = int(ys.min()), int(ys.max())
    bw, bh = x1 - x0 + 1, y1 - y0 + 1
    min_w, max_w = max(5, int(round(7 * scale))), max(17, int(round(17 * scale)))
    min_h, max_h = max(9, int(round(11 * scale))), max(22, int(round(22 * scale)))
    if not (min_w <= bw <= max_w and min_h <= bh <= max_h):
        return PixelHit(found=False, source="pixel_hunger_zero")

    # Confirm hollow interior of the digit "0"
    cx0 = x0 + max(1, bw // 3)
    cx1 = x1 - max(1, bw // 3) + 1
    cy0 = y0 + max(2, bh // 3)
    cy1 = y1 - max(2, bh // 3) + 1
    if cx1 > cx0 and cy1 > cy0 and float(np.mean(orange[cy0:cy1, cx0:cx1])) > 0.36:
        return PixelHit(found=False, source="pixel_hunger_zero")

    rect = Rect(x=rx + x0, y=ry + y0, width=bw, height=bh)
    return PixelHit(
        found=True,
        confidence=0.94,
        center=rect.center,
        rect=rect,
        source="pixel_hunger_zero",
        detail=f"số 0 cam đói ({bw}x{bh}px)",
    )


def detect_low_stamina_toast_pixel(frame_bgr: Any) -> PixelHit:
    """Detect top-center dark charcoal low-stamina toast pill in <0.2ms (matches real `hunger_zero.png`).

    Calibrated from `LOW_STAMINA_TOAST_ROI` + real `hunger_zero.png` (`431x37`,
    top/bot_dark=100%, V_p50=64, S_p50=53, colorful=0.1%, crisp white text=7.2%).
    """
    if not _valid_bgr(frame_bgr):
        return PixelHit(found=False, source="pixel_stamina_toast")

    fh, fw = frame_bgr.shape[:2]
    sx = fw / REF_W
    sy = fh / REF_H
    rx, ry, rw, rh = _scale_roi(LOW_STAMINA_TOAST_ROI_720, fw, fh)
    crop = frame_bgr[ry : ry + rh, rx : rx + rw]
    if crop.size == 0:
        return PixelHit(found=False, source="pixel_stamina_toast")

    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    b = crop[:, :, 0].astype(np.int16)
    r = crop[:, :, 2].astype(np.int16)
    s = hsv[:, :, 1]
    v = hsv[:, :, 2]

    dark = (v >= 20) & (v <= 118) & (s <= 78) & (np.abs(r - b) <= 34)
    closed = cv2.morphologyEx(dark.astype(np.uint8), cv2.MORPH_CLOSE, np.ones((5, 13), dtype=np.uint8))
    num_lbl, _, stats, _ = cv2.connectedComponentsWithStats(closed)

    min_w = max(140, int(round(200 * sx)))
    min_h = max(16, int(round(22 * sy)))
    max_h = max(42, int(round(60 * sy)))

    for lbl in range(1, num_lbl):
        bx, by, bw, bh, area = int(stats[lbl, 0]), int(stats[lbl, 1]), int(stats[lbl, 2]), int(stats[lbl, 3]), int(stats[lbl, 4])
        if bw < min_w or not (min_h <= bh <= max_h):
            continue
        if (area / float(max(1, bw * bh))) < 0.68:
            continue

        # Must be horizontally near screen center
        pill_cx = rx + bx + bw * 0.5
        if abs(pill_cx - fw * 0.5) > fw * 0.14:
            continue

        band_h = max(2, min(4, bh // 6))
        top_dark = float(np.mean(dark[by : by + band_h, bx : bx + bw]))
        bot_dark = float(np.mean(dark[by + bh - band_h : by + bh, bx : bx + bw]))
        if top_dark < 0.72 or bot_dark < 0.72:
            continue

        patch_v = v[by : by + bh, bx : bx + bw]
        patch_s = s[by : by + bh, bx : bx + bw]
        white_text = float(np.mean((patch_v >= 165) & (patch_s <= 68)))
        colorful = float(np.mean((patch_v >= 120) & (patch_s >= 85)))
        contrast = float(np.percentile(patch_v.ravel(), 98) - np.percentile(patch_v.ravel(), 20))
        if 0.025 <= white_text <= 0.28 and colorful <= 0.06 and contrast >= 65.0:
            rect = Rect(x=rx + bx, y=ry + by, width=bw, height=bh)
            return PixelHit(
                found=True,
                confidence=0.92,
                center=rect.center,
                rect=rect,
                source="pixel_stamina_toast",
                detail=f"thanh báo hết thể lực ({bw}x{bh}px)",
            )

    return PixelHit(found=False, source="pixel_stamina_toast")


def detect_food_slot_empty_pixel(
    frame_bgr: Any,
    *,
    roi: Rect | tuple[int, int, int, int] | None = None,
) -> PixelHit:
    """Detect whether the `[Z]` quick-food slot shows the monochrome empty spoon-and-fork placeholder.

    Verified on real `food_empty.png` (37x44):
      - `bright_color(V >= 125 & S >= 75) == 0.00%` (equipped food dishes always have colorful art!)
      - `bright_white(V >= 170 & S <= 55) == 19.23%` (white crossed spoon & fork)
      - `dark(V <= 115) == 78.01%` (dark circular slot backing)
    """
    if not _valid_bgr(frame_bgr):
        return PixelHit(found=False, source="pixel_food_empty")

    rx, ry, rw, rh = _roi_tuple(frame_bgr, roi, FOOD_SLOT_ROI_720)
    sub = frame_bgr[ry : ry + rh, rx : rx + rw]
    if sub.size == 0 or sub.shape[0] < 16 or sub.shape[1] < 16:
        return PixelHit(found=False, source="pixel_food_empty")

    hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
    s = hsv[:, :, 1]
    v = hsv[:, :, 2]

    bright_color = float(np.mean((v >= 125) & (s >= 75)))
    bright_white = float(np.mean((v >= 170) & (s <= 55)))
    dark = float(np.mean(v <= 115))

    if bright_color <= 0.025 and 0.045 <= bright_white <= 0.45 and dark >= 0.45:
        rect = Rect(x=rx, y=ry, width=rw, height=rh)
        return PixelHit(
            found=True,
            confidence=0.90,
            center=rect.center,
            rect=rect,
            source="pixel_food_empty",
            detail=f"ô đồ ăn trống (color={bright_color:.2%}, white={bright_white:.1%})",
        )
    return PixelHit(found=False, source="pixel_food_empty")


# =============================================================================
# 5. LIVE PIXEL DIAGNOSTIC BENCHMARK (FOR UI "KIỂM TRA QUÉT PIXEL")
# =============================================================================


def run_pixel_diagnostics(frame_bgr: Any) -> dict[str, Any]:
    """Run all pure-pixel detectors on a single frame and return results + millisecond timings."""
    if not _valid_bgr(frame_bgr):
        return {"ok": False, "error": "Chưa có khung hình game OpenCV hợp lệ.", "checks": []}

    checks: list[dict[str, Any]] = []
    total_ms = 0.0

    def _bench(key: str, label: str, fn: Any) -> None:
        nonlocal total_ms
        t0 = time.perf_counter()
        res = fn()
        dt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        total_ms += dt_ms
        if isinstance(res, PixelHit):
            checks.append(
                {
                    "key": key,
                    "label": label,
                    "found": res.found,
                    "confidence": res.confidence,
                    "ms": dt_ms,
                    "detail": res.detail or ("Phát hiện" if res.found else "Không thấy"),
                }
            )
        elif isinstance(res, DialoguePixelState):
            checks.append(
                {
                    "key": key,
                    "label": label,
                    "found": res.active,
                    "confidence": res.cream_ratio,
                    "ms": dt_ms,
                    "detail": f"{res.action} ({res.detail})" if res.active else "Không thấy hộp thoại",
                }
            )
        else:
            checks.append(
                {
                    "key": key,
                    "label": label,
                    "found": bool(res and res != "unknown"),
                    "confidence": 1.0 if res and res != "unknown" else 0.0,
                    "ms": dt_ms,
                    "detail": str(res),
                }
            )

    _bench("bite", "🎣 Móc cá cắn (pixel vàng)", lambda: detect_bite_badge_pixel(frame_bgr))
    _bench("red_struggle", "🔴 Pixel đỏ cá vùng vẫy (buông cần)", lambda: detect_red_struggle_pixel(frame_bgr))
    _bench("rod_equipped", "🎣 Kiểm tra cầm Cần Câu", lambda: detect_fishing_rod_status_pixel(frame_bgr))
    _bench("rod_hud", "🎣 Trạng thái cần câu (góc dưới phải)", lambda: detect_rod_action_pixel(frame_bgr))
    _bench("pickup", "🧭 Nhặt đồ [F] (pill than + chữ sáng)", lambda: detect_interact_pickup_pixel(frame_bgr))
    _bench("dialogue", "💬 Hộp thoại NPC (nền kem + nút chọn)", lambda: detect_dialogue_state_pixel(frame_bgr))
    _bench("cook_btn", "🍳 Nút Nấu Ăn (pill vàng cam)", lambda: detect_cook_button_pixel(frame_bgr))
    _bench("cook_esc", "🍳 Nút bỏ qua Esc (góc trên phải)", lambda: detect_cook_esc_pixel(frame_bgr))
    _bench("cook_products", "🎁 Màn hình sản phẩm được nấu (sau Esc)", lambda: detect_cook_products_screen_pixel(frame_bgr))
    _bench("cook_reward", "🍳 Bảng nhận món ăn", lambda: detect_cook_reward_pixel(frame_bgr))
    _bench("cook_rare", "🛡️ Nguyên liệu hiếm Tím/Vàng", lambda: detect_rare_ingredient_slot_pixel(frame_bgr))
    _bench("hunger_zero", "🍱 Số 0 cam đói", lambda: detect_hunger_zero_pixel(frame_bgr))
    _bench("stamina_toast", "🍱 Thanh báo hết thể lực", lambda: detect_low_stamina_toast_pixel(frame_bgr))
    _bench("food_empty", "🍱 Ô thức ăn [Z] trống", lambda: detect_food_slot_empty_pixel(frame_bgr))

    return {
        "ok": True,
        "width": int(frame_bgr.shape[1]),
        "height": int(frame_bgr.shape[0]),
        "total_ms": round(total_ms, 2),
        "checks": checks,
    }


# Safe Auto-Cooking: right-panel ingredient slots strip on 1280x720 reference
COOK_INGREDIENT_SLOTS_ROI_720 = (680, 320, 560, 250)


def detect_rare_ingredient_slot_pixel(frame_bgr: Any) -> PixelHit:
    """Detect Epic Purple or Legendary Gold ingredient card frames in the kitchen panel (<0.3ms).

    Dual-frame rare ingredient protection: flags high-saturation
    purple (`H in [126..156]`) or vivid metallic gold/orange (`H in [14..26], S >= 165, V >= 200`)
    ingredient slot cards so batch cooking never accidentally burns rare purple/gold ingredients.
    """
    if not _valid_bgr(frame_bgr):
        return PixelHit(found=False, source="pixel_rare_ingredient")

    fh, fw = frame_bgr.shape[:2]
    rx, ry, rw, rh = _scale_roi(COOK_INGREDIENT_SLOTS_ROI_720, fw, fh)
    crop = frame_bgr[ry : ry + rh, rx : rx + rw]
    if crop.size == 0:
        return PixelHit(found=False, source="pixel_rare_ingredient")

    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    h, s, v = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]

    purple = (h >= 126) & (h <= 156) & (s >= 95) & (v >= 110)
    legend_gold = (h >= 14) & (h <= 26) & (s >= 165) & (v >= 200)

    sx = fw / REF_W
    sy = fh / REF_H
    min_area = max(350, int(round(650 * sx * sy)))

    for label, mask in (("tím (Đặc biệt)", purple), ("vàng (Hiếm)", legend_gold)):
        closed = cv2.morphologyEx(mask.astype(np.uint8), cv2.MORPH_CLOSE, np.ones((5, 5), dtype=np.uint8))
        num_lbl, _, stats, _ = cv2.connectedComponentsWithStats(closed)
        for lbl in range(1, num_lbl):
            bx, by, bw, bh, area = (
                int(stats[lbl, 0]),
                int(stats[lbl, 1]),
                int(stats[lbl, 2]),
                int(stats[lbl, 3]),
                int(stats[lbl, 4]),
            )
            if area < min_area or bw < int(24 * sx) or bh < int(24 * sy):
                continue
            aspect = bw / float(max(1, bh))
            # Square-ish ingredient slot card (rejects wide horizontal "Nấu Ăn" pill buttons!)
            if 0.55 <= aspect <= 1.65:
                rect = Rect(x=rx + bx, y=ry + by, width=bw, height=bh)
                return PixelHit(
                    found=True,
                    confidence=0.92,
                    center=rect.center,
                    rect=rect,
                    source="pixel_rare_ingredient",
                    detail=f"nguyên liệu hiếm {label} ({bw}x{bh}px)",
                )

    return PixelHit(found=False, source="pixel_rare_ingredient")
