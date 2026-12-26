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
s=once(s,'        <div className="flex items-center justify-between">','''        {canEdit && scenes.length > 0 && project?.production_mode !== "commercial_ad" && (
          <button data-testid="repair-mixed-scenes" onClick={repairMixed} disabled={repairingMixed || generating || autoAttaching}
            className="rounded-md bg-blue-600 px-3 py-2 text-sm font-semibold text-white disabled:opacity-50">
            {repairingMixed ? "Repairing…" : "Repair timeline & plan Remotion graphics"}
          </button>
        )}
        <div className="flex items-center justify-between">''')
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
q=root/'frontend/src/lib/format.js'; f=q.read_text()
a=f.index('export function sceneBudgetLabel('); b=f.index('\nexport function ',a+1)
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
