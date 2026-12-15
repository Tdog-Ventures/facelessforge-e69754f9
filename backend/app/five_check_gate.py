"""Paid five-check final-QA judge gate (Troy approved build 15 Dec 2026).

Design (Astra five checks, bake-off lessons):
- Five forced-choice checks per frame, each with MANDATORY evidence:
  subject_action, geography, period, contradictory_text, crop_survival.
- The model never aggregates its own verdict: reject-on-any-fail is computed
  in code, and a check with missing/empty evidence fails.
- Deterministic gates decide where a rule can: OCR text/number comparison
  (Tesseract), era cues from the narration phrase, crop edge analysis.
- Providers: Gemini 3.1 Flash-Lite (paid primary, one call per frame,
  output capped) with a labelled Ollama fallback. A 402/quota failure
  latches to the fallback and the receipt says so — never silent.
- Money: every paid call passes api_limits.judge_call_permitted() first
  (per-run FF_JUDGE_RUN_BUDGET_AUD brake + call cap), and every call is
  receipted via cost_telemetry at provider rates.
- Modes (FF_FIVE_CHECK_MODE): shadow (default until the paid re-test bar
  is met — verdicts logged, would_block recorded, existing evaluator still
  decides release), enforce (failures block), off (prior behaviour).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

CHECKS = ("subject_action", "geography", "period", "contradictory_text", "crop_survival")
_SEVERITY = {
    "subject_action": "high",
    "geography": "medium",
    "period": "medium",
    "contradictory_text": "high",
    "crop_survival": "medium",
}

# Provider list prices (USD per 1M tokens), verified 15 Dec 2026
# (pricing-verified-20261215.md). AUD at 1 USD = 1.5416 AUD.
FX_AUD = 1.5416
PRICES_USD = {
    "gemini-3.1-flash-lite": (0.25, 1.50),
    "gemini-2.5-flash-lite": (0.10, 0.40),
}

_WORD_NUMBERS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60,
    "seventy": 70, "eighty": 80, "ninety": 90, "hundred": 100,
    "thousand": 1000, "million": 1_000_000,
}
_UNIT_KM = {"km", "kilometre", "kilometres", "kilometer", "kilometers"}
_UNIT_MILE = {"mile", "miles", "mi"}
_PLACE_STOP = {
    "the", "a", "an", "in", "on", "at", "of", "to", "through", "across",
    "into", "over", "under", "with", "for", "and", "or", "is", "was",
}


def gate_mode() -> str:
    mode = (os.getenv("FF_FIVE_CHECK_MODE") or "shadow").strip().lower()
    return mode if mode in {"shadow", "enforce", "off"} else "shadow"


# ---------------------------------------------------------------------------
# Deterministic helpers (pure code — unit-tested without any model)
# ---------------------------------------------------------------------------

def extract_numbers(text: str) -> list[tuple[float, str]]:
    """Numbers with optional units, incl. simple word numbers ('a thousand')."""
    found: list[tuple[float, str]] = []
    lowered = f" {text.lower()} "
    for match in re.finditer(r"(\d[\d,]*(?:\.\d+)?)\s*([a-z]{0,12})", lowered):
        try:
            value = float(match.group(1).replace(",", ""))
        except ValueError:
            continue
        found.append((value, match.group(2) or ""))
    for word, value in _WORD_NUMBERS.items():
        for match in re.finditer(rf"\b{word}\b\s*([a-z]{{0,12}})", lowered):
            found.append((float(value), match.group(1) or ""))
    # "a thousand" / "over a thousand miles" -> thousand with following unit
    return found


def _unit_family(unit: str) -> str | None:
    unit = unit.strip().lower()
    if unit in _UNIT_KM:
        return "km"
    if unit in _UNIT_MILE:
        return "mile"
    return None


def text_contradiction(ocr_text: str, phrase: str) -> tuple[bool, str]:
    """Mechanical check-4: visible text/numbers vs the narration phrase.

    Returns (contradicts, evidence). Two mechanical rules:
    1. Distance contradiction: OCR shows a km figure while the phrase
       claims miles (or vice versa) with an incompatible magnitude
       (e.g. "146.6km" under "over a thousand miles").
    2. Place-name contradiction: OCR shows a capitalised place token that
       names a different place than the phrase's setting cue (e.g. a
       "BYRON BAY" jetty sign under a desert-railway line) — applied only
       when the phrase carries a setting cue word (desert, beach, city...)
       and the OCR place token is not among the phrase's words.
    """
    ocr_numbers = extract_numbers(ocr_text)
    phrase_numbers = extract_numbers(phrase)
    for value, unit in ocr_numbers:
        family = _unit_family(unit)
        if not family:
            continue
        for p_value, p_unit in phrase_numbers:
            p_family = _unit_family(p_unit)
            if not p_family or p_family == family:
                continue
            # Convert both to km and compare magnitudes loosely (2x band).
            ocr_km = value if family == "km" else value * 1.60934
            phrase_km = p_value if p_family == "km" else p_value * 1.60934
            if phrase_km > 0 and not (0.5 <= ocr_km / phrase_km <= 2.0):
                return True, (
                    f"visible text shows {value:g}{unit} but narration claims "
                    f"{p_value:g} {p_unit} ({phrase_km:.0f}km vs {ocr_km:.0f}km)"
                )
    setting_cues = {
        "desert", "beach", "ocean", "sea", "city", "town", "forest",
        "mountain", "river", "snow", "ice", "jungle", "farm", "harbour",
        "harbor", "jetty", "coast",
    }
    phrase_words = set(re.findall(r"[a-z']+", phrase.lower()))
    phrase_settings = phrase_words & setting_cues
    if phrase_settings:
        ocr_tokens = [t for t in re.findall(r"[A-Za-z]{3,}", ocr_text)]
        upper_places = [t for t in ocr_tokens if t.isupper() and len(t) >= 4]
        for token in upper_places:
            if token.lower() not in phrase_words and token.lower() not in _PLACE_STOP:
                return True, (
                    f"visible sign text {token!r} names a place/setting that "
                    f"contradicts the narration setting ({', '.join(sorted(phrase_settings))})"
                )
    return False, ""


def era_cue(phrase: str) -> str | None:
    """Era cue from the phrase itself (metadata-first era gate)."""
    lowered = phrase.lower()
    year = re.search(r"\b(1[5-9]\d\d|20[0-2]\d)s?\b", lowered)
    if year:
        return f"year {year.group(1)}"
    for cue in ("1910s", "1920s", "victorian", "medieval", "ancient",
                "nineteenth century", "19th century", "world war",
                "steam age", "colonial"):
        if cue in lowered:
            return cue
    return None


def crop_edge_analysis(frame_path: str | Path) -> tuple[bool, str]:
    """Deterministic crop-survival signal: diagram/text content cut at an edge.

    Measures ink density in the outermost 6px bands vs the frame interior.
    A diagram whose halves are missing shows heavy structured ink running
    off one edge with a hard vertical/horizontal cut. Returns
    (suspect_cut, evidence). This is a signal, combined with VLM evidence
    in code; alone it fails the check only when ink is dense AND the edge
    band is dominated by straight-line structure (row/column ink runs).
    """
    try:
        from PIL import Image
    except Exception:
        return False, "edge analysis unavailable (PIL missing)"
    try:
        img = Image.open(frame_path).convert("L")
    except Exception as exc:
        return False, f"edge analysis unavailable ({type(exc).__name__})"
    w, h = img.size
    if w < 40 or h < 40:
        return False, "frame too small for edge analysis"
    px = img.load()
    band = max(3, min(w, h) // 60)
    # Ink = strong deviation from the frame's own mean luminance, so a
    # uniform bright/dark background never counts as structured content.
    sample = img.resize((32, 32))
    mean_lum = sum(sample.getdata()) / (32 * 32)

    def band_stats(horizontal: bool, at_start: bool) -> tuple[float, float]:
        total = 0
        ink = 0
        runs = 0
        if horizontal:
            ys = range(band) if at_start else range(h - band, h)
            for y in ys:
                row_ink = 0
                for x in range(w):
                    total += 1
                    if abs(px[x, y] - mean_lum) > 50:
                        ink += 1
                        row_ink += 1
                if row_ink > w * 0.35:
                    runs += 1
        else:
            xs = range(band) if at_start else range(w - band, w)
            for x in xs:
                col_ink = 0
                for y in range(h):
                    total += 1
                    if abs(px[x, y] - mean_lum) > 50:
                        ink += 1
                        col_ink += 1
                if col_ink > h * 0.35:
                    runs += 1
        return (ink / max(1, total)), (runs / max(1, band))

    worst = ""
    suspect = False
    for name, horizontal, at_start in (
        ("top", True, True), ("bottom", True, False),
        ("left", False, True), ("right", False, False),
    ):
        density, run_frac = band_stats(horizontal, at_start)
        if density > 0.30 and run_frac > 0.5:
            suspect = True
            worst = f"{name} edge band ink density {density:.2f} with straight-line runs {run_frac:.2f}"
    if suspect:
        return True, f"structured content runs off the frame edge ({worst})"
    return False, "no structured content cut at frame edges"


def ocr_frame(frame_path: str | Path) -> tuple[str, str]:
    """OCR via Tesseract when available. Returns (text, source)."""
    tesseract = os.getenv("FF_TESSERACT_PATH", "tesseract")
    try:
        done = subprocess.run(
            [tesseract, str(frame_path), "stdout", "--psm", "11"],
            capture_output=True, text=True, timeout=20,
        )
        if done.returncode == 0:
            return " ".join(done.stdout.split())[:2000], "tesseract"
    except Exception:
        pass
    return "", "unavailable"


# ---------------------------------------------------------------------------
# Verdict aggregation (code decides — the model never aggregates)
# ---------------------------------------------------------------------------

@dataclass
class CheckVerdict:
    check: str
    passed: bool
    evidence: str
    source: str  # deterministic | vlm | deterministic+vlm

    def valid(self) -> bool:
        return bool(self.evidence and len(self.evidence.strip()) >= 4)


@dataclass
class FrameVerdict:
    frame_ref: str
    timestamp: float
    phrase: str
    checks: dict[str, CheckVerdict] = field(default_factory=dict)
    provider: str = ""
    model: str = ""
    fallback: bool = False
    latency_ms: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_aud: float = 0.0

    @property
    def passed(self) -> bool:
        if set(self.checks) != set(CHECKS):
            return False
        return all(v.passed and v.valid() for v in self.checks.values())

    @property
    def failed_checks(self) -> list[str]:
        return [c for c in CHECKS if c not in self.checks or not (self.checks[c].passed and self.checks[c].valid())]

    def to_dict(self) -> dict[str, Any]:
        return {
            "frame_ref": self.frame_ref,
            "timestamp": self.timestamp,
            "phrase": self.phrase[:300],
            "passed": self.passed,
            "failed_checks": self.failed_checks,
            "checks": {
                c: {"passed": v.passed, "evidence": v.evidence[:400], "source": v.source}
                for c, v in self.checks.items()
            },
            "provider": self.provider,
            "model": self.model,
            "fallback": self.fallback,
            "latency_ms": self.latency_ms,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cost_aud": round(self.cost_aud, 6),
        }


def aggregate_checks(raw: dict[str, Any], deterministic: dict[str, CheckVerdict]) -> dict[str, CheckVerdict]:
    """Merge VLM sub-verdicts with deterministic gates; code computes pass/fail.

    Deterministic FAIL overrides a VLM pass (mechanical evidence wins).
    Missing VLM evidence fails the check.
    """
    merged: dict[str, CheckVerdict] = {}
    for check in CHECKS:
        det = deterministic.get(check)
        if det is not None and not det.passed:
            merged[check] = det
            continue
        entry = raw.get(check) if isinstance(raw, dict) else None
        if not isinstance(entry, dict):
            merged[check] = CheckVerdict(check, False, "judge returned no verdict for this check", "vlm")
            continue
        evidence = str(entry.get("evidence") or "").strip()
        passed = entry.get("pass") is True
        if passed and len(evidence) < 4:
            merged[check] = CheckVerdict(check, False, "judge passed without evidence", "vlm")
            continue
        if det is not None and det.passed and passed:
            merged[check] = CheckVerdict(check, True, f"{evidence} | {det.evidence}", "deterministic+vlm")
        else:
            merged[check] = CheckVerdict(check, passed, evidence or "judge failed without evidence", "vlm")
    return merged


# ---------------------------------------------------------------------------
# Providers
# ---------------------------------------------------------------------------

def _five_check_prompt(phrase: str, era: str | None) -> str:
    era_line = f" The narration places this in: {era}." if era else ""
    return (
        "You are a strict footage judge. The narration line for this frame is: "
        f"\"{phrase}\".{era_line} Answer five checks about THIS frame only. "
        "For each check give pass (true/false) and evidence quoting or naming "
        "what is actually visible. Never pass a check you cannot evidence.\n"
        "1. subject_action: name the frame's main subject and the action shown. "
        "Pass only if that subject/action is what the narration line describes.\n"
        "2. geography: name the setting/place visible. Pass only if it fits the "
        "place the narration describes.\n"
        "3. period: name the era the visible clothing/vehicles/technology belong "
        "to. Pass only if consistent with the narration's time.\n"
        "4. contradictory_text: quote ALL visible text and numbers exactly. "
        "Pass only if no visible text/number contradicts the narration. "
        "If there is no visible text, evidence must say \"no visible text\".\n"
        "5. crop_survival: pass only if no diagram, text, face or main subject "
        "is cut off at any frame edge. Evidence must name the main subject's "
        "position (e.g. \"subject centred, fully in frame\").\n"
        "Reply with JSON only: {\"subject_action\":{\"pass\":bool,\"evidence\":\"...\"},"
        "\"geography\":{\"pass\":bool,\"evidence\":\"...\"},"
        "\"period\":{\"pass\":bool,\"evidence\":\"...\"},"
        "\"contradictory_text\":{\"pass\":bool,\"evidence\":\"...\"},"
        "\"crop_survival\":{\"pass\":bool,\"evidence\":\"...\"}}"
    )


class ProviderUnavailable(RuntimeError):
    pass


def _cost_aud(model: str, input_tokens: int, output_tokens: int) -> float:
    prices = PRICES_USD.get(model)
    if not prices:
        return 0.0
    usd = (input_tokens * prices[0] + output_tokens * prices[1]) / 1_000_000
    return usd * FX_AUD


def _gemini_judge(frame_path: str, phrase: str, era: str | None) -> tuple[dict, dict]:
    """One paid call: five evidence-backed sub-verdicts. Raises ProviderUnavailable."""
    from . import api_limits

    key = (os.getenv("GOOGLE_GENAI_API_KEY") or os.getenv("GOOGLE_API_KEY") or "").strip()
    if not key:
        raise ProviderUnavailable("gemini key not configured")
    if not api_limits.judge_call_permitted():
        raise ProviderUnavailable("judge budget exhausted")
    model = (os.getenv("FF_FIVE_CHECK_GEMINI_MODEL") or "gemini-3.1-flash-lite").strip()
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=key)
    api_limits.record_paid_call()
    started = time.monotonic()
    try:
        response = client.models.generate_content(
            model=model,
            contents=[
                _five_check_prompt(phrase, era),
                types.Part.from_bytes(data=Path(frame_path).read_bytes(), mime_type="image/jpeg"),
            ],
            config=types.GenerateContentConfig(
                temperature=0,
                response_mime_type="application/json",
                max_output_tokens=300,
            ),
        )
    except Exception as exc:
        text = f"{type(exc).__name__}: {exc}"
        lowered = text.lower()
        if "resource_exhausted" in lowered or "402" in text or "quota" in lowered or "deplet" in lowered:
            api_limits.mark_gemini_depleted()
            raise ProviderUnavailable("gemini balance depleted") from exc
        raise ProviderUnavailable(f"gemini call failed: {type(exc).__name__}") from exc
    usage = getattr(response, "usage_metadata", None)
    in_tok = int(getattr(usage, "prompt_token_count", 0) or 0)
    out_tok = int(getattr(usage, "candidates_token_count", 0) or 0)
    try:
        from . import cost_telemetry

        cost_telemetry.record_model_call_background(
            call_kind="five_check_qa", model=model, response=response)
    except Exception:
        pass
    raw_text = (getattr(response, "text", None) or "").strip()
    try:
        parsed = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise ProviderUnavailable("gemini returned invalid JSON") from exc
    meta = {
        "provider": "gemini", "model": model, "fallback": False,
        "latency_ms": int((time.monotonic() - started) * 1000),
        "input_tokens": in_tok, "output_tokens": out_tok,
        "cost_aud": _cost_aud(model, in_tok, out_tok),
    }
    return parsed, meta


def _parse_judge_json(text: str) -> dict:
    """Parse a judge JSON reply, tolerating prose around the object."""
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, re.S)
        if match:
            return json.loads(match.group(0))
        raise


def _ollama_generate(base: str, model: str, prompt: str, image_b64: str | None,
                     fmt: str | None, num_predict: int, timeout: float = 300) -> dict:
    import httpx

    body: dict[str, Any] = {
        "model": model, "prompt": prompt, "stream": False, "keep_alive": "15m",
        "options": {"temperature": 0, "num_predict": num_predict,
                    "num_thread": 2, "num_ctx": 2048},
    }
    if image_b64:
        body["images"] = [image_b64]
    if fmt:
        body["format"] = fmt
    with httpx.Client(timeout=timeout, trust_env=False) as client:
        resp = client.post(f"{base}/api/generate", json=body)
        resp.raise_for_status()
        return resp.json()


def _ollama_judge(frame_path: str, phrase: str, era: str | None) -> tuple[dict, dict]:
    """Zero-cost fallback. Direct VL judging (qwen2.5vl:3b) measured
    250–450s/frame on this host (bake-off, 14 Dec) — unusable across 16
    QA frames. The production fallback reuses the proven zero-cost lane:
    moondream captions the frame, deterministic OCR/edge signals are
    measured in code, and a local text model returns the five
    evidence-backed sub-verdicts. Aggregation stays in code; the receipt
    labels the provider ollama-fallback. Set FF_FIVE_CHECK_OLLAMA_MODEL
    to a VL model name to use direct VL judging instead (slow)."""
    import base64
    from io import BytesIO

    from PIL import Image

    base = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/").removesuffix("/api/generate")
    started = time.monotonic()
    vl_model = (os.getenv("FF_FIVE_CHECK_OLLAMA_MODEL") or "").strip()
    img = Image.open(frame_path).convert("RGB")
    img.thumbnail((256, 256))
    buf = BytesIO()
    img.save(buf, format="JPEG", quality=82)
    image_b64 = base64.b64encode(buf.getvalue()).decode("ascii")

    if vl_model:
        try:
            data = _ollama_generate(
                base, vl_model, _five_check_prompt(phrase, era),
                image_b64, "json", 300, timeout=900)
        except Exception as exc:
            raise ProviderUnavailable(f"ollama VL judge failed: {type(exc).__name__}") from exc
        try:
            parsed = _parse_judge_json(str(data.get("response") or ""))
        except json.JSONDecodeError as exc:
            raise ProviderUnavailable("ollama VL judge returned invalid JSON") from exc
        model_label = vl_model
        in_tok = int(data.get("prompt_eval_count") or 0)
        out_tok = int(data.get("eval_count") or 0)
    else:
        vision_model = (os.getenv("FF_LOCAL_VISION_MODEL") or "moondream:latest").strip()
        text_model = (os.getenv("FF_LOCAL_TEXT_MODEL") or "qwen2.5:3b-instruct").strip()
        try:
            cap = _ollama_generate(
                base, vision_model,
                "Describe this video frame in detail: the main subject, what it is "
                "doing, the setting/place, any visible text or numbers (quote them "
                "exactly), clothing/vehicles/technology that date the scene, and "
                "whether anything is cut off at the frame edges.",
                image_b64, None, 120, timeout=300)
            caption = " ".join(str(cap.get("response") or "").split())[:1200]
            if not caption:
                raise ProviderUnavailable("ollama caption empty")
            ocr_text, ocr_source = ocr_frame(frame_path)
            era_line = f" The narration places this in: {era}." if era else ""
            judge_prompt = (
                "You are a strict footage judge. A vision model described one video "
                f"frame as follows:\n\"{caption}\"\n"
                f"OCR of the frame ({ocr_source}): \"{ocr_text or 'no text detected'}\"\n"
                f"The narration line for this frame is: \"{phrase}\".{era_line}\n"
                "Answer five checks. Evidence must quote the description or OCR "
                "text above — never invent details not in them. If the description "
                "does not evidence a check, fail it.\n"
                "1. subject_action: pass only if the described subject/action is "
                "what the narration describes.\n"
                "2. geography: pass only if the described setting fits the place "
                "the narration describes.\n"
                "3. period: pass only if the described clothing/vehicles/technology "
                "fit the narration's time.\n"
                "4. contradictory_text: pass only if no quoted/OCR text or number "
                "contradicts the narration. Evidence quotes the text or says "
                "\"no visible text\".\n"
                "5. crop_survival: pass only if the description shows the main "
                "subject fully in frame, nothing cut at the edges.\n"
                "Reply with JSON only: {\"subject_action\":{\"pass\":bool,\"evidence\":\"...\"},"
                "\"geography\":{\"pass\":bool,\"evidence\":\"...\"},"
                "\"period\":{\"pass\":bool,\"evidence\":\"...\"},"
                "\"contradictory_text\":{\"pass\":bool,\"evidence\":\"...\"},"
                "\"crop_survival\":{\"pass\":bool,\"evidence\":\"...\"}}"
            )
            data = _ollama_generate(base, text_model, judge_prompt, None, "json", 220, timeout=300)
        except ProviderUnavailable:
            raise
        except Exception as exc:
            raise ProviderUnavailable(f"ollama fallback judge failed: {type(exc).__name__}") from exc
        try:
            parsed = _parse_judge_json(str(data.get("response") or ""))
        except json.JSONDecodeError as exc:
            raise ProviderUnavailable("ollama fallback judge returned invalid JSON") from exc
        model_label = f"{vision_model}+{text_model}"
        in_tok = int(cap.get("prompt_eval_count") or 0) + int(data.get("prompt_eval_count") or 0)
        out_tok = int(cap.get("eval_count") or 0) + int(data.get("eval_count") or 0)

    try:
        from . import cost_telemetry

        cost_telemetry.record_model_call_background(
            call_kind="five_check_qa", model=model_label, provider="ollama",
            input_tokens=in_tok, output_tokens=out_tok, verdict="five_check")
    except Exception:
        pass
    meta = {
        "provider": "ollama", "model": model_label, "fallback": True,
        "latency_ms": int((time.monotonic() - started) * 1000),
        "input_tokens": in_tok,
        "output_tokens": out_tok,
        "cost_aud": 0.0,
    }
    return parsed, meta


def judge_frame(frame_path: str, frame_ref: str, timestamp: float, phrase: str) -> FrameVerdict:
    """Judge one frame against its narration phrase. Never raises for
    provider problems: falls back, labelled; if every provider fails the
    frame FAILs closed with the reason as evidence."""
    verdict = FrameVerdict(frame_ref=frame_ref, timestamp=timestamp, phrase=phrase)
    era = era_cue(phrase)

    deterministic: dict[str, CheckVerdict] = {}
    ocr_text, ocr_source = ocr_frame(frame_path)
    if ocr_source == "tesseract" and ocr_text:
        contradicts, evidence = text_contradiction(ocr_text, phrase)
        if contradicts:
            # Hard override (proven on the 146.6km sign frame, 15 Dec retest).
            deterministic["contradictory_text"] = CheckVerdict(
                "contradictory_text", False, f"OCR: {evidence}", "deterministic")
        # No contradiction found by OCR is NOT proof of no contradiction
        # (tesseract misses text) — the judge's verdict stands.
    # Crop edge analysis is advisory only. Retest 15 Dec: edge-band ink
    # fired on 13/15 frames incl. all controls (full-bleed photos carry
    # content at the edges) and missed the one true cut diagram, so the
    # heuristic cannot separate photo edges from cut diagrams. It is
    # recorded in the receipt (crop_suspect) but never overrides.
    suspect, crop_evidence = crop_edge_analysis(frame_path)

    raw: dict[str, Any] = {}
    meta: dict[str, Any] | None = None
    errors: list[str] = []
    provider_pref = (os.getenv("FF_JUDGE_PROVIDER") or "auto").strip().lower()
    order = ["ollama"] if provider_pref in {"ollama", "local"} else ["gemini", "ollama"]
    for name in order:
        try:
            raw, meta = (_gemini_judge if name == "gemini" else _ollama_judge)(frame_path, phrase, era)
            break
        except ProviderUnavailable as exc:
            errors.append(f"{name}: {exc}")
            continue
    if meta is None:
        verdict.provider = "none"
        verdict.fallback = True
        reason = "; ".join(errors) or "no judge provider available"
        verdict.checks = {
            c: CheckVerdict(c, False, f"judge unavailable ({reason})", "vlm") for c in CHECKS
        }
        # Deterministic failures still stand on their own evidence.
        for c, det in deterministic.items():
            if not det.passed:
                verdict.checks[c] = det
        return verdict

    verdict.provider = meta["provider"]
    verdict.model = meta["model"]
    verdict.fallback = bool(meta["fallback"])
    verdict.latency_ms = meta["latency_ms"]
    verdict.input_tokens = meta["input_tokens"]
    verdict.output_tokens = meta["output_tokens"]
    verdict.cost_aud = meta["cost_aud"]
    verdict.checks = aggregate_checks(raw, deterministic)
    if suspect:
        crop = verdict.checks["crop_survival"]
        verdict.checks["crop_survival"] = CheckVerdict(
            "crop_survival", crop.passed,
            f"{crop.evidence} | advisory edge analysis: {crop_evidence}", crop.source)
    # OCR unavailable: the VLM's quoted-text evidence still goes through the
    # mechanical contradiction comparison.
    if ocr_source != "tesseract":
        entry = raw.get("contradictory_text") if isinstance(raw, dict) else None
        quoted = str(entry.get("evidence") or "") if isinstance(entry, dict) else ""
        contradicts, evidence = text_contradiction(quoted, phrase)
        if contradicts:
            verdict.checks["contradictory_text"] = CheckVerdict(
                "contradictory_text", False,
                f"judge-quoted text contradicts narration: {evidence}", "deterministic+vlm")
    return verdict


def judge_frames(frames: list[dict[str, Any]], scene_windows: list[dict[str, Any]] | None) -> dict[str, Any]:
    """Judge sampled frames against their scene narration. Returns the
    five-check summary block for QA artifacts + job receipts."""
    windows = scene_windows or []

    def phrase_for(timestamp: float) -> str:
        for window in windows:
            if float(window.get("start") or 0) <= timestamp <= float(window.get("end") or 0):
                return str(window.get("text") or "")
        if windows:
            nearest = min(windows, key=lambda w: abs(float(w.get("start") or 0) - timestamp))
            return str(nearest.get("text") or "")
        return ""

    verdicts: list[FrameVerdict] = []
    for frame in frames:
        phrase = phrase_for(float(frame.get("timestamp") or 0))
        verdicts.append(judge_frame(
            str(frame["path"]), str(frame.get("frame_ref") or ""),
            float(frame.get("timestamp") or 0), phrase))
    failed = [v for v in verdicts if not v.passed]
    providers = sorted({f"{v.provider}:{v.model}" for v in verdicts})
    return {
        "mode": gate_mode(),
        "frames_judged": len(verdicts),
        "frames_failed": len(failed),
        "would_block": bool(failed),
        "providers": providers,
        "fallback_used": any(v.fallback for v in verdicts),
        "total_cost_aud": round(sum(v.cost_aud for v in verdicts), 6),
        "frames": [v.to_dict() for v in verdicts],
    }


def issues_from_summary(summary: dict[str, Any]) -> list[dict[str, Any]]:
    """Convert failed five-check frames into VisualQAResult issue dicts."""
    issues: list[dict[str, Any]] = []
    for frame in summary.get("frames", []):
        for check in frame.get("failed_checks", []):
            detail = (frame.get("checks") or {}).get(check) or {}
            issues.append({
                "issue_id": f"five-check-{frame.get('frame_ref', 'frame')}-{check}",
                "category": f"five_check_{check}",
                "severity": _SEVERITY.get(check, "medium"),
                "confidence": 0.9 if detail.get("source", "").startswith("deterministic") else 0.75,
                "timestamp_start": float(frame.get("timestamp") or 0),
                "timestamp_end": float(frame.get("timestamp") or 0),
                "frame_refs": [str(frame.get("frame_ref") or "")],
                "element": "sampled frame",
                "observation": str(detail.get("evidence") or f"{check} check failed")[:300],
                "expected": f"footage matching narration: {str(frame.get('phrase') or '')[:160]}",
                "measured": {
                    "evaluator": "five_check_gate",
                    "provider": frame.get("provider"),
                    "model": frame.get("model"),
                    "fallback": frame.get("fallback"),
                    "check_source": detail.get("source"),
                },
                "remediation": {"action": "review", "target": "render", "property": "footage",
                                "recommended_value": "replace flagged footage"},
            })
    return issues[:20]
