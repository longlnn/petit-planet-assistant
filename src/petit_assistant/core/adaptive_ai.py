"""Self-learning on-device Adaptive AI for Ultra-Fast Cooking & Smart Auto-Eating.

Runs completely on-device in <0.30ms/frame (zero cloud latency during the 60 FPS loop!)
and persists its learned knowledge to `data/adaptive_ai.json` so the assistant continuously
gets faster and more accurate across sessions:

1. `CookingAdaptiveAI`:
   - Learns compact 24-dim visual prototypes for Petit Planet cooking states:
     `kitchen_ready`, `cutscene`, `showcase` (up to 6 distinct dish-reveal/mastery/feast clusters),
     and `reward` (`Nhận vật phẩm / Ấn bất kỳ để tiếp tục`).
   - Learns & caches the exact normalized bounding box of the active `"Nấu Ăn"` button so
     kitchen-return verification runs in <0.15ms without full-screen template sweeps.
   - Online EMA timing optimizer learns exact per-PC latencies (`esc_delay_sec`,
     `stage2_pulse_sec`, `reward_fade_sec`, `avg_cycle_sec`) to eliminate fixed waits
     between dishes.
   - Optional Gemini Vision fallback ONLY when an unknown screen stalls >4s and the user
     has configured a Gemini API key (automatically teaches the local <0.3ms classifier!).

2. `AutoEatAdaptiveAI`:
   - Learns in-game eating behavior from BOTH automated eats and the player's own manual
     eating (`[Z]` key press or observed stamina recovery / hunger-clear transitions).
   - Learns exact equipped-food vs empty-slot visual signatures, real eat animation duration,
     stamina recovery gain, preferred manual-eat stamina threshold, and per-task hunger cadence.
   - Auto-adapts key hold duration (`food_hold_ms`) if an eat attempt fails to register and
     verifies every eat attempt to measure real accuracy.
"""

from __future__ import annotations

import base64
import json
import math
from pathlib import Path
import threading
import time
from typing import Any
from urllib import request as urlrequest

from .models import Frame, MatchResult, Rect

try:
    import cv2  # type: ignore
    import numpy as np  # type: ignore

    HAS_CV2 = True
except Exception:  # pragma: no cover
    cv2 = None  # type: ignore
    np = None  # type: ignore
    HAS_CV2 = False


def _clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(val)))


def _ema(old: float, new: float, alpha: float = 0.28) -> float:
    return (1.0 - alpha) * float(old) + alpha * float(new)


def _vec_l1_similarity(a: list[float], b: list[float]) -> float:
    """Normalized [0..1] similarity between two compact [0..1] feature vectors."""
    if not a or not b or len(a) != len(b):
        return 0.0
    diff = sum(abs(float(x) - float(y)) for x, y in zip(a, b)) / float(len(a))
    return max(0.0, min(1.0, 1.0 - diff * 2.2))


def _blend_vec(old: list[float], new: list[float], alpha: float = 0.22) -> list[float]:
    if not old or len(old) != len(new):
        return [round(float(x), 4) for x in new]
    return [round((1.0 - alpha) * float(o) + alpha * float(n), 4) for o, n in zip(old, new)]


