"""Read-only rendered-video QA scoring; never runs models or authorises release."""
from typing import Optional

QUALITY_VERSION = "rendered_qa_v1"
# Fifty points from measured playback checks, fifty from sampled visual review.
TECHNICAL_WEIGHTS = {
    "timing": 7, "silence_gaps": 8, "volume_consistency": 6,
    "shot_change_rate": 9, "captions_present": 8, "no_pillarbox": 7,
    "loudnorm": 5,
}


def _visual_attempt(job: dict) -> Optional[dict]:
    qa = job.get("video_qa")
    if not isinstance(qa, dict) or qa.get("video_id") != job.get("id"):
        return None
    # Current QA uses attempts; older builds kept the same records in qa_passes.
    attempts = qa.get("attempts", qa.get("qa_passes"))
    if not isinstance(attempts, list) or not attempts:
        return None
    last = attempts[-1]
    if not isinstance(last, dict) or last.get("reason") != "visual_qa":
        return None
    if last.get("status") not in {"PASS", "FAIL"}:
        return None
    score, frames = last.get("score"), last.get("frames_analyzed")
    if type(score) is not int or not 0 <= score <= 100:
        return None
    if type(frames) is not int or frames <= 0:
        return None
    return last


def rendered_quality(project: dict, render_job: Optional[dict]) -> dict:
    """Return no overall score unless final artifact and both QA lanes exist.

    Score measures sampled audiovisual QA only, not script, retention or factual
    accuracy. A high score is not release approval. No legacy checklist scores
    or skipped/missing checks are treated as evidence.
    """
    report = {"version": QUALITY_VERSION, "score": None, "technical_score": None,
              "visual_score": None, "frames_analyzed": None, "state": "not_assessed",
              "checks": [], "release_eligible": False, "capped": False}
    job = render_job or {}
    if project.get("production_mode") == "commercial_ad":
        report["state"] = "separate_commercial_gate"
        return report
    if not job.get("id") or job.get("project_id") != project.get("id"):
        return report
    if str(job.get("status") or "").lower() != "completed" or not job.get("output_url"):
        report["state"] = "awaiting_render" if str(job.get("status") or "").lower() != "failed" else "render_failed"
        return report
    report["job_id"] = job["id"]
    report["state"] = "review_incomplete"
    verification = job.get("verification")
    rows = verification.get("checks") if isinstance(verification, dict) else None
    by_name = {}
    duplicate = set()
    if isinstance(rows, list):
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("name"), str) or row["name"] not in TECHNICAL_WEIGHTS:
                continue
            name = row["name"]
            if name in by_name:
                duplicate.add(name)
            by_name[name] = row
    earned = 0
    measured = 0
    for name, weight in TECHNICAL_WEIGHTS.items():
        row = by_name.get(name, {})
        valid = (name not in duplicate and type(row.get("passed")) is bool
                 and not row.get("skipped") and not row.get("error"))
        # Captions must be on for an editorial explainer. Checking that no
        # captions were burned does not demonstrate caption quality.
        if name == "captions_present" and row.get("expect_captions") is False:
            valid = False
        status = "not_assessed"
        if valid:
            measured += weight
            status = "pass" if row["passed"] else "fail"
            if row["passed"]:
                earned += weight
        report["checks"].append({"name": name, "weight": weight, "status": status})
    report["technical_coverage"] = measured * 2
    if measured == 50:
        report["technical_score"] = earned * 2
    visual = _visual_attempt(job)
    if visual is not None:
        report["visual_score"] = visual["score"]
        report["frames_analyzed"] = visual["frames_analyzed"]
    if measured != 50 or visual is None:
        return report
    # This is a sampled QA grade, not a prediction of audience engagement.
    score = int(earned + visual["score"] / 2 + 0.5)
    # A failed gate cannot look publish-ready. This NEVER changes the gate.
    qa = job["video_qa"]
    release = (job.get("release_eligible") is True and qa.get("release_eligible") is True
               and qa.get("status") == "PASS" and visual["status"] == "PASS"
               and verification.get("overall_passed") is True and earned == 50
               and job.get("deterministic_qa_blocked") == [])
    report["release_eligible"] = release
    report["capped"] = bool(not release and score > 69)
    report["score"] = score if release else min(score, 69)
    report["state"] = "assessed" if release else "review_required"
    return report
