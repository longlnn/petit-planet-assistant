"""Auto Instrument Chord & Melody Player (`music_player`) for Petit Planet.

Automatically plays songs on Petit Planet's in-game instruments with 60 FPS precision timing:
  - Melody Mini Guitar (Chords Mode): A=C | S=Dm | D=Em | F=F | J=G | K=Am | L=G7
  - Melody Recorder (7-Note Diatonic): A=C | S=D  | D=E  | F=F | J=G | K=A  | L=B
  - Supports auto-transposition of any online chord sheet to C Major / A Minor, natural strumming
    patterns (`single`, `ballad_2`, `pop_4`, `waltz_3`), live HUD chord telemetry, and instant F12 stop.
"""

from __future__ import annotations

from dataclasses import dataclass
import time
from typing import Any

from ..core.models import Frame
from ..core.music_engine import BUILTIN_SONGS, DEFAULT_PETIT_KEYS, parse_chord_sheet
from .base import BaseTask


@dataclass
class _ScheduledPress:
    offset_sec: float
    key: str
    symbol: str
    original: str
    chord_idx: int
    total_chords: int
    is_repeat_strum: bool = False


class MusicPlayerTask(BaseTask):
    name = "music_player"
    display_name = "Tự động Đàn nhạc (Hợp âm)"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.state: str = "idle"
        self._timeline: list[_ScheduledPress] = []
        self._song_duration_sec: float = 0.0
        self._started_at: float = 0.0
        self._play_origin: float = 0.0
        self._next_idx: int = 0
        self._notes_played: int = 0
        self._loops_done: int = 0
        self._song_title: str = ""
        self._bpm: int = 96
        self._total_chords: int = 0

    def _build_timeline(self) -> None:
        cfg = self.cfg
        sheet = str(cfg.get("song_sheet", "")).strip()
        title = str(cfg.get("song_title", "")).strip()
        if not sheet:
            default_song = BUILTIN_SONGS[0]
            sheet = str(default_song["sheet"])
            title = title or str(default_song["title"])
        instrument = str(cfg.get("instrument", "guitar_chords")).strip().lower()
        bpm = max(40, min(220, int(cfg.get("bpm", 96))))
        beats_per_chord = max(0.25, min(16.0, float(cfg.get("beats_per_chord", 4.0))))
        auto_transpose = bool(cfg.get("auto_transpose", True))
        strum = str(cfg.get("strum_pattern", "ballad_2")).strip().lower()
        custom_keys = cfg.get("custom_keys")
        if not isinstance(custom_keys, list) or len(custom_keys) < 7:
            custom_keys = list(DEFAULT_PETIT_KEYS)

        parsed = parse_chord_sheet(
            sheet,
            title=title or "Bài hát tùy chỉnh",
            instrument=instrument,
            bpm=bpm,
            beats_per_chord=beats_per_chord,
            auto_transpose=auto_transpose,
            custom_keys=custom_keys,
        )

        beat_sec = 60.0 / float(parsed.bpm)
        timeline: list[_ScheduledPress] = []
        cursor_sec = 0.0
        total = len(parsed.events)

        for idx, ev in enumerate(parsed.events):
            dur_beats = max(0.25, float(ev.beats))
            if ev.key:
                # Expand strumming pattern for guitar chords; single press for recorder notes
                if instrument == "recorder_notes" or strum == "single" or dur_beats < 1.5:
                    sub_beats = [0.0]
                elif strum == "pop_4":
                    count = max(1, int(round(dur_beats)))
                    sub_beats = [float(b) for b in range(count)]
                elif strum == "waltz_3":
                    count = max(1, min(3, int(round(dur_beats))))
                    sub_beats = [float(b) for b in range(count)]
                else:  # ballad_2: warm down-strum on beat 1 & beat 3 (or midpoint)
                    mid = 2.0 if dur_beats >= 3.0 else (dur_beats / 2.0)
                    sub_beats = [0.0, mid] if mid < dur_beats else [0.0]

                for s_i, sb in enumerate(sub_beats):
                    timeline.append(
                        _ScheduledPress(
                            offset_sec=cursor_sec + sb * beat_sec,
                            key=ev.key,
                            symbol=ev.symbol,
                            original=ev.original,
                            chord_idx=idx + 1,
                            total_chords=total,
                            is_repeat_strum=(s_i > 0),
                        )
                    )
            cursor_sec += dur_beats * beat_sec

        self._timeline = timeline
        self._song_duration_sec = cursor_sec
        self._song_title = parsed.title
        self._bpm = parsed.bpm
        self._total_chords = total
        self.metrics.extra.update(
            {
                "song_title": parsed.title,
                "instrument": parsed.instrument,
                "bpm": parsed.bpm,
                "original_key": parsed.original_key,
                "transposed_semitones": parsed.transposed_semitones,
                "total_chords": total,
                "total_presses": len(timeline),
                "current_chord": "",
                "next_chord": timeline[0].symbol if timeline else "",
                "notes_played": 0,
                "loops_done": 0,
            }
        )

    def reset(self) -> None:
        super().reset()
        self.state = "lead_in"
        self._started_at = 0.0
        self._play_origin = 0.0
        self._next_idx = 0
        self._notes_played = 0
        self._loops_done = 0
        self.metrics.extra = {}
        self._build_timeline()
        self.metrics.state = self.state

    def step(self, frame: Frame, now: float | None = None) -> str:
        ts = time.monotonic() if now is None else now
        cfg = self.cfg
        lead_in = max(0.0, min(5.0, float(cfg.get("lead_in_sec", 1.5))))
        key_hold_ms = max(25, min(220, int(cfg.get("key_hold_ms", 65))))
        loop_song = bool(cfg.get("loop_song", False))

        if not self._timeline:
            self.metrics.last_detection = "⚠️ Chưa có hợp âm hợp lệ — hãy chọn bài hoặc tìm hợp âm trên mạng!"
            self.state = "completed"
            self.metrics.state = self.state
            self.prev_frame = frame
            return "completed"

        if self._started_at == 0.0:
            self._started_at = ts
            self._play_origin = ts + lead_in
            self.log(
                "info",
                f"🎸 Chuẩn bị đàn '{self._song_title}' ({self._total_chords} hợp âm · {self._bpm} BPM) sau {lead_in:.1f}s...",
            )

        # 1. Lead-in countdown so player focuses Petit Planet & holds instrument
        if ts < self._play_origin:
            rem = max(0.0, self._play_origin - ts)
            self.state = "lead_in"
            self.metrics.state = self.state
            self.metrics.last_detection = f"🎸 Chuẩn bị đàn '{self._song_title}' ({rem:.1f}s) · Hãy cầm đàn trong game!"
            self.prev_frame = frame
            return self.state

        # 2. Fire any scheduled note(s) whose timestamp has arrived (non-blocking 60 FPS precision!)
        elapsed = ts - self._play_origin
        fired_any = False
        while self._next_idx < len(self._timeline) and elapsed >= self._timeline[self._next_idx].offset_sec:
            item = self._timeline[self._next_idx]
            self._next_idx += 1
            if hasattr(self.input_ctrl, "fast_tap"):
                self.input_ctrl.fast_tap(item.key, hold_ms=key_hold_ms, count=1)
            else:
                try:
                    self.input_ctrl.press(item.key, hold_ms=key_hold_ms, fast=True)
                except TypeError:
                    self.input_ctrl.press(item.key, hold_ms=key_hold_ms)
            self._notes_played += 1
            self.metrics.actions_performed += 1
            self.metrics.extra["notes_played"] = self._notes_played
            self.metrics.extra["current_chord"] = f"[{item.key.upper()}] {item.symbol}"

            nxt_label = ""
            if self._next_idx < len(self._timeline):
                nxt = self._timeline[self._next_idx]
                nxt_label = f" · Tiếp: [{nxt.key.upper()}] {nxt.symbol}"
                self.metrics.extra["next_chord"] = f"[{nxt.key.upper()}] {nxt.symbol}"
            else:
                self.metrics.extra["next_chord"] = "Hết bài"

            self.metrics.last_detection = (
                f"🎸 [{item.chord_idx}/{item.total_chords}] Đang đàn [{item.key.upper()}] {item.symbol}{nxt_label} ({self._bpm} BPM)"
            )
            self.metrics.last_action = f"🎵 Bấm [{item.key.upper()}] → {item.symbol}"
            fired_any = True

        # 3. End-of-song handling (wait until final chord's duration finishes cleanly)
        if self._next_idx >= len(self._timeline) and elapsed >= self._song_duration_sec:
            self._loops_done += 1
            self.metrics.cycles_completed = self._loops_done
            self.metrics.extra["loops_done"] = self._loops_done
            if loop_song:
                self._next_idx = 0
                self._play_origin = ts + 0.6
                self.log("info", f"🔁 Đàn xong lượt #{self._loops_done} '{self._song_title}' -> lặp lại!")
                self.state = "playing"
                self.metrics.state = self.state
                self.prev_frame = frame
                return self.state
            self.log(
                "info",
                f"🎶 Đã đàn xong bài '{self._song_title}' ({self._notes_played} lần gảy phím)!",
            )
            self.state = "completed"
            self.metrics.state = self.state
            self.prev_frame = frame
            return "completed"

        self.state = "playing"
        self.metrics.state = self.state
        if not fired_any and self._next_idx < len(self._timeline):
            nxt = self._timeline[self._next_idx]
            cur = self.metrics.extra.get("current_chord") or "Bắt đầu..."
            self.metrics.last_detection = (
                f"🎸 {cur} · Tiếp: [{nxt.key.upper()}] {nxt.symbol} ({self._bpm} BPM)"
            )
        self.prev_frame = frame
        return self.state
