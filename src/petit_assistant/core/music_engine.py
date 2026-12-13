"""Petit Planet Instrument Chord & Melody Engine + Live Online Chord Search.

Authentic Petit Planet PC keyboard mappings (verified against real in-game instruments):
  1. Melody Mini Guitar (Chords Mode):
       A = C  | S = Dm | D = Em | F = F | J = G | K = Am | L = G7
  2. Melody Recorder (7-Note Diatonic Scale):
       A = C (Do/1) | S = D (Re/2) | D = E (Mi/3) | F = F (Fa/4) | J = G (Sol/5) | K = A (La/6) | L = B (Si/7)
  3. Custom 7-key layout (user-configurable).

Includes:
  - Universal chord-sheet parser (supports `[C] lyric [G]`, chord-over-lyrics lines, `C - G - Am - F`,
    beat durations `C:2`, rests `-`, and Jianpu `1 2 3 4 5 6 7` for Recorder).
  - Automatic key-detection & transposition into C Major / A Minor so ANY song found online maps
    cleanly to Petit Planet's 7 guitar chord keys (`C Dm Em F G Am G7`).
  - Live online chord search (stdlib `urllib` only: HopAmChuan, HopAmViet, optional Gemini AI
    chord arranger) + 14 built-in popular V-Pop / Ballad / Anime / Cozy songs.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import html as html_lib
import json
import re
import unicodedata
from typing import Any
from urllib.error import URLError
from urllib.parse import quote_plus, urljoin
from urllib.request import Request, urlopen

# Exact Petit Planet default 7 keys: A S D F J K L
DEFAULT_PETIT_KEYS: tuple[str, ...] = ("a", "s", "d", "f", "j", "k", "l")

GUITAR_CHORD_SLOTS: tuple[str, ...] = ("C", "Dm", "Em", "F", "G", "Am", "G7")
RECORDER_NOTE_SLOTS: tuple[str, ...] = ("C", "D", "E", "F", "G", "A", "B")

NOTE_TO_PC: dict[str, int] = {
    "C": 0, "B#": 0,
    "C#": 1, "DB": 1,
    "D": 2,
    "D#": 3, "EB": 3,
    "E": 4, "FB": 4,
    "F": 5, "E#": 5,
    "F#": 6, "GB": 6,
    "G": 7,
    "G#": 8, "AB": 8,
    "A": 9,
    "A#": 10, "BB": 10,
    "B": 11, "CB": 11,
}
PC_NAMES: tuple[str, ...] = ("C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B")

# Exact C-major / A-minor chord slots available on Petit Planet Melody Mini Guitar
PETIT_GUITAR_SPEC: dict[tuple[int, str], str] = {
    (0, "maj"): "C",
    (2, "min"): "Dm",
    (4, "min"): "Em",
    (5, "maj"): "F",
    (7, "maj"): "G",
    (9, "min"): "Am",
    (7, "dom7"): "G7",
}

# Fallback harmonic mapping for any non-diatonic / borrowed chord after transposing to C Major
FALLBACK_GUITAR_MAP: dict[tuple[int, str], str] = {
    (0, "min"): "Am",
    (0, "dom7"): "C",
    (1, "maj"): "Dm",
    (1, "min"): "Dm",
    (2, "maj"): "Dm",
    (2, "dom7"): "Dm",
    (3, "maj"): "Em",
    (3, "min"): "Em",
    (4, "maj"): "Em",
    (4, "dom7"): "Em",
    (5, "min"): "F",
    (5, "dom7"): "F",
    (6, "maj"): "G",
    (6, "min"): "Dm",
    (7, "min"): "G",
    (8, "maj"): "Am",
    (8, "min"): "Am",
    (9, "maj"): "Am",
    (9, "dom7"): "Am",
    (10, "maj"): "F",
    (10, "min"): "Dm",
    (11, "maj"): "G7",
    (11, "min"): "Em",
    (11, "dom7"): "G7",
    (11, "dim"): "G7",
}

# Recorder single-note mapping (C major scale -> A S D F J K L)
PC_TO_RECORDER_SLOT: dict[int, str] = {
    0: "C", 1: "C",
    2: "D", 3: "D",
    4: "E",
    5: "F", 6: "F",
    7: "G", 8: "G",
    9: "A", 10: "A",
    11: "B",
}

SOLFEGE_TO_NOTE: dict[str, str] = {
    "do": "C", "re": "D", "mi": "E", "fa": "F", "sol": "G", "so": "G", "la": "A", "si": "B", "ti": "B",
    "1": "C", "2": "D", "3": "E", "4": "F", "5": "G", "6": "A", "7": "B",
}

CHORD_TOKEN_RE = re.compile(
    r"^([A-G](?:#|b)?)(maj7|maj9|maj|min7|min|m7b5|m7|m9|m6|m|dim7|dim|aug|sus2|sus4|add9|add2|7|9|6|5)?(?:/[A-G](?:#|b)?)?(?::(\d+(?:\.\d+)?))?$"
)


@dataclass
class MusicEvent:
    symbol: str          # Mapped Petit Planet chord or note (e.g. "Am", "G7", "C", or "-" for rest)
    original: str        # Original symbol from sheet (e.g. "Bm7")
    key: str             # PC keyboard key to press (e.g. "k", "l", "a", or "" for rest)
    beats: float = 4.0   # Duration in beats


@dataclass
class ParsedSong:
    title: str
    artist: str
    instrument: str
    bpm: int
    original_key: str
    transposed_semitones: int
    events: list[MusicEvent] = field(default_factory=list)
    preview_tokens: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "artist": self.artist,
            "instrument": self.instrument,
            "bpm": self.bpm,
            "original_key": self.original_key,
            "transposed_semitones": self.transposed_semitones,
            "event_count": len(self.events),
            "events": [
                {"symbol": e.symbol, "original": e.original, "key": e.key, "beats": e.beats}
                for e in self.events
            ],
            "preview": " → ".join(self.preview_tokens[:28]) + (" ..." if len(self.preview_tokens) > 28 else ""),
        }


def _norm_search(text: str) -> str:
    low = str(text or "").strip().lower().replace("đ", "d")
    decomposed = unicodedata.normalize("NFD", low)
    cleaned = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    return re.sub(r"\s+", " ", cleaned)


def parse_chord_symbol(token: str) -> tuple[int, str, float | None] | None:
    """Parse a chord token like `Am7`, `F#m`, `G7:2`, `C/E` -> `(root_pc, quality, beats_override)`."""
    t = str(token or "").strip().strip("[]()|,;")
    if not t:
        return None
    m = CHORD_TOKEN_RE.match(t)
    if not m:
        return None
    root_s = m.group(1)
    qual_s = m.group(2) or ""
    beats_s = m.group(3)
    pc = NOTE_TO_PC.get(root_s[0].upper() + (root_s[1:].upper() if len(root_s) > 1 else ""))
    if pc is None:
        return None
    if qual_s in ("dim", "dim7", "m7b5"):
        q = "dim"
    elif qual_s.startswith("m") and not qual_s.startswith("maj"):
        q = "min"
    elif qual_s in ("7", "9"):
        q = "dom7"
    else:
        q = "maj"
    beats_val = float(beats_s) if beats_s else None
    return (pc, q, beats_val)


def find_best_c_major_shift(chords: list[tuple[int, str]]) -> int:
    """Find optimal semitone transposition (0..11) to align any song onto Petit Planet's C-Major 7 chords."""
    if not chords:
        return 0
    best_shift = 0
    best_score = -1e9
    for shift in range(12):
        score = 0.0
        for idx, (pc, q) in enumerate(chords):
            tpc = (pc + shift) % 12
            if (tpc, q) in PETIT_GUITAR_SPEC:
                score += 3.5
            elif (tpc, "maj" if q == "dom7" else q) in PETIT_GUITAR_SPEC:
                score += 2.2
            elif tpc in (0, 2, 4, 5, 7, 9):
                score += 0.8
            # Tonic preference on first & last chord (C or Am)
            if idx in (0, len(chords) - 1) and ((tpc == 0 and q == "maj") or (tpc == 9 and q == "min")):
                score += 1.6
        if shift == 0:
            score += 0.25  # Keep original C/Am when tied
        if score > best_score:
            best_score = score
            best_shift = shift
    # Express shift cleanly in [-5..+6]
    return best_shift - 12 if best_shift > 6 else best_shift


