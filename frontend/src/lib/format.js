// Status metadata and helpers
export const STATUS_META = {
  DRAFT:               { label: "Draft",              color: "var(--ff-text-muted)", bg: "rgba(161,161,170,0.08)" },
  SCRIPT_GENERATED:    { label: "Script Ready",       color: "var(--ff-accent)", bg: "rgba(0,229,255,0.08)" },
  SCENES_GENERATED:    { label: "Scenes Ready",       color: "var(--ff-accent)", bg: "rgba(0,229,255,0.08)" },
  METADATA_GENERATED:  { label: "Metadata Ready",     color: "var(--ff-accent-2)", bg: "rgba(123,97,255,0.1)" },
  ASSETS_READY:        { label: "Assets Ready",       color: "var(--ff-accent-2)", bg: "rgba(123,97,255,0.1)" },
  READY_TO_RENDER:     { label: "Ready to Render",    color: "var(--ff-warning)", bg: "rgba(255,176,32,0.1)" },
  COMPLETED:           { label: "Completed",          color: "var(--ff-success)", bg: "rgba(0,255,102,0.1)" },
  FAILED:              { label: "Failed",             color: "var(--ff-error)", bg: "rgba(255,51,102,0.1)" },
};

export function qualityColor(score) {
  if (score >= 90) return "var(--ff-success)";
  if (score >= 70) return "var(--ff-accent)";
  if (score >= 40) return "var(--ff-warning)";
  return "var(--ff-error)";
}

export function qualityLabel(score) {
  if (score >= 90) return "Publish Ready";
  if (score >= 70) return "Good";
  if (score >= 40) return "Needs Work";
  return "Poor";
}

export function formatDuration(seconds) {
  const s = Math.max(0, Math.round(seconds));
  const m = Math.floor(s / 60);
  const r = s % 60;
  return `${m}:${String(r).padStart(2, "0")}`;
}

export function formatCurrency(n) {
  return `$${Number(n || 0).toFixed(2)}`;
}

export function relativeTime(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  const diff = (Date.now() - d.getTime()) / 1000;
  if (diff < 60) return "just now";
  if (diff < 3600) return `${Math.floor(diff / 60)}m ago`;
  if (diff < 86400) return `${Math.floor(diff / 3600)}h ago`;
  return `${Math.floor(diff / 86400)}d ago`;
}
