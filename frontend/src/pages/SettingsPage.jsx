import React, { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { toast } from "sonner";
import { Loader2, Save, CreditCard } from "lucide-react";
import AppShell from "../components/AppShell";
import TopBar from "../components/TopBar";
import { api, formatApiError } from "../lib/api";
import { TONES, VOICES, VISUAL_STYLES, ASPECTS, DURATIONS, fmtDur } from "../lib/createOptions";

export default function SettingsPage() {
  const [settings, setSettings] = useState(null);
  const [billing, setBilling] = useState(null);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    (async () => {
      try {
        const { data } = await api.get("/settings");
        setSettings(data);
      } catch {/* ignore */}
      try {
        const { data } = await api.get("/billing/balance");
        setBilling(data);
      } catch {/* billing card degrades to link only */}
    })();
  }, []);

  const save = async () => {
    setSaving(true);
    try {
      const { data } = await api.patch("/settings", {
        default_tone: settings.default_tone,
        default_visual_style: settings.default_visual_style,
        default_voice: settings.default_voice,
        default_duration: Number(settings.default_duration),
        default_aspect_ratio: settings.default_aspect_ratio,
        cost_limit_monthly: Number(settings.cost_limit_monthly),
        preferred_provider: settings.preferred_provider,
      });
      setSettings(data);
      toast.success("Settings saved");
    } catch (err) {
      toast.error("Save failed", { description: formatApiError(err.response?.data?.detail) || err.message });
    } finally {
      setSaving(false);
    }
  };

  if (!settings) {
    return (
      <AppShell>
        <TopBar title="Settings" />
        <div className="p-8 text-sm text-[var(--ff-text-dim)] font-mono">Loading…</div>
      </AppShell>
    );
  }

  const inp = "w-full bg-[var(--ff-surface)] border border-[var(--ff-border)] px-3 py-2.5 text-sm rounded-sm focus:border-[var(--ff-accent)]";
  const L = ({ children }) => (
    <label className="font-mono text-[10px] uppercase tracking-widest text-[var(--ff-text-dim)] mb-2 block">{children}</label>
  );
  const spend = Number(settings.month_spend_usd || 0);
  const limit = Number(settings.cost_limit_monthly || 0);
  const resetLabel = settings.cost_reset_date
    ? new Date(settings.cost_reset_date + "T00:00:00").toLocaleDateString("en-AU", { day: "numeric", month: "long", year: "numeric" })
    : "the 1st of next month";
  const planLabel = billing
    ? (billing.operator_unmetered ? "Operator account — unmetered" : `${(billing.plan || "free").replace(/^./, (c) => c.toUpperCase())} plan · ${billing.remaining ?? billing.credits ?? 0} credits left`)
    : "Plan and credits load from Billing";

  return (
    <AppShell>
      <TopBar
        title="Settings"
        subtitle="Studio configuration"
        right={
          <Link
            to="/pricing"
            data-testid="settings-billing-tab"
            className="flex items-center gap-2 font-mono text-[11px] tracking-widest uppercase px-3 py-1.5 border border-[var(--ff-border)] hover:border-[var(--ff-accent)] hover:text-[var(--ff-accent)] text-[var(--ff-text-muted)] rounded-sm transition-colors"
          >
            <CreditCard size={12} /> Billing
          </Link>
        }
      />
      <div className="p-8 max-w-3xl space-y-6">
        <div className="border border-[var(--ff-border)] bg-[var(--ff-surface)] p-4 rounded-sm flex items-center justify-between">
          <div>
            <div className="text-sm font-semibold text-[var(--ff-text)] flex items-center gap-2"><CreditCard size={14} className="text-[var(--ff-accent)]" /> Billing</div>
            <div className="font-mono text-[10px] text-[var(--ff-text-dim)] mt-1" data-testid="settings-billing-summary">{planLabel} — Dodo Payments</div>
          </div>
          <Link to="/pricing" data-testid="settings-go-billing" className="font-mono text-[11px] tracking-widest uppercase bg-[#00E5FF] text-black px-3 py-1.5 rounded-sm hover:bg-[#33EFFF]">Go to Billing →</Link>
        </div>
        <div className="border border-[var(--ff-border)] bg-[var(--ff-surface)] p-6 rounded-sm space-y-5">
          <h3 className="text-sm font-semibold text-[var(--ff-text)] mb-2">AI provider</h3>
          <div>
            <L>Preferred provider</L>
            <select
              data-testid="setting-provider"
              value={settings.preferred_provider}
              onChange={(e) => setSettings({ ...settings, preferred_provider: e.target.value })}
              className={inp + " font-mono uppercase text-xs"}
            >
              <option value="deepseek/deepseek-chat">deepseek / deepseek-chat</option>
              <option value="anthropic/claude-sonnet-4-5-20250929">anthropic / claude-sonnet-4.5</option>
              <option value="gemini/gemini-3-flash-preview">gemini / 3-flash-preview</option>
            </select>
            <p className="font-mono text-[10px] text-[var(--ff-text-dim)] mt-2">
              Generation runs on EthinX's server keys. A free local model is tried first when available, then your preferred provider, then the other providers in turn. If every provider fails, generation stops with an error — it never silently substitutes a template script.
            </p>
            <div className="mt-3 space-y-1" data-testid="provider-status">
              {(settings.providers || []).map((p) => (
                <p key={p.id} className="font-mono text-[10px] text-[var(--ff-text-dim)]">
                  {p.label} ({p.model || "no model set"}): {p.configured ? "key configured" : "not configured"}{p.last_success_at ? " · last worked " + new Date(p.last_success_at).toLocaleString("en-AU") : " · no successful call recorded"}
                </p>
              ))}
            </div>
          </div>
          <div>
            <L>Monthly cost limit (USD)</L>
            <input
              data-testid="setting-cost-limit"
              type="number"
              min="0"
              value={settings.cost_limit_monthly}
              onChange={(e) => setSettings({ ...settings, cost_limit_monthly: e.target.value })}
              className={inp + " font-mono"}
            />
            <p className="font-mono text-[10px] text-[var(--ff-text-dim)] mt-2" data-testid="cost-spend">
              Spent this month: ${spend.toFixed(2)} of ${limit.toFixed(2)} · resets {resetLabel}. At the limit, new generation pauses until the reset or until you raise the limit.
            </p>
          </div>
        </div>

        <div className="border border-[var(--ff-border)] bg-[var(--ff-surface)] p-6 rounded-sm space-y-5">
          <h3 className="text-sm font-semibold text-[var(--ff-text)] mb-2">Defaults</h3>
          <p className="font-mono text-[10px] text-[var(--ff-text-dim)]">New projects start with these. You can still change everything per project.</p>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-5">
            <div>
              <L>Default tone</L>
              <select data-testid="setting-tone" value={settings.default_tone} onChange={(e) => setSettings({ ...settings, default_tone: e.target.value })} className={inp}>
                {TONES.map((t) => (<option key={t.value} value={t.value}>{t.label}</option>))}
              </select>
            </div>
            <div>
              <L>Default visual style</L>
              <select data-testid="setting-visual" value={settings.default_visual_style} onChange={(e) => setSettings({ ...settings, default_visual_style: e.target.value })} className={inp}>
                {VISUAL_STYLES.map((t) => (<option key={t.value} value={t.value}>{t.label}</option>))}
              </select>
            </div>
            <div>
              <L>Default voice</L>
              <select data-testid="setting-voice" value={settings.default_voice} onChange={(e) => setSettings({ ...settings, default_voice: e.target.value })} className={inp}>
                {VOICES.map((v) => (<option key={v.id} value={v.id}>{v.label}</option>))}
              </select>
            </div>
            <div>
              <L>Default shape</L>
              <select data-testid="setting-shape" value={settings.default_aspect_ratio} onChange={(e) => setSettings({ ...settings, default_aspect_ratio: e.target.value })} className={inp}>
                {ASPECTS.map((a) => (<option key={a.value} value={a.value}>{a.label}</option>))}
              </select>
            </div>
            <div>
              <L>Default duration (seconds)</L>
              <input data-testid="setting-duration" type="number" min="5" max="3600" value={settings.default_duration}
                onChange={(e) => setSettings({ ...settings, default_duration: e.target.value })} className={inp + " font-mono"} />
              <div className="flex flex-wrap gap-2 mt-2">
                {DURATIONS.map((d) => (
                  <button key={d} type="button" data-testid={`setting-duration-${d}`}
                    onClick={() => setSettings({ ...settings, default_duration: d })}
                    className={`font-mono text-[10px] px-2 py-1 rounded-sm uppercase tracking-widest ${Number(settings.default_duration) === d ? "ff-pill-active" : "ff-pill"}`}>
                    {d}s · {fmtDur(d)}
                  </button>
                ))}
              </div>
            </div>
          </div>
        </div>

        <button
          data-testid="save-settings-btn"
          onClick={save}
          disabled={saving}
          className="flex items-center gap-2 bg-[#00E5FF] text-black font-semibold text-sm px-5 py-2.5 rounded-sm hover:bg-[#33EFFF] disabled:opacity-60 transition-colors"
        >
          {saving ? <Loader2 size={14} className="animate-spin" /> : <Save size={14} strokeWidth={2} />}
          Save settings
        </button>
      </div>
    </AppShell>
  );
}
