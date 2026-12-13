import React, { useState } from "react";
import { useNavigate } from "react-router-dom";
import { Loader2, Sparkles } from "lucide-react";
import { toast } from "sonner";
import AppShell from "../components/AppShell";
import TopBar from "../components/TopBar";
import { api, formatApiError } from "../lib/api";

const PLATFORMS = [
  { key: "instagram", label: "Instagram" },
  { key: "facebook", label: "Facebook" },
  { key: "threads", label: "Threads" },
];

const TONES = [
  { value: "calm-authoritative", label: "Calm & authoritative", desc: "Steady, trusted delivery. Facts land with weight; the voice stays even and sure." },
  { value: "curious-expert", label: "Curious expert", desc: "An expert who is genuinely interested. Questions, discoveries and 'here is why' energy." },
  { value: "cinematic", label: "Cinematic", desc: "Big-screen narration. Slower, dramatic pacing with room to breathe between lines." },
  { value: "energetic", label: "Energetic", desc: "Fast, punchy and upbeat. Short sentences, high pace — built to stop the scroll." },
  { value: "mysterious", label: "Mysterious", desc: "Lower, slower, with tension. Withholds answers and builds intrigue." },
  { value: "warm-narrative", label: "Warm narrative", desc: "Storytelling warmth. Personal and human, like a friend explaining something they love." },
];
const TONE_VALUES = TONES.map((x) => x.value);
const VOICES = [
  { id: "aussie-expressive-male", label: "Aussie & expressive — male", voice_id: "HhZz3hiP5lrqMIJOxTVX", desc: "Australian male in his 30s, natural and expressive. Sounds like a local talking to you, not reading at you.", pairs: ["energetic", "curious-expert", "warm-narrative"] },
  { id: "calm-steady-male", label: "Calm & steady — male", voice_id: "onwK4e9ZLuTAKqWW03F9", desc: "Steady broadcaster delivery. Even, trusted, unhurried — the voice of a documentary narrator.", pairs: ["calm-authoritative", "curious-expert"] },
  { id: "deep-dramatic-male", label: "Deep & dramatic — male", voice_id: "nPczCjzI2devNBz1zQrb", desc: "Deep, resonant and comforting with real weight. Built for tension and big moments.", pairs: ["mysterious", "cinematic"] },
  { id: "warm-storyteller-male", label: "Warm storyteller — male", voice_id: "JBFqnCBsd6RMkjVDRZzb", desc: "Warm, captivating storytelling voice. Draws the viewer in like a story around a fire.", pairs: ["warm-narrative", "cinematic"] },
  { id: "warm-friendly-female", label: "Warm & friendly — female", voice_id: "hpp4J3VqNfWAUOO0d1Us", desc: "Professional, bright and warm. Approachable and human — good for explainers people trust.", pairs: ["warm-narrative", "calm-authoritative"] },
  { id: "bright-energetic-female", label: "Bright & energetic — female", voice_id: "cgSgspJ2msm6clMCkdW9", desc: "Playful, bright and warm with pace. Keeps short videos moving and upbeat.", pairs: ["energetic", "curious-expert"] },
  { id: "clear-confident-female", label: "Clear & confident — female", voice_id: "EXAVITQu4vr4xnSDxMaL", desc: "Mature, reassuring and confident. Clear diction that carries facts without sounding cold.", pairs: ["calm-authoritative", "curious-expert"] },
  { id: "aussie-warm-female", label: "Aussie & warm — female", voice_id: "45QK5CxiD3FlRfGSmrSb", desc: "Australian female, middle-aged and warm. Local and relatable for Australian audiences.", pairs: ["warm-narrative", "energetic"] },
  { id: "troy-clone", label: "Your voice — Troy clone", voice_id: "kq0Y9X6PiaL98w7VYlV3", desc: "Troy's approved voice clone. Use when the video should sound like Troy himself.", pairs: TONE_VALUES },
];
const VISUAL_STYLES = [
  { value: "cinematic b-roll", label: "Cinematic b-roll", desc: "Film-style stock footage with slow, sweeping movement. The classic explainer look." },
  { value: "moody minimal", label: "Moody minimal", desc: "Dark, sparse visuals with a darker grade. Single strong subjects, lots of shadow." },
  { value: "motion graphic heavy", label: "Motion graphics", desc: "Bold on-screen text and graphic moments carry the key points over clean backgrounds." },
  { value: "archival + painterly", label: "Archival + painterly", desc: "Real historical and archive imagery first, with a warm painterly grade. Best for history topics." },
  { value: "anime-inspired", label: "Anime-inspired", desc: "Vivid, stylised colour and illustrated-looking scenes. Note: sourced from real footage and stills, so it feels illustrated rather than true hand-drawn animation." },
  { value: "stock + text cards", label: "Stock + text cards", desc: "Bright stock footage with a big readable text card for every key point. Great for social feeds." },
];
const MONETISATION = [
  { value: "Grow channel to 50k subs", desc: "Success = subscribers. Script hooks fast, holds retention, ends with a subscribe invitation." },
  { value: "Sell my product", desc: "Success = sales. Script builds the problem, presents your product as the answer, ends with a buy invitation." },
  { value: "Build authority", desc: "Success = trust. Script teaches something genuinely useful and positions you as the go-to source." },
  { value: "Ads", desc: "Success = watch time and ad revenue. Strong open loops, steady pacing, advertiser-safe." },
  { value: "Ads + affiliate", desc: "Success = ad revenue plus affiliate clicks. Watch time first, with a natural product recommendation." },
  { value: "Affiliate", desc: "Success = affiliate clicks. The recommended product is shown in use, with a link invitation." },
  { value: "Digital product", desc: "Success = digital product sales. Teach the core idea, show the transformation, invite viewers to get the full product." },
  { value: "Sponsorship", desc: "Success = sponsor appeal. High production quality and brand safety, with a natural sponsor slot." },
];
const CTAS = [
  { value: "Visit website", desc: "Sends viewers to your website for more detail." },
  { value: "Subscribe", desc: "Asks viewers to subscribe to the channel." },
  { value: "Buy product", desc: "Direct purchase invitation." },
  { value: "Join newsletter", desc: "Builds your email list." },
  { value: "Book a call", desc: "Invites viewers to book a call with you." },
  { value: "Watch next video", desc: "Chains viewers into your next video on the topic." },
  { value: "Follow for more", desc: "Social follow invitation for short-form feeds." },
];
const ASPECTS = [
  { value: "9:16", label: "9:16 · Shorts/Reels", resolution: "1080x1920" },
  { value: "16:9", label: "16:9 · YouTube", resolution: "1920x1080" },
  { value: "1:1", label: "1:1 · Square", resolution: "1080x1080" },
];
const DURATIONS = [30, 60, 90, 180, 300, 600];
const fmtDur = (s) => `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
const countWords = (txt) => (txt.match(/\b\w+\b/g) || []).length;

const inputClass = "ff-input w-full border px-3 py-2.5 text-sm rounded-sm transition-colors";
const selectClass = "ff-select w-full border px-3 py-2.5 rounded-sm font-mono uppercase text-xs tracking-wider transition-colors";
const checkboxClass = "ff-checkbox h-4 w-4 rounded";

const Field = ({ label, name, controlId, children, hint, errors }) => {
  const targetId = controlId || `field-input-${name}`;
  const hintId = hint ? `hint-${name}` : undefined;
  const errorId = errors[name] ? `error-${name}` : undefined;
  const describedBy = [hintId, errorId].filter(Boolean).join(" ") || undefined;
  const hasError = Boolean(errors[name]);

  const attachControlProps = (node) => {
    if (!React.isValidElement(node)) return node;
    const tag = typeof node.type === "string" ? node.type : "";
    if (tag === "input" || tag === "textarea" || tag === "select") {
      return React.cloneElement(node, {
        id: node.props.id || targetId,
        "aria-invalid": hasError ? "true" : undefined,
        "aria-describedby": [node.props["aria-describedby"], describedBy].filter(Boolean).join(" ") || undefined,
      });
    }
    return node;
  };

  const enhancedChildren = React.Children.map(children, attachControlProps);

  return (
    <div className="space-y-2">
      <label
        htmlFor={targetId}
        className="ff-label font-mono text-[10px] uppercase tracking-widest flex items-center justify-between"
      >
        <span>{label}</span>
        {hint && (
          <span id={hintId} className="ff-hint normal-case tracking-normal">
            {hint}
          </span>
        )}
      </label>
      {enhancedChildren}
      {hasError && (
        <div
          id={errorId}
          role="alert"
          className="ff-error text-xs font-mono"
          data-testid={`error-${name}`}
        >
          {errors[name]}
        </div>
      )}
    </div>
  );
};

export default function CreateProjectPage() {
  const navigate = useNavigate();
  const [form, setForm] = useState({
    name: "",
    niche: "",
    topic: "",
    audience: "",
    tone: TONES[0].value,
    target_duration: 300,
    voice_style: VOICES[0].id,
    visual_style: VISUAL_STYLES[0].value,
    monetisation_intent: MONETISATION[1].value,
    cta_goal: CTAS[0].value,
    auto_post: false,
    platforms: PLATFORMS.map((p) => p.key),
    production_mode: "editorial",
    client_name: "",
    structured_brief: { service: "", offer: "", audience: "", location: "", problem: "" },
    verified_cta: { text: "", destination: "", verified: false },
    brand_assets_supplied: false,
    aspect_ratio: "9:16",
    resolution: "1080x1920",
  });
  const [errors, setErrors] = useState({});
  const [loading, setLoading] = useState(false);
  const [sourceUrl, setSourceUrl] = useState("");
  const [linkBusy, setLinkBusy] = useState(false);
  const [linkPreview, setLinkPreview] = useState(null);
  const [startMode, setStartMode] = useState("idea");
  const [scriptText, setScriptText] = useState("");
  const [durationTouched, setDurationTouched] = useState(false);
  const scriptWords = countWords(scriptText);
  const scriptEstSeconds = Math.max(5, Math.min(3600, Math.round(scriptWords / 2.5) || 0));

  const readLink = async () => {
    const url = sourceUrl.trim();
    if (!url) return;
    setLinkBusy(true);
    try {
      const { data } = await api.post("/projects/from-url/preview", { url });
      setLinkPreview(data);
      setForm((f) => ({
        ...f,
        name: data.suggested_name || f.name,
        niche: data.suggested_niche || f.niche,
        topic: data.suggested_topic || f.topic,
        audience: data.suggested_audience || f.audience,
        tone: TONE_VALUES.includes(data.suggested_tone) ? data.suggested_tone : f.tone,
      }));
      toast.success("Link read", { description: "Fields filled from the page — check them before creating." });
    } catch (err) {
      toast.error("Could not read that link", { description: formatApiError(err.response?.data?.detail) || err.message });
    } finally {
      setLinkBusy(false);
    }
  };

  const update = (k, v) => setForm({ ...form, [k]: v });
  const isCommercial = form.production_mode === "commercial_ad";

  const validate = () => {
    const e = {};
    if (!form.name.trim()) e.name = "Name is required";
    if (startMode === "link" && !linkPreview) e.source_url = "Read the link first so we can fill the fields from the page";
    if (startMode === "script") {
      if (scriptWords < 20) e.script_text = "Paste your full voiceover script — at least 20 words";
    } else {
      if (form.niche.trim().length < 3) e.niche = "At least 3 characters";
      if (form.topic.trim().length < 10) e.topic = "At least 10 characters";
      if (!form.audience.trim()) e.audience = "Audience is required";
    }
    if (!form.tone) e.tone = "Pick a tone";
    const d = Number(form.target_duration);
    if (!(d >= 5 && d <= 3600)) e.target_duration = "5–3600 seconds";
    if (isCommercial) {
      if (!form.client_name.trim()) e.client_name = "Client name is required";
      for (const key of ["service", "offer", "audience", "location"]) {
        if (!form.structured_brief[key].trim()) e[`brief_${key}`] = "Required for a commercial brief";
      }
      if (!form.verified_cta.text.trim() || !form.verified_cta.destination.trim() || !form.verified_cta.verified) e.verified_cta = "Enter and verify the CTA destination";
    }
    setErrors(e);
    return Object.keys(e).length === 0;
  };

  const submit = async (e) => {
    e.preventDefault();
    if (!validate()) return;
    setLoading(true);
    try {
      const voice = VOICES.find((v) => v.id === form.voice_style) || VOICES[0];
      const payload = {
        ...form,
        voice_style: voice.id,
        voice_id: voice.voice_id,
        target_duration: startMode === "script" && !durationTouched ? scriptEstSeconds : Number(form.target_duration),
      };
      if (startMode === "script") {
        payload.script_text = scriptText.trim();
        if (!payload.topic.trim()) payload.topic = scriptText.trim().slice(0, 200);
        if (!payload.niche.trim()) payload.niche = "general";
        if (!payload.audience.trim()) payload.audience = "general audience";
      }
      if (startMode === "link" && linkPreview) {
        payload.source_url = linkPreview.source_url;
        payload.source_excerpt = (linkPreview.excerpt || "").slice(0, 2000);
      }
      if (!isCommercial) {
        payload.client_name = "";
        payload.structured_brief = null;
        payload.verified_cta = null;
        payload.brand_assets_supplied = false;
      }
      const { data } = await api.post("/projects", payload);
      toast.success("Project created", { description: data.name });
      navigate(`/app/projects/${data.id}`);
    } catch (err) {
      toast.error("Could not create project", { description: formatApiError(err.response?.data?.detail) || err.message });
    } finally {
      setLoading(false);
    }
  };

  const durationDescribedBy = ["hint-target_duration", errors.target_duration ? "error-target_duration" : null]
    .filter(Boolean)
    .join(" ");
  const verifiedCtaDescribedBy = errors.verified_cta ? "error-verified_cta" : undefined;

  return (
    <AppShell>
      <TopBar title="Create Project" subtitle="New video package" />

      <div className="p-8">
        <form onSubmit={submit} data-testid="create-project-form" className="max-w-4xl space-y-8">
          <div className="ff-form-card p-6 rounded-sm space-y-5">
            <div className="flex items-center gap-2 text-[var(--ff-accent)] mb-2">
              <Sparkles size={14} strokeWidth={1.5} aria-hidden="true" />
              <span className="font-mono text-[10px] uppercase tracking-widest">Step 1 · Core idea</span>
            </div>
            <div className="grid grid-cols-1 md:grid-cols-3 gap-3" role="tablist" aria-label="How to start">
              {[
                { key: "link", label: "Website link", desc: "Paste a page link — we read it and fill the fields for you." },
                { key: "idea", label: "Type your own idea", desc: "Name the niche and topic; the AI writes the script." },
                { key: "script", label: "Paste your own script", desc: "Already have the words? Paste them — no AI writing needed." },
              ].map((o) => (
                <button key={o.key} type="button" role="tab" aria-selected={startMode === o.key} data-testid={`start-${o.key}`}
                  onClick={() => setStartMode(o.key)}
                  className={`text-left p-4 rounded-sm border ${startMode === o.key ? "ff-pill-active" : "ff-pill"}`}>
                  <span className="block text-sm font-medium">{o.label}</span>
                  <span className="block text-xs mt-1 opacity-80">{o.desc}</span>
                </button>
              ))}
            </div>
            {startMode === "link" && (
            <div className="space-y-2">
              <label htmlFor="field-source-url" className="ff-label font-mono text-[10px] uppercase tracking-widest flex items-center justify-between">
                <span>Start from a website link</span>
                <span className="ff-hint normal-case tracking-normal">Paste a link and we fill the fields from the page</span>
              </label>
              <div className="flex gap-2">
                <input
                  id="field-source-url"
                  data-testid="field-source-url"
                  type="url"
                  inputMode="url"
                  value={sourceUrl}
                  onChange={(e) => setSourceUrl(e.target.value)}
                  onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); readLink(); } }}
                  className={inputClass}
                  placeholder="https://example.com/article"
                />
                <button
                  type="button"
                  data-testid="button-read-link"
                  onClick={readLink}
                  disabled={linkBusy || !sourceUrl.trim()}
                  className="shrink-0 px-4 py-2.5 rounded-sm text-sm font-medium border disabled:opacity-50"
                >
                  {linkBusy ? "Reading…" : "Read link"}
                </button>
              </div>
              {linkPreview && (
                <div className="ff-hint text-xs space-y-1" data-testid="link-preview">
                  <p>Read from <a href={linkPreview.source_url} target="_blank" rel="noreferrer" className="underline">{linkPreview.source_url}</a> — fields below are filled from this page. Edit anything before creating.</p>
                  {linkPreview.excerpt && <p className="line-clamp-3">{linkPreview.excerpt}</p>}
                </div>
              )}
              {errors.source_url && <p className="text-xs text-[var(--ff-error)]" role="alert">{errors.source_url}</p>}
            </div>
            )}
            {startMode === "script" && (
              <div className="space-y-2">
                <Field label="Your script" name="script_text" hint="Paste the full voiceover script — it is saved exactly as written" errors={errors}>
                  <textarea data-testid="field-script-text" value={scriptText} onChange={(e) => setScriptText(e.target.value)} rows={8}
                    className={inputClass + " resize-none"} placeholder="Paste or write the full voiceover script here…" />
                </Field>
                <p className="ff-hint text-xs" data-testid="script-estimate">
                  {scriptWords} words · about {fmtDur(scriptEstSeconds)} of narration at a natural pace
                  {durationTouched ? " · using your Step 2 duration" : " · duration set from your script (change it in Step 2)"}
                </p>
              </div>
            )}
            {startMode !== "script" ? (<>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-5">
              <Field label="Project name" name="name" errors={errors}>
                <input
                  data-testid="field-name"
                  value={form.name}
                  onChange={(e) => update("name", e.target.value)}
                  className={inputClass}
                  placeholder="e.g. The Hidden Psychology of Dark Mode"
                />
              </Field>
              <Field label="YouTube niche" name="niche" hint="≥ 3 chars" errors={errors}>
                <input
                  data-testid="field-niche"
                  value={form.niche}
                  onChange={(e) => update("niche", e.target.value)}
                  className={inputClass}
                  placeholder="finance, design, history…"
                />
              </Field>
            </div>
            <Field label="Video topic" name="topic" hint="≥ 10 chars" errors={errors}>
              <textarea
                data-testid="field-topic"
                value={form.topic}
                onChange={(e) => update("topic", e.target.value)}
                rows={3}
                className={inputClass + " resize-none"}
                placeholder="What exactly will this video explain?"
              />
            </Field>
            <Field label="Who's watching? ⓘ" name="audience" hint="Who will watch this? This shapes voice + examples" errors={errors}>
              <input
                data-testid="field-audience"
                value={form.audience}
                onChange={(e) => update("audience", e.target.value)}
                className={inputClass}
                placeholder="e.g. Gen Z tech hobbyists, busy pros"
              />
            </Field>
            </>) : (
              <Field label="Project name" name="name" errors={errors}>
                <input data-testid="field-name-script" value={form.name} onChange={(e) => update("name", e.target.value)} className={inputClass} placeholder="e.g. My Harbour Bridge script" />
              </Field>
            )}
          </div>

          <div className="ff-form-card p-6 rounded-sm space-y-4">
            <div className="flex items-center gap-2 text-[var(--ff-accent)]">
              <Sparkles size={14} strokeWidth={1.5} aria-hidden="true" />
              <span className="font-mono text-[10px] uppercase tracking-widest">Optional · Paid client ad</span>
            </div>
            <div className="flex items-start gap-3">
              <input
                id="commercial-mode"
                data-testid="field-commercial"
                type="checkbox"
                checked={isCommercial}
                onChange={(e) => update("production_mode", e.target.checked ? "commercial_ad" : "editorial")}
                aria-describedby="commercial-mode-hint"
                className={`mt-0.5 ${checkboxClass}`}
              />
              <div>
                <label htmlFor="commercial-mode" className="text-sm font-medium text-[var(--ff-text)]">
                  This is a paid client ad (commercial)
                </label>
                <p id="commercial-mode-hint" className="ff-hint text-xs mt-1">
                  Leave unchecked for an editorial YouTube video. Commercial ads require client ground truth and verified CTA details.
                </p>
              </div>
            </div>
          </div>

          {isCommercial && (
            <div className="ff-form-card-accent p-6 rounded-sm space-y-5">
              <div className="flex items-center gap-2 text-[var(--ff-accent)] mb-2">
                <Sparkles size={14} strokeWidth={1.5} aria-hidden="true" />
                <span className="font-mono text-[10px] uppercase tracking-widest">Commercial ground truth · required</span>
              </div>
              <Field label="Client business name" name="client_name" errors={errors}>
                <input
                  data-testid="field-client-name"
                  value={form.client_name}
                  onChange={(e) => update("client_name", e.target.value)}
                  className={inputClass}
                  placeholder="e.g. Effective Wash"
                />
              </Field>
              <div className="grid grid-cols-1 md:grid-cols-2 gap-5">
                {[
                  ["service", "Advertised service", "Pressure washing"],
                  ["offer", "Offer", "Free driveway quote"],
                  ["audience", "Client audience", "Adelaide homeowners"],
                  ["location", "Location", "Adelaide, SA"],
                ].map(([key, label, placeholder]) => (
                  <Field key={key} label={label} name={`brief_${key}`} errors={errors}>
                    <input
                      data-testid={`field-brief-${key}`}
                      value={form.structured_brief[key]}
                      onChange={(e) => update("structured_brief", { ...form.structured_brief, [key]: e.target.value })}
                      className={inputClass}
                      placeholder={placeholder}
                    />
                  </Field>
                ))}
              </div>
              <Field label="Verified CTA" name="verified_cta" controlId="field-input-verified-cta-text" errors={errors}>
                <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                  <input
                    id="field-input-verified-cta-text"
                    data-testid="field-verified-cta-text"
                    aria-label="Verified CTA text"
                    aria-invalid={errors.verified_cta ? "true" : undefined}
                    aria-describedby={verifiedCtaDescribedBy}
                    value={form.verified_cta.text}
                    onChange={(e) => update("verified_cta", { ...form.verified_cta, text: e.target.value })}
                    className={inputClass}
                    placeholder="Call for a free quote"
                  />
                  <input
                    id="field-input-verified-cta-destination"
                    data-testid="field-verified-cta-destination"
                    aria-label="Verified CTA destination"
                    aria-invalid={errors.verified_cta ? "true" : undefined}
                    aria-describedby={verifiedCtaDescribedBy}
                    value={form.verified_cta.destination}
                    onChange={(e) => update("verified_cta", { ...form.verified_cta, destination: e.target.value })}
                    className={inputClass}
                    placeholder="https://… or tel:+61…"
                  />
                </div>
                <label
                  htmlFor="verified-cta-confirm"
                  className="flex items-center gap-2 text-sm text-[var(--ff-text)] mt-3"
                >
                  <input
                    id="verified-cta-confirm"
                    data-testid="field-verified-cta-checkbox"
                    type="checkbox"
                    checked={form.verified_cta.verified}
                    aria-invalid={errors.verified_cta ? "true" : undefined}
                    aria-describedby={verifiedCtaDescribedBy}
                    onChange={(e) => update("verified_cta", { ...form.verified_cta, verified: e.target.checked })}
                    className={checkboxClass}
                  />
                  <span>I verified this CTA with the client.</span>
                </label>
              </Field>
              <Field label="Brand assets supplied" name="brand_assets_supplied" hint="Feeds the release grounding gate" errors={errors}>
                <label htmlFor="field-input-brand_assets_supplied" className="flex items-center gap-2 text-sm text-[var(--ff-text)]">
                  <input
                    id="field-input-brand_assets_supplied"
                    type="checkbox"
                    data-testid="field-brand-assets"
                    checked={form.brand_assets_supplied}
                    onChange={(e) => update("brand_assets_supplied", e.target.checked)}
                    className={checkboxClass}
                  />
                  <span>The client supplied their own brand assets (logo, footage, product shots).</span>
                </label>
              </Field>
            </div>
          )}

          <div className="ff-form-card p-6 rounded-sm space-y-5">
            <div className="flex items-center gap-2 text-[var(--ff-accent-2)] mb-2">
              <Sparkles size={14} strokeWidth={1.5} aria-hidden="true" />
              <span className="font-mono text-[10px] uppercase tracking-widest">Step 2 · Production style</span>
            </div>
            <div className="grid grid-cols-1 md:grid-cols-3 gap-5">
              <div>
                <Field label="Tone" name="tone" errors={errors}>
                  <select data-testid="field-tone" value={form.tone} onChange={(e) => update("tone", e.target.value)} className={selectClass}>
                    {TONES.map((t) => (<option key={t.value} value={t.value}>{t.label}</option>))}
                  </select>
                </Field>
                <p className="ff-hint text-xs mt-2" data-testid="tone-desc">{(TONES.find((t) => t.value === form.tone) || {}).desc}</p>
              </div>
              <div>
                <Field label="Voice" name="voice_style" errors={errors}>
                  <select data-testid="field-voice" value={form.voice_style} onChange={(e) => update("voice_style", e.target.value)} className={selectClass}>
                    {VOICES.map((v) => (<option key={v.id} value={v.id}>{v.label}</option>))}
                  </select>
                </Field>
                <p className="ff-hint text-xs mt-2" data-testid="voice-desc">{(VOICES.find((v) => v.id === form.voice_style) || {}).desc}</p>
                <p className="ff-hint text-xs mt-1" data-testid="voice-pairing">
                  {((VOICES.find((v) => v.id === form.voice_style) || {}).pairs || []).includes(form.tone)
                    ? `Good match for the ${(TONES.find((t) => t.value === form.tone) || {}).label} tone.`
                    : `Pairs best with: ${((VOICES.find((v) => v.id === form.voice_style) || {}).pairs || []).map((p) => (TONES.find((t) => t.value === p) || {}).label).join(", ")}.`}
                </p>
              </div>
              <div>
                <Field label="Visual style" name="visual_style" errors={errors}>
                  <select data-testid="field-visual" value={form.visual_style} onChange={(e) => update("visual_style", e.target.value)} className={selectClass}>
                    {VISUAL_STYLES.map((t) => (<option key={t.value} value={t.value}>{t.label}</option>))}
                  </select>
                </Field>
                <p className="ff-hint text-xs mt-2" data-testid="visual-desc">{(VISUAL_STYLES.find((t) => t.value === form.visual_style) || {}).desc}</p>
              </div>
            </div>
            <Field label="Video shape" name="aspect_ratio" errors={errors}>
              <div className="flex flex-wrap gap-2" role="group" aria-label="Video shape">
                {ASPECTS.map((a) => (
                  <button key={a.value} type="button" data-testid={`aspect-${a.value}`} aria-pressed={form.aspect_ratio === a.value}
                    onClick={() => setForm({ ...form, aspect_ratio: a.value, resolution: a.resolution })}
                    className={`font-mono text-[10px] px-2 py-1 rounded-sm uppercase tracking-widest ${form.aspect_ratio === a.value ? "ff-pill-active" : "ff-pill"}`}>
                    {a.label}
                  </button>
                ))}
              </div>
            </Field>
            <Field label="Target duration (seconds)" name="target_duration" controlId="field-input-target_duration" hint="5 – 3600 · total video length (includes ~2.5s intro; narration budget shown on the project, editable later)" errors={errors}>
              <div className="flex flex-wrap items-center gap-3">
                <input
                  id="field-input-target_duration"
                  data-testid="field-duration"
                  type="number"
                  min={5}
                  max={3600}
                  aria-invalid={errors.target_duration ? "true" : undefined}
                  aria-describedby={durationDescribedBy}
                  value={form.target_duration}
                  onChange={(e) => { setDurationTouched(true); update("target_duration", e.target.value); }}
                  className={inputClass + " w-32 font-mono"}
                />
                <div className="flex flex-wrap gap-2" role="group" aria-label="Target duration presets">
                  {DURATIONS.map((d) => {
                    const selected = Number(form.target_duration) === d;
                    return (
                      <button
                        key={d}
                        type="button"
                        aria-pressed={selected}
                        onClick={() => { setDurationTouched(true); update("target_duration", d); }}
                        className={`font-mono text-[10px] px-2 py-1 rounded-sm uppercase tracking-widest ${
                          selected ? "ff-pill-active" : "ff-pill"
                        }`}
                      >
                        {d}s · {fmtDur(d)}
                      </button>
                    );
                  })}
                </div>
              </div>
            </Field>
          </div>

          <div className="ff-form-card p-6 rounded-sm space-y-5">
            <div className="flex items-center gap-2 text-[var(--ff-warning)] mb-2">
              <Sparkles size={14} strokeWidth={1.5} aria-hidden="true" />
              <span className="font-mono text-[10px] uppercase tracking-widest">Step 3 · Goals</span>
            </div>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-5">
              <div>
                <Field label="What's the goal? ⓘ" name="monetisation_intent" hint="What do you want this video to do?" errors={errors}>
                  <select data-testid="field-mon" value={form.monetisation_intent} onChange={(e) => update("monetisation_intent", e.target.value)} className={selectClass}>
                    {MONETISATION.map((t) => (<option key={t.value} value={t.value}>{t.value}</option>))}
                  </select>
                </Field>
                <p className="ff-hint text-xs mt-2" data-testid="goal-desc">{(MONETISATION.find((t) => t.value === form.monetisation_intent) || {}).desc}</p>
              </div>
              <div>
                <Field label="What should they do? ⓘ" name="cta_goal" hint="Main action you want viewer to take" errors={errors}>
                  <select data-testid="field-cta" value={form.cta_goal} onChange={(e) => update("cta_goal", e.target.value)} className={selectClass}>
                    {CTAS.map((t) => (<option key={t.value} value={t.value}>{t.value}</option>))}
                  </select>
                </Field>
                <p className="ff-hint text-xs mt-2" data-testid="cta-desc">{(CTAS.find((t) => t.value === form.cta_goal) || {}).desc}</p>
              </div>
            </div>
          </div>

          <div className="ff-form-card p-6 rounded-sm space-y-4">
            <div className="flex items-center gap-2 text-[var(--ff-success)] mb-2">
              <Sparkles size={14} strokeWidth={1.5} aria-hidden="true" />
              <span className="font-mono text-[10px] uppercase tracking-widest">Step 4 · Distribution</span>
            </div>
            <div className="flex items-center gap-3">
              <input
                id="auto-post"
                type="checkbox"
                checked={form.auto_post}
                onChange={(e) => setForm({ ...form, auto_post: e.target.checked })}
                className={checkboxClass}
              />
              <label htmlFor="auto-post" className="text-sm text-[var(--ff-text)]">
                Auto-post to social when the video is ready
              </label>
            </div>
            {form.auto_post && (
              <div className="pl-7 space-y-2">
                {PLATFORMS.map((p) => (
                  <label key={p.key} htmlFor={`auto-post-${p.key}`} className="flex items-center gap-2 text-sm text-[var(--ff-text)]">
                    <input
                      id={`auto-post-${p.key}`}
                      type="checkbox"
                      checked={form.platforms.includes(p.key)}
                      onChange={(e) => {
                        const next = e.target.checked
                          ? [...form.platforms, p.key]
                          : form.platforms.filter((x) => x !== p.key);
                        setForm({ ...form, platforms: next });
                      }}
                      className={checkboxClass}
                    />
                    <span>Auto-post to {p.label} when ready</span>
                  </label>
                ))}
              </div>
            )}
          </div>

          <div className="flex items-center gap-3">
            <button
              data-testid="create-project-submit"
              type="submit"
              disabled={loading}
              className="ff-btn-primary flex items-center gap-2 font-semibold text-sm px-5 py-2.5 rounded-sm"
            >
              {loading ? <Loader2 size={14} className="animate-spin" aria-hidden="true" /> : <Sparkles size={14} strokeWidth={2} aria-hidden="true" />}
              {loading ? "Creating" : "Create Project"}
            </button>
            <button
              type="button"
              onClick={() => navigate("/app/projects")}
              className="ff-btn-secondary text-sm px-4 py-2 rounded-sm"
            >
              Cancel
            </button>
          </div>
        </form>
      </div>
    </AppShell>
  );
}