def map_chord_to_petit_guitar(pc: int, quality: str) -> str:
    """Map transposed `(pc, quality)` to one of Petit Planet's 7 Melody Mini Guitar chords."""
    key = (pc % 12, quality)
    if key in PETIT_GUITAR_SPEC:
        return PETIT_GUITAR_SPEC[key]
    if key in FALLBACK_GUITAR_MAP:
        return FALLBACK_GUITAR_MAP[key]
    return "C"


def build_keymap(instrument: str = "guitar_chords", custom_keys: list[str] | None = None) -> dict[str, str]:
    """Return `{symbol: keyboard_key}` for the selected Petit Planet instrument."""
    keys = (
        [str(k).strip().lower() for k in custom_keys[:7]]
        if isinstance(custom_keys, (list, tuple)) and len(custom_keys) >= 7
        else list(DEFAULT_PETIT_KEYS)
    )
    slots = RECORDER_NOTE_SLOTS if instrument == "recorder_notes" else GUITAR_CHORD_SLOTS
    return {slot: keys[i] for i, slot in enumerate(slots)}


def _extract_raw_tokens(text: str, instrument: str) -> list[str]:
    """Extract chord or note tokens from bracketed (`[C] ... [G]`), chord-over-lyrics, or plain sheets."""
    raw = str(text or "").strip()
    if not raw:
        return []

    # 1. Bracketed format (HopAmChuan / HopAmViet / ChordPro): `[C] lyric [G] lyric [Am]`
    bracketed = re.findall(r"\[([^\[\]\n]{1,14})\]", raw)
    if len(bracketed) >= 2:
        valid_b: list[str] = []
        for tok in bracketed:
            s = tok.strip()
            if s in ("-", "_", "."):
                valid_b.append("-")
            elif instrument == "recorder_notes":
                low = s.lower().split(":")[0]
                if low in SOLFEGE_TO_NOTE or parse_chord_symbol(s) is not None:
                    valid_b.append(s)
            elif parse_chord_symbol(s) is not None:
                valid_b.append(s)
        if len(valid_b) >= 2:
            return valid_b

    # 2. Line-by-line scan: keeps pure chord/note lines and ignores lyric lines cleanly
    tokens: list[str] = []
    for line in raw.splitlines():
        clean_line = line.replace("|", " ").replace("→", " ").replace("->", " ").replace(",", " ")
        parts = [p.strip() for p in clean_line.split() if p.strip()]
        if not parts:
            continue
        # Skip section headers like "Verse 1:", "Chorus:", "Intro:"
        if len(parts) <= 3 and parts[0].rstrip(":").lower() in ("intro", "verse", "chorus", "bridge", "outro", "dk", "đk", "capo"):
            continue

        line_hits: list[str] = []
        non_sep = 0
        for p in parts:
            if p in ("-", "–", "—", "_", "."):
                line_hits.append("-")
                continue
            non_sep += 1
            if instrument == "recorder_notes":
                base_p = p.split(":")[0].lower()
                if base_p in SOLFEGE_TO_NOTE:
                    line_hits.append(p)
                    continue
            if parse_chord_symbol(p) is not None:
                line_hits.append(p)

        # Accept line if at least 60% of its non-separator words are valid chords/notes
        valid_non_sep = sum(1 for h in line_hits if h != "-")
        if non_sep > 0 and valid_non_sep > 0 and (valid_non_sep / float(non_sep)) >= 0.6:
            tokens.extend(line_hits)

    return tokens


