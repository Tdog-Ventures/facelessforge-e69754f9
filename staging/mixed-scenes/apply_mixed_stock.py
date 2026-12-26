"""Narrow stock-slot integration; existing carried operations retain legacy accounting."""
from pathlib import Path
import sys
p=Path(sys.argv[1])/'backend/app/routes/api.py'
s=p.read_text()
def once(s,old,new):
    if s.count(old)!=1: raise RuntimeError(f"Stock patch anchor {old[:80]!r}: {s.count(old)} matches")
    return s.replace(old,new,1)
helper='''def _mixed_stock_slots(project, scene):
    if project.get("production_mode") == "commercial_ad" or not scene.get("visual_plan"):
        return None
    from ..mixed_scene_plan import footage_slots
    return footage_slots(scene)


'''
s=once(s,'async def _attach_scene_stock(db, *, lease, project, scene, replace_existing, user, store,',helper+'async def _attach_scene_stock(db, *, lease, project, scene, replace_existing, user, store,')
s=once(s,'    needed = max(floor, math.ceil(duration / 3))\n','''    needed = max(floor, math.ceil(duration / 3))
    planned = _mixed_stock_slots(project,scene) if not carried else None
    if planned is not None:
        needed = floor = planned
        if needed == 0:
            # No provider search, credit debit, or replacement of an existing attachment.
            return {"scene_id":str(scene.get("id") or scene.get("_id")),
                    "status":"skipped","attached":0,"charged":0,"skipped":0,
                    "near_duplicates":0,"details":[],"reason":"planned_remotion_only"}
''')
# Modify commitment only after determining carried state, preserving old settlement.
a=s.index('async def _attach_scene_stock_committing(')
b=s.index('\nasync def ',a+1)
part=s[a:b]
part=once(part,'    carried_committed = False\n','''    carried_committed = False
    planned = _mixed_stock_slots(project,scene) if not carried else None
    if planned is not None:
        floor = num_needed = planned
''')
s=s[:a]+part+s[b:]
# Preflight count checks: carry count remains conservative and is charged exactly as before.
a=s.index('async def _auto_attach_under_lease(')
b=s.index('\nasync def ',a+1)
part=s[a:b]
part=once(part,'            if count > 0 and not body.replace_existing:\n','''            planned = _mixed_stock_slots(project,scene)
            if planned is not None:
                needed = planned
                if needed == 0:
                    continue
            if count > 0 and not body.replace_existing:
''')
s=s[:a]+part+s[b:]
compile(s,str(p),'exec')
p.write_text(s)