class CookingAdaptiveAI:
    """Self-learning visual state classifier & timing optimizer for ultra-fast cooking."""

    MAX_SHOWCASE_CLUSTERS = 6

    def __init__(self, state_dict: dict[str, Any] | None = None) -> None:
        self.load_dict(state_dict or {})

    def load_dict(self, data: dict[str, Any]) -> None:
        self.dishes_learned: int = int(data.get("dishes_learned", 0))
        self.baseline_cycle_sec: float = float(data.get("baseline_cycle_sec", 0.0))
        self.avg_cycle_sec: float = float(data.get("avg_cycle_sec", 0.0))
        self.best_cycle_sec: float = float(data.get("best_cycle_sec", 0.0))
        self.learned_esc_delay_sec: float = _clamp(float(data.get("learned_esc_delay_sec", 0.32)), 0.12, 1.20)
        self.learned_stage2_pulse_sec: float = _clamp(float(data.get("learned_stage2_pulse_sec", 0.065)), 0.05, 0.18)
        self.learned_reward_fade_sec: float = _clamp(float(data.get("learned_reward_fade_sec", 0.16)), 0.08, 0.60)
        raw_btn = data.get("learned_btn_norm_rect")
        if (
            isinstance(raw_btn, list)
            and len(raw_btn) == 4
            and float(raw_btn[1]) >= 0.48
            and 0.04 <= float(raw_btn[2]) <= 0.40
            and 0.02 <= float(raw_btn[3]) <= 0.16
        ):
            self.learned_btn_norm_rect: list[float] | None = [float(x) for x in raw_btn]
        else:
            # Auto-heal any bad/stale upper-screen rect from earlier builds
            self.learned_btn_norm_rect = None
        raw_protos = data.get("prototypes", {})
        self.prototypes: dict[str, list[float]] = {}
        if isinstance(raw_protos, dict):
            for k in ("kitchen_ready", "cutscene", "reward", "products_screen"):
                v = raw_protos.get(k)
                if isinstance(v, list) and len(v) >= 12:
                    self.prototypes[k] = [float(x) for x in v]
        raw_show = data.get("showcase_clusters", [])
        self.showcase_clusters: list[list[float]] = []
        if isinstance(raw_show, list):
            for c in raw_show[: self.MAX_SHOWCASE_CLUSTERS]:
                if isinstance(c, list) and len(c) >= 12:
                    self.showcase_clusters.append([float(x) for x in c])
        self.fast_hits: int = int(data.get("fast_hits", 0))
        self.gemini_teach_count: int = int(data.get("gemini_teach_count", 0))
        self.last_updated_ts: float = float(data.get("last_updated_ts", 0.0))

    def to_dict(self) -> dict[str, Any]:
        return {
            "dishes_learned": self.dishes_learned,
            "baseline_cycle_sec": round(self.baseline_cycle_sec, 3),
            "avg_cycle_sec": round(self.avg_cycle_sec, 3),
            "best_cycle_sec": round(self.best_cycle_sec, 3),
            "learned_esc_delay_sec": round(self.learned_esc_delay_sec, 3),
            "learned_stage2_pulse_sec": round(self.learned_stage2_pulse_sec, 3),
            "learned_reward_fade_sec": round(self.learned_reward_fade_sec, 3),
            "learned_btn_norm_rect": (
                [round(float(x), 4) for x in self.learned_btn_norm_rect]
                if self.learned_btn_norm_rect is not None
                else None
            ),
            "prototypes": self.prototypes,
            "showcase_clusters": self.showcase_clusters,
            "fast_hits": self.fast_hits,
            "gemini_teach_count": self.gemini_teach_count,
            "last_updated_ts": round(self.last_updated_ts, 3),
        }

    def reset(self) -> None:
        self.load_dict({})

    def time_saved_pct(self) -> float:
        if self.baseline_cycle_sec <= 0.1 or self.avg_cycle_sec <= 0.1:
            return 0.0
        gain = (self.baseline_cycle_sec - self.avg_cycle_sec) / self.baseline_cycle_sec * 100.0
        return round(_clamp(gain, 0.0, 85.0), 1)

    def get_summary(self) -> dict[str, Any]:
        return {
            "dishes_learned": self.dishes_learned,
            "avg_cycle_sec": round(self.avg_cycle_sec, 2),
            "best_cycle_sec": round(self.best_cycle_sec, 2),
            "baseline_cycle_sec": round(self.baseline_cycle_sec, 2),
            "time_saved_pct": self.time_saved_pct(),
            "learned_esc_delay_ms": int(round(self.learned_esc_delay_sec * 1000)),
            "learned_stage2_pulse_ms": int(round(self.learned_stage2_pulse_sec * 1000)),
            "learned_reward_fade_ms": int(round(self.learned_reward_fade_sec * 1000)),
            "learned_states": len(self.prototypes) + len(self.showcase_clusters),
            "showcase_patterns": len(self.showcase_clusters),
            "has_btn_cache": self.learned_btn_norm_rect is not None,
            "fast_hits": self.fast_hits,
            "gemini_teach_count": self.gemini_teach_count,
        }

    def record_cook_button_rect(self, frame: Frame, rect: Rect | None) -> None:
        """Remember the normalized screen position of the golden 'Nấu Ăn' button (lower half only)."""
        if rect is None or frame.width <= 0 or frame.height <= 0:
            return
        nx = _clamp(rect.x / float(frame.width), 0.0, 0.98)
        ny = _clamp(rect.y / float(frame.height), 0.0, 0.98)
        nw = _clamp(rect.width / float(frame.width), 0.02, 0.50)
        nh = _clamp(rect.height / float(frame.height), 0.02, 0.25)
        # Strict geometry guard: Petit Planet's 'Nấu Ăn' button is always a horizontal pill in the lower half!
        aspect = rect.width / float(max(1, rect.height))
        if ny < 0.48 or not (1.6 <= aspect <= 8.5) or nw > 0.40 or nh > 0.16:
            return
        if self.learned_btn_norm_rect is None:
            self.learned_btn_norm_rect = [nx, ny, nw, nh]
        else:
            # Smooth small jitter while snapping cleanly if the button moved significantly
            dx = abs(nx - self.learned_btn_norm_rect[0])
            dy = abs(ny - self.learned_btn_norm_rect[1])
            if dx > 0.06 or dy > 0.06:
                self.learned_btn_norm_rect = [nx, ny, nw, nh]
            else:
                self.learned_btn_norm_rect = _blend_vec(self.learned_btn_norm_rect, [nx, ny, nw, nh], alpha=0.35)
        self.last_updated_ts = time.time()

    def learned_button_search_roi(self, frame: Frame, pad_px: int = 28) -> Rect | None:
        """Return a tight localized ROI around the learned 'Nấu Ăn' button for <0.4ms template matching."""
        if self.learned_btn_norm_rect is None or frame.width <= 0 or frame.height <= 0:
            return None
        nx, ny, nw, nh = self.learned_btn_norm_rect
        x0 = max(0, int(round(nx * frame.width)) - pad_px)
        y0 = max(0, int(round(ny * frame.height)) - pad_px)
        x1 = min(frame.width, int(round((nx + nw) * frame.width)) + pad_px)
        y1 = min(frame.height, int(round((ny + nh) * frame.height)) + pad_px)
        if (x1 - x0) < 20 or (y1 - y0) < 16:
            return None
        return Rect(x=x0, y=y0, width=x1 - x0, height=y1 - y0)

    def fast_check_learned_cook_button(self, frame: Frame) -> MatchResult | None:
        """Ultra-fast (<0.15ms) check at the AI-learned 'Nấu Ăn' button patch!

        Verifies active golden-amber fill + text stroke contrast so grayed-out (empty ingredients)
        buttons are strictly rejected.
        """
        if not HAS_CV2 or frame.image is None or self.learned_btn_norm_rect is None:
            return None
        fh, fw = frame.image.shape[:2]
        if fh < 60 or fw < 100:
            return None
        nx, ny, nw, nh = self.learned_btn_norm_rect
        x0 = max(0, int(round(nx * fw)))
        y0 = max(0, int(round(ny * fh)))
        w = max(12, int(round(nw * fw)))
        h = max(10, int(round(nh * fh)))
        x1 = min(fw, x0 + w)
        y1 = min(fh, y0 + h)
        if (x1 - x0) < 12 or (y1 - y0) < 10:
            return None

        patch = frame.image[y0:y1, x0:x1]
        hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
        b = patch[:, :, 0].astype(np.int16)
        g = patch[:, :, 1].astype(np.int16)
        r = patch[:, :, 2].astype(np.int16)
        gold = (
            (hsv[:, :, 0] >= 12)
            & (hsv[:, :, 0] <= 35)
            & (hsv[:, :, 1] >= 85)
            & (hsv[:, :, 2] >= 155)
            & ((r - b) >= 55)
            & ((g - b) >= 28)
        )
        gold_ratio = float(np.mean(gold))
        if gold_ratio < 0.44:
            return None
        gray_std = float(cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY).std())
        if (1.0 - gold_ratio) < 0.012 and gray_std < 8.5:
            return None

        rect = Rect(x=x0, y=y0, width=x1 - x0, height=y1 - y0)
        self.fast_hits += 1
        return MatchResult(
            found=True,
            confidence=round(min(0.99, 0.72 + gold_ratio * 0.28), 3),
            rect=rect,
            template_name="ai_learned_cook_btn",
            source="adaptive_ai_fast_btn",
        )

    def extract_signature(self, frame: Frame) -> list[float] | None:
        """Compute a compact 24-dim resolution-independent visual fingerprint in <0.25ms."""
        mock_sig = frame.mock_signals.get("ai_cook_signature")
        if isinstance(mock_sig, list) and len(mock_sig) >= 12:
            return [round(_clamp(float(v), 0.0, 1.0), 4) for v in mock_sig[:24]]

        if not HAS_CV2 or frame.image is None:
            return None
        img = frame.image
        if getattr(img, "ndim", 0) != 3 or img.shape[0] < 36 or img.shape[1] < 64:
            return None

        fh, fw = img.shape[:2]
        # 4x3 tiny HSV grid -> 12 value + 4 saturation quadrant means = 16 spatial features
        small = cv2.resize(img, (4, 3), interpolation=cv2.INTER_AREA)
        shsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
        vals = (shsv[:, :, 2].astype(np.float32) / 255.0).ravel().tolist()  # 12 dims
        sats = [
            float(np.mean(shsv[:2, :2, 1])) / 255.0,
            float(np.mean(shsv[:2, 2:, 1])) / 255.0,
            float(np.mean(shsv[1:, :2, 1])) / 255.0,
            float(np.mean(shsv[1:, 2:, 1])) / 255.0,
        ]  # 4 dims

        # 8 domain-specific cooking HUD features:
        # 1) Bottom-right cook button gold ratio
        if self.learned_btn_norm_rect is not None:
            nx, ny, nw, nh = self.learned_btn_norm_rect
            bx0, by0 = max(0, int(nx * fw)), max(0, int(ny * fh))
            bx1, by1 = min(fw, bx0 + max(8, int(nw * fw))), min(fh, by0 + max(8, int(nh * fh)))
        else:
            bx0, by0 = int(fw * 0.78), int(fh * 0.85)
            bx1, by1 = int(fw * 0.98), int(fh * 0.98)
        bp = img[by0:by1, bx0:bx1]
        if bp.size > 0:
            bhsv = cv2.cvtColor(bp, cv2.COLOR_BGR2HSV)
            btn_gold = float(
                np.mean(
                    (bhsv[:, :, 0] >= 12)
                    & (bhsv[:, :, 0] <= 35)
                    & (bhsv[:, :, 1] >= 80)
                    & (bhsv[:, :, 2] >= 150)
                )
            )
            btn_val = float(np.mean(bhsv[:, :, 2])) / 255.0
        else:
            btn_gold, btn_val = 0.0, 0.0

        # 2) Top-right Esc ROI bright/dark contrast
        ep = img[0 : max(8, int(fh * 0.14)), int(fw * 0.76) : fw]
        if ep.size > 0:
            ehsv = cv2.cvtColor(ep, cv2.COLOR_BGR2HSV)
            esc_dark = float(np.mean(ehsv[:, :, 2] <= 120))
            esc_bright = float(np.mean((ehsv[:, :, 2] >= 175) & (ehsv[:, :, 1] <= 90)))
        else:
            esc_dark, esc_bright = 0.0, 0.0

        # 3) Top-center Reward title gold & dimming
        tp = img[int(fh * 0.17) : int(fh * 0.30), int(fw * 0.38) : int(fw * 0.62)]
        if tp.size > 0:
            thsv = cv2.cvtColor(tp, cv2.COLOR_BGR2HSV)
            rw_gold = float(
                np.mean(
                    (thsv[:, :, 0] >= 14)
                    & (thsv[:, :, 0] <= 38)
                    & (thsv[:, :, 1] >= 60)
                    & (thsv[:, :, 2] >= 150)
                )
            )
            rw_dark = float(np.mean(thsv[:, :, 2] <= 145))
        else:
            rw_gold, rw_dark = 0.0, 0.0

        # 4) Bottom-center continue strip dark & contrast
        cp = img[int(fh * 0.85) : int(fh * 0.97), int(fw * 0.38) : int(fw * 0.62)]
        if cp.size > 0:
            chsv = cv2.cvtColor(cp, cv2.COLOR_BGR2HSV)
            cont_dark = float(np.mean(chsv[:, :, 2] <= 145))
            cont_bright = float(np.mean((chsv[:, :, 2] >= 165) & (chsv[:, :, 1] <= 90)))
        else:
            cont_dark, cont_bright = 0.0, 0.0

        vec = vals + sats + [btn_gold, btn_val, esc_dark, esc_bright, rw_gold, rw_dark, cont_dark, cont_bright]
        return [round(_clamp(float(v), 0.0, 1.0), 4) for v in vec]

    def observe_state(self, state_label: str, frame: Frame) -> bool:
        """Online-learn the visual prototype for `kitchen_ready`, `cutscene`, `reward`, `products_screen`, or `showcase`."""
        sig = self.extract_signature(frame)
        if sig is None:
            return False

        if state_label in ("kitchen_ready", "cutscene", "reward", "products_screen"):
            prev = self.prototypes.get(state_label)
            self.prototypes[state_label] = _blend_vec(prev or [], sig, alpha=0.22)
            self.last_updated_ts = time.time()
            return True

        if state_label == "showcase":
            best_idx = -1
            best_sim = 0.0
            for idx, centroid in enumerate(self.showcase_clusters):
                sim = _vec_l1_similarity(sig, centroid)
                if sim > best_sim:
                    best_sim = sim
                    best_idx = idx
            if best_idx >= 0 and best_sim >= 0.82:
                self.showcase_clusters[best_idx] = _blend_vec(self.showcase_clusters[best_idx], sig, alpha=0.24)
            elif len(self.showcase_clusters) < self.MAX_SHOWCASE_CLUSTERS:
                self.showcase_clusters.append(sig)
            else:
                # Replace oldest cluster slot (round-robin via moving updated to end)
                self.showcase_clusters.pop(0)
                self.showcase_clusters.append(sig)
            self.last_updated_ts = time.time()
            return True

        return False

    def classify_frame(self, frame: Frame, min_confidence: float = 0.78) -> tuple[str, float]:
        """Classify a cooking frame in <0.30ms using learned visual prototypes."""
        sig = self.extract_signature(frame)
        if sig is None:
            return "unknown", 0.0

        best_label = "unknown"
        best_sim = 0.0

        for label, proto in self.prototypes.items():
            sim = _vec_l1_similarity(sig, proto)
            if sim > best_sim:
                best_sim = sim
                best_label = label

        for centroid in self.showcase_clusters:
            sim = _vec_l1_similarity(sig, centroid)
            if sim > best_sim:
                best_sim = sim
                best_label = "showcase"

        if best_sim < min_confidence:
            return "unknown", round(best_sim, 3)
        return best_label, round(best_sim, 3)

    def has_left_kitchen(self, frame: Frame) -> tuple[bool, float]:
        """Return True when the frame has visually departed from the learned `kitchen_ready` prototype."""
        proto = self.prototypes.get("kitchen_ready")
        if proto is None:
            return False, 0.0
        sig = self.extract_signature(frame)
        if sig is None:
            return False, 0.0
        sim = _vec_l1_similarity(sig, proto)
        # Button gold feature is index 16; also check overall visual divergence
        btn_gold_now = sig[16] if len(sig) > 16 else 0.0
        btn_gold_ref = proto[16] if len(proto) > 16 else 0.0
        btn_vanished = btn_gold_ref >= 0.30 and btn_gold_now < 0.14
        departed = sim < 0.78 or (btn_vanished and sim < 0.88)
        return departed, round(1.0 - sim, 3)

    def record_cycle_timing(
        self,
        *,
        total_cycle_sec: float,
        esc_delay_sec: float | None = None,
        reward_fade_sec: float | None = None,
        esc_retries: int = 0,
        showcase_pulses: int = 0,
    ) -> None:
        """Update learned cooking timings via bounded EMA so each cycle gets smoother & faster."""
        if total_cycle_sec <= 0.15 or total_cycle_sec > 30.0:
            return
        self.dishes_learned += 1
        if self.baseline_cycle_sec <= 0.0:
            self.baseline_cycle_sec = max(total_cycle_sec, 2.2)
            self.avg_cycle_sec = total_cycle_sec
            self.best_cycle_sec = total_cycle_sec
        else:
            self.avg_cycle_sec = _ema(self.avg_cycle_sec, total_cycle_sec, alpha=0.28)
            if total_cycle_sec < self.best_cycle_sec:
                self.best_cycle_sec = total_cycle_sec

        if esc_delay_sec is not None and 0.05 <= esc_delay_sec <= 2.5:
            # Aim slightly ahead (92%) if Esc succeeded cleanly on try 1, or back off slightly if retries needed
            target_esc = esc_delay_sec * (0.94 if esc_retries <= 1 else 1.08)
            self.learned_esc_delay_sec = _clamp(
                _ema(self.learned_esc_delay_sec, target_esc, alpha=0.30),
                0.14,
                0.90,
            )

        if reward_fade_sec is not None and 0.04 <= reward_fade_sec <= 1.5:
            self.learned_reward_fade_sec = _clamp(
                _ema(self.learned_reward_fade_sec, reward_fade_sec, alpha=0.30),
                0.08,
                0.45,
            )

        # Tune Stage 2 pulse cadence: fast (0.06s) when showcase finishes cleanly, slightly gentler if many pulses
        if showcase_pulses > 0:
            target_pulse = 0.060 if showcase_pulses <= 8 else 0.075
            self.learned_stage2_pulse_sec = _clamp(
                _ema(self.learned_stage2_pulse_sec, target_pulse, alpha=0.25),
                0.055,
                0.110,
            )
        self.last_updated_ts = time.time()

    def classify_stuck_screen_with_gemini(
        self,
        frame: Frame,
        api_key: str,
        model: str = "gemini-2.5-flash",
    ) -> tuple[str, str]:
        """Optional Gemini Vision screen classifier for unknown stuck cooking screens.

        NEVER runs in the hot loop — only called if an unrecognized screen stalls >4s and the
        user configured a Gemini API key. Immediately teaches the local <0.3ms prototype memory!
        """
        key = str(api_key or "").strip()
        if not key or not HAS_CV2 or frame.image is None:
            return "unknown", ""
        try:
            small = cv2.resize(frame.image, (640, 360), interpolation=cv2.INTER_AREA)
            ok, buf = cv2.imencode(".jpg", small, [int(cv2.IMWRITE_JPEG_QUALITY), 72])
            if not ok:
                return "unknown", ""
            b64 = base64.b64encode(buf.tobytes()).decode("ascii")
            prompt = (
                "You are analyzing a screenshot of the cooking minigame in Petit Planet. "
                "Classify the screen into EXACTLY ONE label and return JSON only: "
                '{"state": "kitchen_ready|cutscene|showcase|reward|out_of_ingredients|unknown", "action": "cook|esc|click|stop|wait"}. '
                "cutscene = cooking pot animation or Esc skip badge; "
                "showcase = dish reveal / perfect / mastery / miracle feast screen; "
                "reward = item obtained / tap anywhere to continue; "
                "kitchen_ready = recipe list with yellow Cook button."
            )
            payload = {
                "contents": [
                    {
                        "parts": [
                            {"text": prompt},
                            {"inline_data": {"mime_type": "image/jpeg", "data": b64}},
                        ]
                    }
                ],
                "generationConfig": {"temperature": 0.1, "maxOutputTokens": 96},
            }
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}"
            req = urlrequest.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urlrequest.urlopen(req, timeout=6.0) as resp:
                raw = json.loads(resp.read().decode("utf-8"))
            txt = (
                raw.get("candidates", [{}])[0]
                .get("content", {})
                .get("parts", [{}])[0]
                .get("text", "")
            )
            start = txt.find("{")
            end = txt.rfind("}")
            if start >= 0 and end > start:
                parsed = json.loads(txt[start : end + 1])
                st = str(parsed.get("state", "unknown")).strip().lower()
                act = str(parsed.get("action", "")).strip().lower()
                if st in ("kitchen_ready", "cutscene", "showcase", "reward"):
                    self.observe_state(st, frame)
                    self.gemini_teach_count += 1
                    return st, act
                if st == "out_of_ingredients":
                    self.gemini_teach_count += 1
                    return st, "stop"
        except Exception:
            pass
        return "unknown", ""


