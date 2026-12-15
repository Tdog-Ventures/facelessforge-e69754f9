import React, { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { toast } from "sonner";
import { Loader2, Save, CreditCard } from "lucide-react";
import AppShell from "../components/AppShell";
import TopBar from "../components/TopBar";
import { api, formatApiError } from "../lib/api";
import { TONES, VOICES, VISUAL_STYLES, ASPECTS, DURATIONS, fmtDur } from "../lib/createOptions";
import InfoTip, { USD_TIP, VOICE_COST_LINE, AFFILIATE_DISCLOSURE } from "../components/InfoTip";

const PROVIDERS = [
  { id: "deepseek", label: "DeepSeek", needsKey: true },
  { id: "anthropic", label: "Anthropic (Claude)", needsKey: true },
  { id: "gemini", label: "Google Gemini", needsKey: true },
  { id: "openai", label: "OpenAI", needsKey: true },
  { id: "groq", label: "Groq", needsKey: true },
  { id: "ollama", label: "Local model (Ollama)", needsKey: false },
];

const normProvider = (v) => {
  const s = String(v || "deepseek").toLowerCase();
  if (s.startsWith("anthropic") || s.startsWith("claude")) return "anthropic";
  if (s.startsWith("gemini") || s.startsWith("google")) return "gemini";
  if (s.startsWith("openai") || s.startsWith("gpt")) return "openai";
  if (s.startsWith("groq")) return "groq";
  if (s.startsWith("ollama") || s.startsWith("local")) return "ollama";
  return "deepseek";
};

export default function SettingsPage() {
  const [settings, setSettings] = useState(null);
  const [billing, setBilling] = useState(null);
  const [saving, setSaving] = useState(false);
  const [keyDrafts, setKeyDrafts] = useState({});
  const [keyBusy, setKeyBusy] = useState({});
  const [keyResults, setKeyResults] = useState({});
  const [ollamaModels, setOllamaModels] = useState(null); // null=loading, {reachable, models, message}
  const [voiceSettings, setVoiceSettings] = useState(null);
  const [cloneBusy, setCloneBusy] = useState(null);
  const [cloneConsent, setCloneConsent] = useState(false);
  const [cloneTest, setCloneTest] = useState(null);

  useEffect(() => {
    (async () => {
      try {
        const { data } = await api.get("/settings");
        data.preferred_provider = normProvider(data.preferred_provider);
        setSettings(data);
      } catch {/* ignore */}
      try {
        const { data } = await api.get("/billing/balance");
        setBilling(data);
      } catch {/* billing card degrades to link only */}
      try {
        const { data } = await api.get("/settings/voices");
        setVoiceSettings(data);
      } catch { /* voices section degrades */ }
      try {
        const { data } = await api.get("/providers/ollama/models");
        setOllamaModels(data);
      } catch {
        setOllamaModels({ reachable: false, models: [], message: "Local model unreachable." });
      }
    })();
  }, []);

  const save = async () => {
    const dur = Number(settings.default_duration);
    if (!(dur >= 30 && dur <= 1800)) {
      toast.error(dur > 1800 ? "Videos are capped at 30 minutes for now" : "Videos need to be at least 30 seconds");
      return;
    }
    setSaving(true);
    try {
      const { data } = await api.patch("/settings", {
        default_tone: settings.default_tone,
        default_visual_style: settings.default_visual_style,
        default_voice: settings.default_voice,
        default_duration: Number(settings.default_duration),
        default_aspect_ratio: settings.default_aspect_ratio,
        cost_limit_monthly: Number(settings.cost_limit_monthly),
        preferred_provider: normProvider(settings.preferred_provider),
        ollama_model: settings.ollama_model || "qwen2.5:3b-instruct",
      });
      data.preferred_provider = normProvider(data.preferred_provider);
      setSettings({ ...settings, ...data });
      toast.success("Settings saved");
    } catch (err) {
      toast.error("Save failed", { description: formatApiError(err.response?.data?.detail) || err.message });
    } finally {
      setSaving(false);
    }
  };

  const refreshKeys = async () => {
    try {
      const { data } = await api.get("/settings");
      setSettings((prev) => ({ ...prev, provider_keys: data.provider_keys }));
    } catch { /* keep current view */ }
  };

  const saveKey = async (pid) => {
    const val = (keyDrafts[pid] || "").trim();
    if (val.length < 8) { toast.error("Paste the full key first"); return; }
    setKeyBusy((b) => ({ ...b, [pid]: "save" }));
    try {
      await api.put(`/settings/provider-keys/${pid}`, { api_key: val });
      setKeyDrafts((d) => ({ ...d, [pid]: "" }));
      setKeyResults((r) => ({ ...r, [pid]: null }));
      await refreshKeys();
      toast.success("Key saved");
    } catch (err) {
      toast.error("Could not save key", { description: formatApiError(err.response?.data?.detail) || err.message });
    } finally { setKeyBusy((b) => ({ ...b, [pid]: null })); }
  };

  const removeKey = async (pid) => {
    setKeyBusy((b) => ({ ...b, [pid]: "remove" }));
    try {
      await api.delete(`/settings/provider-keys/${pid}`);
      setKeyResults((r) => ({ ...r, [pid]: null }));
      await refreshKeys();
      toast.success("Key removed");
    } catch (err) {
      toast.error("Could not remove key", { description: formatApiError(err.response?.data?.detail) || err.message });
    } finally { setKeyBusy((b) => ({ ...b, [pid]: null })); }
  };

  const refreshVoices = async () => {
    try {
      const { data } = await api.get("/settings/voices");
      setVoiceSettings(data);
    } catch { /* keep current view */ }
    await refreshKeys();
  };

  const cloneVoice = async (file) => {
    if (!file) return;
    if (!cloneConsent) { toast.error("Tick the consent box first"); return; }
    const form = new FormData();
    form.append("file", file);
    form.append("consent", "true");
    form.append("name", "My FacelessForge voice");
    setCloneBusy("clone");
    const tid = toast.loading("Cloning your voice in your ElevenLabs account…");
    try {
      const { data } = await api.post("/settings/voices/clone", form, { headers: { "Content-Type": "multipart/form-data" } });
      toast.success(data.message || "Voice cloned", { id: tid });
      await refreshVoices();
    } catch (err) {
      toast.error("Cloning failed", { id: tid, description: formatApiError(err.response?.data?.detail) || err.message });
    } finally { setCloneBusy(null); }
  };

  const deleteClone = async () => {
    setCloneBusy("delete");
    try {
      await api.delete("/settings/voices/clone");
      toast.success("Clone deleted — the voice slot in your ElevenLabs account is free again");
      await refreshVoices();
    } catch (err) {
      toast.error("Delete failed", { description: formatApiError(err.response?.data?.detail) || err.message });
    } finally { setCloneBusy(null); }
  };

  const testClone = async () => {
    setCloneBusy("test");
    try {
      const { data } = await api.post("/settings/voices/clone/test-line", {});
      setCloneTest(data);
      toast.success("Test line recorded");
    } catch (err) {
      toast.error("Test failed", { description: formatApiError(err.response?.data?.detail) || err.message });
    } finally { setCloneBusy(null); }
  };

  const setVoiceSource = async (source) => {
    try {
      await api.post("/settings/voices/key-source", { source });
      await refreshVoices();
      toast.success(source === "byok" ? "All voiceover now runs on your ElevenLabs key" : "Standard voices included again");
    } catch (err) {
      toast.error("Could not change", { description: formatApiError(err.response?.data?.detail) || err.message });
    }
  };

  const testKey = async (pid) => {
    setKeyBusy((b) => ({ ...b, [pid]: "test" }));
    try {
      const { data } = await api.post(`/settings/provider-keys/${pid}/test`);
      setKeyResults((r) => ({ ...r, [pid]: data }));
    } catch (err) {
      setKeyResults((r) => ({ ...r, [pid]: { ok: false, message: formatApiError(err.response?.data?.detail) || "Test failed." } }));
    } finally { setKeyBusy((b) => ({ ...b, [pid]: null })); }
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
          <Link to="/pricing" data-testid="settings-go-billing" className="font-mono text-[11px] tracking-widest uppercase bg-[#B08D57] text-black px-3 py-1.5 rounded-sm hover:bg-[#D4AF37]">Go to Billing →</Link>
        </div>
        <div className="border border-[var(--ff-border)] bg-[var(--ff-surface)] p-6 rounded-sm space-y-5">
          <h3 className="text-sm font-semibold text-[var(--ff-text)] mb-2">AI provider</h3>
          <div>
            <L>Preferred provider</L>
            <select
              data-testid="setting-provider"
              value={normProvider(settings.preferred_provider)}
              onChange={(e) => setSettings({ ...settings, preferred_provider: e.target.value })}
              className={inp + " font-mono uppercase text-xs"}
            >
              {PROVIDERS.map((p) => (<option key={p.id} value={p.id}>{p.label}</option>))}
            </select>
            <p className="font-mono text-[10px] text-[var(--ff-text-dim)] mt-2">
              If every provider fails, generation stops with an error — it never substitutes a template script.
            </p>
            {normProvider(settings.preferred_provider) === "ollama" && (
              <div className="mt-4" data-testid="ollama-model-picker">
                <L>Local model</L>
                {ollamaModels === null ? (
                  <p className="font-mono text-[10px] text-[var(--ff-text-dim)]">Checking the local model server…</p>
                ) : !ollamaModels.reachable ? (
                  <p className="font-mono text-[10px] text-rose-400" data-testid="ollama-unreachable">
                    Local model unreachable — the Ollama server did not answer. Generation will fall back to the cloud providers.
                  </p>
                ) : ollamaModels.models.length === 0 ? (
                  <p className="font-mono text-[10px] text-rose-400">No generation models installed on the local model server.</p>
                ) : (
                  <select
                    data-testid="setting-ollama-model"
                    value={settings.ollama_model || ollamaModels.selected || "qwen2.5:3b-instruct"}
                    onChange={(e) => setSettings({ ...settings, ollama_model: e.target.value })}
                    className={inp + " font-mono text-xs"}
                  >
                    {ollamaModels.models.map((m) => (<option key={m.name} value={m.name}>{m.name}</option>))}
                  </select>
                )}
                <p className="font-mono text-[10px] text-[var(--ff-text-dim)] mt-2">
                  Runs free on the EthinX server. Save settings to keep your choice.
                </p>
              </div>
            )}
            <div className="mt-4 space-y-3" data-testid="provider-keys">
              <L>Your own API keys (optional)</L>
              <p className="font-mono text-[10px] text-[var(--ff-text-dim)] -mt-2">
                Add your own key and that provider runs on your account instead of EthinX's. Leave blank to use the server key.
              </p>
              {PROVIDERS.map((p) => {
                const saved = settings.provider_keys?.[p.id]?.saved;
                const suffix = settings.provider_keys?.[p.id]?.suffix;
                const busy = keyBusy[p.id];
                const result = keyResults[p.id];
                return (
                  <div key={p.id} className="border border-[var(--ff-border)] rounded-sm p-3" data-testid={`provider-key-${p.id}`}>
                    <div className="flex items-center justify-between gap-2 flex-wrap">
                      <span className="text-sm text-[var(--ff-text)]">{p.label}</span>
                      {p.needsKey && saved && (
                        <span className="font-mono text-[10px] text-[var(--ff-accent)]" data-testid={`key-saved-${p.id}`}>Your key saved{suffix ? ` ····${suffix}` : ""}</span>
                      )}
                      {!p.needsKey && <span className="font-mono text-[10px] text-[var(--ff-text-dim)]">Runs on the server — no key needed</span>}
                    </div>
                    {p.needsKey && (
                      <input
                        type="password"
                        autoComplete="off"
                        data-testid={`key-input-${p.id}`}
                        placeholder={saved ? "Paste a new key to replace" : "Paste your API key"}
                        value={keyDrafts[p.id] || ""}
                        onChange={(e) => setKeyDrafts((d) => ({ ...d, [p.id]: e.target.value }))}
                        className={inp + " font-mono mt-2"}
                      />
                    )}
                    <div className="flex gap-2 mt-2 flex-wrap">
                      {p.needsKey && (
                        <button type="button" data-testid={`key-save-${p.id}`} disabled={!!busy} onClick={() => saveKey(p.id)}
                          className="font-mono text-[10px] px-2 py-1 rounded-sm uppercase tracking-widest ff-pill disabled:opacity-60">
                          {busy === "save" ? "Saving…" : saved ? "Replace key" : "Save key"}
                        </button>
                      )}
                      <button type="button" data-testid={`key-test-${p.id}`} disabled={!!busy} onClick={() => testKey(p.id)}
                        className="font-mono text-[10px] px-2 py-1 rounded-sm uppercase tracking-widest ff-pill disabled:opacity-60">
                        {busy === "test" ? "Testing…" : "Test key"}
                      </button>
                      {p.needsKey && saved && (
                        <button type="button" data-testid={`key-remove-${p.id}`} disabled={!!busy} onClick={() => removeKey(p.id)}
                          className="font-mono text-[10px] px-2 py-1 rounded-sm uppercase tracking-widest ff-pill disabled:opacity-60">
                          {busy === "remove" ? "Removing…" : "Remove"}
                        </button>
                      )}
                    </div>
                    {result && (
                      <p className={`font-mono text-[10px] mt-2 ${result.ok ? "text-[var(--ff-accent)]" : "text-rose-400"}`} data-testid={`key-result-${p.id}`}>{result.message}</p>
                    )}
                  </div>
                );
              })}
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


        <div className="border border-[var(--ff-border)] bg-[var(--ff-surface)] p-6 rounded-sm space-y-5" data-testid="voices-section">
          <h3 className="text-sm font-semibold text-[var(--ff-text)] mb-2">Voices</h3>
          <p className="text-xs text-[var(--ff-text-muted)]">
            {VOICE_COST_LINE}<InfoTip text={USD_TIP} label="About US dollar pricing" />
          </p>
          <p className="text-xs text-[var(--ff-text-muted)]">
            <a href={voiceSettings?.affiliate_url || "https://try.elevenlabs.io/xxsv7adtmcgq"} target="_blank" rel="noreferrer" className="underline">Get an ElevenLabs account</a>
            {" "}· {AFFILIATE_DISCLOSURE}
          </p>
          <div className="border border-[var(--ff-border)] rounded-sm p-3" data-testid="elevenlabs-key-card">
            <div className="flex items-center justify-between gap-2 flex-wrap">
              <span className="text-sm text-[var(--ff-text)]">Your ElevenLabs API key</span>
              {settings.provider_keys?.elevenlabs?.saved && (
                <span className="font-mono text-[10px] text-[var(--ff-accent)]">Your key saved ····{settings.provider_keys.elevenlabs.suffix}</span>
              )}
            </div>
            <p className="font-mono text-[10px] text-[var(--ff-text-dim)] mt-1">
              Find it in ElevenLabs under Profile → API keys. For cloning, edit the key and turn on Voices Write. Your clone lives in your account — FacelessForge never stores your voice.
            </p>
            <input type="password" autoComplete="off" data-testid="key-input-elevenlabs"
              placeholder={settings.provider_keys?.elevenlabs?.saved ? "Paste a new key to replace" : "Paste your ElevenLabs API key"}
              value={keyDrafts.elevenlabs || ""} onChange={(e) => setKeyDrafts((d) => ({ ...d, elevenlabs: e.target.value }))}
              className={inp + " font-mono mt-2"} />
            <div className="flex gap-2 mt-2 flex-wrap">
              <button type="button" data-testid="key-save-elevenlabs" disabled={!!keyBusy.elevenlabs} onClick={() => saveKey("elevenlabs").then(refreshVoices)}
                className="font-mono text-[10px] px-2 py-1 rounded-sm uppercase tracking-widest ff-pill disabled:opacity-60">
                {keyBusy.elevenlabs === "save" ? "Saving…" : settings.provider_keys?.elevenlabs?.saved ? "Replace key" : "Save key"}
              </button>
              <button type="button" data-testid="key-test-elevenlabs" disabled={!!keyBusy.elevenlabs} onClick={() => testKey("elevenlabs")}
                className="font-mono text-[10px] px-2 py-1 rounded-sm uppercase tracking-widest ff-pill disabled:opacity-60">
                {keyBusy.elevenlabs === "test" ? "Testing…" : "Test key"}
              </button>
              {settings.provider_keys?.elevenlabs?.saved && (
                <button type="button" data-testid="key-remove-elevenlabs" disabled={!!keyBusy.elevenlabs} onClick={() => removeKey("elevenlabs").then(refreshVoices)}
                  className="font-mono text-[10px] px-2 py-1 rounded-sm uppercase tracking-widest ff-pill disabled:opacity-60">Remove</button>
              )}
            </div>
            {keyResults.elevenlabs && (
              <p className={`font-mono text-[10px] mt-2 ${keyResults.elevenlabs.ok ? "text-[var(--ff-accent)]" : "text-rose-400"}`} data-testid="key-result-elevenlabs">{keyResults.elevenlabs.message}</p>
            )}
          </div>
          <div>
            <L>Standard voices run on</L>
            <div className="flex gap-2 flex-wrap">
              <button type="button" data-testid="voice-source-server" onClick={() => setVoiceSource("server")}
                className={`font-mono text-[10px] px-3 py-2 rounded-sm uppercase tracking-widest ${(voiceSettings?.voice_key_source || "server") === "server" ? "ff-pill-active" : "ff-pill"}`}>
                Included with your plan
              </button>
              <button type="button" data-testid="voice-source-byok" onClick={() => setVoiceSource("byok")}
                className={`font-mono text-[10px] px-3 py-2 rounded-sm uppercase tracking-widest ${voiceSettings?.voice_key_source === "byok" ? "ff-pill-active" : "ff-pill"}`}>
                My ElevenLabs key
              </button>
            </div>
          </div>
          <div className="border border-[var(--ff-border)] rounded-sm p-3 space-y-3" data-testid="clone-card">
            <div className="text-sm text-[var(--ff-text)]">Clone your voice</div>
            {voiceSettings?.voice_clone?.status === "ready" ? (
              <div className="space-y-2">
                <p className="text-xs text-[var(--ff-accent)]">Your clone is ready — pick “Your voice — personal clone” when you create a video.</p>
                <div className="flex gap-2 flex-wrap">
                  <button type="button" data-testid="clone-test-btn" disabled={!!cloneBusy} onClick={testClone}
                    className="font-mono text-[10px] px-2 py-1 rounded-sm uppercase tracking-widest ff-pill disabled:opacity-60">
                    {cloneBusy === "test" ? "Recording…" : "Hear my clone"}
                  </button>
                  <button type="button" data-testid="clone-delete-btn" disabled={!!cloneBusy} onClick={deleteClone}
                    className="font-mono text-[10px] px-2 py-1 rounded-sm uppercase tracking-widest ff-pill disabled:opacity-60">
                    {cloneBusy === "delete" ? "Deleting…" : "Delete clone"}
                  </button>
                </div>
                {cloneTest?.audio_url && (
                  <audio controls src={cloneTest.audio_url} className="w-full" data-testid="clone-test-audio" />
                )}
                <p className="text-xs text-[var(--ff-text-muted)]">To replace it, tick consent and upload a new sample below — the old clone is deleted from your ElevenLabs account.</p>
              </div>
            ) : (
              <p className="text-xs text-[var(--ff-text-muted)]">Upload 1–5 minutes of clear speech from a quiet room (mp3, wav or m4a). The clone is created in your ElevenLabs account, on your plan.</p>
            )}
            <label className="flex items-start gap-2 text-xs text-[var(--ff-text-muted)]">
              <input type="checkbox" data-testid="clone-consent" checked={cloneConsent} onChange={(e) => setCloneConsent(e.target.checked)} className="mt-0.5" />
              This is my own voice, or I have permission to clone it.
            </label>
            <label className={`inline-block font-mono text-[10px] uppercase tracking-widest px-3 py-2 rounded-md ${cloneConsent && settings.provider_keys?.elevenlabs?.saved ? "bg-[#B08D57] text-black cursor-pointer" : "bg-[var(--ff-track)] text-[var(--ff-text-dim)] cursor-not-allowed"}`}>
              {cloneBusy === "clone" ? "Cloning…" : "Upload voice sample"}
              <input data-testid="clone-upload" type="file" accept="audio/*" className="hidden" disabled={!cloneConsent || !settings.provider_keys?.elevenlabs?.saved}
                onChange={(e) => cloneVoice(e.target.files?.[0])} />
            </label>
            {!settings.provider_keys?.elevenlabs?.saved && (
              <p className="text-xs text-amber-400">Add your ElevenLabs API key above first — cloning uses your own account.</p>
            )}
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
              <input data-testid="setting-duration" type="number" min="30" max="1800" value={settings.default_duration}
                onChange={(e) => setSettings({ ...settings, default_duration: e.target.value })} className={inp + " font-mono"} />
              <p className="font-mono text-[10px] text-[var(--ff-text-dim)] mt-1">Pick a preset or type your own, in seconds (30–1800).</p>
              {Number(settings.default_duration) > 1800 && (
                <p className="font-mono text-[10px] text-rose-400 mt-1">Videos are capped at 30 minutes for now.</p>
              )}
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
          className="flex items-center gap-2 bg-[#B08D57] text-black font-semibold text-sm px-5 py-2.5 rounded-sm hover:bg-[#D4AF37] disabled:opacity-60 transition-colors"
        >
          {saving ? <Loader2 size={14} className="animate-spin" /> : <Save size={14} strokeWidth={2} />}
          Save settings
        </button>
      </div>
    </AppShell>
  );
}
