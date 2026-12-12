"""AI Strategy Engine + Pure-Pixel CV Table Scanner + Optional Gemini Vision Advisor
for Petit Planet's Galactic Bazaar UNO-style card minigame (Amira).

Features:
  1. Complete UNO / Amira Rule Engine (`is_card_playable`, stacking `+2`/`+4`, wild colors, UNO shout).
  2. Local Tactical Heuristic AI (`UnoTacticalAI`) with 3 playstyles (`balanced`, `aggressive`, `safe`),
     color-chain optimization, wild-card preservation, opponent low-card threat counter, and clear
     Vietnamese explanations for every move.
  3. Fast Pure-Pixel + optional OCR Table Scanner (`UnoTableScanner`) that reads discard top color/rank,
     segments bottom hand cards, detects bright/raised playable cards on your turn, and detects the
     4-color Wild picker overlay.
  4. Optional Gemini Multimodal Vision AI (`query_gemini_uno_move`, stdlib `urllib` only) when user
     supplies a Google Gemini API key — with automatic seamless fallback to local AI!
"""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
import json
import re
from typing import Any
from urllib.error import URLError
from urllib.request import Request, urlopen

from .models import Frame, Rect

try:
    import cv2  # type: ignore
except ImportError:
    cv2 = None

try:
    import numpy as np  # type: ignore
except ImportError:
    np = None

HAS_CV2 = cv2 is not None and np is not None

UNO_COLORS = ("red", "yellow", "green", "blue")
COLOR_VI: dict[str, str] = {
    "red": "🟥 Đỏ",
    "yellow": "🟨 Vàng",
    "green": "🟩 Xanh lá",
    "blue": "🟦 Xanh dương",
    "wild": "🌈 Đổi màu",
    "unknown": "⬜ Chưa rõ",
}
VALUE_VI: dict[str, str] = {
    "+2": "+2 Rút bài",
    "+4": "+4 Đổi màu",
    "skip": "Cấm lượt (Skip)",
    "reverse": "Đảo chiều (Reverse)",
    "wild": "Đổi màu (Wild)",
}

# Default normalized table anchor positions (cx, cy) on 16:9 screen (customizable in UI!)
DEFAULT_UNO_POINTS: dict[str, list[float]] = {
    "discard": [0.535, 0.455],      # Center discard pile top card
    "draw": [0.435, 0.455],         # Center-left draw deck
    "uno_btn": [0.765, 0.620],      # "Amira! / UNO!" shout button
    "color_red": [0.445, 0.430],    # Wild picker Red quadrant
    "color_yellow": [0.555, 0.430], # Wild picker Yellow quadrant
    "color_green": [0.445, 0.540],  # Wild picker Green quadrant
    "color_blue": [0.555, 0.540],   # Wild picker Blue quadrant
}
DEFAULT_HAND_ROI: list[float] = [0.12, 0.68, 0.76, 0.31]


@dataclass
class UnoCard:
    color: str  # red | yellow | green | blue | wild | unknown
    value: str  # "0".."9" | "+2" | "skip" | "reverse" | "wild" | "+4" | "unknown"
    index: int = 0
    center: tuple[int, int] | None = None
    rect: Rect | None = None
    playable_hint: bool = False  # True when card is bright / lifted on player's turn
    brightness: float = 0.0

    def label_vi(self) -> str:
        c = COLOR_VI.get(self.color, self.color)
        v = VALUE_VI.get(self.value, self.value.upper() if self.value != "unknown" else "?")
        return f"{c} {v}"


@dataclass
class UnoDecision:
    action: str  # "play" | "draw" | "pick_color" | "shout_uno" | "wait"
    card: UnoCard | None = None
    wild_color: str = "red"
    click_norm: tuple[float, float] | None = None
    score: float = 0.0
    reason: str = ""
    source: str = "local_ai"


@dataclass
class UnoTableState:
    top_card: UnoCard | None = None
    hand: list[UnoCard] = field(default_factory=list)
    is_my_turn: bool = False
    color_picker_open: bool = False
    uno_button_visible: bool = False
    pending_draw_penalty: int = 0
    opponent_min_cards: int = 7