def parse_chord_sheet(
    text: str,
    *,
    title: str = "Bài hát tùy chỉnh",
    artist: str = "",
    instrument: str = "guitar_chords",
    bpm: int = 96,
    beats_per_chord: float = 4.0,
    auto_transpose: bool = True,
    custom_keys: list[str] | None = None,
) -> ParsedSong:
    """Parse any chord/note sheet into Petit Planet key-press events with optional auto-transposition."""
    inst = "recorder_notes" if str(instrument).strip().lower() == "recorder_notes" else "guitar_chords"
    kmap = build_keymap(inst, custom_keys=custom_keys)
    raw_tokens = _extract_raw_tokens(text, inst)
    default_beats = max(0.25, min(16.0, float(beats_per_chord)))

    if inst == "recorder_notes":
        events: list[MusicEvent] = []
        preview: list[str] = []
        for tok in raw_tokens:
            if tok == "-":
                events.append(MusicEvent(symbol="-", original="-", key="", beats=default_beats))
                preview.append("·")
                continue
            parts = tok.split(":")
            base = parts[0].strip()
            b_ovr = float(parts[1]) if len(parts) > 1 and parts[1].replace(".", "", 1).isdigit() else default_beats
            sol = SOLFEGE_TO_NOTE.get(base.lower())
            if sol:
                slot = sol
            else:
                parsed = parse_chord_symbol(base)
                if parsed is None:
                    continue
                slot = PC_TO_RECORDER_SLOT[parsed[0]]
            key = kmap.get(slot, "a")
            events.append(MusicEvent(symbol=slot, original=tok, key=key, beats=b_ovr))
            preview.append(f"[{key.upper()}]{slot}")
        return ParsedSong(
            title=title,
            artist=artist,
            instrument=inst,
            bpm=max(40, min(220, int(bpm))),
            original_key="C",
            transposed_semitones=0,
            events=events,
            preview_tokens=preview,
        )

    # Guitar chords mode
    parsed_items: list[tuple[str, int | None, str, float]] = []
    chord_pcs: list[tuple[int, str]] = []
    for tok in raw_tokens:
        if tok == "-":
            parsed_items.append(("-", None, "rest", default_beats))
            continue
        p = parse_chord_symbol(tok)
        if p is None:
            continue
        pc, q, b_ovr = p
        chord_pcs.append((pc, q))
        parsed_items.append((tok, pc, q, b_ovr if b_ovr is not None else default_beats))

    shift = find_best_c_major_shift(chord_pcs) if (auto_transpose and chord_pcs) else 0
    orig_key = "C"
    if chord_pcs:
        first_pc, first_q = chord_pcs[0]
        orig_key = PC_NAMES[first_pc] + ("m" if first_q == "min" else "")

    events = []
    preview = []
    for tok, pc, q, b_val in parsed_items:
        if pc is None:
            events.append(MusicEvent(symbol="-", original="-", key="", beats=b_val))
            preview.append("·")
            continue
        tpc = (pc + shift) % 12
        slot = map_chord_to_petit_guitar(tpc, q)
        key = kmap.get(slot, "a")
        events.append(MusicEvent(symbol=slot, original=tok, key=key, beats=b_val))
        preview.append(f"[{key.upper()}]{slot}")

    return ParsedSong(
        title=title,
        artist=artist,
        instrument=inst,
        bpm=max(40, min(220, int(bpm))),
        original_key=orig_key,
        transposed_semitones=shift,
        events=events,
        preview_tokens=preview,
    )


