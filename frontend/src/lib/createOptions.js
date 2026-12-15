// Shared Create Project / Settings option lists — single source of truth.
export const TONES = [
  { value: "calm-authoritative", label: "Calm & authoritative", desc: "Steady, trusted delivery. Facts land with weight; the voice stays even and sure." },
  { value: "curious-expert", label: "Curious expert", desc: "An expert who is genuinely interested. Questions, discoveries and 'here is why' energy." },
  { value: "cinematic", label: "Cinematic", desc: "Big-screen narration. Slower, dramatic pacing with room to breathe between lines." },
  { value: "energetic", label: "Energetic", desc: "Fast, punchy and upbeat. Short sentences, high pace — built to stop the scroll." },
  { value: "mysterious", label: "Mysterious", desc: "Lower, slower, with tension. Withholds answers and builds intrigue." },
  { value: "warm-narrative", label: "Warm narrative", desc: "Storytelling warmth. Personal and human, like a friend explaining something they love." },
];
export const TONE_VALUES = TONES.map((x) => x.value);
export const VOICES = [
  { id: "aussie-expressive-male", label: "Aussie & expressive — male", voice_id: "HhZz3hiP5lrqMIJOxTVX", desc: "Australian male in his 30s, natural and expressive. Sounds like a local talking to you, not reading at you.", pairs: ["energetic", "curious-expert", "warm-narrative"] },
  { id: "calm-steady-male", label: "Calm & steady — male", voice_id: "onwK4e9ZLuTAKqWW03F9", desc: "Steady broadcaster delivery. Even, trusted, unhurried — the voice of a documentary narrator.", pairs: ["calm-authoritative", "curious-expert"] },
  { id: "deep-dramatic-male", label: "Deep & dramatic — male", voice_id: "nPczCjzI2devNBz1zQrb", desc: "Deep, resonant and comforting with real weight. Built for tension and big moments.", pairs: ["mysterious", "cinematic"] },
  { id: "warm-storyteller-male", label: "Warm storyteller — male", voice_id: "JBFqnCBsd6RMkjVDRZzb", desc: "Warm, captivating storytelling voice. Draws the viewer in like a story around a fire.", pairs: ["warm-narrative", "cinematic"] },
  { id: "warm-friendly-female", label: "Warm & friendly — female", voice_id: "hpp4J3VqNfWAUOO0d1Us", desc: "Professional, bright and warm. Approachable and human — good for explainers people trust.", pairs: ["warm-narrative", "calm-authoritative"] },
  { id: "bright-energetic-female", label: "Bright & energetic — female", voice_id: "cgSgspJ2msm6clMCkdW9", desc: "Playful, bright and warm with pace. Keeps short videos moving and upbeat.", pairs: ["energetic", "curious-expert"] },
  { id: "clear-confident-female", label: "Clear & confident — female", voice_id: "EXAVITQu4vr4xnSDxMaL", desc: "Mature, reassuring and confident. Clear diction that carries facts without sounding cold.", pairs: ["calm-authoritative", "curious-expert"] },
  { id: "aussie-warm-female", label: "Adwewin Bling — Aussie & warm female", voice_id: "45QK5CxiD3FlRfGSmrSb", desc: "Adwewin Bling — a generated Australian female voice, warm and middle-aged. Local and relatable for Australian audiences.", pairs: ["warm-narrative", "energetic"] },
  { id: "avago-bling", label: "Avago Bling — Aussie male", voice_id: "LMccyvLB3eNj1UYveh6q", desc: "Avago Bling — a generated Australian male voice. Energetic, local and expressive.", pairs: ["energetic", "curious-expert", "warm-narrative", "calm-authoritative"] },
];
export const VISUAL_STYLES = [
  { value: "cinematic b-roll", label: "Cinematic b-roll", desc: "Film-style stock footage with slow, sweeping movement. The classic explainer look." },
  { value: "moody minimal", label: "Moody minimal", desc: "Dark, sparse visuals with a darker grade. Single strong subjects, lots of shadow." },
  { value: "motion graphic heavy", label: "Motion graphics", desc: "Bold on-screen text and graphic moments carry the key points over clean backgrounds." },
  { value: "archival + painterly", label: "Archival + painterly", desc: "Real historical and archive imagery first, with a warm painterly grade. Best for history topics." },
  { value: "anime-inspired", label: "Anime-inspired", desc: "Vivid, stylised colour and illustrated-looking scenes. Note: sourced from real footage and stills, so it feels illustrated rather than true hand-drawn animation." },
  { value: "stock + text cards", label: "Stock + text cards", desc: "Bright stock footage with a big readable text card for every key point. Great for social feeds." },
];
export const MONETISATION = [
  { value: "Grow channel to 50k subs", desc: "Success = subscribers. Script hooks fast, holds retention, ends with a subscribe invitation." },
  { value: "Sell my product", desc: "Success = sales. Script builds the problem, presents your product as the answer, ends with a buy invitation." },
  { value: "Build authority", desc: "Success = trust. Script teaches something genuinely useful and positions you as the go-to source." },
  { value: "Ads", desc: "Success = watch time and ad revenue. Strong open loops, steady pacing, advertiser-safe." },
  { value: "Ads + affiliate", desc: "Success = ad revenue plus affiliate clicks. Watch time first, with a natural product recommendation." },
  { value: "Affiliate", desc: "Success = affiliate clicks. The recommended product is shown in use, with a link invitation." },
  { value: "Digital product", desc: "Success = digital product sales. Teach the core idea, show the transformation, invite viewers to get the full product." },
  { value: "Sponsorship", desc: "Success = sponsor appeal. High production quality and brand safety, with a natural sponsor slot." },
];
export const CTAS = [
  { value: "Visit website", desc: "Sends viewers to your website for more detail." },
  { value: "Subscribe", desc: "Asks viewers to subscribe to the channel." },
  { value: "Buy product", desc: "Direct purchase invitation." },
  { value: "Join newsletter", desc: "Builds your email list." },
  { value: "Book a call", desc: "Invites viewers to book a call with you." },
  { value: "Watch next video", desc: "Chains viewers into your next video on the topic." },
  { value: "Follow for more", desc: "Social follow invitation for short-form feeds." },
];
export const ASPECTS = [
  { value: "9:16", label: "9:16 · Shorts/Reels", resolution: "1080x1920" },
  { value: "16:9", label: "16:9 · YouTube", resolution: "1920x1080" },
  { value: "1:1", label: "1:1 · Square", resolution: "1080x1080" },
];
export const DURATIONS = [30, 60, 90, 180, 300, 600];
export const fmtDur = (s) => `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
export const countWords = (txt) => (txt.match(/\b\w+\b/g) || []).length;

