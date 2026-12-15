"""Loudnorm deterministic-gate alignment (constitution §6g: -14 LUFS ±1)."""
from app import qa


def _stats(i_val: float, tp: float = -2.76) -> dict:
    return {"input_i": str(i_val), "input_tp": str(tp)}


def test_loudnorm_passes_production_target_render():
    # The 14 Dec 2026 dog-breeds artifact: -13.71 LUFS passes verify.py
    # check_g and the render two-pass tolerance; the old -16±2 gate blocked it.
    verdict = qa._loudnorm_verdict(_stats(-13.71))
    assert verdict["status"] == "pass"
    assert verdict["input_i"] == -13.71
    assert verdict["input_tp"] == -2.76


def test_loudnorm_boundaries_are_inclusive():
    assert qa._loudnorm_verdict(_stats(-15.0))["status"] == "pass"
    assert qa._loudnorm_verdict(_stats(-13.0))["status"] == "pass"
    assert qa._loudnorm_verdict(_stats(-15.01))["status"] == "fail"
    assert qa._loudnorm_verdict(_stats(-12.99))["status"] == "fail"


def test_loudnorm_true_peak_ceiling_blocks():
    verdict = qa._loudnorm_verdict(_stats(-14.0, tp=-0.5))
    assert verdict["status"] == "fail"
    assert verdict["input_tp"] == -0.5
    assert qa._loudnorm_verdict(_stats(-14.0, tp=-1.0))["status"] == "pass"


def test_loudnorm_missing_or_unparseable_stats_fail_closed():
    assert qa._loudnorm_verdict(None)["status"] == "fail"
    assert qa._loudnorm_verdict({})["status"] == "fail"
    assert qa._loudnorm_verdict({"input_i": "loud", "input_tp": "-2"})["status"] == "fail"