def normalize_card_value(raw_text: str) -> str:
    txt = str(raw_text or "").strip().lower()
    if not txt:
        return "unknown"
    if "+4" in txt or "plus4" in txt or "draw4" in txt:
        return "+4"
    if "+2" in txt or "plus2" in txt or "draw2" in txt:
        return "+2"
    if any(k in txt for k in ("skip", "block", "cam", "ban", "禁止", "跳过")):
        return "skip"
    if any(k in txt for k in ("rev", "dao", "反转", "转向")):
        return "reverse"
    if any(k in txt for k in ("wild", "doi mau", "万能", "变色")):
        return "wild"
    m = re.search(r"[0-9]", txt)
    if m:
        return m.group(0)
    return "unknown"


def is_card_playable(
    card: UnoCard,
    top_card: UnoCard | None,
    *,
    pending_draw_penalty: int = 0,
    allow_stack_draw: bool = True,
) -> bool:
    """Strict UNO / Amira rule checker."""
    # If game UI explicitly highlighted/lifted this card while others are dimmed, respect it when value is unknown
    if top_card is None or (top_card.color == "unknown" and top_card.value == "unknown"):
        return card.playable_hint or card.color in UNO_COLORS or card.color == "wild"

    if pending_draw_penalty > 0:
        if not allow_stack_draw:
            return False
        if top_card.value == "+4":
            return card.value == "+4"
        if top_card.value == "+2":
            return card.value in ("+2", "+4")
        return False

    if card.color == "wild" or card.value in ("wild", "+4"):
        return True
    if card.color != "unknown" and top_card.color != "unknown" and card.color == top_card.color:
        return True
    if card.value != "unknown" and top_card.value != "unknown" and card.value == top_card.value:
        return True
    if card.playable_hint and card.value == "unknown" and card.color == "unknown":
        return True
    return False


