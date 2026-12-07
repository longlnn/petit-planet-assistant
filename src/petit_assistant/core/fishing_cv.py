"""All-lighting ultra-fast OpenCV fish-shadow & closed-loop cast-reticle engine for Petit Planet.

Implements verified coastal/pond fishing computer-vision invariants:
1. Fast open-water segmentation (`segment_open_water`) separating ocean/pond water from sand,
   cliffs, piers, HUD, and avatar, plus shore-attached shadow rejection.
2. Quarter-resolution masked local-mean baseline (`_masked_local_means`, ~2ms) powering 4 branches:
   - Primary navy-indigo underwater fish shadow (day/overcast/shallow) with 24-point 360° ring check.
   - Tropical-teal neutral-hue daytime fish shadow.
   - Emissive gold-rimmed rare/stellar fish shadow (with player nameplate exclusion & merge).
   - Dusk/sunset cool-chroma & blue-hour/night Fresnel bright-rim fish shadow.
3. Zero-template elliptical cast-reticle detector (`detect_cast_reticle`) classifying:
   - `"hit"`: solid glowing white ring locked onto a real fish (instant cast release!)
   - `"miss"`: dashed white ring over empty water (keep steering!)
   - `"red"`: hollow red ring over dry land (steer back to water or cancel!)
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any

try:
    import cv2  # type: ignore
    import numpy as np  # type: ignore
except ImportError:  # pragma: no cover
    cv2 = None
    np = None


@dataclass(frozen=True)
class FishShadowCandidate:
    cx: float
    cy: float
    area_px: int
    peak_contrast: float
    box: tuple[int, int, int, int]  # (x, y, w, h) in full-frame pixels
    dist_to_player: float
    is_gold: bool = False
    source: str = "primary"  # "primary" | "day_neutral" | "gold" | "dusk_chroma" | "night_rim"


@dataclass(frozen=True)
class CastReticle:
    state: str  # "hit" | "miss" | "red"
    cx: int
    cy: int
    score: float
    coverage: float
    transitions: int
    inner_bright: int


if np is not None:
    _RING24_THETAS = np.linspace(0.0, 2.0 * np.pi, 24, endpoint=False, dtype=np.float32)
    _RING24_COS = np.cos(_RING24_THETAS)
    _RING24_SIN = np.sin(_RING24_THETAS)
    _ELLIPSE72_THETAS = np.linspace(0.0, 2.0 * np.pi, 72, endpoint=False, dtype=np.float32)
    _ELLIPSE72_COS = np.cos(_ELLIPSE72_THETAS)
    _ELLIPSE72_SIN = np.sin(_ELLIPSE72_THETAS)
    _RED36_THETAS = np.linspace(0.0, 2.0 * np.pi, 36, endpoint=False, dtype=np.float32)
    _RED36_COS = np.cos(_RED36_THETAS)
    _RED36_SIN = np.sin(_RED36_THETAS)


def normalize_target_quality(raw: object) -> str:
    val = str(raw or "gold_priority").strip().lower()
    if val in ("gold_only", "gold", "only_gold"):
        return "gold_only"
    if val in ("all", "any"):
        return "all"
    return "gold_priority"


def select_fish_candidates(
    candidates: list[FishShadowCandidate],
    target_quality: str = "gold_priority",
) -> list[FishShadowCandidate]:
    policy = normalize_target_quality(target_quality)
    if policy == "gold_only":
        return [c for c in candidates if c.is_gold]
    if policy == "gold_priority":
        gold = [c for c in candidates if c.is_gold]
        normal = [c for c in candidates if not c.is_gold]
        return gold + normal
    return list(candidates)


def build_hud_mask(h: int, w: int) -> Any:
    """Mask out fixed Petit Planet HUD corners (minimap, top-right icons, bottom-right tool bar)."""
    mask = np.zeros((h, w), dtype=np.uint8)
    # Top-left minimap / quest HUD
    mask[: int(h * 0.22), : int(w * 0.17)] = 255
    # Top-right buttons
    mask[: int(h * 0.14), int(w * 0.80) :] = 255
    # Bottom-left chat / status
    mask[int(h * 0.84) :, : int(w * 0.22)] = 255
    # Bottom-right tool / food / Tab HUD
    mask[int(h * 0.74) :, int(w * 0.74) :] = 255
    return mask


def _masked_local_means(
    fields: tuple[Any, ...],
    weight: Any,
    *,
    sigma: float = 30.0,
    scale: float = 0.25,
) -> tuple[Any, ...]:
    """Quarter-resolution masked Gaussian background estimator (~2ms on 1280x720!)."""
    h, w = weight.shape[:2]
    sw = max(16, int(round(w * scale)))
    sh = max(16, int(round(h * scale)))
    sig_s = max(1.5, sigma * scale)
    w_s = cv2.resize(weight, (sw, sh), interpolation=cv2.INTER_AREA)
    w_blur = cv2.GaussianBlur(w_s, (0, 0), sig_s)
    w_safe = np.maximum(w_blur, 1e-4)
    out: list[Any] = []
    for field in fields:
        f_s = cv2.resize(field * weight, (sw, sh), interpolation=cv2.INTER_AREA)
        f_blur = cv2.GaussianBlur(f_s, (0, 0), sig_s)
        mean_s = f_blur / w_safe
        out.append(cv2.resize(mean_s, (w, h), interpolation=cv2.INTER_LINEAR))
    return tuple(out)


def segment_open_water(bgr: Any, *, hsv: Any | None = None) -> Any:
    """Segment open ocean/river/pond water across noon, tropical teal, sunset, and night lighting."""
    h, w = bgr.shape[:2]
    if hsv is None:
        hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)

    b = bgr[:, :, 0].astype(np.float32)
    g = bgr[:, :, 1].astype(np.float32)
    r = bgr[:, :, 2].astype(np.float32)
    hh = hsv[:, :, 0].astype(np.float32)
    ss = hsv[:, :, 1].astype(np.float32)
    vv = hsv[:, :, 2].astype(np.float32)
    r_ratio = r / np.maximum(b, 1.0)

    # Cool blue/cyan/teal/shallow-aqua/greenish-pond water (day, shallow beach, tropical teal, moonlit night)
    cool_water = (
        (hh >= 62.0)
        & (hh <= 136.0)
        & (ss >= 18.0)
        & (vv >= 20.0)
        & (vv <= 250.0)
        & (b >= g - 38.0)
        & (r_ratio <= 0.90)
    )
    # Sunset / dusk warm-reflected crimson-plum ocean (lower sky-reflection saturation)
    dusk_water = (
        (hh >= 92.0)
        & (hh <= 168.0)
        & (ss >= 18.0)
        & (ss <= 165.0)
        & (vv >= 24.0)
        & (vv <= 175.0)
        & (b >= g - 12.0)
        & (r_ratio <= 1.22)
    )

    seed = cool_water
    if int(np.count_nonzero(cool_water)) < int(h * w * 0.045):
        seed = cool_water | dusk_water

    mask = (seed.astype(np.uint8)) * 255
    # Exclude top sky band and HUD corners
    mask[: int(h * 0.13), :] = 0
    mask[build_hud_mask(h, w) > 0] = 0

    # Fast quarter-res morphological close + open to merge waves/foam smoothly into water mask
    sw, sh = max(32, w // 4), max(32, h // 4)
    m_small = cv2.resize(mask, (sw, sh), interpolation=cv2.INTER_NEAREST)
    k_close = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9))
    k_open = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    m_small = cv2.morphologyEx(m_small, cv2.MORPH_CLOSE, k_close)
    m_small = cv2.morphologyEx(m_small, cv2.MORPH_OPEN, k_open)

    # Keep substantial water bodies (>= 0.8% of screen, including small coastal coves & ponds)
    num, labels, stats, _ = cv2.connectedComponentsWithStats(m_small)
    min_comp = max(24, int(sw * sh * 0.008))
    cleaned = np.zeros_like(m_small)
    for lbl in range(1, num):
        if int(stats[lbl, cv2.CC_STAT_AREA]) >= min_comp:
            cleaned[labels == lbl] = 255
    return cv2.resize(cleaned, (w, h), interpolation=cv2.INTER_NEAREST)


def detect_fish_shadows_advanced(
    bgr: Any,
    *,
    ocean_mask: Any | None = None,
    exclude_xy: tuple[float, float] | None = None,
    target_quality: str = "gold_priority",
) -> list[FishShadowCandidate]:
    """Detect all-lighting fish shadows (noon, teal, gold-rimmed rare, dusk/sunset, night-rim).

    Works cleanly across 720p/768p/900p/1080p/1440p by normalizing pixel thresholds to `1280x720`.
    """
    if cv2 is None or np is None or bgr is None or bgr.size == 0:
        return []

    orig_h, orig_w = bgr.shape[:2]
    if orig_w < 320 or orig_h < 200:
        return []

    # Normalize to 1280x720 working space so every radius/area invariant matches verified geometry (~8-12ms!)
    scale_x = orig_w / 1280.0
    scale_y = orig_h / 720.0
    if abs(scale_x - 1.0) > 0.04 or abs(scale_y - 1.0) > 0.04:
        work = cv2.resize(bgr, (1280, 720), interpolation=cv2.INTER_AREA)
    else:
        work = bgr
        scale_x = 1.0
        scale_y = 1.0

    h, w = work.shape[:2]
    hsv = cv2.cvtColor(work, cv2.COLOR_BGR2HSV)
    if ocean_mask is not None:
        ocean = (
            cv2.resize(ocean_mask, (w, h), interpolation=cv2.INTER_NEAREST)
            if ocean_mask.shape[:2] != (h, w)
            else ocean_mask
        )
    else:
        ocean = segment_open_water(work, hsv=hsv)

    if int(np.count_nonzero(ocean)) < 2000:
        return []

    hud = build_hud_mask(h, w)
    if exclude_xy is not None:
        ex_w = int(round(exclude_xy[0] / scale_x))
        ey_w = int(round(exclude_xy[1] / scale_y))
        cv2.ellipse(hud, (ex_w, ey_w), (78, 54), 0.0, 0.0, 360.0, 255, -1)

    b = work[:, :, 0].astype(np.float32)
    g = work[:, :, 1].astype(np.float32)
    r = work[:, :, 2].astype(np.float32)
    hh = hsv[:, :, 0].astype(np.float32)
    ss = hsv[:, :, 1].astype(np.float32)
    vv = hsv[:, :, 2].astype(np.float32)

    sand_like = ((ocean == 0) & (ss <= 85.0) & (vv <= 220.0)).astype(np.uint8) * 255
    sand_like = cv2.morphologyEx(sand_like, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9)))

    dist_from_shore = cv2.distanceTransform(ocean, cv2.DIST_L2, 5)
    dist_from_sand = cv2.distanceTransform(cv2.bitwise_not(sand_like), cv2.DIST_L2, 5)

    max_y = min(h, 635)
    search = (dist_from_shore >= 4.0) & (dist_from_sand >= 14.0) & (hud == 0)
    search[:95, :] = False
    search[max_y:, :] = False

    r_ratio = r / np.maximum(b, 1.0)
    bg_diff = b - g
    ocean_px = ocean > 0
    ocean_px_s = ocean[::4, ::4] > 0
    if np.any(ocean_px_s):
        ocean_r_med = float(np.median(r_ratio[::4, ::4][ocean_px_s]))
        ocean_v_med = float(np.median(vv[::4, ::4][ocean_px_s]))
        ocean_h_med = float(np.median(hh[::4, ::4][ocean_px_s]))
        ocean_bg_med = float(np.median(bg_diff[::4, ::4][ocean_px_s]))
    else:
        ocean_r_med, ocean_v_med, ocean_h_med, ocean_bg_med = 0.15, 120.0, 98.0, 20.0

    is_tropical_teal = ocean_h_med < 92.0 and ocean_v_med >= 120.0
    w_r_cap = max(0.20, min(0.46, ocean_r_med + 0.08))
    w_h_min = max(78.0, ocean_h_med - 5.0) if is_tropical_teal else 89.0
    w_f = (
        ocean_px
        & (vv >= 28.0)
        & (vv <= 220.0)
        & (r_ratio <= w_r_cap)
        & (hh >= w_h_min)
        & (hh <= 118.0)
    ).astype(np.float32)
    if int(np.count_nonzero(w_f)) < 2000:
        w_f = ocean_px.astype(np.float32)
    bg_g, bg_v, bg_h = _masked_local_means((g, vv, hh), w_f, sigma=30.0)

    g_drop = bg_g - g
    g_rel_drop = g_drop / np.maximum(bg_g, 1.0)
    v_drop = bg_v - vv
    v_rel_drop = v_drop / np.maximum(bg_v, 1.0)
    h_shift = hh - bg_h
    dark_scale = float(np.clip(ocean_v_med / 110.0, 0.55, 1.0))
    min_bg_diff = np.maximum(10.0 * dark_scale, 0.17 * bg_v)

    # Unclipped dark silhouettes for shore-attached shadow rejection (piers/rocks/trees)
    unclipped_dark = ocean_px & ((v_drop >= 16.0) | (g_drop >= 16.0))
    _, dark_labels, _, _ = cv2.connectedComponentsWithStats(unclipped_dark.astype(np.uint8))
    shore_edge_mask = dist_from_shore <= 3.0
    shore_touch_cache: dict[int, bool] = {}

    def _is_shore_attached(bx: int, by: int, bbw: int, bbh: int, raw_mask: Any) -> bool:
        patch = dark_labels[by : by + bbh, bx : bx + bbw]
        nonzero = patch[raw_mask & (patch > 0)]
        if nonzero.size == 0:
            return False
        u_lbls, cnts = np.unique(nonzero, return_counts=True)
        dom = int(u_lbls[int(np.argmax(cnts))])
        cached = shore_touch_cache.get(dom)
        if cached is not None:
            return cached
        attached = int(np.count_nonzero((dark_labels == dom) & shore_edge_mask)) >= 12
        shore_touch_cache[dom] = attached
        return attached

    px0, py0 = 640.0, 420.0
    candidates: list[FishShadowCandidate] = []

    # ---- Branch 1: Primary navy-indigo / teal underwater fish shadows ----
    fish_px = (
        search
        & (g_drop >= 7.0 * dark_scale)
        & (g_rel_drop >= 0.13)
        & (v_drop >= 6.0 * dark_scale)
        & (h_shift >= 1.5)
        & (hh >= 92.0)
        & (hh <= 132.0)
        & (bg_diff >= min_bg_diff * 0.85)
        & (r >= 2.0)
        & (r_ratio <= 0.50)
    ).astype(np.uint8) * 255
    fish_px = cv2.morphologyEx(fish_px, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)))
    if int(np.count_nonzero(fish_px)) >= 42:
        grouped = cv2.dilate(fish_px, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (21, 21)))
        num, labels, stats, _ = cv2.connectedComponentsWithStats(grouped)
        for lbl in range(1, num):
            x, y, bw, bh = int(stats[lbl, 0]), int(stats[lbl, 1]), int(stats[lbl, 2]), int(stats[lbl, 3])
            if max(bw, bh) > 205:
                continue
            sub_raw = (fish_px[y : y + bh, x : x + bw] > 0) & (labels[y : y + bh, x : x + bw] == lbl)
            raw_px = int(np.sum(sub_raw))
            if raw_px < 42 or raw_px > 4800 or _is_shore_attached(x, y, bw, bh, sub_raw):
                continue
            ys, xs = np.nonzero(sub_raw)
            cx = float(x) + float(np.mean(xs))
            cy = float(y) + float(np.mean(ys))
            peak_dg = float(np.percentile(g_drop[y + ys, x + xs], 90))
            peak_rel = float(np.percentile(g_rel_drop[y + ys, x + xs], 90))
            med_dh = float(np.median(h_shift[y + ys, x + xs]))
            if peak_dg < 9.0 * dark_scale or peak_rel < 0.16 or med_dh < 1.8:
                continue
            body_v_vals = vv[y + ys, x + xs]
            body_v_med = float(np.median(body_v_vals))
            if body_v_med > ocean_v_med + 28.0:
                continue
            pad_r = max(24, int(max(bw, bh) * 0.55) + 12)
            rxs = np.clip(np.round(cx + pad_r * _RING24_COS).astype(np.intp), 0, w - 1)
            rys = np.clip(np.round(cy + pad_r * _RING24_SIN).astype(np.intp), 0, h - 1)
            oc_ring = ocean[rys, rxs] > 0
            if float(np.mean(oc_ring)) < 0.45:
                continue
            ring_v_p25 = float(np.percentile(vv[rys[oc_ring], rxs[oc_ring]], 25))
            ring_g_p25 = float(np.percentile(g[rys[oc_ring], rxs[oc_ring]], 25))
            body_v_dark = float(np.percentile(body_v_vals, 15))
            body_g_dark = float(np.percentile(g[y + ys, x + xs], 15))
            if (ring_v_p25 - body_v_med) < 3.0 or (ring_v_p25 - body_v_dark) < 6.5 or (ring_g_p25 - body_g_dark) < 5.0:
                continue
            candidates.append(
                FishShadowCandidate(
                    cx=cx, cy=cy, area_px=raw_px, peak_contrast=peak_dg,
                    box=(int(x), int(y), int(bw), int(bh)),
                    dist_to_player=float(np.hypot(cx - px0, cy - py0)),
                    is_gold=False, source="primary",
                )
            )

    # ---- Branch 2: Daytime / tropical-teal / shallow-pond neutral-hue dark silhouettes ----
    dn_h_min = max(68.0, ocean_h_med - 8.0) if is_tropical_teal else 78.0
    dn_bg_min = min(-4.0, ocean_bg_med - 18.0) if is_tropical_teal else -2.0
    day_px = (
        search
        & (dist_from_shore >= 8.0)
        & (v_drop >= 12.0 * dark_scale)
        & (v_rel_drop >= 0.11)
        & (g_drop >= 8.0 * dark_scale)
        & (g_rel_drop >= 0.10)
        & (hh >= dn_h_min)
        & (hh <= 132.0)
        & (bg_diff >= dn_bg_min)
        & (r_ratio <= 0.56)
    ).astype(np.uint8) * 255
    day_px = cv2.morphologyEx(day_px, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)))
    if int(np.count_nonzero(day_px)) >= 48:
        d_grouped = cv2.dilate(day_px, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (19, 19)))
        d_num, d_labels, d_stats, _ = cv2.connectedComponentsWithStats(d_grouped)
        for lbl in range(1, d_num):
            x, y, bw, bh = int(d_stats[lbl, 0]), int(d_stats[lbl, 1]), int(d_stats[lbl, 2]), int(d_stats[lbl, 3])
            if max(bw, bh) > 220:
                continue
            sub_raw = (day_px[y : y + bh, x : x + bw] > 0) & (d_labels[y : y + bh, x : x + bw] == lbl)
            raw_px = int(np.sum(sub_raw))
            if raw_px < 48 or raw_px > 5200 or _is_shore_attached(x, y, bw, bh, sub_raw):
                continue
            ys, xs = np.nonzero(sub_raw)
            cx = float(x) + float(np.mean(xs))
            cy = float(y) + float(np.mean(ys))
            pad_r = max(24, int(max(bw, bh) * 0.55) + 12)
            rxs = np.clip(np.round(cx + pad_r * _RING24_COS).astype(np.intp), 0, w - 1)
            rys = np.clip(np.round(cy + pad_r * _RING24_SIN).astype(np.intp), 0, h - 1)
            if float(np.mean(ocean[rys, rxs] > 0)) < 0.55:
                continue
            ring_v_p25 = float(np.percentile(vv[rys, rxs], 25))
            ring_g_p25 = float(np.percentile(g[rys, rxs], 25))
            dv25 = ring_v_p25 - float(np.median(vv[y + ys, x + xs]))
            dg25 = ring_g_p25 - float(np.median(g[y + ys, x + xs]))
            if dv25 < 12.0 * dark_scale or (dv25 / max(ring_v_p25, 1.0)) < 0.12 or dg25 < 6.0:
                continue
            if any(math.hypot(c.cx - cx, c.cy - cy) <= 45.0 for c in candidates):
                continue
            candidates.append(
                FishShadowCandidate(
                    cx=cx, cy=cy, area_px=raw_px, peak_contrast=dv25,
                    box=(int(x), int(y), int(bw), int(bh)),
                    dist_to_player=float(np.hypot(cx - px0, cy - py0)),
                    is_gold=False, source="day_neutral",
                )
            )

    # ---- Branch 3: Gold-rimmed rare/stellar fish shadows (merges & upgrades existing shadows!) ----
    search_gold = (dist_from_shore >= 10.0) & (dist_from_sand >= 48.0) & (hud == 0)
    search_gold[:100, :] = False
    search_gold[max_y:, :] = False
    # Exclude player avatar & overhead yellow nameplate
    search_gold[max(0, int(py0) - 145) : min(h, int(py0) + 45), max(0, int(px0) - 48) : min(w, int(px0) + 48)] = False
    rb_diff = r - b
    gb_diff = g - b
    gold_px = (
        search_gold
        & (
            ((hh >= 24.0) & (hh <= 60.0) & (ss >= 34.0) & (vv >= np.maximum(bg_v + 24.0, 115.0)) & (rb_diff >= 4.0) & (gb_diff >= 18.0))
            | ((hh >= 45.0) & (hh <= 67.0) & (ss >= 32.0) & (vv >= np.maximum(bg_v + 65.0, 200.0)) & (rb_diff >= 1.5) & (gb_diff >= 28.0))
        )
    ).astype(np.uint8) * 255
    if int(np.count_nonzero(gold_px)) >= 12:
        g_grouped = cv2.dilate(gold_px, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (19, 19)))
        g_num, g_labels, g_stats, _ = cv2.connectedComponentsWithStats(g_grouped)
        for lbl in range(1, g_num):
            x, y, bw, bh = int(g_stats[lbl, 0]), int(g_stats[lbl, 1]), int(g_stats[lbl, 2]), int(g_stats[lbl, 3])
            if max(bw, bh) > 210:
                continue
            sub_raw = (gold_px[y : y + bh, x : x + bw] > 0) & (g_labels[y : y + bh, x : x + bw] == lbl)
            raw_px = int(np.sum(sub_raw))
            if raw_px < 12 or raw_px > 4500:
                continue
            ys, xs = np.nonzero(sub_raw)
            cx = float(x) + float(np.mean(xs))
            cy = float(y) + float(np.mean(ys))
            iy_c = max(0, min(h - 1, int(round(cy))))
            ix_c = max(0, min(w - 1, int(round(cx))))
            if float(dist_from_shore[iy_c, ix_c]) < 34.0:
                continue
            med_s = float(np.median(ss[y + ys, x + xs]))
            p90_s = float(np.percentile(ss[y + ys, x + xs], 90))
            if med_s < 35.0 or med_s > 98.0 or p90_s < 46.0:
                continue
            peak_gold = float(np.percentile(rb_diff[y + ys, x + xs], 90))
            peak_gb = float(np.percentile(gb_diff[y + ys, x + xs], 90))
            peak_v = float(np.percentile(vv[y + ys, x + xs], 90))
            if not ((peak_gold >= 6.0 and peak_gb >= 40.0) or (peak_v >= 210.0 and peak_gold >= 2.5 and peak_gb >= 32.0)):
                continue
            pad_r = max(30, int(max(bw, bh) * 0.58) + 14)
            rxs = np.clip(np.round(cx + pad_r * _RING24_COS).astype(np.intp), 0, w - 1)
            rys = np.clip(np.round(cy + pad_r * _RING24_SIN).astype(np.intp), 0, h - 1)
            if float(np.mean(ocean[rys, rxs] > 0)) < 0.82 or float(np.median(rb_diff[rys, rxs])) > -16.0:
                continue
            merged = False
            for idx, existing in enumerate(candidates):
                if math.hypot(existing.cx - cx, existing.cy - cy) <= 55.0:
                    ex0, ey0, ebw, ebh = existing.box
                    nx0, ny0 = min(ex0, int(x)), min(ey0, int(y))
                    nx1, ny1 = max(ex0 + ebw, int(x + bw)), max(ey0 + ebh, int(y + bh))
                    candidates[idx] = FishShadowCandidate(
                        cx=existing.cx, cy=existing.cy, area_px=existing.area_px + raw_px,
                        peak_contrast=max(existing.peak_contrast, peak_gold),
                        box=(nx0, ny0, nx1 - nx0, ny1 - ny0),
                        dist_to_player=existing.dist_to_player, is_gold=True, source=existing.source,
                    )
                    merged = True
                    break
            if not merged and raw_px >= 40:
                candidates.append(
                    FishShadowCandidate(
                        cx=cx, cy=cy, area_px=raw_px, peak_contrast=peak_gold,
                        box=(int(x), int(y), int(bw), int(bh)),
                        dist_to_player=float(np.hypot(cx - px0, cy - py0)),
                        is_gold=True, source="gold",
                    )
                )

    # ---- Branch 4a: Dusk / Sunset warm-reflected water cool-chroma silhouettes ----
    if ocean_r_med >= 0.48 and int(np.count_nonzero(ocean_px)) >= 15000:
        br = b - r
        w_dusk = (ocean_px & (vv >= 30.0) & (vv <= 125.0)).astype(np.float32)
        if int(np.count_nonzero(w_dusk)) < 2000:
            w_dusk = ocean_px.astype(np.float32)
        bg_s_d, bg_br_d = _masked_local_means((ss, br), w_dusk, sigma=30.0)
        s_boost = ss - bg_s_d
        br_boost = br - bg_br_d
        dusk_px = (
            search
            & (
                ((hh >= 97.0) & (hh <= 118.0) & (ss >= 58.0) & (vv >= 40.0) & (vv <= 115.0) & (s_boost >= 16.0) & (br_boost >= 7.0) & (bg_diff >= 11.0))
                | ((ocean_r_med >= 0.68) & (v_drop >= 12.0) & (br_boost >= 10.0) & (vv >= 30.0) & (vv <= 95.0) & (rb_diff <= 18.0))
            )
        ).astype(np.uint8) * 255
        dusk_px = cv2.morphologyEx(dusk_px, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)))
        if int(np.count_nonzero(dusk_px)) >= 75:
            dk_grouped = cv2.dilate(dusk_px, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (19, 19)))
            dk_num, dk_labels, dk_stats, _ = cv2.connectedComponentsWithStats(dk_grouped)
            for lbl in range(1, dk_num):
                x, y, bw, bh = int(dk_stats[lbl, 0]), int(dk_stats[lbl, 1]), int(dk_stats[lbl, 2]), int(dk_stats[lbl, 3])
                if max(bw, bh) > 200:
                    continue
                sub_raw = (dusk_px[y : y + bh, x : x + bw] > 0) & (dk_labels[y : y + bh, x : x + bw] == lbl)
                raw_px = int(np.sum(sub_raw))
                if raw_px < 75 or raw_px > 4500:
                    continue
                ys, xs = np.nonzero(sub_raw)
                cx = float(x) + float(np.mean(xs))
                cy = float(y) + float(np.mean(ys))
                if any(math.hypot(c.cx - cx, c.cy - cy) <= 45.0 for c in candidates):
                    continue
                pad_r = max(28, int(max(bw, bh) * 0.55) + 14)
                rxs = np.clip(np.round(cx + pad_r * _RING24_COS).astype(np.intp), 0, w - 1)
                rys = np.clip(np.round(cy + pad_r * _RING24_SIN).astype(np.intp), 0, h - 1)
                if float(np.mean(ocean[rys, rxs] > 0)) < 0.70:
                    continue
                candidates.append(
                    FishShadowCandidate(
                        cx=cx, cy=cy, area_px=raw_px,
                        peak_contrast=float(np.percentile(s_boost[y + ys, x + xs], 90)),
                        box=(int(x), int(y), int(bw), int(bh)),
                        dist_to_player=float(np.hypot(cx - px0, cy - py0)),
                        is_gold=False, source="dusk_chroma",
                    )
                )

    # ---- Branch 4b: Night / Blue-hour bright Fresnel cyan-rim silhouettes ----
    if ocean_v_med <= 88.0 and ocean_r_med < 0.72 and int(np.count_nonzero(ocean_px)) >= 15000:
        bg_b_rim = _masked_local_means((b,), w_f, sigma=30.0)[0]
        v_boost = vv - bg_v
        b_boost = b - bg_b_rim
        gx = cv2.Sobel(vv, cv2.CV_32F, 1, 0, ksize=3)
        gy = cv2.Sobel(vv, cv2.CV_32F, 0, 1, ksize=3)
        v_grad = np.hypot(gx, gy)
        rim_px = (
            search
            & (dist_from_shore >= 18.0)
            & (v_boost >= 6.0)
            & (b_boost >= 6.0)
            & (v_boost <= 42.0)
            & (vv <= 124.0)
            & (h_shift <= 1.2)
            & (h_shift >= -4.5)
            & (hh >= 95.0)
            & (hh <= 112.0)
            & (ss >= 95.0)
            & (ss <= 215.0)
            & (bg_diff >= 8.0)
            & (r_ratio <= max(0.48, ocean_r_med + 0.08))
        ).astype(np.uint8) * 255
        rim_px = cv2.morphologyEx(rim_px, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)))
        if int(np.count_nonzero(rim_px)) >= 45:
            rm_grouped = cv2.dilate(rim_px, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (17, 17)))
            rm_num, rm_labels, rm_stats, _ = cv2.connectedComponentsWithStats(rm_grouped)
            for lbl in range(1, rm_num):
                x, y, bw, bh = int(rm_stats[lbl, 0]), int(rm_stats[lbl, 1]), int(rm_stats[lbl, 2]), int(rm_stats[lbl, 3])
                if max(bw, bh) > 190:
                    continue
                sub_raw = (rim_px[y : y + bh, x : x + bw] > 0) & (rm_labels[y : y + bh, x : x + bw] == lbl)
                raw_px = int(np.sum(sub_raw))
                if raw_px < 45 or raw_px > 3800:
                    continue
                ys, xs = np.nonzero(sub_raw)
                cx = float(x) + float(np.mean(xs))
                cy = float(y) + float(np.mean(ys))
                if float(np.percentile(v_grad[y + ys, x + xs], 90)) < 26.0:
                    continue
                if any(math.hypot(c.cx - cx, c.cy - cy) <= 45.0 for c in candidates):
                    continue
                pad_r = max(28, int(max(bw, bh) * 0.55) + 14)
                rxs = np.clip(np.round(cx + pad_r * _RING24_COS).astype(np.intp), 0, w - 1)
                rys = np.clip(np.round(cy + pad_r * _RING24_SIN).astype(np.intp), 0, h - 1)
                if float(np.mean(ocean[rys, rxs] > 0)) < 0.78:
                    continue
                candidates.append(
                    FishShadowCandidate(
                        cx=cx, cy=cy, area_px=raw_px,
                        peak_contrast=float(np.percentile(v_boost[y + ys, x + xs], 90)),
                        box=(int(x), int(y), int(bw), int(bh)),
                        dist_to_player=float(np.hypot(cx - px0, cy - py0)),
                        is_gold=False, source="night_rim",
                    )
                )

    candidates.sort(key=lambda c: c.dist_to_player - min(c.area_px, 1800) * 0.04)
    selected = select_fish_candidates(candidates, target_quality)

    # Map coordinates back to original frame resolution
    if scale_x != 1.0 or scale_y != 1.0:
        mapped: list[FishShadowCandidate] = []
        for c in selected:
            bx, by, bbw, bbh = c.box
            mapped.append(
                FishShadowCandidate(
                    cx=c.cx * scale_x,
                    cy=c.cy * scale_y,
                    area_px=int(round(c.area_px * scale_x * scale_y)),
                    peak_contrast=c.peak_contrast,
                    box=(int(round(bx * scale_x)), int(round(by * scale_y)), max(4, int(round(bbw * scale_x))), max(4, int(round(bbh * scale_y)))),
                    dist_to_player=c.dist_to_player * scale_x,
                    is_gold=c.is_gold,
                    source=c.source,
                )
            )
        return mapped
    return selected


def _classify_white_ring(hsv_roi: Any, ox: int, oy: int, cx: int, cy: int) -> CastReticle | None:
    """Classify a candidate white bobber ring into solid `'hit'` vs dashed `'miss'`."""
    rh, rw = hsv_roi.shape[:2]
    lx, ly = cx - ox, cy - oy
    v = hsv_roi[:, :, 2].astype(np.float32)
    s = hsv_roi[:, :, 1].astype(np.float32)
    ring_map = np.clip(v - 0.35 * s, 0.0, 255.0)
    dr_vec = np.array([-2.0, -1.0, 0.0, 1.0, 2.0], dtype=np.float32)[:, None]
    cos_row = _ELLIPSE72_COS[None, :]
    sin_row = _ELLIPSE72_SIN[None, :]

    best_ring: dict[str, float | int] | None = None
    for rx in range(42, 76, 3):
        x2 = np.clip(np.round(lx + (rx + dr_vec) * cos_row).astype(np.intp), 0, rw - 1)
        xi = np.clip(np.round(lx + rx * 0.72 * _ELLIPSE72_COS).astype(np.intp), 0, rw - 1)
        for aspect in (0.50, 0.60, 0.70, 0.78):
            ry = rx * aspect
            y2 = np.clip(np.round(ly + (ry + dr_vec * aspect) * sin_row).astype(np.intp), 0, rh - 1)
            vals = ring_map[y2, x2].max(axis=0)
            yi = np.clip(np.round(ly + ry * 0.72 * _ELLIPSE72_SIN).astype(np.intp), 0, rh - 1)
            contrast = vals - ring_map[yi, xi]
            mean_c = float(np.mean(contrast))
            if best_ring is None or mean_c > best_ring["mean_c"]:
                on = (contrast >= 32.0) & (vals >= 145.0)
                cov = float(np.mean(on))
                tr = int(np.sum(on != np.roll(on, 1)))
                best_ring = {"mean_c": mean_c, "cov": cov, "tr": tr, "p50": float(np.percentile(contrast, 50))}

    if best_ring is None or best_ring["cov"] < 0.30 or best_ring["mean_c"] < 22.0:
        return None

    p_v = v[max(0, ly - 12) : min(rh, ly + 13), max(0, lx - 12) : min(rw, lx + 13)]
    p_s = s[max(0, ly - 12) : min(rh, ly + 13), max(0, lx - 12) : min(rw, lx + 13)]
    ib = int(np.sum((p_v >= 200.0) & (p_s <= 130.0)))
    tr = int(best_ring["tr"])
    cov = float(best_ring["cov"])
    p50 = float(best_ring["p50"])
    is_hit = (cov >= 0.82 and tr <= 10) or (tr <= 10 and ib >= 170 and p50 >= 65.0)
    return CastReticle(
        state="hit" if is_hit else "miss",
        cx=cx,
        cy=cy,
        score=float(best_ring["mean_c"]) / 100.0,
        coverage=cov,
        transitions=tr,
        inner_bright=ib,
    )


def detect_cast_reticle(bgr: Any, *, hint_xy: tuple[int, int] | None = None) -> CastReticle | None:
    """Zero-template detector for Petit Planet's held-LMB aiming ring ('hit' solid / 'miss' dashed / 'red' land)."""
    if cv2 is None or np is None or bgr is None or bgr.size == 0:
        return None
    orig_h, orig_w = bgr.shape[:2]
    if orig_w < 320 or orig_h < 200:
        return None

    sx = orig_w / 1280.0
    sy = orig_h / 720.0
    work = cv2.resize(bgr, (1280, 720), interpolation=cv2.INTER_AREA) if (abs(sx - 1.0) > 0.04 or abs(sy - 1.0) > 0.04) else bgr
    h, w = work.shape[:2]
    hud = build_hud_mask(h, w)

    # Search compact crop around hint_xy first (~3ms) if available
    if hint_xy is not None:
        hx, hy = int(round(hint_xy[0] / sx)), int(round(hint_xy[1] / sy))
        x0, y0 = max(0, hx - 160), max(0, hy - 130)
        x1, y1 = min(w, hx + 160), min(h, hy + 130)
        if (x1 - x0) >= 120 and (y1 - y0) >= 100:
            sub_hsv = cv2.cvtColor(work[y0:y1, x0:x1], cv2.COLOR_BGR2HSV)
            ring = _classify_white_ring(sub_hsv, x0, y0, hx, hy)
            if ring is not None:
                return CastReticle(
                    state=ring.state, cx=int(round(ring.cx * sx)), cy=int(round(ring.cy * sy)),
                    score=ring.score, coverage=ring.coverage, transitions=ring.transitions, inner_bright=ring.inner_bright,
                )

    hsv = cv2.cvtColor(work, cv2.COLOR_BGR2HSV)

    # 1. Detect bright white elliptical aiming ring center via high-luminance low-saturation ring mask
    white = ((hsv[:, :, 2] >= 205) & (hsv[:, :, 1] <= 75)).astype(np.uint8) * 255
    white[hud > 0] = 0
    white[: int(h * 0.14), :] = 0
    white[int(h * 0.85) :, :] = 0
    if int(cv2.countNonZero(white)) >= 120:
        dil_w = cv2.dilate(white, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (11, 11)))
        num_w, _, stats_w, _ = cv2.connectedComponentsWithStats(dil_w)
        best_white: CastReticle | None = None
        for lbl in range(1, num_w):
            x, y, bw, bh = int(stats_w[lbl, 0]), int(stats_w[lbl, 1]), int(stats_w[lbl, 2]), int(stats_w[lbl, 3])
            if not (65 <= bw <= 210 and 38 <= bh <= 165):
                continue
            aspect = bw / float(max(1, bh))
            if not (1.05 <= aspect <= 2.40):
                continue
            cx, cy = x + bw // 2, y + bh // 2
            rx0, ry0 = max(0, cx - 105), max(0, cy - 105)
            rx1, ry1 = min(w, cx + 105), min(h, cy + 105)
            cand = _classify_white_ring(hsv[ry0:ry1, rx0:rx1], rx0, ry0, cx, cy)
            if cand is not None:
                if best_white is None or (cand.state == "hit" and best_white.state != "hit") or cand.coverage > best_white.coverage:
                    best_white = cand
        if best_white is not None:
            return CastReticle(
                state=best_white.state,
                cx=int(round(best_white.cx * sx)),
                cy=int(round(best_white.cy * sy)),
                score=best_white.score,
                coverage=best_white.coverage,
                transitions=best_white.transitions,
                inner_bright=best_white.inner_bright,
            )

    # 2. Hollow red invalid-cast indicator on dry land
    red = (
        ((hsv[:, :, 0] <= 8) | (hsv[:, :, 0] >= 172))
        & (hsv[:, :, 1] >= 120)
        & (hsv[:, :, 2] >= 150)
    ).astype(np.uint8) * 255
    red[hud > 0] = 0
    if int(cv2.countNonZero(red)) < 180:
        return None
    dil_r = cv2.dilate(red, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9)))
    num_r, _, stats_r, _ = cv2.connectedComponentsWithStats(dil_r)
    for lbl in range(1, num_r):
        x, y, bw, bh = int(stats_r[lbl, 0]), int(stats_r[lbl, 1]), int(stats_r[lbl, 2]), int(stats_r[lbl, 3])
        if not (42 <= bw <= 130 and 32 <= bh <= 115):
            continue
        aspect = bw / float(max(1, bh))
        if not (0.85 <= aspect <= 1.55):
            continue
        sub = red[y : y + bh, x : x + bw]
        px = int(cv2.countNonZero(sub))
        fill_ratio = px / float(max(1, bw * bh))
        if not (180 <= px <= 2200 and 0.08 <= fill_ratio <= 0.42):
            continue
        rcx, rcy = x + bw / 2.0, y + bh / 2.0
        rx_e, ry_e = bw * 0.40, bh * 0.40
        ring_hits, mid_hits = 0, 0
        for c_th, s_th in zip(_RED36_COS, _RED36_SIN):
            px1, py1 = int(round(rcx + rx_e * float(c_th))), int(round(rcy + ry_e * float(s_th)))
            if 0 <= px1 < w and 0 <= py1 < h and np.any(red[max(0, py1 - 2) : py1 + 3, max(0, px1 - 2) : px1 + 3] > 0):
                ring_hits += 1
            px2, py2 = int(round(rcx + rx_e * 0.52 * float(c_th))), int(round(rcy + ry_e * 0.52 * float(s_th)))
            if 0 <= px2 < w and 0 <= py2 < h and red[py2, px2] > 0:
                mid_hits += 1
        if ring_hits >= 16 and mid_hits <= 6:
            return CastReticle(
                state="red",
                cx=int(round(rcx * sx)),
                cy=int(round(rcy * sy)),
                score=fill_ratio,
                coverage=ring_hits / 36.0,
                transitions=mid_hits,
                inner_bright=px,
            )
    return None
