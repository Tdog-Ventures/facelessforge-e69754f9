"""Zero-provider maintenance for the deployed mixed-scenes release.
Run inside the live FacelessForge container, with an offline, acknowledged
database backup. Default is read-only audit; --apply uses the existing fenced route.
No provider calls, renders, downloads, or publication. Never alter old MP4 files.
"""
from __future__ import annotations
import argparse, asyncio, collections, hashlib, json, os, pathlib, subprocess, sys
from datetime import datetime, timezone
from motor.motor_asyncio import AsyncIOMotorClient
from app import render, paid_egress
from app.routes import api
from app.timing import TimingContract, normalize_scene_timeline
from app.mixed_scene_plan import plan_scene, with_mixed_plans, MAX_HOLD_FRAMES

FIELDS=("scene_number","start_frame","end_frame","duration_frames","start_time","end_time","duration","visual_plan")
def guard():
    assert not paid_egress.armed(), "Paid egress armed"
    for name in ("FF_PAID_EGRESS_ARMED","FF_ALLOW_PAID_API_CALLS","DECISION_JUDGE_SHADOW"):
        assert os.environ.get(name)=="0", name+" not explicitly paused"
    assert os.environ.get("FORGE_SCHEDULER_ENABLED")=="false", "Scheduler not paused"
def stable_hash(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,default=str).encode()).hexdigest()
def words(s): return " ".join(str(s or "").split())
def check_clock(scenes, timing):
    cursor=0
    for i,s in enumerate(scenes,1):
        a,b,n=s.get("start_frame"),s.get("end_frame"),s.get("duration_frames")
        if any(type(v) is not int for v in (a,b,n)) or s.get("scene_number")!=i or a!=cursor or b!=a+n or n<=0: return False
        for k,expected in (("start_time",a/timing.fps),("end_time",b/timing.fps),("duration",n/timing.fps)):
            if not isinstance(s.get(k),(int,float)) or abs(s[k]-expected)>0.000002: return False
        cursor=b
    return cursor==timing.narration_frames
def check_plan(scenes):
    try: return all(s.get("visual_plan")==plan_scene(s) for s in scenes)
    except (ValueError,TypeError,OverflowError): return False
def classify(project,script,scenes):
    if not project.get("target_duration"): return "missing_target",None
    if project.get("production_mode")=="commercial_ad": return "commercial_separate",None
    if not script: return "missing_script",None
    if not scenes: return "missing_scenes",None
    if len(scenes)>500 or any(not s.get("id") for s in scenes) or len({s["id"] for s in scenes})!=len(scenes): return "invalid_scene_ids_or_count",None
    if not api.revisions_match(project,script): return "stale_script_revision",None
    rev=api._seen_revision(project)
    if project.get("scene_plan_revision")!=rev or any(s.get("content_revision")!=rev for s in scenes): return "stale_scene_revision",None
    if not words(script.get("full_script")) or words(script.get("full_script"))!=" ".join(words(s.get("narration_text")) for s in scenes): return "narration_mismatch",None
    try:
        timing=TimingContract.from_project(project)
        if check_clock(scenes,timing):
            if check_plan(scenes): return "already_current",None
            # Preserve existing frame-accurate/voice-aligned timings. No weighted retime.
            proposed=with_mixed_plans(project,scenes)
            weighted=with_mixed_plans(project,normalize_scene_timeline(scenes,narration_frames=timing.narration_frames,fps=timing.fps))
            if any(any(a[k]!=b[k] for k in FIELDS[:-1]) for a,b in zip(proposed,weighted)): return "valid_clock_preserve_alignment",None
        else: proposed=with_mixed_plans(project,normalize_scene_timeline(scenes,narration_frames=timing.narration_frames,fps=timing.fps))
        assert check_clock(proposed,timing) and check_plan(proposed)
        return "eligible",proposed
    except (ValueError,TypeError,OverflowError,AssertionError,KeyError): return "invalid_timing_or_plan",None

