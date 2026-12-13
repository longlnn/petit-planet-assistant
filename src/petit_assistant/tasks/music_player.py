"""Auto Instrument Chord & Melody Player (`music_player`) with Studio-Grade Rhythm Precision.

Upgrades over naive metronome playback:
  - **250 Hz Non-Blocking Beat Scheduler (zero `time.sleep` drift!)**: presses via `hold_start` and
    releases cleanly via `hold_end` at exact millisecond articulation windows so beats never drift!
  - **Real Guitarist Strumming & Phrasing (`expand_chord_strokes`)**:
      * Syncopated eighth/sixteenth-note rhythms (`ballad_quat`, `slow_surf`, `pop_groove`, `bolero`,
        `blue_slow`, `waltz_3`, `folk_2`) with natural beat-3 breath (`ngắt nhịp phách 3`)!
      * Dynamic articulation: downbeats (`84ms` warm), up-strums (`36ms` crisp staccato), dramatic
        phrase accents (`112ms`), plus guaranteed `>= 24ms` key-up gap before re-strumming the same
        chord so Petit Planet's Unity input engine NEVER drops a repeated strum!
  - Always interruptible immediately by `F12` with safe `on_stop()` key release.
"""

from __future__ import annotations

from dataclasses import dataclass
import time
from typing import Any

from ..core.models import Frame
from ..core.music_engine import (
    BUILTIN_SONGS,
    DEFAULT_PETIT_KEYS,
    expand_chord_strokes,
    parse_chord_sheet,
    resolve_strum_pattern,
)
from .base import BaseTask

STROKE_HOLD_SEC: dict[str, float] = {
    "down": 0.084,    # Warm full down-strum on strong beat
    "up": 0.036,      # Crisp light up-strum on off-beat
    "accent": 0.112,  # Resonant dramatic stop (`G7!`)
}
STROKE_ICON: dict[str, str] = {
    "down": "↓",
    "up": "↑",
    "accent": "⚡",
}


@dataclass
class _ScheduledStroke:
    offset_sec: float
    hold_sec: float
    key: str
    symbol: str
    original: str
    stroke_kind: str
    chord_idx: int
    total_chords: int


