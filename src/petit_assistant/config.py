"""Configuration loader, persistence, and normalized ROI utilities."""

from __future__ import annotations

import copy
import json
from pathlib import Path
import sys
from typing import Any

from .core.models import Rect

IS_FROZEN = bool(getattr(sys, "frozen", False))
BUNDLE_ROOT = (
    Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    if IS_FROZEN
    else Path(__file__).resolve().parents[2]
)
PROJECT_ROOT = (
    Path(sys.executable).resolve().parent
    if IS_FROZEN
    else Path(__file__).resolve().parents[2]
)
DEFAULT_CONFIG_PATH = BUNDLE_ROOT / "config" / "default_config.json"
SEED_DATA_PATH = BUNDLE_ROOT / "config" / "seed_companion_data.json"
USER_CONFIG_PATH = PROJECT_ROOT / "config" / "user_config.json"


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Recursively merge override dictionary into a copy of base."""
    result = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


class ConfigManager:
    """Manages merged default + user configuration."""

    def __init__(
        self,
        default_path: Path | None = None,
        user_path: Path | None = None,
    ) -> None:
        self.default_path = Path(default_path or DEFAULT_CONFIG_PATH)
        self.user_path = Path(user_path or USER_CONFIG_PATH)
        self.data: dict[str, Any] = {}
        self.reload()

    def reload(self) -> dict[str, Any]:
        with self.default_path.open("r", encoding="utf-8") as fh:
            default_data = json.load(fh)
        if self.user_path.exists():
            with self.user_path.open("r", encoding="utf-8") as fh:
                user_data = json.load(fh)
            self.data = deep_merge(default_data, user_data)
        else:
            self.data = default_data
        return self.data

    def save_user_overrides(self, updates: dict[str, Any]) -> dict[str, Any]:
        self.data = deep_merge(self.data, updates)
        self.user_path.parent.mkdir(parents=True, exist_ok=True)
        with self.user_path.open("w", encoding="utf-8") as fh:
            json.dump(self.data, fh, indent=2, ensure_ascii=False)
        return self.data

    def resolve_path(self, key: str) -> Path:
        raw = self.data["app"][key]
        path = Path(raw)
        if not path.is_absolute():
            path = PROJECT_ROOT / path
        return path

    def get_roi(self, name: str, frame_width: int, frame_height: int) -> Rect:
        """Convert normalized ROI [x, y, w, h] into pixel Rect clamped to frame."""
        norm = self.data.get("rois", {}).get(name, [0.0, 0.0, 1.0, 1.0])
        nx, ny, nw, nh = (float(norm[0]), float(norm[1]), float(norm[2]), float(norm[3]))
        x = max(0, min(frame_width - 1, int(round(nx * frame_width))))
        y = max(0, min(frame_height - 1, int(round(ny * frame_height))))
        w = max(1, min(frame_width - x, int(round(nw * frame_width))))
        h = max(1, min(frame_height - y, int(round(nh * frame_height))))
        return Rect(x=x, y=y, width=w, height=h)
