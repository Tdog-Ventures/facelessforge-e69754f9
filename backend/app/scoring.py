"""Quality scoring, status transitions, export helpers."""
from typing import Optional
from .rendered_quality import rendered_quality


STATUSES = [
    "DRAFT",
    "SCRIPT_GENERATED",
    "SCENES_GENERATED",
    "METADATA_GENERATED",
    "ASSETS_READY",
    "READY_TO_RENDER",
    "COMPLETED",
    "FAILED",
]


def quality_score(*, project: dict, script: Optional[dict], scenes: list,
                  metadata: Optional[dict], render_job: Optional[dict],
                  grounding: Optional[dict] = None) -> Optional[int]:
    """Compatibility helper: editorial grades require rendered QA evidence.

    Commercial projects retain their separate gating contract. This function
    does not authorise publishing.
    """
    if project.get("production_mode") == "commercial_ad":
        if not grounding or not grounding.get("ok"):
            return 0
        if not render_job or not render_job.get("release_eligible"):
            return 0
        return 100
    return rendered_quality(project, render_job)["score"]


def commercial_scorecard(*, grounding: dict, render_job: Optional[dict], qa_result: Optional[dict] = None) -> dict:
    """Non-compensatory release dimensions for client commercial work."""
    technical = bool(qa_result and qa_result.get("release_eligible"))
    captions_audio = bool((render_job or {}).get("has_audio") and (render_job or {}).get("captions_burned"))
    dimensions = {
        "technical_validity": technical,
        "captions_and_audio": captions_audio,
        "shot_to_script_alignment": bool(grounding.get("scene_assignments")) and not grounding.get("semantic_rejections"),
        "client_grounding": bool(grounding.get("ok")),
        "branding": any(item["key"] == "brand_assets" and item["ok"] for item in grounding.get("checklist", [])),
        "local_authenticity": bool(grounding.get("ok")),
        "commercial_readiness": bool(grounding.get("ok")) and technical and captions_audio,
    }
    return {"dimensions": dimensions, "release_eligible": all(dimensions.values())}


def quality_label(score: Optional[int]) -> str:
    if score is None:
        return "Not assessed"
    if score <= 39:
        return "Poor"
    if score <= 69:
        return "Needs Work"
    if score <= 89:
        return "Good"
    return "High QA score"


def compute_project_status(*, has_script: bool, has_scenes: bool, has_metadata: bool,
                           has_assets: bool, render_status: Optional[str]) -> str:
    normalized_render_status = str(render_status or "").upper()
    if normalized_render_status == "COMPLETED":
        return "COMPLETED"
    if normalized_render_status == "FAILED":
        return "FAILED"
    if has_script and has_scenes and has_metadata and has_assets:
        return "READY_TO_RENDER"
    if has_script and has_scenes and has_metadata:
        return "ASSETS_READY" if has_assets else "METADATA_GENERATED"
    if has_script and has_scenes:
        return "SCENES_GENERATED"
    if has_script:
        return "SCRIPT_GENERATED"
    return "DRAFT"


def scenes_to_csv(scenes: list) -> str:
    lines = ["scene_number,start_time,end_time,narration,visual_direction,asset_type,search_terms,caption,status"]
    for sc in sorted(scenes, key=lambda x: x["scene_number"]):
        search = ";".join(sc.get("search_terms") or [])
        def esc(v): return '"' + str(v).replace('"', '""') + '"'
        lines.append(",".join([
            str(sc["scene_number"]), str(sc["start_time"]), str(sc["end_time"]),
            esc(sc.get("narration_text", "")),
            esc(sc.get("visual_direction", "")),
            esc(sc.get("asset_type", "")),
            esc(search),
            esc(sc.get("caption_text", "")),
            esc(sc.get("status", "")),
        ]))
    return "\n".join(lines)