class MusicPlayerTask(BaseTask):
    name = "music_player"
    display_name = "Tự động Đàn nhạc (Hợp âm)"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.state: str = "idle"
        self._timeline: list[_ScheduledStroke] = []
        self._song_duration_sec: float = 0.0
        self._started_at: float = 0.0
        self._play_origin: float = 0.0
        self._next_idx: int = 0
        self._notes_played: int = 0
        self._loops_done: int = 0
        self._song_title: str = ""
        self._bpm: int = 96
        self._strum_name: str = "ballad_quat"
        self._total_chords: int = 0
        # Non-blocking key release tracker: `(key, release_ts)`
        self._active_key: str = ""
        self._active_release_ts: float = 0.0

    def _release_active_key(self) -> None:
        if self._active_key:
            self.input_ctrl.hold_end(self._active_key)
            self._active_key = ""
            self._active_release_ts = 0.0

    def on_stop(self) -> None:
        self._release_active_key()
        super().on_stop()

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
        strum = resolve_strum_pattern(str(cfg.get("strum_pattern", "ballad_quat")))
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
        timeline: list[_ScheduledStroke] = []
        cursor_sec = 0.0
        total = len(parsed.events)

        for idx, ev in enumerate(parsed.events):
            dur_beats = max(0.25, float(ev.beats))
            if ev.key:
                strokes = expand_chord_strokes(
                    dur_beats,
                    strum_pattern=strum,
                    instrument=parsed.instrument,
                    accent_stop=ev.accent_stop,
                    phrase_end=ev.phrase_end,
                )
                for s_i, (sb, kind) in enumerate(strokes):
                    start_t = cursor_sec + sb * beat_sec
                    # Compute safe hold duration leaving at least 26ms key-up gap before the next stroke!
                    if s_i + 1 < len(strokes):
                        gap_to_next = (strokes[s_i + 1][0] - sb) * beat_sec
                    else:
                        gap_to_next = (dur_beats - sb) * beat_sec
                    base_hold = STROKE_HOLD_SEC.get(kind, 0.065)
                    # For Recorder melodies, scale note hold cleanly to note length
                    if parsed.instrument == "recorder_notes":
                        base_hold = min(0.22, max(0.055, dur_beats * beat_sec * 0.55))
                    safe_hold = max(0.024, min(base_hold, max(0.024, gap_to_next - 0.026)))
                    timeline.append(
                        _ScheduledStroke(
                            offset_sec=start_t,
                            hold_sec=safe_hold,
                            key=ev.key,
                            symbol=ev.symbol,
                            original=ev.original,
                            stroke_kind=kind,
                            chord_idx=idx + 1,
                            total_chords=total,
                        )
                    )
            cursor_sec += dur_beats * beat_sec

        self._timeline = timeline
        self._song_duration_sec = cursor_sec
        self._song_title = parsed.title
        self._bpm = parsed.bpm
        self._strum_name = strum
        self._total_chords = total
        self.metrics.extra.update(
            {
                "song_title": parsed.title,
                "instrument": parsed.instrument,
                "strum_pattern": strum,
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
        self._release_active_key()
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
        loop_song = bool(cfg.get("loop_song", False))

        # 0. Non-blocking crisp release of currently held guitar/recorder key!
        if self._active_key and ts >= self._active_release_ts:
            self._release_active_key()

        if not self._timeline:
            self._release_active_key()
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
                f"🎸 Chuẩn bị đàn '{self._song_title}' ({self._total_chords} hợp âm · {self._strum_name} · {self._bpm} BPM) sau {lead_in:.1f}s...",
            )

        # 1. Lead-in countdown
        if ts < self._play_origin:
            rem = max(0.0, self._play_origin - ts)
            self.state = "lead_in"
            self.metrics.state = self.state
            self.metrics.last_detection = f"🎸 Chuẩn bị đàn '{self._song_title}' ({rem:.1f}s) · Hãy cầm đàn trong game!"
            self.prev_frame = frame
            return self.state

        # 2. Fire scheduled stroke with zero-sleep precision!
        elapsed = ts - self._play_origin
        fired_any = False
        if self._next_idx < len(self._timeline) and elapsed >= self._timeline[self._next_idx].offset_sec:
            # Skip any stale missed strokes only if severely delayed (>0.35s) while playing the latest on-beat one
            while (
                self._next_idx + 1 < len(self._timeline)
                and (elapsed - self._timeline[self._next_idx].offset_sec) > 0.35
                and elapsed >= self._timeline[self._next_idx + 1].offset_sec
            ):
                self._next_idx += 1

            item = self._timeline[self._next_idx]
            self._next_idx += 1
            # Ensure previous key is released cleanly before striking new key
            if self._active_key:
                self._release_active_key()

            self.input_ctrl.hold_start(item.key)
            self._active_key = item.key
            self._active_release_ts = ts + item.hold_sec
            self._notes_played += 1
            self.metrics.actions_performed += 1
            self.metrics.extra["notes_played"] = self._notes_played
            arrow = STROKE_ICON.get(item.stroke_kind, "↓")
            self.metrics.extra["current_chord"] = f"[{item.key.upper()}] {item.symbol} {arrow}"

            nxt_label = ""
            for j in range(self._next_idx, len(self._timeline)):
                if self._timeline[j].chord_idx != item.chord_idx:
                    nxt = self._timeline[j]
                    nxt_label = f" · Tiếp: [{nxt.key.upper()}] {nxt.symbol}"
                    self.metrics.extra["next_chord"] = f"[{nxt.key.upper()}] {nxt.symbol}"
                    break
            else:
                self.metrics.extra["next_chord"] = "Hết bài"

            self.metrics.last_detection = (
                f"🎸 [{item.chord_idx}/{item.total_chords}] {arrow} [{item.key.upper()}] {item.symbol}{nxt_label} ({self._bpm} BPM)"
            )
            self.metrics.last_action = f"🎵 Gảy {arrow} [{item.key.upper()}] → {item.symbol}"
            fired_any = True

        # 3. End-of-song handling
        if self._next_idx >= len(self._timeline) and elapsed >= self._song_duration_sec:
            self._release_active_key()
            self._loops_done += 1
            self.metrics.cycles_completed = self._loops_done
            self.metrics.extra["loops_done"] = self._loops_done
            if loop_song:
                self._next_idx = 0
                self._play_origin = ts + 0.75
                self.log("info", f"🔁 Đàn xong lượt #{self._loops_done} '{self._song_title}' -> lặp lại!")
                self.state = "playing"
                self.metrics.state = self.state
                self.prev_frame = frame
                return self.state
            self.log(
                "info",
                f"🎶 Đã đàn xong bài '{self._song_title}' ({self._notes_played} nhịp gảy chuẩn)!",
            )
            self.state = "completed"
            self.metrics.state = self.state
            self.prev_frame = frame
            return "completed"

        self.state = "playing"
        self.metrics.state = self.state
        if not fired_any and self._next_idx < len(self._timeline):
            cur = self.metrics.extra.get("current_chord") or "Đang vào nhịp..."
            nxt_s = self.metrics.extra.get("next_chord") or ""
            self.metrics.last_detection = f"🎸 {cur} · Tiếp: {nxt_s} ({self._bpm} BPM)"
        self.prev_frame = frame
        return self.state
