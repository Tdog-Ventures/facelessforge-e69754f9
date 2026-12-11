import React, { useEffect, useState } from "react";
import { toast } from "sonner";
import { Play, Loader2, Film } from "lucide-react";
import { api, formatApiError, API } from "../lib/api";
import { renderCreditCost } from "../lib/credits";
import {
  ACTIVE_RENDER_STATES as ACTIVE_STATES, checkRenderConflict, listRenderJobs, normalizeRenderJob,
  reconnectRender, shouldReconnectRender,
} from "../lib/renderJobs";
import PrereqChecklist from "./render/PrereqChecklist";
import RenderPreviewCards from "./render/RenderPreviewCards";
import JobStatusCard from "./render/JobStatusCard";
import LastTerminalNotice from "./render/LastTerminalNotice";
import JobHistory from "./render/JobHistory";
import VoiceStylePicker from "./voiceover/VoiceStylePicker";
import MusicPanel from "./MusicPanel";

const TERMINAL = new Set(["completed", "failed", "cancelled"]);
// Only completed jobs deserve the full status card (they show the player +
// download). In-progress jobs also show it. Cancelled / failed get a calm
// banner instead (see LastTerminalNotice) and live in the history list.
const PROMOTABLE = new Set([...ACTIVE_STATES, "completed"]);
function usablePreflight(data) {
  return Boolean(data)
    && typeof data === "object"
    && !Array.isArray(data)
    && typeof data.ok === "boolean"
    && Array.isArray(data.checklist);
}