# ==================== BUILT-IN CURATED SONG LIBRARY (OFFLINE READY!) ====================
BUILTIN_SONGS: list[dict[str, Any]] = [
    {
        "id": "canon_in_c",
        "title": "Canon in D (Bản Đô trưởng)",
        "artist": "Johann Pachelbel",
        "instrument": "guitar_chords",
        "bpm": 88,
        "beats_per_chord": 4,
        "strum_pattern": "ballad_2",
        "source": "Thư viện có sẵn",
        "sheet": "C G Am Em F C F G\nC G Am Em F C Dm G7\nC G Am Em F C F G C",
    },
    {
        "id": "noi_nay_co_anh",
        "title": "Nơi Này Có Anh",
        "artist": "Sơn Tùng M-TP",
        "instrument": "guitar_chords",
        "bpm": 96,
        "beats_per_chord": 4,
        "strum_pattern": "ballad_2",
        "source": "Thư viện có sẵn",
        "sheet": "C G Am Em F C Dm G\nC G Am Em F G C G7\nF G Em Am Dm G C\nF G Em Am Dm G7 C",
    },
    {
        "id": "em_gai_mua",
        "title": "Em Gái Mưa",
        "artist": "Hương Tràm",
        "instrument": "guitar_chords",
        "bpm": 76,
        "beats_per_chord": 4,
        "strum_pattern": "ballad_2",
        "source": "Thư viện có sẵn",
        "sheet": "Am Dm G C F Dm Em Am\nAm Dm G C F Dm G7 C\nF G Em Am Dm G C\nF G Em Am Dm Em Am",
    },
    {
        "id": "thang_tu_la_loi_noi_doi",
        "title": "Tháng Tư Là Lời Nói Dối Của Em",
        "artist": "Hà Anh Tuấn",
        "instrument": "guitar_chords",
        "bpm": 78,
        "beats_per_chord": 4,
        "strum_pattern": "ballad_2",
        "source": "Thư viện có sẵn",
        "sheet": "C G Am Em F Em Dm G\nC G Am Em F G C\nF G Em Am Dm G C\nF G Em Am Dm G7 C",
    },
    {
        "id": "see_tinh",
        "title": "See Tình",
        "artist": "Hoàng Thùy Linh",
        "instrument": "guitar_chords",
        "bpm": 118,
        "beats_per_chord": 2,
        "strum_pattern": "pop_4",
        "source": "Thư viện có sẵn",
        "sheet": "F G Em Am Dm G C G7\nF G Em Am Dm G C\nF G Em Am Dm G C G7\nF G Em Am Dm G C",
    },
    {
        "id": "hong_nhan",
        "title": "Hồng Nhan / Bạc Phận",
        "artist": "Jack",
        "instrument": "guitar_chords",
        "bpm": 92,
        "beats_per_chord": 4,
        "strum_pattern": "ballad_2",
        "source": "Thư viện có sẵn",
        "sheet": "Am F C G Am Dm Em Am\nAm F C G Dm Em Am\nF G Em Am Dm Em Am",
    },
    {
        "id": "lac_troi",
        "title": "Lạc Trôi",
        "artist": "Sơn Tùng M-TP",
        "instrument": "guitar_chords",
        "bpm": 98,
        "beats_per_chord": 4,
        "strum_pattern": "pop_4",
        "source": "Thư viện có sẵn",
        "sheet": "Am G F Em Dm C Em Am\nAm G F G Am G F Em\nDm G C Am Dm Em Am",
    },
    {
        "id": "cho_em_gan_anh_them_chut_nua",
        "title": "Sau Tất Cả",
        "artist": "ERIK",
        "instrument": "guitar_chords",
        "bpm": 82,
        "beats_per_chord": 4,
        "strum_pattern": "ballad_2",
        "source": "Thư viện có sẵn",
        "sheet": "C G Am Em F C Dm G\nC G Am Em F G C\nF G Em Am Dm G C",
    },
    {
        "id": "river_flows_in_you",
        "title": "River Flows In You",
        "artist": "Yiruma",
        "instrument": "guitar_chords",
        "bpm": 84,
        "beats_per_chord": 4,
        "strum_pattern": "ballad_2",
        "source": "Thư viện có sẵn",
        "sheet": "Am F C G\nAm F C G\nAm F C G\nAm F C G Am",
    },
    {
        "id": "let_it_be",
        "title": "Let It Be",
        "artist": "The Beatles",
        "instrument": "guitar_chords",
        "bpm": 76,
        "beats_per_chord": 4,
        "strum_pattern": "ballad_2",
        "source": "Thư viện có sẵn",
        "sheet": "C G Am F C G F C\nC G Am F C G F C\nAm G F C C G F C",
    },
    {
        "id": "perfect_ed",
        "title": "Perfect (Nhịp 3/4)",
        "artist": "Ed Sheeran",
        "instrument": "guitar_chords",
        "bpm": 95,
        "beats_per_chord": 3,
        "strum_pattern": "waltz_3",
        "source": "Thư viện có sẵn",
        "sheet": "C Am F G\nC Am F G\nAm F C G\nC Am F G C",
    },
    {
        "id": "cozy_bossa",
        "title": "Petit Planet Cozy Bossa Jam",
        "artist": "Galactic Bazaar",
        "instrument": "guitar_chords",
        "bpm": 104,
        "beats_per_chord": 4,
        "strum_pattern": "ballad_2",
        "source": "Thư viện có sẵn",
        "sheet": "C Am Dm G7 Em Am Dm G7\nF G Em Am Dm G7 C",
    },
    {
        "id": "happy_birthday_guitar",
        "title": "Happy Birthday (Hợp âm Guitar)",
        "artist": "Traditional",
        "instrument": "guitar_chords",
        "bpm": 108,
        "beats_per_chord": 3,
        "strum_pattern": "waltz_3",
        "source": "Thư viện có sẵn",
        "sheet": "C G7 G7 C\nC F C G7 C",
    },
    {
        "id": "twinkle_recorder",
        "title": "Twinkle Twinkle Little Star (Sáo 7 nốt)",
        "artist": "Melody Recorder",
        "instrument": "recorder_notes",
        "bpm": 108,
        "beats_per_chord": 1,
        "strum_pattern": "single",
        "source": "Thư viện có sẵn",
        "sheet": "C C G G A A G:2\nF F E E D D C:2\nG G F F E E D:2\nG G F F E E D:2\nC C G G A A G:2\nF F E E D D C:2",
    },
]


