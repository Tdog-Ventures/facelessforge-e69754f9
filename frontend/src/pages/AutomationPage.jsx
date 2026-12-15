import React, { useEffect, useState } from "react";
import { toast } from "sonner";
import { Loader2, Youtube, Clock, Play, Power, Zap } from "lucide-react";
import AppShell from "../components/AppShell";
import TopBar from "../components/TopBar";
import { api, formatApiError } from "../lib/api";

export default function AutomationPage() {
  const [status, setStatus] = useState(null);
  const [ytStatus, setYtStatus] = useState(null);
  const [loading, setLoading] = useState(true);
  const [running, setRunning] = useState(false);
  const [toggling, setToggling] = useState(false);
  const [countdown, setCountdown] = useState("");
  const [selectedNiche, setSelectedNiche] = useState("AI side hustles");
  const [scheduleTime] = useState("09:00 Australia/Adelaide");

  const fetchAll = async () => {
    try {
      const [s, y] = await Promise.all([
        api.get("/forge/status"),
        api.get("/youtube/status").catch(() => ({ data: { connected: false } })),
      ]);
      setStatus(s.data);
      setYtStatus(y.data);
      if (s.data?.last_run?.niche) setSelectedNiche(s.data.last_run.niche);
    } catch (e) {
      // fallback
      setStatus((prev) => prev || { enabled: false, next_run: null, niches: ["AI side hustles","Faceless automation"] });
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => { fetchAll(); }, []);
  useEffect(() => {
    if (!status?.next_run) return;
    const iv = setInterval(() => {
      const nxt = new Date(status.next_run);
      const diff = nxt - new Date();
      if (diff <= 0) { setCountdown("Due now"); return; }
      const h = Math.floor(diff/3600000);
      const m = Math.floor((diff%3600000)/60000);
      const s = Math.floor((diff%60000)/1000);
      setCountdown(`${h}h ${m}m ${s}s`);
    }, 1000);
    return () => clearInterval(iv);
  }, [status?.next_run]);

  const toggle = async () => {
    setToggling(true);
    const next = !status.enabled;
    try {
      const { data } = await api.post("/forge/toggle", null, { params: { enabled: next } });
      setStatus({ ...status, enabled: data.auto_post_enabled, auto_post_enabled: data.auto_post_enabled });
      toast.success(next ? "Auto-post enabled" : "Auto-post disabled");
    } catch (e) {
      toast.error("Toggle failed", { description: formatApiError(e.response?.data?.detail) });
    } finally { setToggling(false); }
  };

  const runNow = async () => {
    setRunning(true);
    try {
      toast.info("Forging 1 video — this takes ~2-4 minutes");
      const { data } = await api.post("/forge/run-now", null, { params: { topic: undefined, niche: selectedNiche } });
      toast.success(`Forge done — ${data.youtube_url || data.youtube_video_id || "uploaded"}`);
      await fetchAll();
    } catch (e) {
      toast.error("Forge failed", { description: formatApiError(e.response?.data?.detail) || e.message });
    } finally { setRunning(false); }
  };

  const connectYoutube = async () => {
    try {
      const { data } = await api.get("/youtube/auth");
      if (data.auth_url) window.open(data.auth_url, "_blank");
    } catch (e) {
      toast.error("YouTube auth failed", { description: formatApiError(e.response?.data?.detail) });
    }
  };

  if (loading) {
    return <AppShell><TopBar title="Automation" /><div className="p-8 text-sm text-[var(--ff-text-dim)] font-mono">Loading automation…</div></AppShell>;
  }

  const enabled = status?.enabled ?? status?.auto_post_enabled ?? false;
  const lastRun = status?.last_run;
  const recent = status?.recent_runs || [];

  return (
    <AppShell>
      <TopBar title="Automation" subtitle="FacelessForge Auto-Post Loop — Monetisation Ready" />
      <div className="p-8 max-w-4xl space-y-6">
        {/* Toggle + Schedule + Niche */}
        <div className="border border-[var(--ff-border)] bg-[var(--ff-surface)] p-6 rounded-sm space-y-6">
          <div className="flex items-center justify-between">
            <div>
              <h3 className="text-sm font-semibold text-[var(--ff-text)] flex items-center gap-2"><Zap size={14} className="text-[var(--ff-accent)]" /> Auto-post Loop</h3>
              <p className="font-mono text-[10px] text-[var(--ff-text-dim)] mt-1">Daily 09:00 Australia/Adelaide — Topic → Project → Script → Render → YouTube → Shorts</p>
            </div>
            <button
              data-testid="automation-toggle"
              onClick={toggle}
              disabled={toggling}
              className={`flex items-center gap-2 px-4 py-2 rounded-sm font-mono text-xs tracking-widest uppercase border transition-colors ${enabled ? "bg-[#B08D57] text-black border-[var(--ff-accent)]" : "bg-stone-900 text-[var(--ff-text-muted)] border-[var(--ff-input-border)] hover:border-stone-500"}`}
            >
              <Power size={14} /> {enabled ? "ON" : "OFF"}
            </button>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
            <div>
              <label className="font-mono text-[10px] uppercase tracking-widest text-[var(--ff-text-dim)] mb-2 block">Schedule time</label>
              <div className="flex items-center gap-2 bg-[var(--ff-surface)] border border-[var(--ff-border)] px-3 py-2.5 rounded-sm font-mono text-sm text-[var(--ff-text)]">
                <Clock size={14} className="text-[var(--ff-text-dim)]" /> {scheduleTime}
              </div>
            </div>
            <div>
              <label className="font-mono text-[10px] uppercase tracking-widest text-[var(--ff-text-dim)] mb-2 block">Niche selector</label>
              <select
                data-testid="niche-selector"
                value={selectedNiche}
                onChange={(e) => setSelectedNiche(e.target.value)}
                className="w-full bg-[var(--ff-surface)] border border-[var(--ff-border)] px-3 py-2.5 text-sm rounded-sm focus:border-[var(--ff-accent)] text-[var(--ff-text)]"
              >
                {(status?.niches || ["AI side hustles","Faceless automation"]).map((n) => (
                  <option key={n} value={n}>{n}</option>
                ))}
              </select>
            </div>
            <div>
              <label className="font-mono text-[10px] uppercase tracking-widest text-[var(--ff-text-dim)] mb-2 block">YouTube channel</label>
              <div data-testid="yt-connected-badge" className={`flex items-center gap-2 px-3 py-2.5 rounded-sm border font-mono text-xs ${ytStatus?.connected ? "bg-emerald-900/20 border-emerald-800 text-[var(--ff-success)]" : "bg-rose-900/20 border-rose-800 text-[var(--ff-error)]"}`}>
                <Youtube size={14} /> {ytStatus?.connected ? "Connected" : "Not connected"}
                {!ytStatus?.connected && <button onClick={connectYoutube} className="ml-auto underline">Connect</button>}
              </div>
            </div>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-2 gap-4 pt-2">
            <div className="bg-[var(--ff-surface)] border border-[var(--ff-border)] p-4 rounded-sm">
              <div className="font-mono text-[10px] uppercase tracking-widest text-[var(--ff-text-dim)]">Next run countdown</div>
              <div data-testid="next-run-countdown" className="font-mono text-lg text-[var(--ff-text)] mt-1">{countdown || "—"}</div>
              <div className="font-mono text-[10px] text-[var(--ff-text-dim)] mt-1">{status?.next_run ? new Date(status.next_run).toLocaleString("en-AU", { timeZone: "Australia/Adelaide" }) + " Adelaide" : ""}</div>
            </div>
            <div className="bg-[var(--ff-surface)] border border-[var(--ff-border)] p-4 rounded-sm">
              <div className="font-mono text-[10px] uppercase tracking-widest text-[var(--ff-text-dim)]">Last run log</div>
              <div data-testid="last-run-log" className="font-mono text-xs text-[var(--ff-text)] mt-2 max-h-24 overflow-auto whitespace-pre-wrap">
                {lastRun ? (Array.isArray(lastRun.log) ? lastRun.log.join("\n") : JSON.stringify(lastRun, null, 2).slice(0,800)) : "No runs yet"}
              </div>
              {lastRun?.youtube_url && <a href={lastRun.youtube_url} target="_blank" rel="noreferrer" className="font-mono text-[10px] text-[var(--ff-accent)] underline">{lastRun.youtube_url}</a>}
            </div>
          </div>

          <button
            data-testid="run-now-btn"
            onClick={runNow}
            disabled={running}
            className="w-full flex items-center justify-center gap-2 bg-[#B08D57] text-black font-bold text-sm px-6 py-3 rounded-sm hover:bg-[#D4AF37] disabled:opacity-60 transition-colors"
          >
            {running ? <Loader2 size={16} className="animate-spin" /> : <Play size={16} />}
            {running ? "FORGING…" : "RUN NOW - FORGE 1 VIDEO"}
          </button>

          {recent.length > 0 && (
            <div className="border-t border-[var(--ff-border)] pt-4">
              <div className="font-mono text-[10px] uppercase tracking-widest text-[var(--ff-text-dim)] mb-2">Recent runs</div>
              <div className="space-y-1">
                {recent.slice(0,5).map((r) => (
                  <div key={r.id} className="flex items-center justify-between font-mono text-[11px] bg-[var(--ff-surface)] border border-[var(--ff-border)] px-3 py-2 rounded-sm">
                    <span className="text-[var(--ff-text)] truncate">{r.project_id?.slice(0,8)} — {r.youtube_video_id || r.status}</span>
                    <span className={`${r.status==="completed"?"text-[var(--ff-success)]": r.status==="failed"?"text-[var(--ff-error)]":"text-[var(--ff-text-dim)]"}`}>{r.status}</span>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      </div>
    </AppShell>
  );
}
