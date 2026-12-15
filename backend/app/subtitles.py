"""SRT subtitle generation from scene rows.

Used by the render pipeline to burn captions into the video. The frontend
already collects per-scene `caption_text` + start_time/end_time, so we just
serialise those into a standards-compliant SRT and let ffmpeg's `subtitles`
filter render them as a hard-burn.
"""
from __future__ import annotations

from pathlib import Path

# ─── CONSTANTS ────────────────────────────────────────────────────────────────

# CONSTITUTION §5 TEXT ON SCREEN — ffmpeg subtitle filter style string.
# FIX: Captions spec - Arial-Bold 60 white black stroke 3, y=70% centered max-width 1000px
# This is consumed by the render pipeline (render.py) when burning captions.
FFMPEG_SUBTITLE_STYLE = (
    "FontName=Arial,"
    "FontSize=60,"
    "Bold=1,"
    "Alignment=2,"
    "MarginL=460,"
    "MarginR=460,"
    "MarginV=280,"
    "BorderStyle=1,"
    "OutlineColour=&H00000000,"
    "PrimaryColour=&H00FFFFFF,"
    "Outline=3,"
    "Shadow=0"
)

def _ass_layout(play_res_x: int, play_res_y: int) -> tuple[int, int, int, int]:
    """Return font and safe-zone margins for the actual output canvas."""
    if play_res_y > play_res_x:  # 9:16 vertical
        return 64, 96, 96, 300
    if play_res_x == play_res_y:  # 1:1 square
        return 56, 120, 120, 180
    return 60, 460, 460, 280  # 16:9 landscape


def subtitle_region(play_res_x: int, play_res_y: int) -> tuple[int, int, int, int]:
    """Pixel box the burned captions occupy, including their bottom margin.

    Alignment 2 places the text bottom ``margin_v`` pixels above the frame.
    Two lines plus the outline sit above that edge. Returned as
    ``(x0, y0, x1, y1)``.
    """
    font, margin_l, margin_r, margin_v = _ass_layout(play_res_x, play_res_y)
    band_h = 2 * font + 16
    y0 = max(0, int(play_res_y) - int(margin_v) - band_h)
    return int(margin_l), y0, max(int(margin_l), int(play_res_x) - int(margin_r)), int(play_res_y)