def _http_get_text(url: str, timeout: float = 6.5) -> str:
    req = Request(
        url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0 Safari/537.36"
            ),
            "Accept-Language": "vi-VN,vi;q=0.9,en-US;q=0.8,en;q=0.7",
        },
        method="GET",
    )
    with urlopen(req, timeout=timeout) as resp:
        raw = resp.read(350_000)
        return raw.decode("utf-8", errors="ignore")


def _extract_chords_from_html_page(page_html: str) -> list[str]:
    """Extract ordered valid chord symbols from a Vietnamese/international chord webpage."""
    # Strip scripts & styles
    cleaned = re.sub(r"<(?:script|style)[^>]*>.*?</(?:script|style)>", " ", page_html, flags=re.I | re.S)
    # 1. Explicit chord tags used by HopAmChuan / HopAmViet (`<span class="chord">Am</span>` or `class="hopam"`)
    tag_chords = re.findall(
        r'class=["\'][^"\']*(?:chord|hopam|c_chord)[^"\']*["\'][^>]*>\s*\[?([A-G][#b]?[a-zA-Z0-9/]{0,8})\]?\s*<',
        cleaned,
        flags=re.I,
    )
    valid = [c for c in tag_chords if parse_chord_symbol(c) is not None]
    if len(valid) >= 6:
        return valid[:96]

    # 2. Bracketed chords `[Am]` anywhere in page text
    txt = html_lib.unescape(re.sub(r"<[^>]+>", " ", cleaned))
    br = re.findall(r"\[([A-G][#b]?[a-zA-Z0-9/]{0,8})\]", txt)
    valid_br = [c for c in br if parse_chord_symbol(c) is not None]
    if len(valid_br) >= 6:
        return valid_br[:96]

    return []