class UnoTacticalAI:
    """Strategic heuristic AI for Petit Planet Amira / UNO."""

    def choose_best_wild_color(self, hand: list[UnoCard], exclude_index: int = -1) -> str:
        weights: dict[str, float] = {c: 0.0 for c in UNO_COLORS}
        seen_vals: dict[str, set[str]] = {c: set() for c in UNO_COLORS}
        for card in hand:
            if card.index == exclude_index or card.color not in weights:
                continue
            w = 1.0
            if card.value in ("+2", "skip", "reverse"):
                w += 0.35
            if card.value not in seen_vals[card.color]:
                seen_vals[card.color].add(card.value)
                w += 0.2
            weights[card.color] += w
        best = max(UNO_COLORS, key=lambda c: weights[c])
        return best if weights[best] > 0 else "red"

    def decide(
        self,
        table: UnoTableState,
        *,
        playstyle: str = "balanced",
        allow_stack_draw: bool = True,
        auto_shout_uno: bool = True,
    ) -> UnoDecision:
        if table.color_picker_open:
            best_c = self.choose_best_wild_color(table.hand)
            return UnoDecision(
                action="pick_color",
                wild_color=best_c,
                score=100.0,
                reason=f"Chọn màu chủ đạo {COLOR_VI[best_c]} theo số lá còn lại trên tay",
            )

        if not table.is_my_turn and not table.hand:
            return UnoDecision(action="wait", reason="Đang chờ tới lượt đánh...")

        if auto_shout_uno and table.uno_button_visible and len(table.hand) <= 2:
            return UnoDecision(
                action="shout_uno",
                score=120.0,
                reason="Sắp còn 1 lá -> tự bấm nút hô UNO / Amira ngay để tránh bị phạt rút bài!",
            )

        legal = [
            c
            for c in table.hand
            if is_card_playable(
                c,
                table.top_card,
                pending_draw_penalty=table.pending_draw_penalty,
                allow_stack_draw=allow_stack_draw,
            )
        ]

        # If CV detected explicit lifted/bright playable cards on our turn and rule filter found none due to OCR miss
        if not legal and table.is_my_turn:
            bright_hints = [c for c in table.hand if c.playable_hint]
            if bright_hints:
                legal = bright_hints

        if not legal:
            if table.is_my_turn:
                return UnoDecision(
                    action="draw",
                    score=10.0,
                    reason="Không có lá hợp lệ đánh được -> tự rút bài từ bộ bài giữa bàn",
                )
            return UnoDecision(action="wait", reason="Đang chờ tới lượt của bạn...")

        # Count colors in hand for chain-control evaluation
        color_counts: dict[str, int] = {c: 0 for c in UNO_COLORS}
        for c in table.hand:
            if c.color in color_counts:
                color_counts[c.color] += 1

        style = str(playstyle or "balanced").strip().lower()
        opp_threat = table.opponent_min_cards <= 2
        best_card: UnoCard | None = None
        best_score = -9999.0
        best_reason = ""

        for card in legal:
            sc = 50.0
            notes: list[str] = []

            # 1. Visual highlight confirmation bonus
            if card.playable_hint:
                sc += 12.0

            # 2. Winning last card gets absolute priority!
            if len(table.hand) == 1:
                sc += 200.0
                notes.append("lá cuối cùng để thắng ván!")

            # 3. Penalty stacking priority
            if table.pending_draw_penalty > 0 and card.value in ("+2", "+4"):
                sc += 95.0 if card.value == "+2" else 75.0
                notes.append(f"cộng dồn {card.value} đẩy phạt sang đối thủ")

            # 4. Action cards (+2 / Skip / Reverse)
            if card.value == "+2":
                sc += 34.0 if (style == "aggressive" or opp_threat) else (16.0 if style == "balanced" else 4.0)
                notes.append("ép đối thủ rút 2 lá")
            elif card.value in ("skip", "reverse"):
                sc += 26.0 if (style == "aggressive" or opp_threat) else (12.0 if style == "balanced" else 6.0)
                notes.append("chặn lượt đối thủ")

            # 5. Wild / +4 preservation vs emergency threat counter
            if card.color == "wild" or card.value in ("wild", "+4"):
                if opp_threat and card.value == "+4":
                    sc += 38.0
                    notes.append("dùng +4 chặn đối thủ sắp UNO")
                elif len(table.hand) <= 2:
                    sc += 22.0
                    notes.append("đổi màu chốt ván")
                else:
                    sc -= 42.0 if card.value == "+4" else 30.0
                    notes.append("ưu tiên giữ Wild khi còn lá màu khác")

            # 6. High numbers first (shed high point cards & keep low flexible ones)
            if card.value.isdigit():
                num_v = int(card.value)
                sc += num_v * 1.6
                if num_v >= 7:
                    notes.append(f"xả số lớn ({num_v})")

            # 7. Color majority & smart color switch
            if card.color in color_counts:
                cnt = color_counts[card.color]
                sc += cnt * 5.5
                if table.top_card and table.top_card.color in color_counts and card.color != table.top_card.color:
                    if cnt > color_counts[table.top_card.color]:
                        sc += 14.0
                        notes.append(f"đổi sang màu chủ lực {COLOR_VI[card.color]} ({cnt} lá)")
                elif cnt >= 2:
                    notes.append(f"giữ chuỗi {COLOR_VI[card.color]} ({cnt} lá)")

            if sc > best_score:
                best_score = sc
                best_card = card
                best_reason = ", ".join(notes[:2]) if notes else "nước đi tối ưu nhất trên tay"

        assert best_card is not None
        wild_c = self.choose_best_wild_color(table.hand, exclude_index=best_card.index)
        return UnoDecision(
            action="play",
            card=best_card,
            wild_color=wild_c,
            score=round(best_score, 1),
            reason=f"Đánh {best_card.label_vi()} ({best_reason})",
            source="local_ai",
        )


def classify_card_color_bgr(patch_bgr: Any) -> str:
    """Classify dominant UNO/Amira card color in <0.1ms via HSV histogram."""
    if not HAS_CV2 or patch_bgr is None or patch_bgr.size == 0:
        return "unknown"
    small = cv2.resize(patch_bgr, (28, 36), interpolation=cv2.INTER_AREA)
    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
    h, s, v = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]

    sat_mask = (s >= 68) & (v >= 75)
    sat_ratio = float(np.mean(sat_mask))
    dark_ratio = float(np.mean(v <= 62))

    # Multi-color / dark cosmic Wild card detection
    red_m = sat_mask & ((h <= 11) | (h >= 166))
    yel_m = sat_mask & (h >= 16) & (h <= 36)
    grn_m = sat_mask & (h >= 40) & (h <= 86)
    blu_m = sat_mask & (h >= 94) & (h <= 134)

    ratios = {
        "red": float(np.mean(red_m)),
        "yellow": float(np.mean(yel_m)),
        "green": float(np.mean(grn_m)),
        "blue": float(np.mean(blu_m)),
    }
    present_colors = sum(1 for r in ratios.values() if r >= 0.065)
    if (present_colors >= 3) or (dark_ratio >= 0.42 and present_colors >= 2):
        return "wild"

    best_c = max(UNO_COLORS, key=lambda c: ratios[c])
    if ratios[best_c] >= 0.14 and sat_ratio >= 0.16:
        return best_c
    return "unknown"


