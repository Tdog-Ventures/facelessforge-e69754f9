import React, { useState } from "react";

// Small "i" tooltip: hover on desktop, tap/click and keyboard focus on touch.
// Used for details that should not clutter the visible line (e.g. currency).
export default function InfoTip({ text, label = "More info" }) {
  const [show, setShow] = useState(false);
  return (
    <span className="relative inline-flex align-middle ml-1">
      <button
        type="button"
        aria-label={label}
        aria-expanded={show}
        onMouseEnter={() => setShow(true)}
        onMouseLeave={() => setShow(false)}
        onFocus={() => setShow(true)}
        onBlur={() => setShow(false)}
        onClick={(e) => { e.preventDefault(); setShow((v) => !v); }}
        className="inline-flex items-center justify-center w-4 h-4 rounded-full bg-amber-500/20 border border-amber-400/40 text-[var(--ff-primary)] text-[10px] font-bold cursor-pointer"
      >
        i
      </button>
      {show && (
        <span
          role="tooltip"
          className="absolute left-1/2 -translate-x-1/2 bottom-6 w-64 bg-[var(--ff-surface-2)] text-xs text-[var(--ff-text)] px-3 py-2 rounded-md shadow-lg z-50 border border-[var(--ff-border)]"
        >
          {text}
        </span>
      )}
    </span>
  );
}

export const USD_TIP = "ElevenLabs prices are in US dollars. US$5 is about A$7–8 at typical exchange rates — check the current rate when you buy.";

export const VOICE_COST_LINE =
  "Standard voices are included with your plan. To clone your own voice, you'll need your own ElevenLabs account and API key — your clone lives in your account, under your control, and voiceover using it runs on your ElevenLabs credits. Cloning needs a paid ElevenLabs plan. Rough guide: a 90-second video uses about 1.5 minutes of voiceover; ElevenLabs Starter (US$6/month) covers about 30 minutes a month, and a US$5 top-up adds about 25 more minutes.";

export const AFFILIATE_DISCLOSURE =
  "Sign up through this link and EthinX may earn a commission from ElevenLabs, at no extra cost to you.";