def _fetch_hopamchuan(query: str, limit: int = 2) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    try:
        search_url = f"https://hopamchuan.com/search?q={quote_plus(query)}"
        s_html = _http_get_text(search_url, timeout=6.0)
        # Match song links like /song/1234/noi-nay-co-anh/thienv
        links = re.findall(r'href=["\']((?:https?://hopamchuan\.com)?/song/\d+/[^"\'#?]+)["\']', s_html, flags=re.I)
        seen: set[str] = set()
        for raw_link in links:
            full = urljoin("https://hopamchuan.com", raw_link)
            if full in seen:
                continue
            seen.add(full)
            try:
                p_html = _http_get_text(full, timeout=6.0)
                chords = _extract_chords_from_html_page(p_html)
                if len(chords) < 4:
                    continue
                tm = re.search(r"<title[^>]*>(.*?)</title>", p_html, flags=re.I | re.S)
                title = html_lib.unescape(tm.group(1)).strip() if tm else query
                title = re.sub(r"\s*[-|–]\s*Hợp\s*Âm\s*Chuẩn.*$", "", title, flags=re.I).strip()
                results.append(
                    {
                        "id": f"hac_{len(results)}",
                        "title": title or query,
                        "artist": "Hợp Âm Chuẩn",
                        "instrument": "guitar_chords",
                        "bpm": 92,
                        "beats_per_chord": 4,
                        "strum_pattern": "ballad_2",
                        "source": "🌐 Hợp Âm Chuẩn",
                        "url": full,
                        "sheet": " ".join(chords[:64]),
                    }
                )
                if len(results) >= limit:
                    break
            except Exception:
                continue
    except Exception:
        pass
    return results


