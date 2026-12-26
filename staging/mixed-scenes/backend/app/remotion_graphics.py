"""Render trusted, local Remotion compositions as MP4s; no provider call."""
from __future__ import annotations
import asyncio
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
from .mixed_scene_plan import MAX_HOLD_FRAMES

class RemotionError(RuntimeError):
    pass

def renderer_path() -> Path:
    configured = os.getenv("FF_REMOTION_ROOT")
    candidates = [Path(configured)] if configured else [
        Path(__file__).resolve().parents[2]/"remotion-renderer",
        Path("/app/remotion-renderer"), Path("/app/deploy/remotion-renderer"),
    ]
    root = next((p.resolve() for p in candidates if (p/"render.mjs").is_file() and (p/"node_modules/@remotion/renderer").is_dir()),None)
    if root is None or not shutil.which("node"):
        raise RemotionError("Remotion runtime not installed; graphics cannot be rendered")
    return root

def media_receipt(path: Path, job: dict) -> dict:
    """Check the exact generated file, not its source metadata alone."""
    try:
        probe=subprocess.run([os.getenv("FFPROBE_BIN","ffprobe"),"-v","error","-select_streams","v:0",
          "-count_frames","-show_entries","stream=width,height,nb_read_frames,r_frame_rate","-of","json",str(path)],
          capture_output=True, text=True, check=True, timeout=30)
        stream=json.loads(probe.stdout)["streams"][0]
        if (int(stream["width"]),int(stream["height"]),int(stream["nb_read_frames"]))!=(job["width"],job["height"],job["frames"]):
            raise RemotionError("Remotion output dimensions or frame count differ from plan")
        if stream["r_frame_rate"]!="30/1":
            raise RemotionError("Remotion output frame rate differs from plan")
        # Sample actual decoded pixels: must not be a black or frozen text card.
        hashes=[]
        for index in sorted({0,job["frames"]//2,max(0,job["frames"]-1)}):
            sample=subprocess.run([os.getenv("FFMPEG_BIN","ffmpeg"),"-v","error","-ss",str(index/30),
                "-i",str(path),"-frames:v","1","-vf","scale=160:90","-f","rawvideo","-pix_fmt","rgb24","pipe:1"],
                capture_output=True,check=True,timeout=12).stdout
            if not sample or max(sample)-min(sample)<16:
                raise RemotionError("Remotion output sample is flat or missing")
            hashes.append(hashlib.sha256(sample).hexdigest())
        if job["frames"]>=30 and len(set(hashes))<2:
            raise RemotionError("Remotion output is frozen")
        return {"engine":"remotion","artifact_sha256":hashlib.sha256(path.read_bytes()).hexdigest(),
                "frames":job["frames"],"width":job["width"],"height":job["height"],
                "timestamps":[0,round(job["frames"]/60,3),round((job["frames"]-1)/30,3)],
                "illustrative":job["illustrative"], "template":job["template"]}
    except RemotionError:
        raise
    except (OSError,subprocess.SubprocessError,ValueError,KeyError,IndexError,TypeError):
        raise RemotionError("Remotion output could not be verified") from None

def render_batch(jobs: list[dict], work_dir: Path) -> dict[str,tuple[Path,dict]]:
    if not jobs:
        return {}
    root=renderer_path()
    out=(work_dir/"remotion_shots").resolve()
    out.mkdir(parents=True,exist_ok=True)
    if not 1<=len(jobs)<=300 or len({j["id"] for j in jobs})!=len(jobs):
        raise RemotionError("Invalid Remotion render batch")
    if any(not 1<=j["frames"]<=MAX_HOLD_FRAMES for j in jobs):
        raise RemotionError("Invalid Remotion frame budget")
    request=out/"batch.json"
    request.write_text(json.dumps(jobs,ensure_ascii=False),encoding="utf-8")
    env={k:v for k,v in os.environ.items() if k in {"PATH","HOME","TMPDIR","LANG","LC_ALL","FF_REMOTION_BROWSER","LD_LIBRARY_PATH"}}
    try:
        subprocess.run(["node",str(root/"render.mjs"),str(request),str(out)],cwd=root,env=env,
                       capture_output=True,check=True,timeout=min(2400,90+45*len(jobs)))
    except (OSError,subprocess.SubprocessError):
        raise RemotionError("Local Remotion graphics render failed; no substitute was shipped") from None
    receipts={}
    for j in jobs:
        path=out/(j["id"]+".mp4")
        receipts[j["id"]]=(path,media_receipt(path,j))
    return receipts

async def resolve_mixed_visuals(scenes, project, assets, work_dir, width, height, resolve_owned):
    """Build the actual ordered sources for every scene from its planned beats."""
    from .mixed_scene_plan import plan_scene, choose_sources, graphic_job
    all_rows, jobs, used = [], [], set()
    # Existing explicit director shots may enrich matching beats, but cannot
    # override clock or replace a required authentic source with a graphic.
    directed = {}
    director = project.get("visual_director") or {}
    if director.get("enabled"):
        from .visual_director import checked_shots, DirectorError
        try:
            directed = checked_shots(director, scenes, project.get("_mixed_script") or "")
        except DirectorError:
            directed = {}
    for i,scene in enumerate(scenes):
        plan=plan_scene(scene)
        choices = {x.get("narration"):x for x in directed.get(scene.get("id"),[]) if x.get("narration")}
        for shot in plan["shots"]:
            choice=choices.get(shot["narration"])
            if choice and not shot["requires_actual_footage"] and choice.get("kind") in {"text","steps","comparison","timeline"}:
                labels=choice.get("labels") or []
                if labels and all(isinstance(x,str) and x.casefold() in shot["narration"].casefold() and len(x)<=105 for x in labels):
                    shot.update(kind="remotion",template=choice["kind"],labels=labels)
        need=sum(s["kind"]=="footage" for s in plan["shots"])
        owned=await resolve_owned(scene,assets,project,work_dir,i,max_visuals=need,
                                  used_ext_ids=used,allow_fallback=False,topup=False) if need else []
        rows=choose_sources(plan,owned,scene_number=int(scene.get("scene_number") or i+1))
        for shot in rows:
            if shot["source"]=="remotion":
                gid=f"s{i:03d}-b{shot['index']:03d}"
                shot["graphic_id"]=gid
                jobs.append(graphic_job(shot,id=gid,width=width,height=height))
        all_rows.append(rows)
    rendered=await asyncio.to_thread(render_batch,jobs,Path(work_dir))
    visuals, receipts, summary = [], {}, []
    for i,(scene,rows) in enumerate(zip(scenes,all_rows)):
        ordered=[]
        for shot in rows:
            if shot["source"]=="remotion":
                path,receipt=rendered[shot["graphic_id"]]
                receipts[str(path.resolve())]=receipt
                ordered.append((path,"video"))
            else:
                ordered.append(shot["asset"])
            summary.append({"scene_number":scene.get("scene_number"),"shot":shot["index"]+1,
                            "planned":shot["kind"],"source":shot["source"],
                            "frames":shot["frames"],"illustrative":shot["illustrative"],
                            "template":shot["template"] if shot["source"]=="remotion" else None})
        visuals.append((ordered,scene))
    return visuals, all_rows, receipts, summary
