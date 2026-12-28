import React, { useState, useEffect, useRef } from "react";
import { toast } from "sonner";
import { Sparkles, Loader2, Download, Search, X as XIcon, Wand2, CreditCard, Zap, Info, Save, Film, ChevronDown } from "lucide-react";
import { api, formatApiError, API, runGenerationJob, resumeGenerationJob } from "../lib/api";
import { formatDuration } from "../lib/format";
import StockAssetModal from "./StockAssetModal";
import { useConfirm } from "./ConfirmDialog";
import BillingBar from "./BillingBar";
import { useNavigate } from "react-router-dom";
import { createDodoCheckout, DODO_PRODUCT_IDS } from "../lib/dodo";
import { beginAssetAttachment, discardPendingAssetAttachment, finishAssetAttachment, operationIdFor, pendingAssetAttachment } from "../lib/assetAttachmentOperation";

function InfoTip({ text }) {
  const [show, setShow] = useState(false);
  return (
    <span
      className="relative inline-flex"
      onMouseEnter={() => setShow(true)}
      onMouseLeave={() => setShow(false)}
    >
      <span className="inline-flex items-center justify-center w-4 h-4 rounded-full bg-amber-500/20 border border-amber-400/40 text-[var(--ff-primary)] text-[10px] font-bold cursor-help">ⓘ</span>
      {show && (
        <span className="absolute left-1/2 -translate-x-1/2 bottom-6 bg-[var(--ff-surface-2)] text-xs text-[var(--ff-text)] px-3 py-2 rounded-md shadow-lg whitespace-nowrap z-50 border border-[var(--ff-border)]">
          {text}
        </span>
      )}
    </span>
  );
}

