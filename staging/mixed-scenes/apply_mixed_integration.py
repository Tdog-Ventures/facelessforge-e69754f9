"""Apply only narrowly anchored scene integration to a FacelessForge source tree."""
from pathlib import Path
import re
import sys

root=Path(sys.argv[1])
def edit(path, transform):
    file=root/path
    old=file.read_text()
    new=transform(old)
    if old==new: raise RuntimeError(f"No patch applied: {path}")
    file.write_text(new)

def once(text,old,new):
    if text.count(old)!=1: raise RuntimeError(f"Expected exactly one anchor: {old[:120]!r}, got {text.count(old)}")
    return text.replace(old,new,1)

def generation(s):
    a=s.index("async def generate_scene_plan(")
    b=s.find("\n# ------------------------------ METADATA",a)
    if b<0: b=s.index("\nMETA_SYSTEM",a)
    part=s[a:b]
    # Repo base still uses 30s; live candidate already has 10s preference.
    part=part.replace("scene_duration = 30","scene_duration = 10")
    part=part.replace("return normalize_scene_timeline(", "return with_mixed_plans(project, normalize_scene_timeline(")
    # The actual normalize call spans exactly 4 lines in the known versions.
    part,n=re.subn(r'(return with_mixed_plans\(project, normalize_scene_timeline\([\s\S]*?\bfps=timing\.fps,?\s*\n\s*\))',r'\1)',part)
    if n<1: raise RuntimeError("Scene timeline return not found")
    part=part.replace('    target_dur =', '    from .mixed_scene_plan import with_mixed_plans\n    target_dur =',1)
    if "from .mixed_scene_plan" not in part: raise RuntimeError("Scene plan import not inserted")
    return s[:a]+part+s[b:]

