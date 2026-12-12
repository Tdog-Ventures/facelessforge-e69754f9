"""Authorization for the operator-owned publishing credentials and scheduler."""
from fastapi import HTTPException


def evaluate_release_eligibility(qa_result: dict | None, qa_enabled: bool) -> dict:
    """Fail-closed release eligibility evaluation for rendered artifacts."""
    if not qa_enabled or not isinstance(qa_result, dict):
        return {
            "status": "QA_UNVERIFIED",
            "release_eligible": False,
            "qa_passes": 0,
            "reason": "VIDEO_QA_ENABLED is false or vision verifier unavailable",
            "escalation_reason": "visual_qa_disabled" if not qa_enabled else "visual_evaluator_not_configured",
        }
    passes = qa_result.get("qa_passes")
    if isinstance(passes, list):
        # run_video_qa historically returned the attempts list here; count
        # its PASS entries so a real pass is not lost to a type mismatch.
        passes = sum(1 for a in passes if isinstance(a, dict) and a.get("status") == "PASS")
    passed = (
        qa_result.get("status") == "PASS"
        and type(passes) is int
        and passes >= 1
    )
    return {
        **qa_result,
        "status": "PASS" if passed else "QA_BLOCKED",
        "release_eligible": passed,
        "qa_passes": passes if type(passes) is int and passes >= 0 else 0,
    }


def visual_qa_passed(qa: dict | None) -> bool:
    if not isinstance(qa, dict):
        return False
    passes = qa.get("qa_passes")
    if isinstance(passes, list):
        passes = sum(1 for a in passes if isinstance(a, dict) and a.get("status") == "PASS")
    return (
        qa.get("release_eligible") is True
        and qa.get("status") == "PASS"
        and type(passes) is int
        and passes >= 1
    )


def require_publishable_render(job: dict | None) -> None:
    if (
        not job or str(job.get("status", "")).lower() != "completed"
        or job.get("release_eligible") is not True
        or not visual_qa_passed(job.get("video_qa"))
    ):
        raise HTTPException(status_code=409, detail="Render is not release_eligible")


async def verified_local_render_path(db, job):
    """Resolve and verify the exact master of the approved render job."""
    import asyncio
    from pathlib import Path
    from .qa import video_hash
    from .render import STATIC_RENDERS

    require_publishable_render(job)
    project_id, job_id = job.get("project_id"), job.get("id")
    if not project_id or not job_id:
        raise HTTPException(status_code=409, detail="Render identity is missing")
    manifest = await db.release_manifests.find_one(
        {"project_id": project_id, "job_id": job_id}, {"_id": 0},
    )
    expected = (manifest or {}).get("video_hash")
    if expected:
        candidates = [STATIC_RENDERS / project_id / f"{job_id}_verify.mp4"]
        if job.get("output_path"):
            candidates.insert(0, Path(job["output_path"]))
        for path in candidates:
            try:
                if path.is_file() and await asyncio.to_thread(video_hash, path) == expected:
                    return path
            except OSError:
                continue
    raise HTTPException(status_code=409, detail="Verified render master is unavailable")


def ensure_operator(user: dict) -> None:
    if user.get('role') != 'admin':
        raise HTTPException(status_code=403, detail='Operator access required for shared publishing')


async def ensure_operator_project(project: dict) -> None:
    from .db import get_db
    owner = await get_db().users.find_one({'id': project.get('user_id')}, {'_id': 0, 'role': 1})
    ensure_operator(owner or {})