def _fetch_hopamviet(query: str, limit: int = 2) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    try:
        search_url = f"https://hopamviet.vn/chord/search.html?s={quote_plus(query)}"
        s_html = _http_get_text(search_url, timeout=6.0)
        links = re.findall(r'href=["\']((?:https?://hopamviet\.vn)?/chord/song/[^"\'#?]+\.html)["\']', s_html, flags=re.I)
        seen: set[str] = set()
        for raw_link in links:
            full = urljoin("https://hopamviet.vn", raw_link)
            if full in seen:
                continue
            seen.add(full)
            try:
                p_html = _http_get_text(full, timeout=6.0)
                chords = _extract_chords_from_html_page(p_html)
                if len(chords) < 4:
                    continue
                tm = re.search(r"<title[^>]*>(.*?)</title>", p_html, flags=re.I | re.S)
                title = html_lib.unescape(tm.group(1)).strip() if tm else query
                title = re.sub(r"\s*[-|–]\s*Hợp\s*Âm\s*Việt.*$", "", title, flags=re.I).strip()
                results.append(
                    {
                        "id": f"hav_{len(results)}",
                        "title": title or query,
                        "artist": "Hợp Âm Việt",
                        "instrument": "guitar_chords",
                        "bpm": 92,
                        "beats_per_chord": 4,
                        "strum_pattern": "ballad_2",
                        "source": "🌐 Hợp Âm Việt",
                        "url": full,
                        "sheet": " ".join(chords[:64]),
                    }
                )
                if len(results) >= limit:
                    break
            except Exception:
                continue
    except Exception:
        pass
    return results


