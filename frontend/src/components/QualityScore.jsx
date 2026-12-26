import React from "react";
import { qualityColor, qualityLabel } from "../lib/format";

export default function QualityScore({ score = null, report, compact = false }) {
  const color = qualityColor(score);
  const label = qualityLabel(score);
  return (
    <div data-testid="quality-score" className={compact ? "space-y-1" : "space-y-2"}>
      <div className="flex items-baseline justify-between">
        <span className="font-mono text-[10px] uppercase tracking-widest text-[var(--ff-text-muted)]">
          Sampled video QA score
        </span>
        <span className="font-mono text-[10px]" style={{ color }}>
          {label}
        </span>
      </div>
      <div className="flex items-center gap-3">
        <div className="font-mono tabular-nums font-semibold" style={{ color, fontSize: compact ? 20 : 28 }}>
          {score == null ? "Not assessed" : score}
          {score != null && <span className="text-[var(--ff-text-dim)] text-base">/100</span>}
        </div>
        {score != null && <div className="ff-progress flex-1">
          <span style={{ width: `${score}%`, background: color }} />
        </div>}
      </div>
      {report && !compact && <div className="space-y-2 text-xs text-[var(--ff-text-muted)]">
        <p>Technical checks: {report.technical_score == null ? "Incomplete" : `${report.technical_score}/100`}
          {report.technical_coverage != null && ` · ${report.technical_coverage}% coverage`}</p>
        <p>Visual review: {report.visual_score == null ? "Not assessed" : `${report.visual_score}/100 · ${report.frames_analyzed} sampled frames`}</p>
        {report.checks?.length > 0 && <ul className="space-y-1">
          {report.checks.map(check => <li key={check.name} className="flex justify-between">
            <span>{check.name.replaceAll("_", " ")}</span><span>{check.status.replaceAll("_", " ")}</span>
          </li>)}
        </ul>}
        {report.capped && <p>Score capped: release evidence is incomplete or a check did not pass.</p>}
        <p>Sampled playback and visual QA only; not a publishing approval or a prediction of retention.</p>
      </div>}
    </div>
  );
}