class UnoTableScanner:
    """Scans live BGR frames for discard top card, bottom hand cards, turn state & Wild color picker."""

    def scan(
        self,
        frame: Frame,
        *,
        points: dict[str, list[float]] | None = None,
        hand_roi_norm: list[float] | None = None,
        vision: Any = None,
        use_ocr: bool = True,
    ) -> UnoTableState:
        # 1. Mock signal path for deterministic unit tests
        if "uno_state" in frame.mock_signals:
            raw = frame.mock_signals["uno_state"]
            top_raw = raw.get("top_card")
            top = (
                UnoCard(color=str(top_raw.get("color", "unknown")), value=str(top_raw.get("value", "unknown")))
                if isinstance(top_raw, dict)
                else None
            )
            hand = []
            for idx, ch in enumerate(raw.get("hand", [])):
                ctr = tuple(ch["center"]) if isinstance(ch.get("center"), (list, tuple)) else (320 + idx * 90, 620)
                hand.append(
                    UnoCard(
                        color=str(ch.get("color", "unknown")),
                        value=str(ch.get("value", "unknown")),
                        index=idx,
                        center=(int(ctr[0]), int(ctr[1])),
                        playable_hint=bool(ch.get("playable", False)),
                    )
                )
            return UnoTableState(
                top_card=top,
                hand=hand,
                is_my_turn=bool(raw.get("is_my_turn", False)),
                color_picker_open=bool(raw.get("color_picker_open", False)),
                uno_button_visible=bool(raw.get("uno_button_visible", False)),
                pending_draw_penalty=int(raw.get("pending_draw_penalty", 0)),
                opponent_min_cards=int(raw.get("opponent_min_cards", 7)),
            )

        state = UnoTableState()
        if not HAS_CV2 or frame.image is None or getattr(frame.image, "ndim", 0) != 3:
            return state

        img = frame.image
        fh, fw = int(img.shape[0]), int(img.shape[1])
        pts = {**DEFAULT_UNO_POINTS, **(points or {})}

        # 2. Check Wild 4-color picker overlay (4 distinct color quadrants present around center!)
        picker_hits = 0
        for cname in UNO_COLORS:
            px_n, py_n = pts.get(f"color_{cname}", DEFAULT_UNO_POINTS[f"color_{cname}"])[:2]
            cx, cy = int(round(fw * px_n)), int(round(fh * py_n))
            r = max(14, int(round(fw * 0.022)))
            patch = img[max(0, cy - r) : min(fh, cy + r), max(0, cx - r) : min(fw, cx + r)]
            if classify_card_color_bgr(patch) == cname:
                picker_hits += 1
        if picker_hits >= 3:
            state.color_picker_open = True
            state.is_my_turn = True

        # 3. Read discard pile top card color + optional OCR rank
        dx_n, dy_n = pts.get("discard", DEFAULT_UNO_POINTS["discard"])[:2]
        dcx, dcy = int(round(fw * dx_n)), int(round(fh * dy_n))
        dw, dh = max(28, int(round(fw * 0.042))), max(38, int(round(fh * 0.082)))
        drect = Rect(max(0, dcx - dw), max(0, dcy - dh), min(fw, dw * 2), min(fh, dh * 2))
        dpatch = img[drect.top : drect.bottom, drect.left : drect.right]
        top_color = classify_card_color_bgr(dpatch)
        top_val = "unknown"
        if use_ocr and vision is not None and getattr(vision, "has_ocr", False) and top_color != "unknown":
            try:
                top_val = normalize_card_value(vision.read_text(frame, roi=drect))
            except Exception:
                top_val = "unknown"
        if top_color != "unknown" or top_val != "unknown":
            state.top_card = UnoCard(color=top_color, value=top_val, center=(dcx, dcy), rect=drect)

        # 4. Segment bottom hand fan cards
        hroi = hand_roi_norm if (hand_roi_norm and len(hand_roi_norm) == 4) else DEFAULT_HAND_ROI
        hx0 = max(0, int(round(fw * float(hroi[0]))))
        hy0 = max(0, int(round(fh * float(hroi[1]))))
        hw = max(60, min(fw - hx0, int(round(fw * float(hroi[2])))))
        hh = max(40, min(fh - hy0, int(round(fh * float(hroi[3])))))
        hand_crop = img[hy0 : hy0 + hh, hx0 : hx0 + hw]
        if hand_crop.size == 0:
            return state

        hsv_h = cv2.cvtColor(hand_crop, cv2.COLOR_BGR2HSV)
        # Card mask: bright white card frames OR saturated colored card bodies
        card_mask = (((hsv_h[:, :, 1] >= 65) & (hsv_h[:, :, 2] >= 70)) | ((hsv_h[:, :, 1] <= 45) & (hsv_h[:, :, 2] >= 185))).astype(
            np.uint8
        )
        # Keep separate cards distinct horizontally by closing vertically more than horizontally
        closed = cv2.morphologyEx(card_mask, cv2.MORPH_CLOSE, np.ones((9, 3), dtype=np.uint8))
        num_lbl, _, stats, _ = cv2.connectedComponentsWithStats(closed)

        min_cw = max(24, int(round(fw * 0.028)))
        min_ch = max(36, int(round(fh * 0.068)))
        max_cw = max(140, int(round(fw * 0.14)))
        raw_cards: list[tuple[int, int, int, int]] = []
        for lbl in range(1, num_lbl):
            bx, by, bw, bh, area = (
                int(stats[lbl, 0]),
                int(stats[lbl, 1]),
                int(stats[lbl, 2]),
                int(stats[lbl, 3]),
                int(stats[lbl, 4]),
            )
            if bh < min_ch or bw < min_cw or area < (min_cw * min_ch * 0.35):
                continue
            # If overlapping fan merged multiple cards into one wide blob, slice into card-width slots!
            if bw > max_cw:
                slot_w = max(min_cw, int(round(fw * 0.062)))
                n_slots = max(2, min(10, int(round(bw / float(slot_w)))))
                step_w = bw / float(n_slots)
                for si in range(n_slots):
                    sx = int(round(bx + si * step_w))
                    sw = max(min_cw, int(round(step_w)))
                    raw_cards.append((sx, by, min(hw - sx, sw), bh))
            else:
                raw_cards.append((bx, by, bw, bh))

        raw_cards.sort(key=lambda r: r[0])
        brights: list[float] = []
        parsed_cards: list[UnoCard] = []
        for idx, (bx, by, bw, bh) in enumerate(raw_cards[:12]):
            patch = hand_crop[by : by + bh, bx : bx + bw]
            ccolor = classify_card_color_bgr(patch)
            if ccolor == "unknown":
                continue
            mean_v = float(np.mean(hsv_h[by : by + bh, bx : bx + bw, 2]))
            brights.append(mean_v)
            crect = Rect(hx0 + bx, hy0 + by, bw, bh)
            cval = "unknown"
            if use_ocr and vision is not None and getattr(vision, "has_ocr", False):
                try:
                    cval = normalize_card_value(vision.read_text(frame, roi=crect))
                except Exception:
                    cval = "unknown"
            parsed_cards.append(
                UnoCard(
                    color=ccolor,
                    value=cval,
                    index=len(parsed_cards),
                    center=crect.center,
                    rect=crect,
                    brightness=round(mean_v, 1),
                )
            )

        # Mark bright / lifted cards as playable hints (digital UNO dims unplayable cards!)
        if parsed_cards:
            max_v = max(c.brightness for c in parsed_cards)
            min_v = min(c.brightness for c in parsed_cards)
            has_dim_contrast = (max_v - min_v) >= 26.0
            for c in parsed_cards:
                if has_dim_contrast:
                    c.playable_hint = (max_v - c.brightness) <= 22.0
                else:
                    c.playable_hint = c.brightness >= 135.0
            state.hand = parsed_cards
            state.is_my_turn = state.is_my_turn or any(c.playable_hint for c in parsed_cards)

        # 5. Check UNO/Amira shout button visibility (bright golden/orange badge when <= 2 cards)
        if len(state.hand) <= 2 and len(state.hand) > 0:
            ux_n, uy_n = pts.get("uno_btn", DEFAULT_UNO_POINTS["uno_btn"])[:2]
            ucx, ucy = int(round(fw * ux_n)), int(round(fh * uy_n))
            ur = max(18, int(round(fw * 0.032)))
            upatch = img[max(0, ucy - ur) : min(fh, ucy + ur), max(0, ucx - ur) : min(fw, ucx + ur)]
            if upatch.size > 0:
                uhsv = cv2.cvtColor(upatch, cv2.COLOR_BGR2HSV)
                bright_badge = float(np.mean((uhsv[:, :, 1] >= 110) & (uhsv[:, :, 2] >= 165)))
                if bright_badge >= 0.25:
                    state.uno_button_visible = True

        return state


