"""Stage only. Refuse unknown route anchors; never update the database directly."""
from pathlib import Path
import sys
p=Path(sys.argv[1])/'backend/app/routes/api.py'
s=p.read_text()
a=s.index('@router.post("/projects/{project_id}/scenes/repair-timeline")')
b=s.index('\n\n@router.post(',a+1)
s=s[:a]+'''@router.post("/projects/{project_id}/scenes/repair-timeline")
async def repair_scene_timeline(project_id: str, user=Depends(get_current_user)):
    """Re-time existing scenes and create first-class graphic beats at no provider cost."""
    from .. import render as render_service
    from ..timing import TimingContract, normalize_scene_timeline
    from ..mixed_scene_plan import with_mixed_plans

    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=True)
    if user["role"] == "viewer":
        raise HTTPException(status_code=403, detail="Viewer cannot repair scene timing")
    render_lease, asset_lease = await _content_leases(db, project_id)
    try:
        async def mutate(fenced):
            fresh = await fenced.projects.find_one({"id": project_id}, {"_id": 0})
            _ensure_project_access(fresh, user, write=True)
            if await render_service.is_render_active(project_id):
                raise HTTPException(status_code=409, detail="A render is in progress.")
            script = await fenced.scripts.find_one({"project_id": project_id}, {"_id": 0})
            scenes = await fenced.scenes.find({"project_id": project_id}, {"_id": 0}).sort("scene_number", 1).to_list(500)
            if not scenes or not all(x.get("id") for x in scenes) or not revisions_match(fresh, script):
                raise HTTPException(status_code=409, detail="Current script and scene revision must match.")
            revision = _seen_revision(fresh)
            if fresh.get("scene_plan_revision") != revision or any(x.get("content_revision") != revision for x in scenes):
                raise HTTPException(status_code=409, detail="Scene revision is stale; preserve the existing draft.")
            source = " ".join(str((script or {}).get("full_script") or "").split())
            joined = " ".join(" ".join(str(x.get("narration_text") or "").split()) for x in scenes)
            if not source or source != joined:
                raise HTTPException(status_code=409, detail="Scene narration differs from the current script. Repair the script before re-timing.")
            try:
                timing = TimingContract.from_project(fresh)
                repaired = with_mixed_plans(fresh, normalize_scene_timeline(scenes, narration_frames=timing.narration_frames, fps=timing.fps))
            except (ValueError, TypeError) as exc:
                raise HTTPException(status_code=409, detail=str(exc))
            # Preserve the complete old scene records before updating in place; no asset deletion.
            await fenced.scene_timeline_backups.insert_one({"id":str(uuid.uuid4()),"project_id":project_id,"revision":revision,"created_at":_now(),"scenes": scenes})
            for scene in repaired:
                fields = ("scene_number","start_time","end_time","duration","start_frame","end_frame","duration_frames","visual_plan")
                patch = {key: scene[key] for key in fields if key in scene}
                status = await fenced.scenes.update_one(
                    {"id":scene["id"],"project_id":project_id,"content_revision":revision},
                    {"$set":{**patch,"updated_at":_now()}})
                if getattr(status,"matched_count",0) != 1:
                    raise HTTPException(status_code=409,detail="Scene revision changed; repair stopped.")
        await asset_commit.run(db, asset_lease, mutate)
    finally:
        await project_lease.release(db, asset_lease)
        await project_lease.release(db, render_lease)
    return await _attach_project_view(db, await db.projects.find_one({"id": project_id}, {"_id": 0}))
'''+s[b:]
p.write_text(s)
