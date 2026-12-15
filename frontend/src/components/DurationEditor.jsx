import React, { useState } from "react";
import { toast } from "sonner";
import { Loader2, Pencil } from "lucide-react";
import { api, formatApiError } from "../lib/api";
import { formatDuration } from "../lib/format";
import { useConfirm } from "./ConfirmDialog";

const PRESETS = [30, 60, 90, 120, 180, 300, 600];

/**
 * Target-duration display + editor (13 Dec 2026).
 *
 * target_duration is the TOTAL video length the user picked. The narration
 * budget is the total minus the intro, shown alongside so 180s never looks
 * like a mysterious 178. Saving PATCHes the existing project endpoint; when
 * a script already exists the user is prompted to regenerate it so the
 * script never silently mismatches the new target.
 */
export default function DurationEditor({
  projectId,
  targetDuration,
  narrationSeconds,
  canEdit,
  hasScript,
  onSaved,
  onRegenerate,
}) {
  const [editing, setEditing] = useState(false);
  const [value, setValue] = useState(String(targetDuration || 300));
  const [saving, setSaving] = useState(false);
  const confirm = useConfirm();

  const narration =
    narrationSeconds != null
      ? Number(narrationSeconds)
      : Math.max(0, Number(targetDuration || 0) - 2.5);

  const open = () => {
    setValue(String(targetDuration || 300));
    setEditing(true);
  };

  const save = async () => {
    const next = Number(value);
    if (!(next >= 5 && next <= 3600)) {
      toast.error("Target duration must be 5–3600 seconds");
      return;
    }
    setSaving(true);
    try {
      const { data } = await api.patch(`/projects/${projectId}`, {
        target_duration: next,
      });
      setEditing(false);
      toast.success(`Target duration set to ${formatDuration(next)}`);
      if (onSaved) onSaved(data);
      if (hasScript && next !== Number(targetDuration) && onRegenerate) {
        const ok = await confirm({
          title: "Duration changed",
          description:
            "The existing script was written for the old duration. Regenerate it now so the narration matches the new target?",
          confirmLabel: "Regenerate script",
        });
        if (ok) await onRegenerate();
      }
    } catch (err) {
      toast.error("Could not change duration", {
        description: formatApiError(err.response?.data?.detail) || err.message,
      });
    } finally {
      setSaving(false);
    }
  };

  if (!editing) {
    return (
      <span className="inline-flex items-center gap-2" data-testid="duration-display">
        <span className="font-mono text-[10px] text-[var(--ff-text-dim)] uppercase tracking-widest">
          Target {formatDuration(targetDuration)} · narration ~{formatDuration(Math.round(narration))}
        </span>
        {canEdit && (
          <button
            type="button"
            data-testid="duration-edit-btn"
            onClick={open}
            className="inline-flex items-center gap-1 text-[10px] font-mono uppercase tracking-widest text-[var(--ff-accent)] hover:underline"
          >
            <Pencil size={10} /> Edit
          </button>
        )}
      </span>
    );
  }

  return (
    <span className="inline-flex items-center gap-2 flex-wrap" data-testid="duration-editor">
      <label className="font-mono text-[10px] uppercase tracking-widest text-[var(--ff-text-dim)]">
        Target (seconds)
      </label>
      <input
        type="number"
        min={5}
        max={3600}
        data-testid="duration-input"
        value={value}
        onChange={(e) => setValue(e.target.value)}
        className="w-24 bg-[var(--ff-surface-2)] border border-[var(--ff-input-border)] text-[var(--ff-text)] text-sm px-2 py-1 rounded-sm"
      />
      <span className="flex gap-1 flex-wrap" role="group" aria-label="Duration presets">
        {PRESETS.map((d) => (
          <button
            key={d}
            type="button"
            data-testid={`duration-preset-${d}`}
            onClick={() => setValue(String(d))}
            className={`text-[10px] font-mono px-2 py-1 rounded-sm border ${
              Number(value) === d
                ? "border-[var(--ff-accent)] text-[var(--ff-accent)]"
                : "border-[var(--ff-input-border)] text-[var(--ff-text-muted)]"
            }`}
          >
            {formatDuration(d)}
          </button>
        ))}
      </span>
      <span className="font-mono text-[10px] text-[var(--ff-text-dim)]">
        narration ~{formatDuration(Math.max(0, Math.round(Number(value || 0) - 2.5)))}
      </span>
      <button
        type="button"
        data-testid="duration-save-btn"
        onClick={save}
        disabled={saving}
        className="inline-flex items-center gap-1 bg-[#B08D57] text-black text-[10px] font-semibold font-mono uppercase tracking-widest px-3 py-1.5 rounded-sm hover:bg-[#D4AF37] disabled:opacity-50"
      >
        {saving && <Loader2 size={10} className="animate-spin" />} Save
      </button>
      <button
        type="button"
        data-testid="duration-cancel-btn"
        onClick={() => setEditing(false)}
        disabled={saving}
        className="text-[10px] font-mono uppercase tracking-widest text-[var(--ff-text-muted)] hover:text-[var(--ff-text)] border border-[var(--ff-input-border)] px-3 py-1.5 rounded-sm disabled:opacity-50"
      >
        Cancel
      </button>
    </span>
  );
}