function HumanParamsSidebar({ projectId, project, onChange, canEdit }) {
  const [audience, setAudience] = useState(project?.audience || "");
  const [goal, setGoal] = useState(project?.monetisation_intent || "Grow channel to 50k subs");
  const [cta, setCta] = useState(project?.cta_goal || "Subscribe");
  const [saving, setSaving] = useState(false);
  const goalsStorageKey = `ff-goals-card-open:${projectId}`;
  const [open, setOpen] = useState(() => {
    try {
      const saved = window.localStorage.getItem(goalsStorageKey);
      if (saved !== null) return saved === "1";
    } catch { /* storage unavailable — fall through to the default */ }
    const allSet = Boolean((project?.audience || "").trim())
      && Boolean(project?.monetisation_intent)
      && Boolean(project?.cta_goal);
    return !allSet;
  });

  const toggleOpen = () => {
    setOpen((prev) => {
      const next = !prev;
      try { window.localStorage.setItem(goalsStorageKey, next ? "1" : "0"); } catch { /* ignore */ }
      return next;
    });
  };

  useEffect(() => {
    setAudience(project?.audience || "");
    setGoal(project?.monetisation_intent || "Grow channel to 50k subs");
    setCta(project?.cta_goal || "Subscribe");
  }, [project?.audience, project?.monetisation_intent, project?.cta_goal]);

  const save = async () => {
    setSaving(true);
    try {
      const { data } = await api.patch(`/projects/${projectId}`, {
        audience,
        monetisation_intent: goal,
        cta_goal: cta,
      });
      toast.success("Saved");
      onChange(data);
    } catch (e) {
      toast.error("Save failed", { description: formatApiError(e.response?.data?.detail) || e.message });
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="bg-[var(--ff-surface)] border border-[rgba(59,130,246,0.15)] rounded-lg p-5 space-y-5" style={{ boxShadow: "0 0 20px rgba(59,130,246,0.05)" }}>
      <button
        type="button"
        data-testid="toggle-project-goals"
        aria-expanded={open}
        onClick={toggleOpen}
        className="w-full flex items-center justify-between gap-3 text-left"
      >
        <span className="min-w-0">
          <span className="block font-mono text-[11px] uppercase tracking-widest text-[var(--ff-text-muted)]">Project Goals</span>
          <span className="block mt-1 text-xs text-[var(--ff-text-muted)] truncate">
            {(audience || "No audience set")} · {goal} · {cta}
          </span>
        </span>
        <ChevronDown size={16} className={`shrink-0 text-[var(--ff-text-muted)] transition-transform ${open ? "rotate-180" : ""}`} />
      </button>

      {open && (
        <>

      <div className="space-y-1.5">
        <label className="flex items-center gap-2 text-sm font-medium text-[var(--ff-text)]">
          Who's watching? <InfoTip text="Who will watch this? This shapes voice + examples" />
        </label>
        <input
          data-testid="field-audience-human"
          value={audience}
          onChange={(e) => setAudience(e.target.value)}
          placeholder="e.g. Gen Z tech hobbyists, busy pros"
          disabled={!canEdit}
          className="w-full bg-[var(--ff-input-bg)] border border-[var(--ff-input-border)] rounded-md px-3 py-2 text-sm text-[var(--ff-input-text)] placeholder:text-[var(--ff-input-placeholder)] focus:border-amber-500 disabled:opacity-60"
        />
      </div>

      <div className="space-y-1.5">
        <label className="flex items-center gap-2 text-sm font-medium text-[var(--ff-text)]">
          What's the goal? <InfoTip text="What do you want this video to do?" />
        </label>
        <select
          data-testid="field-goal-human"
          value={goal}
          onChange={(e) => setGoal(e.target.value)}
          disabled={!canEdit}
          className="w-full bg-[var(--ff-input-bg)] border border-[var(--ff-input-border)] rounded-md px-3 py-2 text-sm text-[var(--ff-input-text)] focus:border-amber-500 disabled:opacity-60"
        >
          <option>Grow channel to 50k subs</option>
          <option>Sell my product</option>
          <option>Build authority</option>
          <option>Drive affiliate sales</option>
          <option>Educate audience</option>
          <option>Generate leads</option>
        </select>
      </div>

      <div className="space-y-1.5">
        <label className="flex items-center gap-2 text-sm font-medium text-[var(--ff-text)]">
          What should they do? <InfoTip text="Main action you want viewer to take" />
        </label>
        <select
          data-testid="field-cta-human"
          value={cta}
          onChange={(e) => setCta(e.target.value)}
          disabled={!canEdit}
          className="w-full bg-[var(--ff-input-bg)] border border-[var(--ff-input-border)] rounded-md px-3 py-2 text-sm text-[var(--ff-input-text)] focus:border-amber-500 disabled:opacity-60"
        >
          <option>Visit website</option>
          <option>Subscribe</option>
          <option>Buy product</option>
          <option>Join newsletter</option>
          <option>Book a call</option>
        </select>
      </div>

      {canEdit && (
        <button
          data-testid="save-human-params"
          onClick={save}
          disabled={saving}
          className="w-full flex items-center justify-center gap-2 bg-[#B08D57] text-[#0B0B0A] text-sm font-semibold py-2 rounded-md hover:bg-[#D4AF37] disabled:opacity-50"
        >
          {saving ? <Loader2 size={14} className="animate-spin" /> : <Save size={14} />} Save
        </button>
      )}
        </>
      )}
    </div>
  );
}

export default function ScenePlanner({ projectId, scenes, canEdit, onChange, hasScript, attachedAssets = [], project }) {
  const [generating, setGenerating] = useState(false);
  const [autoAttaching, setAutoAttaching] = useState(false);
  const [pendingAttachment, setPendingAttachment] = useState(null);
  const [activeScene, setActiveScene] = useState(null);
  const [previewAsset, setPreviewAsset] = useState(null);
  const [credits, setCredits] = useState(null);
  const [exhaustedInfo, setExhaustedInfo] = useState(null);
  const [showPricingModal, setShowPricingModal] = useState(false);
  const [fullRenderLoading, setFullRenderLoading] = useState(false);
  const [innerProject, setInnerProject] = useState(project || null);
  const confirm = useConfirm();
  const navigate = useNavigate();

  useEffect(() => {
    try {
      const pending = pendingAssetAttachment(projectId);
      setPendingAttachment(pending);
      if (pending) {
        // A refresh mid-run re-attaches to the running operation instead of
        // starting a new one. Terminal states apply quietly (no toast spam for
        // a run that already finished); a live run shows progress and polls.
        setAutoAttaching(true);
        const toastId = toast.loading("Attaching your clips — this takes a couple of minutes", { id: "auto-attach" });
        pollAssetOperation(operationIdFor(pending), pending, toastId, { silentTerminal: true });
      }
    }
    catch (err) { toast.error("Asset retry needs reconciliation", { description: err.message }); }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId]);

  useEffect(() => {
    if (project) setInnerProject(project);
  }, [project]);

  useEffect(() => {
    let alive = true;
    (async () => {
      for (const kind of ["plan", "scenes"]) {
        try {
          const job = await resumeGenerationJob(projectId, kind, {
            onStage: (j) => { if (alive) { setGenerating(true); toast.loading(j.stage_text || "Working…", { id: "gen-scenes" }); } },
          });
          if (job && alive) {
            const { data } = await api.get(`/projects/${projectId}`);
            onChange(data);
            if (data.project) setInnerProject(data.project);
            toast.success("Done", { id: "gen-scenes" });
          }
        } catch { /* terminal failure surfaces on next explicit run */ }
      }
      if (alive) setGenerating(false);
    })();
    return () => { alive = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId]);

  useEffect(() => {
    if (!project && projectId) {
      (async () => {
        try {
          const { data } = await api.get(`/projects/${projectId}`);
          setInnerProject(data.project);
        } catch {}
      })();
    }
  }, [project, projectId]);

  useEffect(() => {
    let alive = true;
    (async () => {
      try {
        const { data } = await api.get("/billing/credits");
        if (alive) setCredits(data);
      } catch {}
    })();
    return () => { alive = false; };
  }, [attachedAssets]);

  const handleExhausted = (err) => {
    const detail = err?.response?.data?.detail;
    const isExhausted = err?.response?.status === 402 || (detail && detail.code === "credits_exhausted");
    if (isExhausted) {
      const info = typeof detail === "object" ? detail : { code: "credits_exhausted", reset_at: credits?.reset_at, plan: credits?.plan || "free", remaining: credits?.remaining ?? 0 };
      setExhaustedInfo(info);
      setShowPricingModal(true);
      return true;
    }
    return false;
  };

  const generate = async () => {
    if (credits && !credits.operator_unmetered && (credits.remaining ?? credits.credits) <= 0) {
      setExhaustedInfo({ reset_at: credits.reset_at || credits.current_period_end, plan: credits.plan || "free" });
      setShowPricingModal(true);
      return;
    }
    setGenerating(true);
    const preserve = scenes.length > 0;
    toast.loading(preserve ? "Regenerating scenes…" : "Planning scenes…", { id: "gen-scenes" });
    try {
      await runGenerationJob(projectId, "scenes", preserve ? { preserveSceneCount: true } : {}, {
        onStage: (j) => toast.loading(j.stage_text || "Planning scenes…", { id: "gen-scenes" }),
      });
      const { data } = await api.get(`/projects/${projectId}`);
      onChange(data);
      if (data.project) setInnerProject(data.project);
      toast.success(preserve ? "Scenes regenerated (count preserved)" : "Scenes generated", { id: "gen-scenes" });
    } catch (err) {
      if (!handleExhausted(err)) toast.error("Generation failed", { id: "gen-scenes", description: err.job ? err.message : (formatApiError(err.response?.data?.detail) || err.message) });
      else toast.error("Credits exhausted", { id: "gen-scenes", description: `0 left, resets ${(() => { try { return new Date(err.response?.data?.detail?.reset_at || credits?.reset_at).toLocaleDateString(); } catch { return err.response?.data?.detail?.reset_at || ""; }})()}` });
    } finally {
      setGenerating(false);
    }
  };

  const planAll = async () => {
    setGenerating(true);
    toast.loading("Writing script + scenes, then checking footage…", { id: "gen-scenes" });
    try {
      const job = await runGenerationJob(projectId, "plan", {}, {
        onStage: (j) => toast.loading(j.stage_text || "Planning…", { id: "gen-scenes" }),
      });
      const { data } = await api.get(`/projects/${projectId}`);
      onChange(data);
      if (data.project) setInnerProject(data.project);
      const probe = job.summary?.footage_probe;
      if (probe?.shortfall?.length) {
        toast.warning("Some scenes need more footage", { id: "gen-scenes", description: `${probe.shortfall.length} scene(s) short — pick an option below.` });
      } else {
        toast.success("Script, scenes and footage check ready", { id: "gen-scenes" });
      }
    } catch (err) {
      toast.error("Planning failed", { id: "gen-scenes", description: err.job ? err.message : (formatApiError(err.response?.data?.detail) || err.message) });
    } finally {
      setGenerating(false);
    }
  };

  const refreshProject = async () => {
    const { data } = await api.get(`/projects/${projectId}`);
    onChange(data);
    if (data.project) setInnerProject(data.project);
    return data;
  };

  const shortenToFootage = async () => {
    try {
      const { data } = await api.post(`/projects/${projectId}/footage/shorten`);
      toast.success(data.message || "Target shortened");
      await refreshProject();
    } catch (err) {
      toast.error("Could not shorten", { description: formatApiError(err.response?.data?.detail) || err.message });
    }
  };

  const huntMore = async () => {
    const tid = toast.loading("Hunting wider for the short scenes…");
    try {
      const { data } = await api.post(`/projects/${projectId}/footage/hunt-more`);
      await refreshProject();
      const left = data.footage_probe?.shortfall?.length || 0;
      toast[left ? "warning" : "success"](left ? `${left} scene(s) still short` : "All scenes covered now", { id: tid });
    } catch (err) {
      toast.error("Hunt failed", { id: tid, description: formatApiError(err.response?.data?.detail) || err.message });
    }
  };

  const changeStyleAndReplan = async (style) => {
    try {
      await api.patch(`/projects/${projectId}`, { visual_style: style });
      await planAll();
    } catch (err) {
      toast.error("Style change failed", { description: formatApiError(err.response?.data?.detail) || err.message });
    }
  };

  const uploadPoolFootage = async (file) => {
    if (!file) return;
    const form = new FormData();
    form.append("file", file);
    form.append("asset_type", file.type.startsWith("video/") ? "client_video" : "client_image");
    const tid = toast.loading("Uploading your footage — long clips are sliced into 10-second pieces…");
    try {
      const { data } = await api.post(`/projects/${projectId}/assets/upload`, form, { headers: { "Content-Type": "multipart/form-data" } });
      await refreshProject();
      const n = data.chunks?.length || 0;
      toast.success(n ? `Uploaded and sliced into ${n} pieces` : "Uploaded to your footage pool", { id: tid });
    } catch (err) {
      toast.error("Upload failed", { id: tid, description: formatApiError(err.response?.data?.detail) || err.message });
    }
  };

  const assignPoolClip = async (asset, sceneId) => {
    if (!sceneId) return;
    try {
      await api.post(`/projects/${projectId}/assets/${asset.id}/assign`, { scene_id: sceneId });
      await refreshProject();
      toast.success("Clip assigned");
    } catch (err) {
      toast.error("Assign failed", { description: formatApiError(err.response?.data?.detail) || err.message });
    }
  };

  const poolClips = (attachedAssets || []).filter(
    (a) => !a.scene_id && ["client_video", "client_image", "before_after"].includes(a.asset_type)
  );
  const probe = innerProject?.footage_probe || project?.footage_probe;
  const shortfall = innerProject?.footage_shortfall || project?.footage_shortfall;

  const exportCsv = () => {
    window.open(`${API}/projects/${projectId}/export/scenes.csv`, "_blank");
  };

  const fullRender = async () => {
    setFullRenderLoading(true);
    try {
      // Single render request: the old triple-POST fallback chain burned
      // the 5-renders/hour quota on every failed attempt.
      await api.post(`/projects/${projectId}/render/start`, {});
      toast.success("Render queued");
    } catch (e) {
      if (e.response?.status === 429) {
        toast.error("Too many render attempts", { description: "Too many render attempts — try again in a few minutes, renders are limited to 5 per hour", duration: 10000 });
      } else {
        toast.error("Render failed", { description: formatApiError(e.response?.data?.detail) || e.message, duration: 10000 });
      }
    } finally {
      setFullRenderLoading(false);
    }
  };

  const detach = async (asset) => {
    try {
      await api.delete(`/projects/${projectId}/assets/${asset.id}`);
      toast.success("Asset detached");
      const { data } = await api.get(`/projects/${projectId}`);
      onChange(data);
    } catch (err) {
      toast.error("Detach failed", { description: formatApiError(err.response?.data?.detail) || err.message });
    }
  };

  const assetsForScene = (sceneId) =>
    (attachedAssets || []).filter(
      (a) => a.scene_id === sceneId && ["stock_video", "stock_image", "client_video", "client_image", "before_after", "brand_image"].includes(a.asset_type)
    );

  const uploadClientAsset = async (scene, file) => {
    if (!file) return;
    const form = new FormData();
    form.append("file", file);
    form.append("scene_id", scene.id);
    form.append("asset_type", file.type.startsWith("video/") ? "client_video" : "client_image");
    try {
      await api.post(`/projects/${projectId}/assets/upload`, form, { headers: { "Content-Type": "multipart/form-data" } });
      const { data } = await api.get(`/projects/${projectId}`);
      onChange(data);
      toast.success(`Client asset assigned to scene ${scene.scene_number}`);
    } catch (err) {
      toast.error("Client upload failed", { description: formatApiError(err.response?.data?.detail) || err.message });
    }
  };

  const uploadBrandAsset = async (file) => {
    if (!file) return;
    const form = new FormData();
    form.append("file", file);
    form.append("asset_type", file.type.startsWith("image/") ? "brand_logo" : "brand_image");
    try {
      await api.post(`/projects/${projectId}/assets/upload`, form, { headers: { "Content-Type": "multipart/form-data" } });
      const { data } = await api.get(`/projects/${projectId}`);
      onChange(data);
      toast.success("Brand asset uploaded with client provenance");
    } catch (err) {
      toast.error("Brand upload failed", { description: formatApiError(err.response?.data?.detail) || err.message });
    }
  };

  const voiceoverForScene = (sceneId) => {
    const list = (attachedAssets || []).filter(
      (a) => a.scene_id === sceneId && a.asset_type === "voiceover_audio"
    );
    if (list.length === 0) return null;
    return list.find((v) => v.status === "selected") || list[0];
  };

  const scenesWithAssets = (scenes || []).filter((s) => assetsForScene(s.id).length > 0).length;
  const scenesWithoutAssets = (scenes || []).length - scenesWithAssets;

  // ---- auto-attach progress polling -------------------------------------
  // The server answers 202 and runs the attach in the background; a lost
  // response (proxy timeout / network drop) is NOT an error — the run
  // continues server-side and this poll follows it to completion.
  const attachPollTimer = useRef(null);
  const attachPollActive = useRef(false);

  useEffect(() => () => {
    if (attachPollTimer.current) clearTimeout(attachPollTimer.current);
    attachPollActive.current = false;
  }, []);

  const stopAttachPolling = () => {
    attachPollActive.current = false;
    if (attachPollTimer.current) {
      clearTimeout(attachPollTimer.current);
      attachPollTimer.current = null;
    }
  };

  const refreshProjectAndCredits = async () => {
    try {
      const { data: refreshed } = await api.get(`/projects/${projectId}`);
      onChange(refreshed);
    } catch {}
    try { const { data } = await api.get("/billing/credits"); setCredits(data); } catch {}
  };

  const clearPendingForFinishedRun = (operation, operationId, summary) => {
    if (!operation) return;
    if (finishAssetAttachment(operation, summary)) {
      setPendingAttachment(null);
      return;
    }
    // finishAssetAttachment refuses when the summary has failures (so the user
    // can retry) or when the finished run is not the pending one. A different
    // run finishing means the assets are attached: drop the stale pending key.
    if (operationIdFor(operation) !== operationId) {
      discardPendingAssetAttachment(projectId);
      setPendingAttachment(null);
    }
  };

  const applyAttachSummary = async (summary, operation, operationId, toastId) => {
    const parts = [
      `${summary.attached} attached`,
      `${summary.skipped} skipped`,
      `${summary.failed} failed`,
    ];
    if (summary.attached > 0) {
      toast.success(`Auto-attach complete`, { id: toastId, description: parts.join(" · ") });
    } else {
      toast.info("Auto-attach finished", { id: toastId, description: parts.join(" · ") });
    }
    await refreshProjectAndCredits();
    clearPendingForFinishedRun(operation, operationId, summary);
    setAutoAttaching(false);
  };

  const handleAttachFailed = (op, toastId) => {
    const error = op?.error;
    if (error && typeof error === "object" && error.code === "credits_exhausted") {
      setExhaustedInfo({ reset_at: error.reset_at || credits?.reset_at, plan: error.plan || credits?.plan || "free" });
      setShowPricingModal(true);
      const resetLabel = (() => { try { return new Date(error.reset_at || credits?.reset_at).toLocaleDateString(); } catch { return error.reset_at || ""; } })();
      toast.error("Credits exhausted", { id: toastId, description: `0 left, resets ${resetLabel}` });
    } else {
      const summary = op?.summary || {};
      const details = Array.isArray(summary.details) ? summary.details : [];
      const reasons = details
        .map((d) => d?.message || d?.dominant_reject_reason || d?.relevance_reason || d?.reason)
        .filter(Boolean);
      const dominant = reasons.length
        ? reasons.sort((a, b) => reasons.filter((r) => r === b).length - reasons.filter((r) => r === a).length)[0]
        : null;
      const fallback = summary.failed
        ? `${summary.failed} scene${summary.failed === 1 ? "" : "s"} got no footage${dominant ? ` (${String(dominant).replace(/_/g, " ")})` : ""}.`
        : "The attach run stopped before it finished. Check the scenes, then retry.";
      toast.error("Auto-attach failed", { id: toastId, description: (error ? formatApiError(error) : "") || fallback });
    }
    setAutoAttaching(false);
  };

  const pollAssetOperation = (operationId, operation, toastId, opts = {}) => {
    stopAttachPolling();
    attachPollActive.current = true;
    const startedAt = Date.now();
    let notFoundSince = null;
    const tick = async () => {
      if (!attachPollActive.current) return;
      try {
        const { data } = await api.get(`/projects/${projectId}/asset-operations/${encodeURIComponent(operationId)}`);
        notFoundSince = null;
        if (data.status === "completed") {
          stopAttachPolling();
          if (opts.silentTerminal) {
            await refreshProjectAndCredits();
            clearPendingForFinishedRun(operation, operationId, data.summary || {});
            setAutoAttaching(false);
          } else {
            await applyAttachSummary(data.summary || {}, operation, operationId, toastId);
          }
          return;
        }
        if (data.status === "failed") {
          stopAttachPolling();
          // A finished-but-failed run must always be surfaced, even when this
          // poll resumed silently after a page reload.
          handleAttachFailed(data, toastId);
          return;
        }
        // Still running: the progress toast stays up and we poll again.
      } catch (err) {
        if (err?.response?.status === 404) {
          if (notFoundSince === null) notFoundSince = Date.now();
          if (Date.now() - notFoundSince > 30000) {
            // The run never started on the server: nothing was charged and
            // there is nothing to follow. Drop the stale pending key so the
            // button goes back to a fresh attach.
            stopAttachPolling();
            discardPendingAssetAttachment(projectId);
            setPendingAttachment(null);
            setAutoAttaching(false);
            if (!opts.silentTerminal) {
              toast.info("That attach didn't start", { id: toastId, description: "Nothing was charged. Press Auto-attach Assets to try again." });
            }
            return;
          }
        }
        // Any other poll failure is not an attach failure: the run continues
        // server-side and the next tick picks it up again.
      }
      if (Date.now() - startedAt > 55 * 60 * 1000) {
        stopAttachPolling();
        setAutoAttaching(false);
        if (!opts.silentTerminal) {
          toast.info("Still attaching your clips", { id: toastId, description: "It's taking longer than usual. The run continues in the background — come back and the clips will be there." });
        }
        return;
      }
      attachPollTimer.current = setTimeout(tick, 5000);
    };
    attachPollTimer.current = setTimeout(tick, 5000);
  };

  const autoAttach = async () => {
    let pending;
    try { pending = pendingAssetAttachment(projectId); }
    catch (err) {
      toast.error("Asset retry needs reconciliation", { description: err.message });
      return;
    }
    // A paid operation can need replay at zero balance after its response was lost.
    if (!pending && credits && !credits.operator_unmetered && (credits.remaining ?? credits.credits) <= 0) {
      setExhaustedInfo({ reset_at: credits.reset_at || credits.current_period_end, plan: credits.plan || "free" });
      setShowPricingModal(true);
      return;
    }
    let replaceExisting = pending?.payload.replace_existing || false;
    if (!pending && scenesWithAssets > 0) {
      const ok = await confirm({
        title: "Replace existing scene assets?",
        description: `${scenesWithAssets} scenes already have assets. Choose Replace to rebuild everything, or Cancel to only fill the ${scenesWithoutAssets} empty scenes.`,
        confirmLabel: "Replace all",
        cancelLabel: scenesWithoutAssets > 0 ? `Fill ${scenesWithoutAssets} empty only` : "Cancel",
        tone: "warning",
      });
      replaceExisting = !!ok;
      if (!ok && scenesWithoutAssets === 0) return;
    }
    setAutoAttaching(true);
    const toastId = toast.loading(
      `Auto-attaching to ${replaceExisting ? "all" : scenesWithoutAssets} scenes…`,
      { id: "auto-attach" },
    );
    try {
      const operation = pending || beginAssetAttachment(projectId, replaceExisting);
      setPendingAttachment(operation);
      const { data } = await api.post(`/projects/${projectId}/auto-attach-assets`, operation.payload);
      if (data?.status === "running" && data?.operation_id) {
        // 202: the run is going in the background. Never an error toast for
        // work that is still running — poll until it lands.
        toast.loading("Attaching your clips — this takes a couple of minutes", { id: toastId });
        pollAssetOperation(data.operation_id, operation, toastId);
        return;
      }
      // A completed replay (or a synchronous summary) answers inline.
      await applyAttachSummary(data, operation, data?.operation_id || operationIdFor(operation), toastId);
    } catch (err) {
      if (handleExhausted(err)) {
        const resetLabel = (() => { try { return new Date(err.response?.data?.detail?.reset_at || credits?.reset_at).toLocaleDateString(); } catch { return err.response?.data?.detail?.reset_at || ""; } })();
        toast.error("Credits exhausted", { id: toastId, description: `0 left, resets ${resetLabel}` });
        setAutoAttaching(false);
        return;
      }
      if (!err?.response || [502, 503, 504, 524].includes(err.response?.status)) {
        // The response was lost (proxy timeout / network drop) but the run
        // continues server-side: follow the pending operation instead of
        // showing an error for work that has not failed.
        let lostOp = null;
        try { lostOp = pendingAssetAttachment(projectId); } catch {}
        if (lostOp) {
          toast.loading("Attaching your clips — this takes a couple of minutes", { id: toastId });
          pollAssetOperation(operationIdFor(lostOp), lostOp, toastId);
          return;
        }
      }
      toast.error("Auto-attach failed", { id: toastId, description: formatApiError(err.response?.data?.detail) || err.message });
      setAutoAttaching(false);
    }
  };

  const handleBuyExtra = async (productId) => {
    try {
      const { checkout_url } = await createDodoCheckout(productId, 1);
      toast.success("Redirecting to Dodo checkout");
      window.location.href = checkout_url;
    } catch (e) {
      const msg = e?.response?.data?.detail || e?.message || String(e);
      toast.error("Checkout failed", { description: msg });
    }
  };

  const exhausted = credits && !credits.operator_unmetered && ((credits.remaining ?? credits.credits ?? 1) <= 0);
  const resetLabel = (() => { const r = credits?.reset_at || credits?.current_period_end; if (!r) return "next cycle"; try { return new Date(r).toLocaleDateString(); } catch { return String(r).slice(0,10); } })();

  if (!scenes || scenes.length === 0) {
    return (
      <div className="grid grid-cols-1 lg:grid-cols-[320px_1fr] gap-6">
        <HumanParamsSidebar projectId={projectId} project={innerProject} onChange={onChange} canEdit={canEdit} />
        <div className="border border-[rgba(59,130,246,0.15)] border-dashed p-10 text-center rounded-lg bg-[var(--ff-surface)]">
          <p className="text-sm text-[var(--ff-text-muted)] mb-4">
            {hasScript ? "No scene plan yet. Generate one from the script." : "Generate a script first, then break it into scenes."}
          </p>
          {canEdit && hasScript && (
            <button
              data-testid="generate-scenes-btn"
              onClick={generate}
              disabled={generating || exhausted}
              title={exhausted ? `0 left, resets ${resetLabel}` : undefined}
              className={`inline-flex items-center gap-2 font-semibold text-sm px-4 py-2 rounded-md transition-colors disabled:opacity-60 ${exhausted ? "bg-[var(--ff-track)] text-[var(--ff-text-dim)] cursor-not-allowed" : "bg-[#B08D57] text-[#0B0B0A] hover:bg-[#D4AF37]"}`}
            >
              {generating ? <Loader2 size={14} className="animate-spin" /> : <Sparkles size={14} strokeWidth={2} />}
              {exhausted ? `0 left, resets ${resetLabel}` : generating ? "Generating…" : "Generate Scenes"}
            </button>
          )}
          {exhausted && <div className="mt-3 font-mono text-[11px] text-[var(--ff-error)]">Credits exhausted — <button onClick={() => setShowPricingModal(true)} className="underline">Buy extra or Upgrade</button></div>}
        </div>
      </div>
    );
  }

  return (
    <div className="grid grid-cols-1 lg:grid-cols-[320px_1fr] gap-6">
      <div className="space-y-4 self-start sticky top-20">
        <HumanParamsSidebar projectId={projectId} project={innerProject} onChange={onChange} canEdit={canEdit} />
        {canEdit && project?.production_mode !== "commercial_ad" && (
          <button
            data-testid="full-render-btn"
            onClick={fullRender}
            disabled={fullRenderLoading}
            className="w-full flex items-center justify-center gap-2 bg-gradient-to-r from-amber-600 to-amber-700 text-white font-bold text-sm px-4 py-3 rounded-md hover:from-amber-500 hover:to-amber-600 disabled:opacity-50 shadow-lg"
          >
            {fullRenderLoading ? <Loader2 size={14} className="animate-spin" /> : <Film size={16} />} FULL RENDER - START TO FINISH
          </button>
        )}
      </div>

      <div className="space-y-4 min-w-0">
        <BillingBar />

        {canEdit && (
          <div className="border border-[var(--ff-border)] bg-[var(--ff-surface)] rounded-sm p-4 space-y-3">
            <div className="flex items-center justify-between flex-wrap gap-2">
              <div>
                <div className="font-mono text-[10px] uppercase tracking-widest text-[var(--ff-text-dim)]">Footage check</div>
                <div className="text-sm text-[var(--ff-text)]">
                  {probe
                    ? `${probe.scenes_ok} of ${probe.scenes_total} scenes have enough footage · needs ${probe.clips_needed} clips`
                    : "Plan the script and scenes together, then we check footage exists for every scene before you render."}
                </div>
              </div>
              <button data-testid="plan-all-btn" onClick={planAll} disabled={generating}
                className="flex items-center gap-1.5 font-mono text-[10px] uppercase tracking-widest px-3 py-2 rounded-md text-[#0B0B0A] bg-[#B08D57] hover:bg-[#D4AF37] disabled:opacity-60">
                {generating ? <Loader2 size={12} className="animate-spin" /> : <Sparkles size={12} />} Plan script + scenes + footage
              </button>
            </div>
            {shortfall?.scenes?.length > 0 && (
              <div className="border border-amber-500/40 bg-amber-500/10 rounded-sm p-3 space-y-2">
                <div className="text-sm font-medium text-[var(--ff-text)]">Not enough footage yet — rendering is paused so your video is never padded with repeats.</div>
                <ul className="text-xs text-[var(--ff-text-muted)] space-y-1">
                  {shortfall.scenes.map((r) => (
                    <li key={r.scene_id}>Scene {r.scene_number}: {r.candidates} of 3 clips found (short {r.missing})</li>
                  ))}
                </ul>
                <div className="flex flex-wrap gap-2 pt-1">
                  <button onClick={shortenToFootage} className="font-mono text-[10px] uppercase tracking-widest px-3 py-2 rounded-md bg-[var(--ff-surface-2)] border border-[var(--ff-border)] text-[var(--ff-text)]">Shorten to {shortfall.supported_seconds}s of covered footage</button>
                  <button onClick={huntMore} className="font-mono text-[10px] uppercase tracking-widest px-3 py-2 rounded-md bg-[var(--ff-surface-2)] border border-[var(--ff-border)] text-[var(--ff-text)]">Hunt more footage</button>
                  <select defaultValue="" onChange={(e) => e.target.value && changeStyleAndReplan(e.target.value)}
                    className="font-mono text-[10px] uppercase tracking-widest px-3 py-2 rounded-md bg-[var(--ff-surface-2)] border border-[var(--ff-border)] text-[var(--ff-text)]">
                    <option value="">Change visual style…</option>
                    <option value="cinematic b-roll">Cinematic b-roll</option>
                    <option value="documentary archive">Documentary archive</option>
                    <option value="bright lifestyle">Bright lifestyle</option>
                    <option value="illustrated">Illustrated</option>
                  </select>
                  <label className="font-mono text-[10px] uppercase tracking-widest px-3 py-2 rounded-md bg-emerald-600 text-white cursor-pointer">
                    Upload your own clips
                    <input type="file" accept="video/*,image/*" className="hidden" onChange={(e) => uploadPoolFootage(e.target.files?.[0])} />
                  </label>
                </div>
              </div>
            )}
            <div className="space-y-2">
              <div className="flex items-center justify-between">
                <div className="font-mono text-[10px] uppercase tracking-widest text-[var(--ff-text-dim)]">Your footage ({poolClips.length} unassigned)</div>
                <label className="font-mono text-[10px] uppercase tracking-widest text-[var(--ff-accent)] cursor-pointer">
                  Upload clip
                  <input data-testid="upload-pool-footage" type="file" accept="video/*,image/*" className="hidden" onChange={(e) => uploadPoolFootage(e.target.files?.[0])} />
                </label>
              </div>
              <p className="text-xs text-[var(--ff-text-muted)]">Your clips are used first. Long clips are sliced into 10-second pieces automatically. Assign a piece to a scene, or let Auto-attach place them.</p>
              {poolClips.length > 0 && (
                <div className="grid grid-cols-2 md:grid-cols-4 gap-2">
                  {poolClips.map((a) => (
                    <div key={a.id} className="border border-[var(--ff-border)] rounded-sm overflow-hidden">
                      {a.preview_url ? <img src={a.preview_url} alt="" className="w-full aspect-video object-cover" /> : <div className="w-full aspect-video bg-[var(--ff-surface-2)]" />}
                      <div className="p-2 space-y-1">
                        <div className="text-[11px] text-[var(--ff-text)] truncate">{a.name}</div>
                        <select defaultValue="" onChange={(e) => assignPoolClip(a, e.target.value)}
                          className="w-full text-[11px] bg-[var(--ff-surface-2)] border border-[var(--ff-border)] rounded px-1 py-1 text-[var(--ff-text)]">
                          <option value="">Assign to scene…</option>
                          {scenes.map((sc) => <option key={sc.id} value={sc.id}>Scene {sc.scene_number}</option>)}
                        </select>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>
        )}
        <div className="flex items-center justify-between">
          <div className="font-mono text-[11px] text-[var(--ff-text-dim)]" title={`Scenes are 10 seconds: ceil(${innerProject?.target_duration || project?.target_duration || 0}s / 10s)`}>
            {(() => {
              const total = innerProject?.target_duration || project?.target_duration || 0;
              const expected = Math.ceil(total / 10);
              const actual = scenes.length;
              const totalStr = formatDuration(scenes[scenes.length - 1]?.end_time || total);
              const mismatch = actual !== expected && actual > 0;
              return (
                <span className={mismatch ? "text-[var(--ff-warning)]" : ""}>
                  Total: {total}s = {expected} × 10s · {actual} scenes · {totalStr} {mismatch ? "⚠ mismatch" : ""}
                </span>
              );
            })()}
          </div>
          <div className="flex items-center gap-2">
            {canEdit && project?.production_mode !== "commercial_ad" && (
              <button
                data-testid="auto-attach-btn"
                onClick={autoAttach}
                disabled={autoAttaching || (exhausted && !pendingAttachment)}
                title={exhausted && !pendingAttachment ? `0 left, resets ${resetLabel}` : undefined}
                className={`flex items-center gap-1.5 font-mono text-[10px] uppercase tracking-widest px-2.5 py-1 rounded-md transition-colors disabled:opacity-60 ${exhausted && !pendingAttachment ? "bg-[var(--ff-track)] text-[var(--ff-text-dim)] cursor-not-allowed" : "text-white bg-emerald-600 hover:bg-emerald-500"}`}
              >
                {autoAttaching ? <Loader2 size={12} className="animate-spin" /> : <Wand2 size={12} strokeWidth={1.8} />}
                {autoAttaching ? "Auto-attaching…" : pendingAttachment ? "Retry asset update" : exhausted ? `0 left, resets ${resetLabel}` : "Auto-attach Assets"}
              </button>
            )}
            {canEdit && project?.production_mode === "commercial_ad" && (
              <label className="font-mono text-[10px] uppercase tracking-widest text-[var(--ff-accent)] border border-[var(--ff-accent)]/40 px-2 py-1 rounded-md cursor-pointer">
                Upload logo / brand asset
                <input data-testid="upload-brand-asset" type="file" accept="image/*" className="hidden" onChange={(e) => uploadBrandAsset(e.target.files?.[0])} />
              </label>
            )}
            <button
              data-testid="export-scenes-csv"
              onClick={exportCsv}
              className="flex items-center gap-1.5 font-mono text-[10px] uppercase tracking-widest text-[var(--ff-text-muted)] hover:text-[var(--ff-primary)] border border-[rgba(59,130,246,0.15)] hover:border-amber-400 px-2 py-1 rounded-md transition-colors"
            >
              <Download size={12} strokeWidth={1.5} /> CSV
            </button>
            {canEdit && (
              <button
                data-testid="regenerate-scenes-btn"
                onClick={generate}
                disabled={generating || exhausted}
                title={exhausted ? `0 left, resets ${resetLabel}` : undefined}
                className={`flex items-center gap-1.5 font-mono text-[10px] uppercase tracking-widest px-2 py-1 rounded-md border transition-colors disabled:opacity-50 ${exhausted ? "border-[var(--ff-border)] text-[var(--ff-text-dim)] cursor-not-allowed" : "text-[var(--ff-text-muted)] hover:text-[var(--ff-primary)] border-[rgba(59,130,246,0.15)] hover:border-amber-400"}`}
              >
                {generating ? <Loader2 size={12} className="animate-spin" /> : <Sparkles size={12} strokeWidth={1.5} />}
                {exhausted ? `0 left, resets ${resetLabel}` : "Regenerate"}
              </button>
            )}
          </div>
        </div>

        <div className="border border-[rgba(59,130,246,0.15)] bg-[var(--ff-surface)] rounded-lg overflow-hidden">
          <table className="w-full text-sm">
            <thead className="border-b border-[var(--ff-border)] bg-[var(--ff-surface-2)]">
              <tr className="font-mono text-[10px] text-[var(--ff-text-dim)] uppercase tracking-widest">
                <th className="text-left px-4 py-3 w-12">#</th>
                <th className="text-left px-4 py-3 w-28">Time</th>
                <th className="text-left px-4 py-3">Narration</th>
                <th className="text-left px-4 py-3 w-64">Visual · asset</th>
                <th className="text-left px-4 py-3 w-56">Caption & assets</th>
              </tr>
            </thead>
            <tbody>
              {scenes.map((s) => {
                const sceneAssets = assetsForScene(s.id);
                return (
                  <tr key={s.id} className="border-b border-[var(--ff-border)] hover:bg-[var(--ff-surface-2)] transition-colors align-top">
                    <td className="px-4 py-3 font-mono text-[var(--ff-primary)] text-xs">{String(s.scene_number).padStart(2, "0")}</td>
                    <td className="px-4 py-3 font-mono text-xs text-[var(--ff-text-muted)]">
                      {formatDuration(s.start_time || 0)} → {formatDuration(s.end_time || 0)}
                    </td>
                    <td className="px-4 py-3 text-[var(--ff-text)] leading-relaxed">
                      {s.narration_text}
                      {(() => {
                        const v = voiceoverForScene(s.id);
                        if (!v) return null;
                        return (
                          <div data-testid={`scene-voiceover-${s.id}`} className="mt-2 flex items-center gap-2">
                            <span
                              className="font-mono text-[9px] uppercase tracking-widest px-1.5 py-0.5 rounded-md border"
                              style={{
                                color: "#F46E7A",
                                background: "rgba(244,114,182,0.1)",
                                borderColor: "rgba(244,114,182,0.4)",
                              }}
                            >
                              VO · {v.voice_style}
                            </span>
                            <audio
                              src={v.preview_url}
                              controls
                              preload="none"
                              className="h-8 max-w-[260px]"
                            />
                          </div>
                        );
                      })()}
                    </td>
                    <td className="px-4 py-3">
                      <div className="text-[var(--ff-text)] mb-1">{s.visual_direction}</div>
                      <div className="font-mono text-[10px] uppercase tracking-widest text-[var(--ff-warning)]">
                        {(s.asset_type || "").replace(/_/g, " ")}
                      </div>
                      {s.search_terms?.length > 0 && (
                        <div className="mt-2 flex flex-wrap gap-1">
                          {s.search_terms.map((t) => (
                            <span key={`term-${s.id}-${t}`} className="font-mono text-[10px] px-1.5 py-0.5 border border-[var(--ff-border)] text-[var(--ff-text-muted)] rounded-md">
                              {t}
                            </span>
                          ))}
                        </div>
                      )}
                    </td>
                    <td className="px-4 py-3 space-y-2">
                      <div className="text-[var(--ff-text)] italic">"{s.caption_text}"</div>
                      {sceneAssets.length > 0 && (
                        <>
                          <div className="grid grid-cols-3 gap-2 max-w-[420px]">
                            {sceneAssets.slice(0,10).map((a, i) => (
                              <div key={a.id} data-testid={`scene-asset-${a.id}`} className="relative aspect-video bg-black border border-[var(--ff-border)] group overflow-hidden rounded-md cursor-pointer" title={`${a.name} · ${a.attribution_name || ""} — click to preview`} onClick={() => setPreviewAsset(a)}>
                                {a.preview_url ? <img src={a.preview_url} alt="" className="w-full h-full object-cover" loading="lazy" referrerPolicy="no-referrer" onError={(e)=>{e.currentTarget.src='/fallback-thumb.png'; e.currentTarget.onerror=null;}} /> : <div className="w-full h-full bg-[var(--ff-input-bg)]" />}
                                <span className="absolute bottom-0 left-0 text-[7px] bg-black/70 px-1 text-white">{i*3}s</span>
                                {a.source && <span className="absolute top-0 left-0 text-[6px] bg-[#D4AF37] text-[#0B0B0A] px-0.5">{a.source[0].toUpperCase()}</span>}
                                {canEdit && (
                                  <button data-testid={`detach-asset-${a.id}`} onClick={(e) => { e.stopPropagation(); detach(a); }} className="absolute top-1 right-1 w-6 h-6 bg-black/80 hover:bg-rose-500 rounded-full flex items-center justify-center text-white hover:text-[var(--ff-text)] opacity-0 group-hover:opacity-100 transition-opacity">
                                    <XIcon size={14} strokeWidth={2} />
                                  </button>
                                )}
                              </div>
                            ))}
                          </div>
                          <div className="text-[9px] text-[var(--ff-text-dim)] mt-1">{credits?.remaining ?? 30} credits · {sceneAssets.length} clips · {Math.round((s.end_time - s.start_time) || s.duration || 30)}s · 3s each</div>
                        </>
                      )}
                      {canEdit && (
                        <div className="flex flex-wrap gap-2">
                          {project?.production_mode === "commercial_ad" ? (
                            <label className="inline-flex items-center gap-1.5 font-mono text-[10px] uppercase tracking-widest text-[var(--ff-accent)] border border-[var(--ff-accent)]/40 px-2 py-1 rounded-md cursor-pointer">
                              Upload client asset
                              <input data-testid={`upload-client-asset-${s.id}`} type="file" accept="image/*,video/*" className="hidden" onChange={(e) => uploadClientAsset(s, e.target.files?.[0])} />
                            </label>
                          ) : (
                            <button data-testid={`find-assets-btn-${s.id}`} onClick={() => setActiveScene(s)} className="inline-flex items-center gap-1.5 font-mono text-[10px] uppercase tracking-widest text-[var(--ff-primary)] hover:text-[var(--ff-text)] border border-amber-500/30 hover:border-amber-400 px-2 py-1 rounded-md transition-colors">
                              <Search size={11} strokeWidth={1.5} /> {sceneAssets.length > 0 ? "Find more" : "Find Assets"}
                            </button>
                          )}
                        </div>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>

        {activeScene && (
          <StockAssetModal
            open={!!activeScene}
            onOpenChange={(o) => !o && setActiveScene(null)}
            projectId={projectId}
            scene={activeScene}
            onAttached={async () => {
              const { data } = await api.get(`/projects/${projectId}`);
              onChange(data);
            }}
          />
        )}

        {previewAsset && (
          <div data-testid="preview-modal" className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 backdrop-blur-sm p-4" onClick={() => setPreviewAsset(null)}>
            <div className="relative bg-[var(--ff-surface)] border border-[var(--ff-border)] rounded-lg max-w-3xl w-full overflow-hidden" onClick={(e) => e.stopPropagation()}>
              <button onClick={() => setPreviewAsset(null)} className="absolute top-2 right-2 w-8 h-8 bg-black/60 hover:bg-black rounded-full flex items-center justify-center text-white z-10">
                <XIcon size={16} />
              </button>
              <div className="aspect-video bg-black">
                {previewAsset.preview_url?.match(/\.(mp4|mov|webm)/) || previewAsset.asset_type === "stock_video" ? (
                  <video src={previewAsset.preview_url} controls autoPlay muted loop className="w-full h-full object-contain" />
                ) : (
                  <img src={previewAsset.preview_url} alt={previewAsset.name} className="w-full h-full object-contain" />
                )}
              </div>
              <div className="p-4 space-y-2">
                <div className="text-sm text-[var(--ff-text)] font-medium">{previewAsset.name}</div>
                <div className="text-xs text-[var(--ff-text-muted)]">{previewAsset.attribution_name || previewAsset.source || ""} · {previewAsset.width}×{previewAsset.height}</div>
                <div className="flex gap-2 pt-2">
                  <a href={previewAsset.preview_url} target="_blank" rel="noreferrer" className="text-xs text-[var(--ff-primary)] hover:underline">Open original</a>
                  <span className="text-xs text-[var(--ff-text-dim)]">|</span>
                  <button onClick={() => { setPreviewAsset(null); detach(previewAsset); }} className="text-xs text-[var(--ff-error)] hover:underline">Detach</button>
                </div>
              </div>
            </div>
          </div>
        )}

        {showPricingModal && (
          <div data-testid="credits-exhausted-modal" className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 backdrop-blur-sm p-4">
            <div className="bg-[var(--ff-surface)] border border-[rgba(59,130,246,0.15)] rounded-lg max-w-lg w-full p-6 space-y-4">
              <div className="flex items-center gap-2 text-[var(--ff-warning)] font-mono text-xs uppercase tracking-widest"><CreditCard size={14} /> Credits exhausted</div>
              <h3 className="text-lg font-semibold text-[var(--ff-text)]">0 credits left</h3>
              <p className="text-sm text-[var(--ff-text-muted)]">Resets {resetLabel} · Plan {(exhaustedInfo?.plan || credits?.plan || "free")} · {exhaustedInfo?.remaining ?? credits?.remaining ?? 0} / {exhaustedInfo?.quota ?? credits?.monthly ?? 30}</p>
              <div className="grid grid-cols-2 gap-3 pt-2">
                <button
                  data-testid="modal-buy-extra-100"
                  onClick={() => handleBuyExtra(DODO_PRODUCT_IDS.topup_100)}
                  className="flex flex-col items-center gap-1 bg-emerald-600 text-white font-mono text-xs uppercase tracking-widest px-3 py-3 rounded-md hover:bg-emerald-500"
                >
                  <span className="font-bold">Buy extra 100</span><span className="text-[11px]">A$19 one-time</span>
                </button>
                <button
                  data-testid="modal-buy-extra-300"
                  onClick={() => handleBuyExtra(DODO_PRODUCT_IDS.topup_300)}
                  className="flex flex-col items-center gap-1 bg-[#B08D57] text-[#0B0B0A] font-mono text-xs uppercase tracking-widest px-3 py-3 rounded-md hover:bg-[#D4AF37]"
                >
                  <span className="font-bold">Buy extra 300</span><span className="text-[11px]">A$49 one-time</span>
                </button>
              </div>
              <div className="flex gap-2 pt-2">
                <button data-testid="modal-upgrade" onClick={() => navigate("/pricing")} className="flex-1 flex items-center justify-center gap-1 bg-white text-stone-900 font-mono text-xs uppercase tracking-widest px-3 py-2 rounded-md hover:bg-stone-200"><Zap size={12} /> Upgrade plan</button>
                <button data-testid="modal-close" onClick={() => setShowPricingModal(false)} className="px-3 py-2 font-mono text-xs text-[var(--ff-text-muted)] hover:text-[var(--ff-text)] border border-[var(--ff-border)] rounded-md">Close</button>
              </div>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