class AutoEatAdaptiveAI:
    """Self-learning in-game eating engine that observes BOTH auto-eat and manual eating."""

    def __init__(self, state_dict: dict[str, Any] | None = None) -> None:
        self.load_dict(state_dict or {})
        # Transient runtime observation buffers (not persisted)
        self._pending_eat: dict[str, Any] | None = None
        self._last_obs_ts: float = 0.0
        self._prev_stamina_ratio: float | None = None
        self._prev_hungry_flag: bool = False
        self._last_eat_event_ts: float = 0.0
        self._last_manual_key_down: bool = False

    def load_dict(self, data: dict[str, Any]) -> None:
        self.auto_eats_learned: int = int(data.get("auto_eats_learned", 0))
        self.manual_eats_learned: int = int(data.get("manual_eats_learned", 0))
        self.eat_success_count: int = int(data.get("eat_success_count", 0))
        self.eat_attempt_count: int = int(data.get("eat_attempt_count", 0))
        self.learned_eat_duration_sec: float = _clamp(float(data.get("learned_eat_duration_sec", 1.35)), 0.35, 4.5)
        self.learned_food_hold_ms: int = int(_clamp(float(data.get("learned_food_hold_ms", 80)), 50, 180))
        self.learned_cooldown_sec: float = _clamp(float(data.get("learned_cooldown_sec", 4.5)), 2.0, 12.0)
        self.learned_stamina_gain: float = _clamp(float(data.get("learned_stamina_gain", 0.35)), 0.05, 1.0)
        self.learned_proactive_threshold: float = _clamp(float(data.get("learned_proactive_threshold", 0.16)), 0.08, 0.45)
        self.avg_eat_interval_sec: float = float(data.get("avg_eat_interval_sec", 0.0))
        raw_intervals = data.get("task_eat_intervals", {})
        self.task_eat_intervals: dict[str, float] = (
            {str(k): round(float(v), 2) for k, v in raw_intervals.items() if float(v) > 0}
            if isinstance(raw_intervals, dict)
            else {}
        )
        self.equipped_slot_proto: list[float] | None = (
            [float(x) for x in data["equipped_slot_proto"]]
            if isinstance(data.get("equipped_slot_proto"), list) and len(data["equipped_slot_proto"]) >= 4
            else None
        )
        self.empty_slot_proto: list[float] | None = (
            [float(x) for x in data["empty_slot_proto"]]
            if isinstance(data.get("empty_slot_proto"), list) and len(data["empty_slot_proto"]) >= 4
            else None
        )
        self.stamina_baseline_full: float = _clamp(float(data.get("stamina_baseline_full", 0.85)), 0.30, 1.0)
        self.last_updated_ts: float = float(data.get("last_updated_ts", 0.0))

    def to_dict(self) -> dict[str, Any]:
        return {
            "auto_eats_learned": self.auto_eats_learned,
            "manual_eats_learned": self.manual_eats_learned,
            "eat_success_count": self.eat_success_count,
            "eat_attempt_count": self.eat_attempt_count,
            "learned_eat_duration_sec": round(self.learned_eat_duration_sec, 3),
            "learned_food_hold_ms": int(self.learned_food_hold_ms),
            "learned_cooldown_sec": round(self.learned_cooldown_sec, 2),
            "learned_stamina_gain": round(self.learned_stamina_gain, 3),
            "learned_proactive_threshold": round(self.learned_proactive_threshold, 3),
            "avg_eat_interval_sec": round(self.avg_eat_interval_sec, 1),
            "task_eat_intervals": self.task_eat_intervals,
            "equipped_slot_proto": (
                [round(float(x), 4) for x in self.equipped_slot_proto]
                if self.equipped_slot_proto is not None
                else None
            ),
            "empty_slot_proto": (
                [round(float(x), 4) for x in self.empty_slot_proto]
                if self.empty_slot_proto is not None
                else None
            ),
            "stamina_baseline_full": round(self.stamina_baseline_full, 3),
            "last_updated_ts": round(self.last_updated_ts, 3),
        }

    def reset(self) -> None:
        self.load_dict({})
        self._pending_eat = None
        self._prev_stamina_ratio = None
        self._prev_hungry_flag = False
        self._last_eat_event_ts = 0.0

    def success_rate_pct(self) -> float:
        if self.eat_attempt_count <= 0:
            return 100.0 if (self.manual_eats_learned > 0) else 0.0
        return round(_clamp((self.eat_success_count / float(self.eat_attempt_count)) * 100.0, 0.0, 100.0), 1)

    def get_summary(self) -> dict[str, Any]:
        total_learned = self.auto_eats_learned + self.manual_eats_learned
        return {
            "total_eats_learned": total_learned,
            "auto_eats_learned": self.auto_eats_learned,
            "manual_eats_learned": self.manual_eats_learned,
            "eat_success_rate_pct": self.success_rate_pct(),
            "learned_eat_duration_sec": round(self.learned_eat_duration_sec, 2),
            "learned_food_hold_ms": int(self.learned_food_hold_ms),
            "learned_cooldown_sec": round(self.learned_cooldown_sec, 1),
            "learned_proactive_pct": int(round(self.learned_proactive_threshold * 100)),
            "learned_stamina_gain_pct": int(round(self.learned_stamina_gain * 100)),
            "avg_eat_interval_sec": round(self.avg_eat_interval_sec, 1),
            "has_slot_profile": self.equipped_slot_proto is not None,
            "has_empty_profile": self.empty_slot_proto is not None,
            "task_eat_intervals": dict(self.task_eat_intervals),
        }

    @staticmethod
    def extract_eat_features(
        frame: Frame,
        *,
        food_slot_roi: Rect | None = None,
        stamina_roi: Rect | None = None,
    ) -> dict[str, Any]:
        """Extract compact <0.18ms eating HUD telemetry (stamina ratio + food slot visual vector)."""
        # Mock signal support for fast deterministic tests
        mock_stamina = frame.mock_signals.get("stamina_ratio")
        mock_slot = frame.mock_signals.get("food_slot_vec")
        if mock_stamina is not None or mock_slot is not None:
            return {
                "stamina_ratio": float(mock_stamina) if mock_stamina is not None else None,
                "slot_vec": [float(x) for x in mock_slot] if isinstance(mock_slot, list) else None,
                "has_valid_hud": True,
            }

        if not HAS_CV2 or frame.image is None:
            return {"stamina_ratio": None, "slot_vec": None, "has_valid_hud": False}

        img = frame.image
        fh, fw = img.shape[:2]
        if fh < 60 or fw < 100:
            return {"stamina_ratio": None, "slot_vec": None, "has_valid_hud": False}

        # 1. Stamina bar fill ratio estimation in `stamina_bar_area`
        stamina_ratio: float | None = None
        sr = stamina_roi or Rect(
            x=int(fw * 0.02), y=int(fh * 0.04), width=max(20, int(fw * 0.24)), height=max(10, int(fh * 0.08))
        )
        sx0, sy0 = max(0, sr.left), max(0, sr.top)
        sx1, sy1 = min(fw, sr.right), min(fh, sr.bottom)
        sp = img[sy0:sy1, sx0:sx1]
        if sp.size > 0 and sp.shape[1] >= 12:
            shsv = cv2.cvtColor(sp, cv2.COLOR_BGR2HSV)
            # Active stamina fill pixels (vibrant green / yellow-green / amber-orange)
            active = (
                (shsv[:, :, 0] >= 10)
                & (shsv[:, :, 0] <= 92)
                & (shsv[:, :, 1] >= 90)
                & (shsv[:, :, 2] >= 120)
            )
            col_fill = np.mean(active, axis=0)
            filled_cols = np.where(col_fill >= 0.18)[0]
            if filled_cols.size >= 2:
                stamina_ratio = round(float(filled_cols[-1] + 1) / float(sp.shape[1]), 3)
            else:
                # Only report 0.0 if a dark stamina track container is actually visible (not a cutscene!)
                dark_track = float(np.mean((shsv[:, :, 2] >= 18) & (shsv[:, :, 2] <= 110) & (shsv[:, :, 1] <= 80)))
                if dark_track >= 0.16:
                    stamina_ratio = 0.0

        # 2. Food slot `[Z]` 6-dim visual signature: [bright_color, bright_white, dark, mean_s, mean_v, mean_r_minus_b]
        slot_vec: list[float] | None = None
        fr = food_slot_roi or Rect(
            x=int(fw * 0.825), y=int(fh * 0.760), width=max(16, int(fw * 0.060)), height=max(16, int(fh * 0.085))
        )
        fx0, fy0 = max(0, fr.left), max(0, fr.top)
        fx1, fy1 = min(fw, fr.right), min(fh, fr.bottom)
        fp = img[fy0:fy1, fx0:fx1]
        if fp.size > 0 and fp.shape[0] >= 12 and fp.shape[1] >= 12:
            fhsv = cv2.cvtColor(fp, cv2.COLOR_BGR2HSV)
            s = fhsv[:, :, 1]
            v = fhsv[:, :, 2]
            bright_color = float(np.mean((v >= 125) & (s >= 75)))
            bright_white = float(np.mean((v >= 170) & (s <= 55)))
            dark = float(np.mean(v <= 115))
            mean_s = float(np.mean(s)) / 255.0
            mean_v = float(np.mean(v)) / 255.0
            rb_delta = _clamp((float(np.mean(fp[:, :, 2].astype(np.float32) - fp[:, :, 0].astype(np.float32))) + 128.0) / 255.0, 0.0, 1.0)
            slot_vec = [
                round(bright_color, 4),
                round(bright_white, 4),
                round(dark, 4),
                round(mean_s, 4),
                round(mean_v, 4),
                round(rb_delta, 4),
            ]

        return {
            "stamina_ratio": stamina_ratio,
            "slot_vec": slot_vec,
            "has_valid_hud": (stamina_ratio is not None) or (slot_vec is not None),
        }

    def is_slot_empty_learned(self, slot_vec: list[float] | None) -> tuple[bool, float]:
        """Classify whether `[Z]` food slot matches learned empty vs equipped profile."""
        if not slot_vec or self.empty_slot_proto is None:
            return False, 0.0
        sim_empty = _vec_l1_similarity(slot_vec, self.empty_slot_proto)
        sim_eq = _vec_l1_similarity(slot_vec, self.equipped_slot_proto) if self.equipped_slot_proto else 0.0
        if sim_empty >= 0.84 and sim_empty > (sim_eq + 0.08):
            return True, round(sim_empty, 3)
        return False, round(sim_empty, 3)

    def _record_eat_interval(self, task_name: str, now: float) -> None:
        if self._last_eat_event_ts > 0.0:
            delta = now - self._last_eat_event_ts
            if 8.0 <= delta <= 900.0:
                if self.avg_eat_interval_sec <= 0.0:
                    self.avg_eat_interval_sec = delta
                else:
                    self.avg_eat_interval_sec = _ema(self.avg_eat_interval_sec, delta, alpha=0.25)
                if task_name:
                    prev_t = self.task_eat_intervals.get(task_name, 0.0)
                    self.task_eat_intervals[task_name] = round(
                        delta if prev_t <= 0.0 else _ema(prev_t, delta, alpha=0.30),
                        1,
                    )
        self._last_eat_event_ts = now

    def begin_auto_eat(
        self,
        *,
        task_name: str,
        features: dict[str, Any],
        is_hungry: bool,
        now: float,
    ) -> None:
        """Start tracking an automated eat press so we can verify recovery & learn from it."""
        self.eat_attempt_count += 1
        self._pending_eat = {
            "started_at": now,
            "task_name": task_name,
            "before_stamina": features.get("stamina_ratio"),
            "before_slot": features.get("slot_vec"),
            "was_hungry": bool(is_hungry),
        }
        self.last_updated_ts = time.time()

    def observe_frame(
        self,
        *,
        task_name: str,
        features: dict[str, Any],
        is_hungry: bool,
        pixel_empty_slot: bool,
        manual_food_key_pressed: bool = False,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Observe live frames to verify pending auto-eats AND passively learn from manual eating!

        Returns a dict with optional `event` (`"auto_eat_verified"`, `"auto_eat_failed"`,
        `"manual_eat_learned"`) and human-readable Vietnamese `message` when something new is learned.
        """
        ts = time.monotonic() if now is None else now
        stamina = features.get("stamina_ratio")
        slot_vec = features.get("slot_vec")
        result: dict[str, Any] = {"event": "", "message": ""}

        # Learn baseline empty-slot visual profile whenever pixel detector confirms it
        if pixel_empty_slot and slot_vec is not None:
            self.empty_slot_proto = _blend_vec(self.empty_slot_proto or [], slot_vec, alpha=0.25)
            self.last_updated_ts = time.time()
        elif not pixel_empty_slot and slot_vec is not None and slot_vec[0] >= 0.08:
            # Slot has colorful dish pixels -> passively refine equipped-food visual profile
            self.equipped_slot_proto = _blend_vec(self.equipped_slot_proto or [], slot_vec, alpha=0.12)

        if stamina is not None and stamina > self.stamina_baseline_full:
            self.stamina_baseline_full = _ema(self.stamina_baseline_full, stamina, alpha=0.15)

        # 1. Verify pending auto-eat attempt
        if self._pending_eat is not None:
            dt = ts - float(self._pending_eat["started_at"])
            before_st = self._pending_eat.get("before_stamina")
            was_hungry = bool(self._pending_eat.get("was_hungry"))
            stamina_jumped = (
                stamina is not None
                and before_st is not None
                and (stamina - float(before_st)) >= 0.10
            )
            hunger_cleared = was_hungry and (not is_hungry)

            if dt >= 0.25 and (hunger_cleared or stamina_jumped):
                # Verified successful eat!
                self.eat_success_count += 1
                self.auto_eats_learned += 1
                self.learned_eat_duration_sec = _clamp(_ema(self.learned_eat_duration_sec, dt, alpha=0.30), 0.35, 4.0)
                self.learned_cooldown_sec = _clamp(max(2.2, self.learned_eat_duration_sec * 2.2 + 0.8), 2.5, 8.0)
                if stamina_jumped and stamina is not None and before_st is not None:
                    gain = float(stamina) - float(before_st)
                    self.learned_stamina_gain = _clamp(_ema(self.learned_stamina_gain, gain, alpha=0.30), 0.08, 1.0)
                before_slot = self._pending_eat.get("before_slot")
                if before_slot is not None and not pixel_empty_slot:
                    self.equipped_slot_proto = _blend_vec(self.equipped_slot_proto or [], before_slot, alpha=0.30)
                self._record_eat_interval(str(self._pending_eat.get("task_name", task_name)), ts)
                self._pending_eat = None
                self.last_updated_ts = time.time()
                result = {
                    "event": "auto_eat_verified",
                    "message": (
                        f"🧠 AI Tự học ăn: xác nhận hồi thể lực sau {dt:.2f}s "
                        f"(tỷ lệ chuẩn {self.success_rate_pct():.0f}%, cooldown tối ưu {self.learned_cooldown_sec:.1f}s)"
                    ),
                }
            elif dt >= 3.2:
                # Eat attempt did NOT clear hunger within 3.2s -> learn why!
                if pixel_empty_slot or (slot_vec is not None and slot_vec[0] <= 0.03):
                    if slot_vec is not None:
                        self.empty_slot_proto = _blend_vec(self.empty_slot_proto or [], slot_vec, alpha=0.35)
                    why = "ô đồ ăn [Z] đã trống"
                else:
                    # Key press may have been too short during an animation -> adapt hold duration upward
                    self.learned_food_hold_ms = min(160, self.learned_food_hold_ms + 15)
                    why = f"tăng thời gian nhấn phím ăn lên {self.learned_food_hold_ms}ms"
                self._pending_eat = None
                self.last_updated_ts = time.time()
                result = {
                    "event": "auto_eat_failed",
                    "message": f"🧠 AI Tự học ăn: lần ăn chưa hồi lực ({why}) -> đã tự hiệu chỉnh!",
                }

        # 2. Passively learn from the PLAYER'S OWN MANUAL EATING in-game!
        else:
            key_edge = manual_food_key_pressed and not self._last_manual_key_down
            stamina_recovery = (
                stamina is not None
                and self._prev_stamina_ratio is not None
                and (stamina - self._prev_stamina_ratio) >= 0.14
            )
            manual_hunger_cleared = self._prev_hungry_flag and (not is_hungry) and (ts - self._last_eat_event_ts) >= 2.5

            if key_edge or stamina_recovery or manual_hunger_cleared:
                # Avoid double-counting within 2.5s of the same manual eat
                if (ts - self._last_eat_event_ts) >= 2.5:
                    self.manual_eats_learned += 1
                    if self._prev_stamina_ratio is not None and 0.02 <= self._prev_stamina_ratio <= 0.45:
                        self.learned_proactive_threshold = _clamp(
                            _ema(self.learned_proactive_threshold, self._prev_stamina_ratio, alpha=0.30),
                            0.10,
                            0.38,
                        )
                    if stamina_recovery and stamina is not None and self._prev_stamina_ratio is not None:
                        gain = float(stamina) - float(self._prev_stamina_ratio)
                        self.learned_stamina_gain = _clamp(_ema(self.learned_stamina_gain, gain, alpha=0.30), 0.08, 1.0)
                    if slot_vec is not None and not pixel_empty_slot and slot_vec[0] >= 0.04:
                        self.equipped_slot_proto = _blend_vec(self.equipped_slot_proto or [], slot_vec, alpha=0.30)
                    self._record_eat_interval(task_name, ts)
                    self.last_updated_ts = time.time()
                    result = {
                        "event": "manual_eat_learned",
                        "message": (
                            f"🧠 AI đã tự học 1 lần ăn trong game (tổng {self.manual_eats_learned + self.auto_eats_learned} lần · "
                            f"ngưỡng ăn chủ động {int(round(self.learned_proactive_threshold * 100))}% thể lực)"
                        ),
                    }

        self._last_manual_key_down = manual_food_key_pressed
        if stamina is not None:
            self._prev_stamina_ratio = stamina
        self._prev_hungry_flag = is_hungry
        self._last_obs_ts = ts
        return result

    def should_proactive_eat(self, features: dict[str, Any], enabled: bool = True) -> tuple[bool, str]:
        """Recommend eating BEFORE stamina hits 0 based on AI-learned manual/auto eating habits."""
        if not enabled:
            return False, ""
        stamina = features.get("stamina_ratio")
        if stamina is None:
            return False, ""
        # Only proactively trigger after AI has observed at least 1 real eating event OR stamina is critically low (<=12%)
        thresh = self.learned_proactive_threshold if (self.manual_eats_learned + self.auto_eats_learned) >= 1 else 0.12
        if 0.0 < float(stamina) <= thresh:
            return True, f"AI tự học: thể lực còn {int(round(float(stamina) * 100))}% ≤ ngưỡng {int(round(thresh * 100))}%"
        return False, ""


class AdaptiveAIStore:
    """Thread-safe persistent container holding `CookingAdaptiveAI` and `AutoEatAdaptiveAI`."""

    def __init__(self, storage_path: Path | str | None = None) -> None:
        self.storage_path: Path | None = Path(storage_path) if storage_path is not None else None
        self._lock = threading.RLock()
        self.cooking = CookingAdaptiveAI()
        self.auto_eat = AutoEatAdaptiveAI()
        self._last_save_ts: float = 0.0
        self.load()

    def load(self) -> None:
        if self.storage_path is None or not self.storage_path.is_file():
            return
        with self._lock:
            try:
                raw = json.loads(self.storage_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    self.cooking.load_dict(raw.get("cooking", {}))
                    self.auto_eat.load_dict(raw.get("auto_eat", {}))
            except Exception:
                # Never crash startup on corrupt/partial profile file
                pass

    def save(self, force: bool = False) -> bool:
        if self.storage_path is None:
            return False
        now = time.monotonic()
        with self._lock:
            if not force and (now - self._last_save_ts) < 1.5:
                return False
            try:
                self.storage_path.parent.mkdir(parents=True, exist_ok=True)
                payload = {
                    "version": 1,
                    "updated_at": round(time.time(), 2),
                    "cooking": self.cooking.to_dict(),
                    "auto_eat": self.auto_eat.to_dict(),
                }
                tmp = self.storage_path.with_suffix(".tmp")
                tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
                tmp.replace(self.storage_path)
                self._last_save_ts = now
                return True
            except Exception:
                return False

    def reset(self, scope: str = "all") -> dict[str, Any]:
        with self._lock:
            sc = str(scope or "all").strip().lower()
            if sc in ("all", "cooking"):
                self.cooking.reset()
            if sc in ("all", "auto_eat", "eat"):
                self.auto_eat.reset()
            self.save(force=True)
            return self.get_summary()

    def get_summary(self) -> dict[str, Any]:
        with self._lock:
            return {
                "cooking": self.cooking.get_summary(),
                "auto_eat": self.auto_eat.get_summary(),
            }