def _fetch_gemini_chords(query: str, api_key: str, model: str = "gemini-2.5-flash") -> list[dict[str, Any]]:
    key = str(api_key or "").strip()
    if not key:
        return []
    try:
        prompt = (
            f"Provide the real chord progression of the song '{query}' transposed into C Major / A Minor "
            "using ONLY these 7 chords: C, Dm, Em, F, G, Am, G7. "
            'Return ONLY valid JSON: {"title": "...", "artist": "...", "bpm": 92, '
            '"beats_per_chord": 4, "strum_pattern": "ballad_2"|"pop_4"|"waltz_3"|"single", '
            '"chords": ["C", "G", "Am", ...]}. Provide 16 to 48 chords covering Intro, Verse and Chorus.'
        )
        body = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2},
        }
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}"
        req = Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(req, timeout=8.0) as resp:
            raw = json.loads(resp.read().decode("utf-8"))
        text = raw.get("candidates", [{}])[0].get("content", {}).get("parts", [{}])[0].get("text", "").strip()
        parsed = json.loads(text)
        chords = [str(c).strip() for c in parsed.get("chords", []) if parse_chord_symbol(str(c)) is not None]
        if len(chords) < 4:
            return []
        return [
            {
                "id": "gemini_ai_0",
                "title": str(parsed.get("title") or query),
                "artist": str(parsed.get("artist") or "Gemini AI"),
                "instrument": "guitar_chords",
                "bpm": max(50, min(180, int(parsed.get("bpm", 92)))),
                "beats_per_chord": max(1, min(8, int(parsed.get("beats_per_chord", 4)))),
                "strum_pattern": str(parsed.get("strum_pattern") or "ballad_2"),
                "source": "✨ Gemini AI",
                "sheet": " ".join(chords[:64]),
            }
        ]
    except (URLError, ValueError, KeyError, OSError, Exception):
        return []


def search_chords_online(
    query: str,
    *,
    gemini_api_key: str = "",
    allow_network: bool = True,
) -> list[dict[str, Any]]:
    """Search online chord sites + optional Gemini AI + built-in library and return playable charts."""
    q = str(query or "").strip()
    q_norm = _norm_search(q)
    found: list[dict[str, Any]] = []

    # 1. Instant match in curated built-in song library (accent-insensitive)
    for song in BUILTIN_SONGS:
        hay = _norm_search(f"{song['title']} {song['artist']}")
        if not q_norm or q_norm in hay or all(w in hay for w in q_norm.split() if len(w) >= 2):
            found.append(dict(song))

    # 2. Live online web search (HopAmChuan & HopAmViet) + optional Gemini AI
    if allow_network and q:
        online_hits = _fetch_hopamchuan(q, limit=2)
        if len(online_hits) < 2:
            online_hits.extend(_fetch_hopamviet(q, limit=2 - len(online_hits)))
        if gemini_api_key:
            online_hits.extend(_fetch_gemini_chords(q, gemini_api_key))
        # Put fresh online results right at the top!
        found = online_hits + found

    # Enrich every result with parsed Petit Planet key preview
    enriched: list[dict[str, Any]] = []
    seen_titles: set[str] = set()
    for item in found[:10]:
        sig = f"{_norm_search(item.get('title', ''))}|{item.get('source', '')}"
        if sig in seen_titles:
            continue
        seen_titles.add(sig)
        parsed = parse_chord_sheet(
            str(item.get("sheet", "")),
            title=str(item.get("title", "")),
            artist=str(item.get("artist", "")),
            instrument=str(item.get("instrument", "guitar_chords")),
            bpm=int(item.get("bpm", 92)),
            beats_per_chord=float(item.get("beats_per_chord", 4)),
            auto_transpose=True,
        )
        row = dict(item)
        row["event_count"] = len(parsed.events)
        row["original_key"] = parsed.original_key
        row["transposed_semitones"] = parsed.transposed_semitones
        row["preview"] = parsed.to_dict()["preview"]
        enriched.append(row)

    return enriched
