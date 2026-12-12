import React from "react";

export default function RenderHistory({ jobs }) {
  if (!jobs || jobs.length === 0) return null;
  return (
    <div className="border border-[var(--ff-border)] bg-[var(--ff-surface)] rounded-sm overflow-hidden">
      <div className="px-4 py-3 border-b border-[var(--ff-border)] font-mono text-[10px] uppercase tracking-widest text-[var(--ff-text-dim)]">
        Render history · {jobs.length} jobs
      </div>
      <div className="divide-y divide-[var(--ff-border)]">
        {jobs.slice(0, 8).map((j) => {
          const _s = String(j.status || "").toLowerCase();
          return (
          <div key={j.id} data-testid={`render-history-${j.id}`} className="px-4 py-3 flex items-center gap-3 text-sm">
            <span className="font-mono text-[10px] uppercase tracking-widest" style={{ color: _s === "completed" ? "var(--ff-success)" : _s === "failed" ? "var(--ff-error)" : _s === "cancelled" ? "var(--ff-text-muted)" : "var(--ff-accent)" }}>{_s}</span>
            <span className="font-mono text-[10px] text-[var(--ff-text-dim)]">{new Date(j.created_at).toLocaleString('en-AU', {timeZone: Intl.DateTimeFormat().resolvedOptions().timeZone, hour12:true})}</span>
            <span className="flex-1" />
            {j.output_url && <a href={j.output_url} target="_blank" rel="noreferrer" className="font-mono text-[10px] uppercase tracking-widest text-[var(--ff-accent)] hover:underline">Open</a>}
          </div>
          );
        })}
      </div>
    </div>
  );
}