def query_gemini_uno_move(
    frame: Frame,
    *,
    api_key: str,
    model: str = "gemini-2.5-flash",
    playstyle: str = "balanced",
    allow_stack_draw: bool = True,
    timeout: float = 8.0,
) -> UnoDecision | None:
    """Optional Gemini Multimodal Vision AI advisor (stdlib urllib only, zero external SDKs)."""
    key = str(api_key or "").strip()
    if not key or not HAS_CV2 or frame.image is None:
        return None
    try:
        resized = cv2.resize(frame.image, (640, 360), interpolation=cv2.INTER_AREA)
        ok, buf = cv2.imencode(".jpg", resized, [int(cv2.IMWRITE_JPEG_QUALITY), 72])
        if not ok:
            return None
        b64 = base64.b64encode(bytes(buf)).decode("ascii")
        prompt = (
            "You are an expert UNO / Amira AI playing Petit Planet's card minigame. "
            f"Playstyle: {playstyle}. Stack +2/+4 allowed: {allow_stack_draw}. "
            "Analyze the screenshot carefully and return ONLY valid JSON with keys: "
            '{"is_my_turn": bool, "action": "play"|"draw"|"pick_color"|"shout_uno"|"wait", '
            '"click_norm": [x_0_to_1, y_0_to_1], "wild_color": "red"|"yellow"|"green"|"blue", '
            '"card_label": "short card name", "reason": "short Vietnamese tactical explanation"}. '
            "Only click a playable card that legally matches the discard pile's color or symbol/number (or Wild). "
            "If it is NOT the player's turn, set action='wait'."
        )
        body = {
            "contents": [
                {
                    "parts": [
                        {"text": prompt},
                        {"inline_data": {"mime_type": "image/jpeg", "data": b64}},
                    ]
                }
            ],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0.1},
        }
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}"
        req = Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(req, timeout=timeout) as resp:
            raw = json.loads(resp.read().decode("utf-8"))
        text = (
            raw.get("candidates", [{}])[0]
            .get("content", {})
            .get("parts", [{}])[0]
            .get("text", "")
            .strip()
        )
        parsed = json.loads(text)
        action = str(parsed.get("action", "wait")).strip().lower()
        if not parsed.get("is_my_turn", False) and action not in ("pick_color", "shout_uno"):
            return UnoDecision(action="wait", reason=str(parsed.get("reason") or "Gemini: đang chờ tới lượt"), source="gemini_ai")
        click_raw = parsed.get("click_norm")
        cn = (
            (max(0.02, min(0.98, float(click_raw[0]))), max(0.02, min(0.98, float(click_raw[1]))))
            if isinstance(click_raw, (list, tuple)) and len(click_raw) == 2
            else None
        )
        wc = str(parsed.get("wild_color", "red")).strip().lower()
        if wc not in UNO_COLORS:
            wc = "red"
        return UnoDecision(
            action=action if action in ("play", "draw", "pick_color", "shout_uno", "wait") else "wait",
            wild_color=wc,
            click_norm=cn,
            score=99.0,
            reason=f"✨ Gemini AI: {parsed.get('reason') or parsed.get('card_label') or action}",
            source="gemini_ai",
        )
    except (URLError, ValueError, KeyError, OSError, Exception):
        return None
