"""Pride Loop round 2 tests (14 Dec 2026): Astra 1-7 + round-2 classes."""
import io

from PIL import Image

from app.asset_relevance import _crop_still_box, _repair_scan_artifacts
from app.generation import estimate_payoff_seconds, payoff_limit_seconds
from app.render import MAX_SUBCLIP_SECONDS, _ken_burns_filter, _retry_delay
from app.subtitles import build_cues_from_words
from app.timing import TimingContract, split_segment_holds


def test_intro_is_zero():
    c = TimingContract.from_project({"target_duration": 90})
    assert c.intro_seconds == 0
    assert c.narration_seconds == 90


def test_split_holds_pacing_profile():
    pieces = split_segment_holds(300, max_seconds=4.0, fps=30)  # 10s scene
    assert sum(pieces) == 300
    assert len(pieces) >= 4  # ~3s target
    assert max(pieces) <= 4.0 * 30
    assert MAX_SUBCLIP_SECONDS == 4.0


def test_caption_backtracking_bad_end():
    words = []
    text = "the bridge carries trains across the harbour every single day"
    t = 0.0
    for w in text.split():
        words.append({"word": w, "start": t, "end": t + 0.3})
        t += 0.35
    cues = build_cues_from_words(words, words_per_cue=5)
    texts = [c["text"] for c in cues]
    # "across the" must not end a cue with "the" stranded from "harbour"
    assert not any(tx.rstrip().endswith(" the") for tx in texts), texts
    assert any("the harbour" in tx for tx in texts), texts


def test_caption_min_duration():
    words = [{"word": "hi", "start": 0.0, "end": 0.1},
             {"word": "there.", "start": 0.15, "end": 0.3}]
    cues = build_cues_from_words(words)
    assert cues and (cues[0]["end"] - cues[0]["start"]) >= 0.8 - 1e-9


def test_payoff_estimate():
    script = ("Water boils at one hundred degrees. " +
              " ".join(["filler"] * 200))
    early = estimate_payoff_seconds(script, "Water boils at one hundred degrees.", 60)
    assert early <= payoff_limit_seconds(60)
    late_script = " ".join(["filler"] * 200) + " Water boils at one hundred degrees."
    late = estimate_payoff_seconds(late_script, "Water boils at one hundred degrees.", 60)
    assert late > payoff_limit_seconds(60)
    assert payoff_limit_seconds(60) == 5.0
    assert payoff_limit_seconds(30) == 3.0


def test_retry_delay():
    assert _retry_delay(429, "12", 0) == 12.0
    assert _retry_delay(503, None, 1) == 8.0
    assert _retry_delay(404, None, 0) is None
    assert _retry_delay(429, "999", 0) == 30.0


def test_scan_border_repair():
    img = Image.new("RGB", (200, 200), (10, 10, 10))  # uniform border
    for x in range(20, 180):
        for y in range(20, 180):
            img.putpixel((x, y), (x % 255, y % 255, 128))
    repaired, box = _repair_scan_artifacts(img)
    assert box is not None
    assert repaired.size[0] < 200 and repaired.size[1] < 200


def test_subject_crop_box():
    img = Image.new("RGB", (400, 200), (200, 100, 50))
    buf = io.BytesIO(); img.save(buf, "JPEG")
    cropped, box = _crop_still_box(buf.getvalue(), "9:16", center=(0.9, 0.5))
    assert cropped and box
    # subject at 90% width: crop window must include it (right-aligned)
    assert box["x1"] > 0.9 and box["x0"] < 0.9


def test_ken_burns_subject_crop_expr():
    vf = _ken_burns_filter("zoom_in", 1080, 1920, subject_center={"x": 0.9, "y": 0.5})
    assert "0.9000*iw" in vf
    vf2 = _ken_burns_filter("zoom_in", 1080, 1920,
                            crop_box={"left": 0.1, "top": 0.1, "right": 0.9, "bottom": 0.9})
    assert "crop=iw*(0.9000-0.1000)" in vf2
