"""UI transform for known source layout. Fail on any unrecognised anchor."""
from pathlib import Path
import sys
root=Path(sys.argv[1])
def once(s,o,n):
    if s.count(o)!=1: raise RuntimeError(f"UI anchor mismatch {o[:80]!r}: {s.count(o)}")
    return s.replace(o,n,1)
p=root/'frontend/src/components/ScenePlanner.jsx'
s=p.read_text()
s=once(s,'  const [generating, setGenerating] = useState(false);','''  const [generating, setGenerating] = useState(false);
  const [repairingMixed, setRepairingMixed] = useState(false);
  const repairMixed = async () => {
    setRepairingMixed(true);
    try {
      const { data } = await api.post(`/projects/${projectId}/scenes/repair-timeline`);
      onChange(data);
      setInnerProject(data.project || project);
      toast.success("Scene timing and mixed-media plan repaired");
    } catch (err) {
      toast.error(err.response?.data?.detail || "Scene repair refused; existing scenes were kept");
    } finally {
      setRepairingMixed(false);
    }
  };''')
header_anchor = '        <div className="flex items-center justify-between">\n          <div className="font-mono text-[11px]'
if s.count(header_anchor)!=1: raise RuntimeError("Unknown scene toolbar")
s=once(s,header_anchor,'''        {canEdit && scenes.length > 0 && project?.production_mode !== "commercial_ad" && (
          <button data-testid="repair-mixed-scenes" onClick={repairMixed} disabled={repairingMixed || generating || autoAttaching}
            className="rounded-md bg-blue-600 px-3 py-2 text-sm font-semibold text-white disabled:opacity-50">
            {repairingMixed ? "Repairing…" : "Repair timeline & plan Remotion graphics"}
          </button>
        )}
        <div className="flex items-center justify-between">
          <div className="font-mono text-[11px]''')
s=once(s,'                      <div className="text-[var(--ff-text)] mb-1">{s.visual_direction}</div>','''                      <div className="text-[var(--ff-text)] mb-1">{s.visual_direction}</div>
                      {s.visual_plan?.shots?.length > 0 && (
                        <ol className="mt-2 space-y-1" aria-label="Planned visual shots">
                          {s.visual_plan.shots.map(shot => (
                            <li key={shot.index} className="text-xs">
                              <span className={shot.kind === "remotion" ? "text-cyan-300 font-semibold" : "text-[var(--ff-text-muted)]"}>
                                {shot.kind === "remotion" ? `Remotion · ${shot.template}` : "Footage · planned"}
                              </span> · {(shot.frames / 30).toFixed(1)}s
                              {shot.requires_actual_footage && " · authentic source required"}
                            </li>
                          ))}
                        </ol>
                      )}''')
s=s.replace('Expected scene count is ceil((target − intro) / 30). Intro is 2.5s for editorial videos.', 'The frame-exact narration timeline must match the duration budget.')
s=s.replace('scene count differs from the duration budget','timeline differs from the duration budget')
s=s.replace('                scenes,\n              });','                scenes,\n                timing: innerProject?.timing || project?.timing,\n              });',1)
# Current live source uses inline timeline rather than sceneBudgetLabel.
if 'const expected = Math.ceil(total / 10);' in s:
    s=once(s,'const expected = Math.ceil(total / 10);','const narrationBudget = innerProject?.timing?.narration_seconds ?? project?.timing?.narration_seconds ?? (total - ((project?.production_mode === "commercial_ad") ? 0 : 2.5));')
    s=once(s,'const mismatch = actual !== expected && actual > 0;','const end = Number(scenes[actual - 1]?.end_time || 0); const summed = scenes.reduce((sum, row) => sum + Number(row.duration || 0), 0); const mismatch = actual > 0 && (Math.abs(end - narrationBudget) > 0.035 || Math.abs(summed - narrationBudget) > 0.035);')
    s=once(s,'Total: {total}s = {expected} × 10s · {actual} scenes · {totalStr}', 'Target: {total}s · narration {narrationBudget}s · {actual} scenes · timeline {totalStr}')
    s=s.replace('title={`Scenes are 10 seconds: ceil(${innerProject?.target_duration || project?.target_duration || 0}s / 10s)`}', 'title="Exact narration timing, independent of scene count"')
if 'scenes have enough footage' in s:
    s=once(s,'`${probe.scenes_ok} of ${probe.scenes_total} scenes have enough footage · needs ${probe.clips_needed} clips`', 'probe.mode === "mixed_media_plan" ? `${probe.planned_remotion} planned Remotion shots · ${probe.clips_needed} planned footage slots · ${probe.attached_candidates} relevant attachment candidates · ${probe.unfilled_footage_slots} unfilled slots (illustrations where appropriate)` : "Old stock-only coverage — repair scene timing and plan graphics"')
    s=s.replace('Footage check</div>','Mixed-media plan</div>').replace('Plan script + scenes + footage','Plan script + scenes + graphics + footage')
    s=s.replace('Not enough footage yet — rendering is paused so your video is never padded with repeats.','A visual plan or required authentic source needs review.')
    s=s.replace('{r.candidates} of 3 clips found (short {r.missing})','{r.reason || r.verdict || "Required footage evidence unavailable"}')
    # Old stock-only probe may not shorten a mixed scene timeline.
    s=s.replace('<button onClick={shortenToFootage}', '<button disabled={probe?.mode === "mixed_media_plan"} onClick={shortenToFootage}')
q=root/'frontend/src/lib/format.js'; f=q.read_text()
a=f.find('export function sceneBudgetLabel(')
if a>=0:
 b=f.index('\nexport function ',a+1)
 f=f[:a]+'''export function sceneBudgetLabel({ targetDuration = 0, productionMode, scenes = [], timing }) {
  const target = Number(targetDuration) || 0;
  const intro = timing?.intro_seconds ?? (productionMode === "commercial_ad" ? 0 : 2.5);
  const narrationBudget = timing?.narration_seconds ?? Math.max(0, target - intro);
  const actual = scenes.length;
  const lastEnd = actual ? Number(scenes[actual - 1].end_time) || 0 : 0;
  const summed = scenes.reduce((sum, scene) => sum + (Number(scene.duration) || 0), 0);
  const tolerance = 1/30 + 0.001;
  const mismatch = actual > 0 && (Math.abs(lastEnd-narrationBudget)>tolerance || Math.abs(summed-narrationBudget)>tolerance);
  const shots = scenes.flatMap(scene => scene.visual_plan?.shots || []);
  const remotion = shots.filter(s => s.kind === "remotion").length;
  const text = `target ${target}s · narration ${narrationBudget}s · ${actual} scenes · ends ${formatDuration(lastEnd)} · ${shots.length ? `${remotion} planned Remotion / ${shots.length-remotion} footage shots` : "mixed plan not yet generated"}`;
  return {text,mismatch,actual,narrationBudget};
}
'''+f[b:]
p.write_text(s); q.write_text(f)