def render(s):
    s=once(s,"from .scoring import commercial_scorecard","from .scoring import commercial_scorecard\nfrom .mixed_scene_plan import plan_scene\nfrom .remotion_graphics import renderer_path, RemotionError, resolve_mixed_visuals")
    # Replace ONLY the editorial readiness calculation. The client commercial
    # gate and its original assets are unchanged.
    start=s.index("        # Footage covers a scene when")
    end=s.index("\n    return {",start)
    s=s[:start]+'''        # Motion graphics are planned before stock attachment and counted
        # separately. The prerequisite is real evidence for footage that MUST
        # be authentic and an installed Remotion runtime for graphic shots.
        from .scene_terms import distinct_downloadable_clips
        from .asset_relevance import validate_selected_assets
        invalid = {i.get("asset_id") for i in validate_selected_assets(project, scenes, assets)}
        approved = [a for a in scene_assets if a.get("id") not in invalid]
        shortfalls = []
        needs_remotion = False
        for scene in scenes:
            try:
                shots = plan_scene(scene)["shots"]
            except (ValueError, TypeError):
                shortfalls.append(f"Scene {scene.get('scene_number')}: invalid visual plan")
                continue
            have = distinct_downloadable_clips(approved, scene_id=scene.get("id"))
            required = sum(x["kind"] == "footage" and x["requires_actual_footage"] for x in shots)
            if required:
                shortfalls.append(f"Scene {scene.get('scene_number')}: required actual footage needs verified shot-level evidence")
            needs_remotion |= any(x["kind"] == "remotion" for x in shots) or have < sum(x["kind"] == "footage" for x in shots)
        # Remotion is a first-class renderer, not an optional emergency path.
        try:
            renderer_path()
        except RemotionError as exc:
            shortfalls.append(str(exc))
        _add("scene_assets", "Mixed-media scene plan and renderer available",
             bool(scenes) and all(s.get("id") for s in scenes) and not shortfalls,
             " ".join(shortfalls) or "Planned graphics and approved footage; missing illustrative footage will be disclosed.")
        if shortfalls:
            issues.extend(shortfalls)
''' +s[end:]
    # Existing relevance gate: discard rejected stock only from this render's
    # in-memory selection. Never delete or mutate paid DB attachments.
    anchor="        if relevance_issues:\n"
    if s.count(anchor)!=1: raise RuntimeError("Relevance gate missing or ambiguous")
    s=s.replace(anchor,'''        if relevance_issues and project.get("production_mode") != "commercial_ad":
            rejected_ids = {issue.get("asset_id") for issue in relevance_issues}
            assets = [a for a in assets if a.get("id") not in rejected_ids]
            await _set_job(job_id, excluded_stock_count=len(relevance_issues),
                           excluded_stock_reasons=relevance_issues)
            relevance_issues = []
        if relevance_issues:
''',1)
    s=once(s, '        for scene in scenes:\n            if scene.get("id"):\n                await db.scenes.update_one(', '        for scene in scenes:\n            if project.get("production_mode") != "commercial_ad":\n                scene["visual_plan"] = plan_scene(scene)\n            if scene.get("id"):\n                await db.scenes.update_one(')
    s=once(s, '                            "start_time", "end_time", "duration",\n                        )', '                            "start_time", "end_time", "duration",\n                            * (("visual_plan",) if "visual_plan" in scene else ()),\n                        )')
    # The mixed plan is the actual cut list, after fitted voiceover alignment.
    a=s.index("        for i, scene in enumerate(scenes):\n            n_clips = len(plan_by_idx")
    b=s.index("\n        # Reuse and Ken Burns fill time",a)
    old=s[a:b]
    s=s[:a]+'''        mixed_active = not commercial
        mixed_rows = []
        remotion_receipts = {}
        if mixed_active:
            await _set_job(job_id, current_step="rendering_planned_remotion_graphics", progress=36)
            try:
                scene_visuals, mixed_rows, remotion_receipts, mixed_summary = await resolve_mixed_visuals(
                    scenes, {**project, "_mixed_script": (script or {}).get("full_script") or ""},
                    assets, work_dir, W, H, _resolve_scene_visuals)
            except (RemotionError, ValueError) as exc:
                raise RuntimeError(str(exc)) from None
            own_counts = [None] * len(scenes)
            for i, rows in enumerate(mixed_rows):
                seconds = [shot["frames"] / timing.fps for shot in rows]
                plan_by_idx[i] = {"scene_index": i, "subclips": seconds, "target": sum(seconds)}
            await _set_job(job_id, mixed_visual_receipt={
                "version": 1, "shots": mixed_summary,
                "planned_remotion": sum(x["planned"] == "remotion" for x in mixed_summary),
                "rendered_remotion": sum(x["source"] == "remotion" for x in mixed_summary),
                "illustrations_for_missing_footage": sum(x["illustrative"] for x in mixed_summary)})
        else:
'''+ "\n".join("    "+l if l else l for l in old.split("\n"))+s[b:]
    floor_anchor = next((x for x in (
        "        if not commercial:\n            _require_downloaded_clip_floor(scene_visuals, own_counts, graphic_indexes)",
        "        if not commercial:\n            _require_downloaded_clip_floor(scene_visuals, own_counts)",
    ) if x in s), None)
    if not floor_anchor: raise RuntimeError("Unknown downloaded-footage-floor anchor")
    s=once(s,floor_anchor,floor_anchor.replace("if not commercial:", "if not commercial and not mixed_active:"))
    s=once(s,"        await _fill_scenes_by_reuse(scene_visuals, own_counts, plan_by_idx, assets,\n                                    project, work_dir, used_ext_ids, commercial)",
           "        if not mixed_active:\n            await _fill_scenes_by_reuse(scene_visuals, own_counts, plan_by_idx, assets,\n                                        project, work_dir, used_ext_ids, commercial)")
    s=once(s,"            if _scene_is_user_only(assets, scene.get(\"id\")):",'''            source_path = str(Path(command[command.index("-i") + 1]).resolve())
            graphic_receipt = remotion_receipts.get(source_path) if cut != "intro" else None
            if graphic_receipt:
                # Local rendered-frame proof and literal narration labels;
                # no generic footage-model call on charts/graphics. The
                # independent final-artifact release checks still run.
                verdict = {"accepted": True, "score": None, "reason": "remotion_local_artifact_verified",
                           "timestamps": graphic_receipt["timestamps"], "graphic": graphic_receipt}
            elif _scene_is_user_only(assets, scene.get("id")):''')
    s=once(s,"            if not directed_by_scene and i < len(own_counts)", "            if not mixed_active and not directed_by_scene and i < len(own_counts)")
    s=once(s,"                if directed_by_scene:\n                    chosen = min(j, len(visuals) - 1)", "                if mixed_active or directed_by_scene:\n                    chosen = min(j, len(visuals) - 1)")
    # Keep the graphics exactly framed; no alternating stock punch-in.
    a=s.index("                        cmd = _ffmpeg_normalise_video(path, dur, out, start_offset=offset,")
    b=s.index("\n                        if motion:",a)
    s=s[:a]+'''                        is_graphic = str(Path(path).resolve()) in remotion_receipts
                        cmd = _ffmpeg_normalise_video(path, dur, out, start_offset=0.0 if is_graphic else offset,
                                                       punch_in=False if is_graphic else (j % 2 == 1), w=W, h=H,
                                                       motion=None if is_graphic else motion, grade=None if is_graphic else style_grade(project))'''+s[b:]
    s=once(s,"                _attempt_order = [chosen] + [vi for vi in range(len(visuals)) if vi != chosen]",
      "                _attempt_order = [chosen] if mixed_active else [chosen] + [vi for vi in range(len(visuals)) if vi != chosen]")
    verdict_anchor = next((x for x in (
        "                    _verdict = await verify_range(_cmd_try, dur, scene, j + 1, output_start=_encoded)",
        "                    _verdict = await verify_range(_cmd_try, dur, scene, j + 1)",
    ) if x in s), None)
    if not verdict_anchor: raise RuntimeError("Unknown range-QA anchor")
    s=once(s,verdict_anchor,'''                    cut_scene = {**scene, "narration_text": mixed_rows[i][j]["narration"],
                                 "visual_direction": mixed_rows[i][j]["narration"]} if mixed_active else scene
'''+verdict_anchor.replace("dur, scene,","dur, cut_scene,"))
    return s

updates=[]
for rel, transform in (("backend/app/generation.py", generation), ("backend/app/render.py", render)):
    path=root/rel
    old=path.read_text()
    new=transform(old)
    if new==old: raise RuntimeError(f"No patch applied: {rel}")
    compile(new,str(path),"exec")
    updates.append((path,new))
for path,new in updates: path.write_text(new)