def build_ass_header(play_res_x: int = 1920, play_res_y: int = 1080) -> str:
    font_size, margin_l, margin_r, margin_v = _ass_layout(play_res_x, play_res_y)
    style = (
        f"Style: Default,Arial,{font_size},16777215,16777215,0,0,-1,0,0,0,"
        f"100,100,0,0,1,3,0,2,{margin_l},{margin_r},{margin_v},1"
    )
    return f"""[Script Info]
Title: FacelessForge Karaoke
ScriptType: v4.00+
PlayResX: {play_res_x}
PlayResY: {play_res_y}
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
{style}

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


ASS_HEADER = build_ass_header()

# Tighter caption defaults per the Quality Constitution.
DEFAULT_WORDS_PER_CUE = 7        # CONSTITUTION §5: 6-8 word chunks
DEFAULT_MAX_CUE_SECONDS = 3.0    # CONSTITUTION §5: timed proportionally
DEFAULT_MIN_CUE_SECONDS = 0.8  # Pride2/Astra#4: no sub-0.8s caption flashes    # CONSTITUTION §5: never more than 2 lines
DEFAULT_MAX_CHARS_PER_LINE = 38  # CONSTITUTION §5: text band ≤15% frame height


def _format_ts(seconds: float) -> str:
    """SRT timestamp: HH:MM:SS,mmm  (note the comma decimal separator)."""
    if seconds is None or seconds < 0:
        seconds = 0
    total_ms = int(round(seconds * 1000))
    ms = total_ms % 1000
    s = (total_ms // 1000) % 60
    m = (total_ms // 60000) % 60
    h = total_ms // 3600000
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _clean_caption(text: str, max_chars_per_line: int = DEFAULT_MAX_CHARS_PER_LINE) -> str:
    """Soft-wrap a caption into at most 2 lines without dropping words.

    CONSTITUTION §5: Never more than 2 lines; text band ≤15% of frame height.
    Words that do not fit on line 1 stay on line 2. An ellipsis used to cut
    the last word off the sentence.
    """
    text = " ".join((text or "").replace("\r", "").split())
    if not text or len(text) <= max_chars_per_line:
        return text
    words = text.split()
    line1: list[str] = []
    rest: list[str] = []
    for word in words:
        if rest:
            rest.append(word)
            continue
        candidate = " ".join(line1 + [word])
        if not line1 or len(candidate) <= max_chars_per_line:
            line1.append(word)
        else:
            rest.append(word)
    if not rest:
        return " ".join(line1)
    return " ".join(line1) + "\n" + " ".join(rest)


def build_srt(
    scenes: list[dict],
    *,
    intro_offset_seconds: float = 0.0,
    prefer_caption_first: bool = True,
) -> str:
    """Return an SRT string for the provided scenes.

    The render pipeline prepends a static intro clip (the thumbnail) — pass
    its duration as `intro_offset_seconds` so subtitle timings align with
    the final concatenated video.

    Each scene contributes ONE cue, using `caption_text` (short hook) when
    available, falling back to `narration_text` truncated.
    """
    cues: list[str] = []
    idx = 1
    for s in sorted(scenes, key=lambda x: x.get("scene_number", 0)):
        start = float(s.get("start_time") or 0) + intro_offset_seconds
        end = float(s.get("end_time") or 0) + intro_offset_seconds
        if end <= start:
            # If timings are bad, give the cue a default 4s on screen
            end = start + 4.0
        if prefer_caption_first:
            raw = s.get("caption_text") or s.get("narration_text") or s.get("visual_direction") or ""
        else:
            raw = s.get("narration_text") or s.get("caption_text") or ""
        text = _clean_caption(str(raw))
        if not text:
            continue
        cues.append(
            f"{idx}\n"
            f"{_format_ts(start)} --> {_format_ts(end)}\n"
            f"{text}\n"
        )
        idx += 1
    return "\n".join(cues) + ("\n" if cues else "")


def write_srt(scenes: list[dict], out_path: Path, *, intro_offset_seconds: float = 0.0) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(build_srt(scenes, intro_offset_seconds=intro_offset_seconds), encoding="utf-8")
    return out_path


def build_cues_from_words(
    words: list[dict],
    *,
    narration_start: float = 0.0,
    fit_scale: float = 1.0,
    video_end: float | None = None,
    words_per_cue: int = DEFAULT_WORDS_PER_CUE,
    min_cue_seconds: float = DEFAULT_MIN_CUE_SECONDS,
) -> list[dict]:
    """Group whisper words onto the video clock.

    Word ``start``/``end`` are seconds from the beginning of the narration
    file. Playback places that file at ``narration_start`` (the same intro
    delay as ``place_narration``). When the words were timed before the fit,
    ``fit_scale`` is ``budget/measured`` — atempo uses ``measured/budget``,
    so cue time is ``narration_start + word_time * (budget/measured)``.
    Times already taken from the fitted file use ``fit_scale=1``.

    A cue closes on punctuation, a pause over 0.45s, or the word cap. A
    duration limit is not a flush: that clamp used to hide the last words.
    A cue whose first word is already at or after ``video_end`` is omitted.
    A cue that starts inside the video keeps that start and clamps its end.
    A short cue may stretch toward the minimum duration. Its end then stops
    at the next cue's start and at ``video_end``, and the start stays on the
    first word. Touching the next cue is allowed; a backwards interval is
    omitted.
    """
    if fit_scale <= 0:
        raise ValueError("fit_scale must be positive")
    pause_gap = 0.45
    # Brand tokens Whisper splits ("Faceless Forge") rejoin as one word so
    # captions never split the product name (Episode 0 frame-check, 14 Dec 2026).
    _BRAND_JOINS = {("faceless", "forge"): "FacelessForge"}
    _raw_words = list(words or [])
    _joined: list[dict] = []
    _i = 0
    while _i < len(_raw_words):
        _w = _raw_words[_i]
        _tok = str(_w.get("word") or "").strip()
        if _i + 1 < len(_raw_words):
            _nxt = str(_raw_words[_i + 1].get("word") or "").strip()
            _pair = (_tok.strip(".,!?;:").lower(), _nxt.strip(".,!?;:").lower())
            if _pair in _BRAND_JOINS:
                _punct = _nxt[len(_nxt.rstrip(".,!?;:")):]
                _joined.append({
                    "word": _BRAND_JOINS[_pair] + _punct,
                    "start": _w.get("start"), "end": _raw_words[_i + 1].get("end"),
                })
                _i += 2
                continue
        _joined.append(_w)
        _i += 1

    placed: list[dict] = []
    for word in _joined:
        token = str(word.get("word") or "").strip()
        if not token:
            continue
        start = float(narration_start) + float(word["start"]) * float(fit_scale)
        end = float(narration_start) + float(word["end"]) * float(fit_scale)
        if end < start:
            end = start
        placed.append({"word": token, "start": start, "end": end})
    if not placed:
        return []

    cues: list[dict] = []
    bucket: list[dict] = []

    def _close(group: list[dict]) -> dict | None:
        start = group[0]["start"]
        end = group[-1]["end"]
        if video_end is not None and start >= float(video_end):
            return None
        if end < start + min_cue_seconds:
            end = start + min_cue_seconds
        if video_end is not None:
            end = min(end, float(video_end))
        return {
            "start": start,
            "end": end,
            "text": " ".join(item["word"] for item in group),
            "words": list(group),
        }

    def _flush() -> None:
        nonlocal bucket
        if not bucket:
            return
        cue = _close(bucket)
        bucket = []
        if cue is not None:
            cues.append(cue)

    # Pride2/Astra#4: a cue must not end on a function word ("across the |
    # harbour"). When the word cap lands on one, carry it into the next cue.
    _BAD_END = {
        "a", "an", "the", "and", "but", "or", "nor", "for", "so", "yet",
        "although", "as", "because", "before", "after", "if", "once",
        "since", "than", "that", "though", "unless", "until", "when",
        "whenever", "whereas", "whether", "while", "about", "above",
        "across", "against", "along", "among", "around", "at", "behind",
        "below", "beneath", "beside", "between", "beyond", "by", "despite",
        "down", "during", "except", "from", "in", "inside", "into", "like",
        "near", "of", "off", "on", "onto", "out", "outside", "over", "past",
        "per", "through", "throughout", "to", "toward", "towards", "under",
        "underneath", "up", "upon", "via", "with", "within", "without",
        "is", "are", "was", "were", "be", "been", "this", "it", "its",
        "their", "his", "her", "then", "no", "not", "my", "your", "our",
    }

    def _bad_end(token: str) -> bool:
        return token.strip(".,!?;:").lower() in _BAD_END

    # Astra#4 extension (Episode 0 v2, 14 Dec 2026): the word cap also split
    # phrases the function-word guard cannot see — adverb|verb ("unfairly |
    # dismissed"), determiner|noun ("one | video"), verb|prep-phrase ("work |
    # for anyone"), verb|participle ("wished | existed"). "extend" holds the
    # cue open (max +3 words) until the phrase completes; "carry" moves the
    # verb into the next cue so its prepositional phrase stays whole.
    _DET = {
        "one", "two", "three", "four", "five", "six", "seven", "eight",
        "nine", "ten", "every", "each", "any", "some", "another", "other",
        "first", "second", "third", "last", "next", "same", "own", "single",
    }
    _PREP = {
        "about", "above", "across", "against", "along", "among", "around",
        "at", "behind", "below", "beneath", "beside", "between", "beyond",
        "by", "despite", "down", "during", "except", "for", "from", "in", "inside",
        "into", "like", "near", "of", "off", "on", "onto", "out", "outside",
        "over", "past", "per", "through", "throughout", "to", "toward",
        "towards", "under", "underneath", "up", "upon", "via", "with",
        "within", "without",
    }

    def _phrase_extension(word: str, nxt_word: str) -> str | None:
        w = word.strip(".,!?;:").lower()
        nw = nxt_word.strip(".,!?;:").lower()
        if not w or not nw:
            return None
        if w.endswith("ly") and len(w) > 3:
            return "extend"  # adverb -> its verb follows
        if w in _DET:
            return "extend"  # determiner/quantifier -> its noun follows
        if w.endswith("ed") and nw.endswith("ed"):
            return "extend"  # verb + participle complement ("wished existed")
        if w.endswith("ed") and nw not in _BAD_END:
            return "extend"  # participle + its noun ("finished video")
        if nw in {"you", "me", "him", "her", "us", "them", "it"}:
            return "extend"  # verb + object pronoun ("teach you")
        if w in {"you", "me", "him", "her", "us", "them"}:
            return "extend"  # object pronoun + complement ("teach you AI")
        if nw in _PREP and w not in _BAD_END:
            return "carry"  # verb + prepositional phrase ("work for anyone")
        return None

    for index, word in enumerate(placed):
        bucket.append(word)
        nxt = placed[index + 1] if index + 1 < len(placed) else None
        long_pause = nxt is not None and (nxt["start"] - word["end"]) > pause_gap
        sentence_break = word["word"].endswith((".", "!", "?"))
        cue_full = len(bucket) >= words_per_cue
        if sentence_break:
            _flush()
        elif long_pause:
            _flush()
        elif cue_full:
            ext = _phrase_extension(word["word"], nxt["word"]) if nxt is not None else None
            if ext == "carry" and len(bucket) > words_per_cue:
                ext = "extend"  # mid-phrase already; complete it instead
            if ext == "extend" and len(bucket) < words_per_cue + 3 and nxt is not None:
                pass  # hold open: phrase completes within the +3 allowance
            elif (
                word["word"].strip(".,!?;:").lower() in _PREP
                and len(bucket) >= 5
                and nxt is not None
                and bucket[-2]["word"].strip(".,!?;:").lower()
                not in {"it", "them", "him", "her", "us", "me", "this", "that", "you"}
            ):
                pair = bucket[-2:]
                del bucket[-2:]
                _flush()
                bucket = pair
            elif (
                word["word"].strip(".,!?;:").lower() in _PREP
                and len(bucket) < words_per_cue + 3
                and nxt is not None
            ):
                pass  # adjunct prep phrase: hold open to its end
            elif (ext == "carry" or _bad_end(word["word"])) and len(bucket) >= 3 and nxt is not None:
                carried = bucket.pop()
                _flush()
                bucket = [carried]
            else:
                _flush()
    _flush()

    # A 1-2 word tail with no real pause is the rest of the previous sentence
    # ("counter" / "dries."). A pause already forced the split; merging it
    # would show those words before they are spoken.
    if len(cues) >= 2 and len(cues[-1]["words"]) <= 2:
        gap = cues[-1]["words"][0]["start"] - cues[-2]["words"][-1]["end"]
        if gap <= pause_gap and not cues[-2]["text"].rstrip().endswith((".", "!", "?")):
            merged = _close(cues[-2]["words"] + cues[-1]["words"])
            if merged is not None:
                cues[-2] = merged
                cues.pop()

    # A cue clamped below the minimum duration by the next cue's start
    # merges into its neighbour instead of flashing (Astra#4): backwards
    # into the previous cue, or forwards when it is the first cue.
    def _clamped_end(index: int) -> float:
        end = cues[index]["end"]
        if index + 1 < len(cues):
            end = min(end, cues[index + 1]["start"])
        if video_end is not None:
            end = min(end, float(video_end))
        return end

    # Merges are capped: chaining short sentence cues ("Script." "Voice.")
    # into one 28-word wall cue was the Episode 0 defect (14 Dec 2026).
    _merge_cap = max(14, words_per_cue * 2)
    changed = True
    while changed and len(cues) > 1:
        changed = False
        for index, cue in enumerate(cues):
            if _clamped_end(index) - cue["start"] >= min_cue_seconds:
                continue
            if index > 0:
                if len(cues[index - 1]["words"]) + len(cue["words"]) > _merge_cap:
                    continue
                merged = _close(cues[index - 1]["words"] + cue["words"])
                if merged is None:
                    continue
                cues[index - 1] = merged
                cues.pop(index)
            else:
                if len(cue["words"]) + len(cues[1]["words"]) > _merge_cap:
                    continue
                merged = _close(cue["words"] + cues[1]["words"])
                if merged is None:
                    continue
                cues[1] = merged
                cues.pop(0)
            changed = True
            break

    # A sentence can legitimately end on a function word ("kicks in.").
    # On screen that still reads as a split, so such a cue merges forward
    # into the next cue and the combined cue ends on a content word.
    changed = True
    while changed and len(cues) > 1:
        changed = False
        for index, cue in enumerate(cues[:-1]):
            # Sentence-final particles ("crowd around.") still read as a
            # split on screen and fail the pacing gate: merge forward so
            # the combined cue ends on a content word.
            if not _bad_end(cue["words"][-1]["word"]):
                continue
            if len(cue["words"]) + len(cues[index + 1]["words"]) > _merge_cap:
                # Merging would breach the cap: shift the trailing
                # function-word run forward instead, so this cue ends
                # on a content word and the next cue carries the phrase.
                words = cue["words"]
                cut = len(words)
                while cut > 3 and _bad_end(words[cut - 1]["word"]):
                    cut -= 1
                if cut >= len(words) or _bad_end(words[cut - 1]["word"]):
                    continue
                head = _close(words[:cut])
                tail = _close(words[cut:] + cues[index + 1]["words"])
                if head is None or tail is None:
                    continue
                cues[index] = head
                cues[index + 1] = tail
                changed = True
                break
            merged = _close(cue["words"] + cues[index + 1]["words"])
            if merged is None:
                continue
            cues[index] = merged
            cues.pop(index + 1)
            changed = True
            break

    # Final guard: no cue may exceed the merge cap. Split at sentence
    # boundaries first, then at the largest pause, carrying a bad-end
    # function word forward so no chunk ends mid-phrase.
    def _split_long(cue_words: list[dict]) -> list[list[dict]]:
        if len(cue_words) <= _merge_cap:
            return [cue_words]
        best = None
        for cut in range(3, len(cue_words) - 2):
            w = cue_words[cut - 1]
            score = 0
            if w["word"].endswith((".", "!", "?")):
                score += 100
            score += min(40, int((cue_words[cut]["start"] - w["end"]) * 100))
            if _bad_end(w["word"]):
                score -= 60
            if _phrase_extension(w["word"], cue_words[cut]["word"]) is not None:
                score -= 60
            if best is None or score > best[0]:
                best = (score, cut)
        cut = best[1] if best else len(cue_words) // 2
        return _split_long(cue_words[:cut]) + _split_long(cue_words[cut:])

    _split_cues: list[dict] = []
    for cue in cues:
        for chunk in _split_long(cue["words"]):
            closed = _close(chunk)
            if closed is not None:
                _split_cues.append(closed)
    cues = _split_cues

    # The floor stretches forward. The next cue already owns the clock from
    # its first word, so this end cannot pass that start.
    visible: list[dict] = []
    for index, cue in enumerate(cues):
        start = cue["start"]
        end = cue["end"]
        if index + 1 < len(cues):
            end = min(end, cues[index + 1]["start"])
        if video_end is not None:
            end = min(end, float(video_end))
        if end < start:
            continue
        spoken_start = cue["words"][0]["start"]
        spoken_end = cue["words"][-1]["end"]
        if end == start and not (spoken_start == spoken_end == start):
            continue
        if end != cue["end"]:
            cue = {**cue, "end": end}
        visible.append(cue)
    return visible


def build_srt_from_words(
    words: list[dict],
    *,
    intro_offset_seconds: float = 0.0,
    words_per_cue: int = DEFAULT_WORDS_PER_CUE,
    max_cue_seconds: float = DEFAULT_MAX_CUE_SECONDS,
    min_cue_seconds: float = DEFAULT_MIN_CUE_SECONDS,
    fit_scale: float = 1.0,
    video_end: float | None = None,
) -> str:
    """Word-synchronised SRT on the video clock.

    ``intro_offset_seconds`` is the narration placement delay, not a fudge
    factor and not a scene boundary. See :func:`build_cues_from_words`.
    ``max_cue_seconds`` is accepted for older callers and is not a flush.
    """
    del max_cue_seconds
    cues = build_cues_from_words(
        words,
        narration_start=intro_offset_seconds,
        fit_scale=fit_scale,
        video_end=video_end,
        words_per_cue=words_per_cue,
        min_cue_seconds=min_cue_seconds,
    )
    out: list[str] = []
    for idx, cue in enumerate(cues, 1):
        text = _clean_caption(cue["text"], max_chars_per_line=DEFAULT_MAX_CHARS_PER_LINE)
        if not text:
            continue
        out.append(f"{idx}\n{_format_ts(cue['start'])} --> {_format_ts(cue['end'])}\n{text}\n")
    return "\n".join(out) + ("\n" if out else "")


def write_srt_from_words(
    words: list[dict],
    out_path: Path,
    *,
    intro_offset_seconds: float = 0.0,
    words_per_cue: int = DEFAULT_WORDS_PER_CUE,
    max_cue_seconds: float = DEFAULT_MAX_CUE_SECONDS,
    min_cue_seconds: float = DEFAULT_MIN_CUE_SECONDS,
    fit_scale: float = 1.0,
    video_end: float | None = None,
) -> Path:
    del max_cue_seconds
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        build_srt_from_words(
            words,
            intro_offset_seconds=intro_offset_seconds,
            words_per_cue=words_per_cue,
            min_cue_seconds=min_cue_seconds,
            fit_scale=fit_scale,
            video_end=video_end,
        ),
        encoding="utf-8",
    )
    return out_path


def write_srt_from_cues(cues: list[dict], out_path: Path) -> Path:
    """Write an SRT from pre-timed cues: [{"start": s, "end": e, "text": t}].

    Times are absolute seconds (caller applies any intro offset). Empty
    texts are dropped; non-positive durations are clamped to the minimum
    cue length.
    """
    out: list[str] = []
    for c in cues:
        text = _clean_caption(str(c.get("text") or ""),
                              max_chars_per_line=DEFAULT_MAX_CHARS_PER_LINE)
        if not text:
            continue
        start = float(c.get("start") or 0.0)
        end = float(c.get("end") or 0.0)
        if end <= start:
            end = start + DEFAULT_MIN_CUE_SECONDS
        out.append(f"{len(out) + 1}\n{_format_ts(start)} --> {_format_ts(end)}\n{text}\n")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(out) + ("\n" if out else ""), encoding="utf-8")
    return out_path


def build_srt_from_text(
    text: str,
    *,
    total_seconds: float,
    intro_offset_seconds: float = 0.0,
    words_per_cue: int = DEFAULT_WORDS_PER_CUE,
) -> str:
    """Fallback SRT when no STT word timings exist.

    Spreads the narration words uniformly across ``total_seconds`` and
    reuses the word-cue grouping of :func:`build_srt_from_words`, so the
    output still honours the 6-8 word chunk spec (CONSTITUTION §5).
    """
    words = (text or "").split()
    if not words or total_seconds <= 0:
        return ""
    per = total_seconds / len(words)
    recs = [{"word": w, "start": i * per, "end": (i + 1) * per}
            for i, w in enumerate(words)]
    return build_srt_from_words(
        recs,
        intro_offset_seconds=intro_offset_seconds,
        words_per_cue=words_per_cue,
    )


def write_srt_from_text(
    text: str,
    out_path: Path,
    *,
    total_seconds: float,
    intro_offset_seconds: float = 0.0,
    words_per_cue: int = DEFAULT_WORDS_PER_CUE,
) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        build_srt_from_text(
            text,
            total_seconds=total_seconds,
            intro_offset_seconds=intro_offset_seconds,
            words_per_cue=words_per_cue,
        ),
        encoding="utf-8",
    )
    return out_path


def _ass_ts(seconds: float) -> str:
    if seconds < 0:
        seconds = 0
    total_cs = int(round(seconds * 100))
    cs = total_cs % 100
    s = (total_cs // 100) % 60
    m = (total_cs // 6000) % 60
    h = total_cs // 360000
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def build_ass_karaoke(
    words: list[dict],
    *,
    intro_offset_seconds: float = 0.0,
    words_per_cue: int = DEFAULT_WORDS_PER_CUE,
    play_res_x: int = 1920,
    play_res_y: int = 1080,
    fit_scale: float = 1.0,
    video_end: float | None = None,
    min_cue_seconds: float = DEFAULT_MIN_CUE_SECONDS,
) -> str:
    """Generate ASS karaoke subtitles on the narration placement clock."""
    header = build_ass_header(play_res_x, play_res_y)
    cues = build_cues_from_words(
        words,
        narration_start=intro_offset_seconds,
        fit_scale=fit_scale,
        video_end=video_end,
        words_per_cue=words_per_cue,
        min_cue_seconds=min_cue_seconds,
    )
    if not cues:
        return header
    lines = [header.strip()]
    for cue in cues:
        karaoke = ""
        for word in cue["words"]:
            dur_cs = max(1, int(round((word["end"] - word["start"]) * 100)))
            karaoke += f"{{\\k{dur_cs}}}{word['word']} "
        lines.append(
            f"Dialogue: 0,{_ass_ts(cue['start'])},{_ass_ts(cue['end'])},Default,,0,0,0,,{karaoke.strip()}"
        )
    return "\n".join(lines) + "\n"


def write_ass_karaoke(
    words: list[dict],
    out_path: Path,
    *,
    intro_offset_seconds: float = 0.0,
    words_per_cue: int = DEFAULT_WORDS_PER_CUE,
    play_res_x: int = 1920,
    play_res_y: int = 1080,
    fit_scale: float = 1.0,
    video_end: float | None = None,
    min_cue_seconds: float = DEFAULT_MIN_CUE_SECONDS,
) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        build_ass_karaoke(
            words,
            intro_offset_seconds=intro_offset_seconds,
            words_per_cue=words_per_cue,
            play_res_x=play_res_x,
            play_res_y=play_res_y,
            fit_scale=fit_scale,
            video_end=video_end,
            min_cue_seconds=min_cue_seconds,
        ),
        encoding="utf-8",
    )
    return out_path


def build_ass_from_cues(
    cues: list[dict],
    *,
    play_res_x: int = 1920,
    play_res_y: int = 1080,
) -> str:
    """Fallback ASS when no word timestamps."""
    lines = [build_ass_header(play_res_x, play_res_y).strip()]
    for c in cues:
        text = _clean_caption(str(c.get("text") or ""))
        if not text:
            continue
        s = float(c.get("start") or 0.0)
        e = float(c.get("end") or 0.0)
        if e <= s:
            e = s + 0.5
        lines.append(f"Dialogue: 0,{_ass_ts(s)},{_ass_ts(e)},Default,,0,0,0,,{text}")
    return "\n".join(lines) + "\n"


def write_ass_from_cues(
    cues: list[dict],
    out_path: Path,
    *,
    play_res_x: int = 1920,
    play_res_y: int = 1080,
) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        build_ass_from_cues(
            cues,
            play_res_x=play_res_x,
            play_res_y=play_res_y,
        ),
        encoding="utf-8",
    )
    return out_path
