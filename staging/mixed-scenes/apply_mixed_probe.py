"""Replace the editorial fixed-stock probe with a no-provider local planning inventory."""
from pathlib import Path
import sys
p=Path(sys.argv[1])/'backend/app/routes/api.py'
s=p.read_text()
a=s.index('async def _run_footage_probe(db, project_id: str, *, revise: bool = True) -> dict:')
b=s.index('    sem = asyncio.Semaphore(4)',a)
addition='''    if project and project.get("production_mode") != "commercial_ad":
        from ..mixed_scene_plan import plan_scene
        from ..scene_terms import distinct_downloadable_clips
        from ..asset_relevance import validate_selected_assets
        assets = await db.assets.find({"project_id":project_id},{"_id":0}).to_list(10000)
        rejected = {x.get("asset_id") for x in validate_selected_assets(project,scenes,assets)}
        approved = [x for x in assets if x.get("id") not in rejected]
        rows = []
        for scene in scenes:
            try:
                shots = plan_scene(scene)["shots"]
            except (ValueError,TypeError) as exc:
                rows.append({"scene_id":scene.get("id"),"scene_number":scene.get("scene_number"),
                    "duration":_get_scene_duration(scene),"verdict":"invalid_plan","reason":str(exc),
                    "planned_stock":0,"planned_remotion":0,"attached_candidates":0,"missing":0})
                continue
            stock = sum(x["kind"]=="footage" for x in shots)
            graphics = len(shots)-stock
            authentic = sum(x["requires_actual_footage"] for x in shots)
            available = distinct_downloadable_clips(approved,scene_id=scene.get("id"))
            rows.append({"scene_id":scene.get("id"),"scene_number":scene.get("scene_number"),
                "duration":_get_scene_duration(scene),"verdict":"authentic_evidence_required" if authentic else "planned",
                "planned_stock":stock,"planned_remotion":graphics,"attached_candidates":available,
                "missing":max(0,stock-available),"requires_authentic":authentic})
        blockers=[x for x in rows if x["verdict"]!="planned"]
        probe={"checked_at":_now().isoformat(),"mode":"mixed_media_plan","scenes":rows,"scenes_total":len(rows),
               "scenes_ok":len(rows)-len(blockers),"clips_needed":sum(x["planned_stock"] for x in rows),
               "planned_remotion":sum(x["planned_remotion"] for x in rows),
               "attached_candidates":sum(x["attached_candidates"] for x in rows),
               "unfilled_footage_slots":sum(x["missing"] for x in rows),
               "supported_seconds":sum(x["duration"] for x in rows if x["verdict"]=="planned"),
               "revised_scenes":0,"shortfall":blockers}
        await db.projects.update_one({"id":project_id},{"$set":{"footage_probe":probe,
            "footage_shortfall":{"scenes":blockers,"supported_seconds":probe["supported_seconds"],
                 "target_seconds":project.get("target_duration")} if blockers else None,"updated_at":_now()}})
        return probe
'''
s=s[:b]+addition+s[b:]
# Refresh the planning inventory after the fenced, no-provider timing repair.
a=s.index('async def repair_scene_timeline('); b=s.index('\n\n@router.post(',a)
part=s[a:b]
anchor='    return await _attach_project_view(db, await db.projects.find_one({"id": project_id}, {"_id": 0}))'
if part.count(anchor)!=1: raise RuntimeError("repair return anchor mismatch")
part=part.replace(anchor,'    await _run_footage_probe(db, project_id, revise=False)\n'+anchor)
s=s[:a]+part+s[b:]
compile(s,str(p),'exec');p.write_text(s)
