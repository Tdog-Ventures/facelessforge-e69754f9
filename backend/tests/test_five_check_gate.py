"""Five-check final-QA judge gate (Troy approved build 15 Dec 2026).

The bake-off failure mode: local judges saw the frame correctly, then
passed it with empty reasons (2/9 bad frames caught). This gate computes
reject-on-any-fail in code, demands evidence for every pass, and decides
text/number contradictions mechanically. These tests pin that behaviour.
"""
from __future__ import annotations

import json

import pytest
from PIL import Image, ImageDraw

from backend.app import five_check_gate as fcg


def _all_pass_raw():
    return {
        c: {"pass": True, "evidence": f"visible evidence for {c}"}
        for c in fcg.CHECKS
    }


# --- aggregation: code decides, model never aggregates ---------------------

def test_any_fail_rejects_frame():
    raw = _all_pass_raw()
    raw["subject_action"] = {"pass": False, "evidence": "main subject is a dog, narration is gas molecules"}
    merged = fcg.aggregate_checks(raw, {})
    verdict = fcg.FrameVerdict("f.jpg", 1.0, "tiny gas molecules", checks=merged)
    assert not verdict.passed
    assert verdict.failed_checks == ["subject_action"]


def test_pass_without_evidence_fails():
    raw = _all_pass_raw()
    raw["geography"] = {"pass": True, "evidence": ""}
    merged = fcg.aggregate_checks(raw, {})
    assert not merged["geography"].passed


def test_missing_check_fails():
    raw = _all_pass_raw()
    del raw["period"]
    merged = fcg.aggregate_checks(raw, {})
    assert not merged["period"].passed


def test_all_evidenced_passes_accept():
    merged = fcg.aggregate_checks(_all_pass_raw(), {})
    verdict = fcg.FrameVerdict("f.jpg", 1.0, "phrase", checks=merged)
    assert verdict.passed


def test_deterministic_fail_overrides_vlm_pass():
    det = {"contradictory_text": fcg.CheckVerdict(
        "contradictory_text", False, "OCR: visible text shows 146.6km", "deterministic")}
    merged = fcg.aggregate_checks(_all_pass_raw(), det)
    assert not merged["contradictory_text"].passed
    assert merged["contradictory_text"].source == "deterministic"


# --- mechanical text/number contradiction (check 4) ------------------------

def test_ocr_km_vs_thousand_miles_contradicts():
    contradicts, evidence = fcg.text_contradiction(
        "146.6km ROAD", "The line is over a thousand miles long.")
    assert contradicts
    assert "146.6" in evidence


def test_ocr_consistent_distance_passes():
    contradicts, _ = fcg.text_contradiction(
        "146.6km", "The line runs 150 kilometres.")
    assert not contradicts


def test_place_sign_contradicts_desert_line():
    contradicts, evidence = fcg.text_contradiction(
        "AT JETTY BYRON BAY", "So the government decided to build a railway straight through the desert.")
    assert contradicts
    assert "BYRON" in evidence or "JETTY" in evidence


def test_no_text_no_contradiction():
    contradicts, _ = fcg.text_contradiction("", "Blue light bounces around the sky.")
    assert not contradicts


def test_word_numbers_extracted():
    numbers = dict(fcg.extract_numbers("over a thousand miles and fifty degrees"))
    assert numbers.get(1000.0) == "miles"
    assert 50.0 in numbers


# --- era gate ---------------------------------------------------------------

def test_era_cue_from_year():
    assert fcg.era_cue("Workers laid track using a track laying machine. (1910s construction)") is not None


def test_era_cue_absent():
    assert fcg.era_cue("Blue light bounces around the sky.") is None


# --- crop edge analysis -----------------------------------------------------

def test_crop_cut_diagram_suspect(tmp_path):
    img = Image.new("L", (640, 360), 240)
    draw = ImageDraw.Draw(img)
    # Diagram bars running off the right edge (halves missing).
    for y in range(40, 320, 24):
        draw.rectangle([420, y, 639, y + 10], fill=20)
    path = tmp_path / "cut.png"
    img.save(path)
    suspect, evidence = fcg.crop_edge_analysis(path)
    assert suspect, evidence


def test_crop_clean_frame_not_suspect(tmp_path):
    img = Image.new("L", (640, 360), 200)
    draw = ImageDraw.Draw(img)
    draw.ellipse([270, 130, 370, 230], fill=90)
    path = tmp_path / "clean.png"
    img.save(path)
    suspect, _ = fcg.crop_edge_analysis(path)
    assert not suspect


# --- provider fallback labelling ---------------------------------------------

def test_fallback_labelled_when_gemini_depleted(monkeypatch, tmp_path):
    img = Image.new("RGB", (320, 180), (120, 140, 160))
    path = tmp_path / "frame.jpg"
    img.save(path)

    def depleted(frame_path, phrase, era):
        raise fcg.ProviderUnavailable("gemini balance depleted")

    def local_ok(frame_path, phrase, era):
        return _all_pass_raw(), {
            "provider": "ollama", "model": "qwen2.5vl:3b", "fallback": True,
            "latency_ms": 5, "input_tokens": 10, "output_tokens": 10, "cost_aud": 0.0,
        }

    monkeypatch.setattr(fcg, "_gemini_judge", depleted)
    monkeypatch.setattr(fcg, "_ollama_judge", local_ok)
    monkeypatch.setattr(fcg, "ocr_frame", lambda p: ("", "unavailable"))
    verdict = fcg.judge_frame(str(path), "frame.jpg", 1.0, "blue light bounces")
    assert verdict.provider == "ollama"
    assert verdict.fallback is True
    assert verdict.passed


def test_all_providers_down_fails_closed(monkeypatch, tmp_path):
    img = Image.new("RGB", (320, 180), (120, 140, 160))
    path = tmp_path / "frame.jpg"
    img.save(path)

    def down(frame_path, phrase, era):
        raise fcg.ProviderUnavailable("down")

    monkeypatch.setattr(fcg, "_gemini_judge", down)
    monkeypatch.setattr(fcg, "_ollama_judge", down)
    monkeypatch.setattr(fcg, "ocr_frame", lambda p: ("", "unavailable"))
    verdict = fcg.judge_frame(str(path), "frame.jpg", 1.0, "blue light bounces")
    assert not verdict.passed
    assert verdict.provider == "none"


# --- shadow vs enforce wiring ------------------------------------------------

def test_gate_mode_env(monkeypatch):
    monkeypatch.setenv("FF_FIVE_CHECK_MODE", "enforce")
    assert fcg.gate_mode() == "enforce"
    monkeypatch.setenv("FF_FIVE_CHECK_MODE", "nonsense")
    assert fcg.gate_mode() == "shadow"
    monkeypatch.setenv("FF_FIVE_CHECK_MODE", "off")
    assert fcg.gate_mode() == "off"


def test_issues_from_summary_shape():
    summary = {
        "frames": [{
            "frame_ref": "frame_003.png", "timestamp": 12.0,
            "phrase": "tiny gas molecules", "provider": "ollama",
            "model": "qwen2.5vl:3b", "fallback": True,
            "failed_checks": ["subject_action"],
            "checks": {"subject_action": {
                "passed": False, "evidence": "main subject is dogs", "source": "vlm"}},
        }],
    }
    issues = fcg.issues_from_summary(summary)
    assert len(issues) == 1
    assert issues[0]["category"] == "five_check_subject_action"
    assert issues[0]["measured"]["fallback"] is True
    json.dumps(issues)  # serialisable for the QA contract