export default function RenderPanel({
  projectId, project, script, scenes, metadata, assets, timing, canEdit, onChange,
}) {
  const [preflight, setPreflight] = useState(null);
  const [preflightStale, setPreflightStale] = useState(false);
  const [loadError, setLoadError] = useState(null);
  const [jobsWarning, setJobsWarning] = useState(null);
  const [jobsKnown, setJobsKnown] = useState(false);
  const [jobs, setJobs] = useState([]);
  const [activeJob, setActiveJob] = useState(null);
  const [starting, setStarting] = useState(false);
  const [startError, setStartError] = useState(null);
  const [cancelling, setCancelling] = useState(false);
  const [fitting, setFitting] = useState(false);
  const [creditState, setCreditState] = useState({ status: "loading", remaining: 0, unmetered: false });
  const [voiceStyle, setVoiceStyle] = useState(project?.voice_style || project?.voice_id || "narrator");
  const [burnSubtitles, setBurnSubtitles] = useState(false);
  // was: aspect_ratio: "9:16"
  const [aspect, setAspect] = useState(project?.aspect_ratio || "9:16");

  useEffect(() => {
    if (project?.voice_style || project?.voice_id) setVoiceStyle(project.voice_style || project.voice_id);
    if (project?.aspect_ratio) setAspect(project.aspect_ratio);
    if (typeof project?.burn_subtitles === "boolean") setBurnSubtitles(project.burn_subtitles);
  }, [project?.voice_style, project?.voice_id, project?.aspect_ratio, project?.burn_subtitles]);

  const loadCredits = async () => {
    try {
      const res = await api.get("/billing/credits", { timeout: 15000 });
      const data = res?.data;
      const unmetered = data?.operator_unmetered === true;
      const remaining = Number(data?.remaining ?? data?.credits);
      if (!unmetered && !Number.isFinite(remaining)) {
        setCreditState({ status: "unavailable", remaining: 0, unmetered: false });
        return;
      }
      setCreditState({
        status: "ready",
        remaining: Number.isFinite(remaining) ? remaining : 0,
        unmetered,
      });
    } catch {
      setCreditState({ status: "unavailable", remaining: 0, unmetered: false });
    }
  };

  const refreshAll = async () => {
    setJobsWarning(null);
    const refreshReadiness = async () => {
      try {
        const { data } = await api.get(`/projects/${projectId}/render/preflight`, { timeout: 15000 });
        if (!usablePreflight(data)) throw new Error("Render preflight returned an unusable response.");
        setPreflight(data);
        setPreflightStale(false);
        setLoadError(null);
      } catch (err) {
        const status = err.response?.status;
        const message = err.response?.data?.detail ? formatApiError(err.response.data.detail) : err.message;
        setLoadError(status ? `${message} (HTTP ${status})` : message);
        setPreflightStale(true);
      }
    };
    const refreshJobs = async () => {
      try {
        const history = await listRenderJobs(projectId);
        setJobs(history);
        const active = history.find((job) => ACTIVE_STATES.has(job.status));
        const latest = history[0];
        setActiveJob(active || (PROMOTABLE.has(latest?.status) ? latest : null));
        setJobsKnown(true);
      } catch (err) {
        const status = err.response?.status;
        const message = err.response?.data?.detail ? formatApiError(err.response.data.detail) : err.message;
        // Preserve the status card when the history request fails.
        setJobsKnown(false);
        setJobsWarning(`Render history did not load. ${status ? `${message} (HTTP ${status})` : message}`);
      }
    };
    await Promise.all([refreshReadiness(), refreshJobs(), loadCredits()]);
  };

  useEffect(() => {
    refreshAll();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId]);

  // Keep status reads short and sequential so a slow gateway cannot pile up requests.
  const activeJobId = ACTIVE_STATES.has(activeJob?.status) ? activeJob.id : null;
  useEffect(() => {
    if (!activeJobId) return;
    let stopped = false;
    let timer;
    const poll = async () => {
      try {
        const { data } = await api.get(`/projects/${projectId}/render/jobs/${activeJobId}`, { timeout: 10000 });
        if (stopped) return;
        const job = normalizeRenderJob(data);
        if (TERMINAL.has(job.status)) {
          setJobs((history) => [job, ...history.filter((item) => item.id !== job.id)]);
          setActiveJob(PROMOTABLE.has(job.status) ? job : null);
          if (job.status === "completed") {
            toast.success("Render complete", { description: "MP4 ready below." });
          } else if (job.status === "failed") {
            toast.error("Render failed", { description: job.error_message || "Unknown error" });
          } else {
            toast("Render cancelled");
          }
          void refreshAll();
          void refreshProject();
          return;
        }
        setActiveJob(job);
      } catch {
        // Continue polling the same job after a transient connection error.
      }
      if (!stopped) timer = setTimeout(poll, 2500);
    };
    timer = setTimeout(poll, 2500);
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId, activeJobId]);

  const refreshProject = async () => {
    try {
      const { data } = await api.get(`/projects/${projectId}`, { timeout: 15000 });
      onChange(data);
    } catch {
      // The status card can show the completed job without this refresh.
    }
  };

  const getAudioDuration = (url) => new Promise((resolve) => {
    if (!url) return resolve(0);
    const audio = new Audio();
    audio.preload = "metadata";
    audio.onloadedmetadata = () => resolve(audio.duration || 0);
    audio.onerror = () => resolve(0);
    audio.src = url;
    setTimeout(() => resolve(0), 5000);
  });

  const renderCost = renderCreditCost(project?.target_duration);

  const creditsAllow = creditState.status === "ready"
    && (creditState.unmetered || creditState.remaining >= renderCost);

  const showRecoveredJob = async (recovered) => {
    const { job, jobs: recoveredJobs } = recovered;
    setJobs(recoveredJobs);
    setActiveJob(PROMOTABLE.has(job.status) ? job : null);
    setJobsKnown(true);
    setJobsWarning(null);
    setStartError(null);
    toast.success("Reconnected to render", { description: `Current status: ${job.status}.` });
    if (TERMINAL.has(job.status)) void refreshProject();
    await loadCredits();
  };

  const start = async () => {
    if (!creditsAllow) {
      const description = creditState.status === "ready"
        ? `${renderCost} credits required, ${creditState.remaining} remaining.`
        : "Credit balance did not load. Render stays off.";
      toast.error("Render stays off", { description });
      return;
    }
    setStarting(true);
    setStartError(null);
    // Pre-render validation: VO vs scenes total mismatch
    try {
      const voAssets = (assets || []).filter(a => a.asset_type === "voiceover_audio" && a.status !== "rejected");
      const fullVO = voAssets.find(a => !a.scene_id && a.id === project.selected_voiceover_asset_id);
      let voDuration = 0;
      if (fullVO?.duration) voDuration = parseFloat(fullVO.duration);
      else if (voAssets.filter(a => a.scene_id).length > 0) {
        const byScene = {};
        voAssets.filter(a => a.scene_id).forEach(v => {
          if (!byScene[v.scene_id] || String(v.created_at) > String(byScene[v.scene_id].created_at)) byScene[v.scene_id] = v;
        });
        voDuration = Object.values(byScene).reduce((sum, v) => sum + parseFloat(v.duration || 0), 0);
        // If duration not in asset, try to probe via audio element
        if (!voDuration) {
          for (const v of Object.values(byScene)) {
            // eslint-disable-next-line no-await-in-loop
            const d = await getAudioDuration(v.preview_url || v.url);
            voDuration += d;
          }
        }
      } else if (fullVO?.preview_url) {
        voDuration = await getAudioDuration(fullVO.preview_url);
      }
      const scenesTotal = (scenes || []).reduce((sum, s) => sum + parseFloat(s.duration || 30), 0);
      const target = parseInt(project?.target_duration || 0, 10);
      const mismatch = Math.abs(voDuration - scenesTotal);
      if (voDuration && scenesTotal && mismatch > 5) {
        // VO is master: backend _build_subclip_plan() scales video to VO
        // exactly (render.py). Warn only — do not block. Video will match VO.
        toast.warning("Stored scene timing differs from the voiceover", {
          description: `Selected target ${target}s stays in charge. Voiceover ${voDuration.toFixed(1)}s, stored scenes ${scenesTotal.toFixed(1)}s. Render fits narration to that target.`,
          duration: 8000,
        });
        console.warn("[Render] Stored scene timing differs from the voiceover", { target, voDuration, scenesTotal, mismatch, projectId });
      }
    } catch (e) {
      console.warn("[Render] Preflight validation failed", e);
    }
    try {
      const { data } = await api.post(`/projects/${projectId}/render/start`, { voice_style: voiceStyle, voice_id: voiceStyle, burn_subtitles: burnSubtitles, aspect_ratio: aspect });
      const job = normalizeRenderJob(data);
      setActiveJob(job);
      setJobs((history) => [job, ...history.filter((item) => item.id !== job.id)]);
      toast.success("Render queued");
      await loadCredits();
    } catch (err) {
      if (err.response?.status === 409) {
        try {
          const found = await checkRenderConflict(projectId, jobs);
          if (found?.job) {
            await showRecoveredJob(found);
            return;
          }
        } catch {
          // One status read failed. The 409 detail is the refusal.
        }
        setJobsKnown(true);
        setJobsWarning(null);
        const message = formatApiError(err.response?.data?.detail);
        setStartError(message);
        toast.error(message);
        return;
      }
      if (shouldReconnectRender(err)) {
        setJobsKnown(false);
        setJobsWarning("Reconnecting to check whether the render was queued…");
        const recovered = await reconnectRender(projectId, jobs);
        if (recovered) {
          await showRecoveredJob(recovered);
        } else {
          setJobsWarning("Render start is unconfirmed. Check status before starting another render.");
        }
        return;
      }
      const detail = err.response?.data?.detail;
      const msg = typeof detail === "object" ? JSON.stringify(detail) : String(detail || err.message);
      console.error("[Render] Start failed", err, detail, err.stack);
      if (err.response?.status === 402) {
        const remaining = typeof detail === "object" && detail != null && detail.remaining != null
          ? Number(detail.remaining)
          : null;
        toast.error("Render stays off", {
          description: remaining == null || !Number.isFinite(remaining)
            ? `${renderCost} credits required.`
            : `${renderCost} credits required, ${remaining} remaining.`,
        });
        if (remaining == null || !Number.isFinite(remaining)) {
          setCreditState({ status: "unavailable", remaining: 0, unmetered: false });
        } else {
          setCreditState({ status: "ready", remaining, unmetered: false });
        }
      } else if (typeof detail === "object" && detail?.issues) {
        const footage = detail.issues.filter((item) => String(item).includes("required distinct clips"));
        if (footage.length) {
          const footageText = footage.join(" ");
          setStartError(footageText);
          toast.error("Not enough footage", { description: footageText });
        }
        const other = detail.issues.filter((item) => !String(item).includes("required distinct clips"));
        if (other.length) {
          toast.error("Cannot start render", { description: other.join(" · ") });
        }
        if (Array.isArray(detail.checklist)) {
          setPreflight({ ok: false, issues: detail.issues, checklist: detail.checklist });
          setPreflightStale(false);
        }
      } else {
        toast.error("Start failed: something went wrong please try again", { description: formatApiError(detail) || err.message + ` | ${msg}` });
      }
      // Surface server logs
      try {
        const pre = await api.get(`/projects/${projectId}/render/preflight`);
        console.log("[Render] Preflight", pre.data);
        if (!pre.data.ok) toast.error(`Preflight: ${pre.data.issues?.join(", ")}`);
      } catch {}
    } finally {
      setStarting(false);
    }
  };

  const cancel = async () => {
    if (!activeJob) return;
    setCancelling(true);
    try {
      await api.post(`/projects/${projectId}/render/jobs/${activeJob.id}/cancel`);
      toast("Cancelling…");
    } catch (err) {
      toast.error("Cancel failed", { description: formatApiError(err.response?.data?.detail) || err.message });
    } finally {
      setCancelling(false);
    }
  };

  const creditsAllowNow = creditState.status === "ready"
    && (creditState.unmetered || creditState.remaining >= renderCost);
  const canRender = preflight?.ok && !preflightStale && jobsKnown && !ACTIVE_STATES.has(String(activeJob?.status || "").toLowerCase() || "") && creditsAllowNow;
  const footageItem = (preflight?.checklist || []).find((item) => item.key === "scene_assets" && item.ok === false);
  const footageMessage = footageItem?.hint || (preflight?.issues || []).filter((item) => String(item).includes("required distinct clips")).join(" ");
  const completed = String(activeJob?.status || "").toLowerCase() === "completed";
  const inProgress = activeJob && ACTIVE_STATES.has(String(activeJob.status || "").toLowerCase());
  const creditStop = inProgress
    ? ""
    : creditState.status === "loading"
      ? "Checking credits…"
      : creditState.status !== "ready"
        ? "Credit balance did not load. Render stays off."
        : !creditsAllowNow
          ? `${renderCost} credits required, ${creditState.remaining} remaining. Render stays off.`
          : "";

  const selectedThumbnail = (assets || []).find(
    (a) => a.id === project.selected_thumbnail_asset_id && a.asset_type === "generated_thumbnail"
  );
  const selectedVoice = (assets || []).find(
    (a) => a.id === project.selected_voiceover_asset_id && a.asset_type === "voiceover_audio"
  );

  const jobCard = activeJob && (
    <JobStatusCard
      job={activeJob}
      project={project}
      selectedThumbnail={selectedThumbnail}
      canEdit={canEdit}
      cancelling={cancelling}
      starting={starting}
      onCancel={cancel}
      onRetry={start}
      retryDisabled={!canRender}
      downloadUrl={`${API}/projects/${projectId}/render/jobs/${activeJob.id}/download`}
    />
  );

  if (!preflight || (preflightStale && !usablePreflight(preflight))) {
    if (loadError) {
      return (
        <div className="p-8 space-y-3" data-testid="render-load-error">
          {jobCard}
          <p className="text-sm text-[var(--ff-text)]">Could not load render readiness.</p>
          <p className="font-mono text-xs text-[var(--ff-text-muted)]">{loadError}</p>
          <button
            type="button"
            data-testid="render-retry"
            onClick={refreshAll}
            className="font-mono text-[10px] uppercase tracking-widest border border-[var(--ff-input-border)] px-3 py-2 text-[var(--ff-text)] hover:border-[#00E5FF] hover:text-[#00E5FF]"
          >
            Retry
          </button>
        </div>
      );
    }
    return (
      <div className="space-y-3">
        {jobCard}
        <p className="p-8 text-sm text-[var(--ff-text-muted)] font-mono">Loading render readiness…</p>
      </div>
    );
  }

  return (
    <div className="space-y-6">
      {timing && (
        <div className="border border-[#00E5FF]/30 bg-[#00E5FF]/5 rounded-sm p-4" data-testid="timing-contract">
          <div className="font-mono text-[10px] uppercase tracking-widest text-[#00E5FF] mb-3">
            Selected duration controls the final video
          </div>
          <div className="grid grid-cols-2 md:grid-cols-4 gap-3 text-sm">
            <div><span className="block text-[var(--ff-text-muted)] text-xs">Final</span>{Number(timing.target_seconds).toFixed(1)}s</div>
            <div><span className="block text-[var(--ff-text-muted)] text-xs">Intro</span>{Number(timing.intro_seconds).toFixed(1)}s</div>
            <div><span className="block text-[var(--ff-text-muted)] text-xs">Narration + scenes</span>{Number(timing.narration_seconds).toFixed(1)}s</div>
            <div><span className="block text-[var(--ff-text-muted)] text-xs">Voiceover</span>{timing.voiceover_seconds ? `${Number(timing.voiceover_seconds).toFixed(1)}s` : "Not generated"}</div>
          </div>
          {(!timing.scenes_match || timing.voiceover_action === "rebuild") && (
            <p className="font-mono text-[10px] text-amber-300 mt-3">
              {!timing.scenes_match && <>Stored scene timing will be repaired to {Number(timing.narration_seconds).toFixed(1)}s. </>}
              {timing.voiceover_action === "rebuild" && "Regenerate the script and voiceover before rendering."}
            </p>
          )}
          {timing.voiceover_action === "tempo_fit" && (
            <p className="font-mono text-[10px] text-[var(--ff-text-muted)] mt-3">
              Voiceover is within 5% and will be tempo-fitted to the narration budget.
            </p>
          )}
        </div>
      )}
      {(loadError || preflightStale) && (
        <div className="border border-[#FF3366]/40 bg-[#FF3366]/10 text-[var(--ff-text)] text-sm px-4 py-3 rounded-sm" data-testid="render-stale-warning">
          Render readiness is out of date. {loadError || "Refresh before starting a render."}
          <button type="button" onClick={refreshAll} className="ml-3 underline">Retry</button>
        </div>
      )}
      {jobsWarning && (
        <div className="border border-amber-500/40 bg-amber-500/10 text-amber-200 text-sm px-4 py-3 rounded-sm" data-testid="render-jobs-warning">
          {jobsWarning}
          <button type="button" onClick={refreshAll} disabled={starting} className="ml-3 underline">Check status</button>
        </div>
      )}
      {footageMessage && (
        <div
          data-testid="footage-gate"
          className="border border-[#FF3366]/50 bg-[#FF3366]/10 text-[var(--ff-text)] rounded-sm px-4 py-3 space-y-1"
        >
          <div className="font-mono text-[11px] uppercase tracking-widest text-[#FF3366]">
            Render stays off until every scene has enough clips
          </div>
          <p className="text-sm leading-relaxed whitespace-pre-line">{footageMessage}</p>
        </div>
      )}
      <PrereqChecklist preflight={preflight} onRefresh={refreshAll} />

      {canEdit && preflight.autofit_suggestion && (
        <div className="border border-[#00E5FF]/30 bg-[#00E5FF]/5 rounded-sm px-4 py-3 flex items-center gap-3 flex-wrap">
          <p className="flex-1 text-sm text-[var(--ff-text)] min-w-[220px]">
            Narration runs {preflight.autofit_suggestion.voiceover_seconds?.toFixed(1)}s — apply a{" "}
            {preflight.autofit_suggestion.from}s → {preflight.autofit_suggestion.to}s duration fit?
          </p>
          <button
            data-testid="autofit-duration-btn"
            disabled={fitting}
            onClick={async () => {
              setFitting(true);
              try {
                const { data } = await api.post(`/projects/${projectId}/render/autofit-duration`);
                toast.success(`Duration fitted to ${data.autofit.to}s`);
                await refreshAll();
                const full = await api.get(`/projects/${projectId}`);
                onChange(full.data);
              } catch (err) {
                toast.error("Auto-fit failed", { description: formatApiError(err.response?.data?.detail) || err.message });
              } finally {
                setFitting(false);
              }
            }}
            className="font-mono text-[10px] uppercase tracking-widest bg-[#00E5FF] text-black px-3 py-2 rounded-sm hover:bg-[#33EFFF] disabled:opacity-50"
          >
            {fitting ? "Fitting…" : `Fit to ${preflight.autofit_suggestion.to}s`}
          </button>
        </div>
      )}

      {canEdit && (
        <div className="border border-[var(--ff-border)] bg-[var(--ff-surface)] rounded-sm p-4 space-y-4">
          <div>
            <div className="font-mono text-[10px] uppercase tracking-widest text-[var(--ff-text-muted)] mb-3">Narrator voice — change until render</div>
            <VoiceStylePicker value={voiceStyle} onChange={setVoiceStyle} />
            <p className="font-mono text-[10px] text-[var(--ff-text-dim)] mt-2">Voice selector stays enabled right up to the Render button, not locked after Part generation.</p>
          </div>
          <MusicPanel
            projectId={projectId}
            project={project}
            assets={assets}
            canEdit={canEdit}
            onProjectChange={async (view) => { await refreshAll(); onChange(view); }}
          />
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4 pt-4 border-t border-[var(--ff-border)]">
            <div>
              <div className="font-mono text-[10px] uppercase tracking-widest text-[var(--ff-text-muted)] mb-2">Aspect ratio</div>
              <select value={aspect} onChange={e=>setAspect(e.target.value)} className="w-full bg-[var(--ff-input-bg)] border border-[var(--ff-border)] px-3 py-2 text-sm rounded-sm focus:border-[#00E5FF]">
                <option value="9:16">9:16 Tall - TikTok / Reels / Shorts</option>
                <option value="16:9">16:9 Wide - YouTube</option>
                <option value="1:1">1:1 Square - Feed</option>
              </select>
              <p className="font-mono text-[10px] text-[var(--ff-text-dim)] mt-1">Choose at render — no need to regenerate.</p>
            </div>
            <div>
              <div className="font-mono text-[10px] uppercase tracking-widest text-[var(--ff-text-muted)] mb-2">Captions</div>
              <label className="flex items-center gap-2 text-sm text-[var(--ff-text)]">
                <input type="checkbox" checked={burnSubtitles} onChange={(e) => setBurnSubtitles(e.target.checked)} className="h-4 w-4 accent-[#00E5FF] bg-[var(--ff-input-bg)] border-[var(--ff-input-border)] rounded" />
                Burn captions into video
              </label>
              <p className="font-mono text-[10px] text-[var(--ff-text-dim)] mt-1">Off = clean video. SRT still saved for CapCut. Platforms auto-caption anyway.</p>
            </div>
          </div>
        </div>
      )}

      <RenderPreviewCards
        selectedThumbnail={selectedThumbnail}
        selectedVoice={selectedVoice}
        aspect={aspect}
      />

      {jobCard}

      {!activeJob && jobs[0] && (String(jobs[0].status || "").toLowerCase() === "cancelled" || String(jobs[0].status || "").toLowerCase() === "failed") && (
        <LastTerminalNotice
          job={jobs[0]}
          canEdit={canEdit}
          starting={starting}
          onRetry={start}
          retryDisabled={!canRender}
        />
      )}

      {/* Action bar */}
      {startError && (
        <p data-testid="render-start-error" className="text-sm text-[#FF3366]">{startError}</p>
      )}
      {creditStop && (
        <p
          data-testid="render-credit-stop"
          className={creditState.status === "loading"
            ? "font-mono text-[11px] text-[var(--ff-text-muted)]"
            : "font-mono text-[11px] text-[var(--ff-error)]"}
        >
          {creditStop}
        </p>
      )}
      <div className="flex flex-wrap items-center gap-3">
        {canEdit && (
          <button
            data-testid="render-start-btn"
            onClick={start}
            disabled={!canRender || starting}
            title={creditStop || (!preflight.ok ? `Missing: ${preflight.issues.join(", ")}` : "")}
            className="flex items-center gap-2 bg-[#00E5FF] text-black font-semibold text-sm px-5 py-2.5 rounded-sm hover:bg-[#33EFFF] disabled:opacity-50 disabled:cursor-not-allowed transition-colors"
          >
            {starting ? <Loader2 size={14} className="animate-spin" /> : <Play size={14} />}
            {inProgress ? "Render running…" : completed ? "Render again" : "Start render"}
          </button>
        )}
        <a
          data-testid="export-package-zip"
          href={`${API}/projects/${projectId}/export/package.zip`}
          className="flex items-center gap-2 border border-[var(--ff-border)] text-[var(--ff-text)] text-sm px-5 py-2.5 rounded-sm hover:border-[#00E5FF] hover:text-[#00E5FF] transition-colors"
        >
          <Film size={14} /> Export package (ZIP)
        </a>
      </div>

      <JobHistory jobs={jobs} projectId={projectId} />
    </div>
  );
}