async def main(opts):
    guard()
    uri=os.environ["MONGO_URL"]; name=os.environ["DB_NAME"]
    from urllib.parse import urlparse
    assert urlparse(uri).hostname=="ff-continuity-mongo" and name=="facelessforge", "Unexpected database"
    client=AsyncIOMotorClient(uri,serverSelectionTimeoutMS=5000)
    db=client[name]; api.get_db=lambda:db; render.get_db=lambda:db
    await client.admin.command("ping")
    user=await db.users.find_one({"email":"tdogga14@gmail.com"},{"_id":0,"id":1,"role":1})
    assert user and user.get("id") and user.get("role") not in (None,"viewer"), "Expected authorised owner unavailable"
    projects=await db.projects.find({"user_id":user["id"]},{"_id":0}).to_list(None)
    assert projects, "No owned projects"
    before_count=await db.projects.count_documents({})
    assets_count=await db.assets.count_documents({})
    report={"mode":"apply" if opts.apply else "audit","at":datetime.now(timezone.utc).isoformat(),"total_projects":before_count,"owned_projects":len(projects),"rows":[],"jobs":[]}
    if opts.apply:
        assert opts.backup_sha and len(opts.backup_sha)==64 and all(c in "0123456789abcdef" for c in opts.backup_sha),"Verified archive SHA required"
        report["backup_sha256"]=opts.backup_sha
    for p in projects:
        guard()
        pid=p["id"]
        scenes=await db.scenes.find({"project_id":pid},{"_id":0}).sort("scene_number",1).to_list(None)
        script=await db.scripts.find_one({"project_id":pid},{"_id":0})
        state,proposed=classify(p,script,scenes)
        if await render.is_render_active(pid): state="active_render"
        row={"id":pid,"title":p.get("title") or p.get("name") or p.get("topic"),"status_before":p.get("status"),"scene_count":len(scenes),"before_hash":stable_hash(scenes),"classification":state}
        if state=="eligible":
            row.update({"target":p["target_duration"],"old_end":scenes[-1].get("end_time"),"new_end":proposed[-1]["end_time"],"planned_remotion":sum(s["kind"]=="remotion" for x in proposed for s in x["visual_plan"]["shots"]),"planned_footage":sum(s["kind"]=="footage" for x in proposed for s in x["visual_plan"]["shots"]),"authentic_required":sum(s["requires_actual_footage"] for x in proposed for s in x["visual_plan"]["shots"])})
            if opts.apply:
                assets0=await db.assets.count_documents({"project_id":pid})
                old_backups=await db.scene_timeline_backups.count_documents({"project_id":pid})
                old_jobs=stable_hash(await db.render_jobs.find({"project_id":pid},{"_id":0}).sort("id",1).to_list(None))
                try:
                    await api.repair_scene_timeline(pid,user)
                except Exception as e:
                    row["route_error"]=type(e).__name__+":"+str(getattr(e,"detail","operation exception"))[:200]
                after=await db.scenes.find({"project_id":pid},{"_id":0}).sort("scene_number",1).to_list(None)
                backup=await db.scene_timeline_backups.find_one({"project_id":pid},{"_id":0},sort=[("created_at",-1),("_id",-1)])
                guards_ok=(await db.scene_timeline_backups.count_documents({"project_id":pid})==old_backups+1 and backup and stable_hash(backup.get("scenes"))==stable_hash(scenes) and [s["id"] for s in after]==[s["id"] for s in scenes] and [s.get("narration_text") for s in after]==[s.get("narration_text") for s in scenes] and await db.assets.count_documents({"project_id":pid})==assets0 and stable_hash(await db.render_jobs.find({"project_id":pid},{"_id":0}).sort("id",1).to_list(None))==old_jobs and stable_hash(await db.scripts.find_one({"project_id":pid},{"_id":0}))==stable_hash(script) and check_clock(after,TimingContract.from_project(p)) and check_plan(after))
                if guards_ok:
                    row["classification"]="repaired"; row["after_hash"]=stable_hash(after); row["backup_id"]=backup["id"]
                    probe=(await db.projects.find_one({"id":pid},{"footage_probe":1})).get("footage_probe") or {}
                    row["probe_mode"]=probe.get("mode"); row["unfilled_footage_slots"]=probe.get("unfilled_footage_slots")
                else:
                    row["classification"]="repair_not_verified"; report["rows"].append(row)
                    print(json.dumps(report,default=str)); raise RuntimeError("Stop batch: repair verification failed")
        report["rows"].append(row)
        # All existing completed exports; each job has its own evidence, not current draft timing.
        for j in await db.render_jobs.find({"project_id":pid,"status":"completed"},{"_id":0}).to_list(None):
            f=j.get("output_path")
            # only known local static paths; never fetch URL
            path=None
            if f and isinstance(f,str):
                candidate=pathlib.Path(f).resolve()
                roots=[pathlib.Path(x).resolve() for x in ("/app/backend/static/renders","/app/deploy/backend/static/renders","/media/ff-renders")]
                if any(candidate.is_relative_to(r) for r in roots) and candidate.is_file() and candidate.suffix.lower()==".mp4": path=str(candidate)
            qa=j.get("video_qa") or {}
            vf=j.get("verification") or {}
            if not isinstance(qa,dict): qa={}
            if not isinstance(vf,dict): vf={}
            report["jobs"].append({"project_id":pid,"title":row["title"],"job_id":j.get("id"),"path":path,"stored_duration":j.get("duration"),"target":(j.get("requested_format") or {}).get("duration") if isinstance(j.get("requested_format"),dict) else None,"stored_qa_status":qa.get("status"),"stored_release_eligible":j.get("release_eligible"),"stored_technical_pass":vf.get("overall_passed"),"artifact_status":"local" if path else "missing_local_file"})
    guard()
    assert await db.projects.count_documents({})==before_count and await db.assets.count_documents({})==assets_count
    report["summary"]=dict(collections.Counter(r["classification"] for r in report["rows"]))
    report["job_summary"]=dict(collections.Counter(j["artifact_status"] for j in report["jobs"]))
    print(json.dumps(report,default=str))
    client.close()

if __name__=="__main__":
    parser=argparse.ArgumentParser();parser.add_argument("--apply",action="store_true");parser.add_argument("--backup-sha")
    asyncio.run(main(parser.parse_args()))
