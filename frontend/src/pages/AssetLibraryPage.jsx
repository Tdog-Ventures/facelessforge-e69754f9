import React, { useEffect, useState } from "react";
import AppShell from "../components/AppShell";
import TopBar from "../components/TopBar";
import { api, formatApiError } from "../lib/api";
import { Link } from "react-router-dom";
import { Boxes, ExternalLink, Trash2, Loader2 } from "lucide-react";
import { toast } from "sonner";
import { useAuth } from "../lib/auth";
import { useConfirm } from "../components/ConfirmDialog";

const TYPE_META = {
  stock_video: { label: "Video · Pexels", color: "#D4AF37" },
  stock_image: { label: "Photo · Pexels", color: "#B08D57" },
  thumbnail_concept: { label: "Thumbnail brief", color: "#D4AF37" },
  generated_thumbnail: { label: "Thumbnail · image", color: "#10B981" },
  voiceover_audio: { label: "Voiceover · audio", color: "#F46E7A" },
  client_video: { label: "My upload · video", color: "#10B981" },
  client_image: { label: "My upload · photo", color: "#10B981" },
  before_after: { label: "My upload", color: "#10B981" },
};

const FILTERS = [
  { id: "all", label: "All" },
  { id: "mine", label: "My uploads" },
  { id: "stock", label: "Stock library" },
  { id: "thumbnail_concept", label: "Thumbnails" },
  { id: "voiceover_audio", label: "Voiceover" },
];

export default function AssetLibraryPage() {
  const { user } = useAuth();
  const confirm = useConfirm();
  const canEdit = user && user.role !== "viewer";
  const [projects, setProjects] = useState([]);
  const [loading, setLoading] = useState(true);
  const [details, setDetails] = useState({});
  const [filter, setFilter] = useState("all");
  const [removing, setRemoving] = useState(null);
  const [stats, setStats] = useState(null);

  const fetchAll = async () => {
    setLoading(true);
    try {
      const { data } = await api.get("/projects");
      setProjects(data);
      const results = await Promise.all(
        data.map((p) => api.get(`/projects/${p.id}`).then((r) => [p.id, r.data]).catch(() => [p.id, null]))
      );
      const map = {};
      results.forEach(([id, v]) => { if (v) map[id] = v; });
      setDetails(map);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => { fetchAll(); }, []);
  useEffect(() => {
    api.get("/assets/library-stats").then(({ data }) => setStats(data)).catch(() => {});
  }, [details]);

  const remove = async (projectId, asset) => {
    const ok = await confirm({
      title: "Remove this asset?",
      description: "It will be detached from its scene and deleted.",
      confirmLabel: "Remove",
      tone: "destructive",
    });
    if (!ok) return;
    setRemoving(asset.id);
    try {
      await api.delete(`/projects/${projectId}/assets/${asset.id}`);
      toast.success("Asset removed");
      await fetchAll();
    } catch (err) {
      toast.error("Remove failed", { description: formatApiError(err.response?.data?.detail) || err.message });
    } finally {
      setRemoving(null);
    }
  };

  if (loading) {
    return (
      <AppShell>
        <TopBar title="Asset Library" />
        <div className="p-8 text-sm text-[var(--ff-text-dim)] font-mono">Loading…</div>
      </AppShell>
    );
  }

  const allAssets = [];
  Object.entries(details).forEach(([pid, v]) => {
    (v.assets || []).forEach((a) => {
      const scene = (v.scenes || []).find((s) => s.id === a.scene_id);
      allAssets.push({ ...a, projectName: v.project.name, projectId: pid, sceneNumber: scene?.scene_number });
    });
  });

  const visible = allAssets.filter((a) => {
    if (filter === "all") return true;
    if (filter === "mine") return ["user_upload", "client_upload"].includes(a.provenance) || a.source === "client_upload";
    if (filter === "stock") return a.asset_type === "stock_video" || a.asset_type === "stock_image";
    return a.asset_type === filter;
  });

  return (
    <AppShell>
      <TopBar title="Asset Library" subtitle={`${allAssets.length} items`} />
      <div className="p-8 space-y-6">
        {stats && (
          <div className="grid grid-cols-2 md:grid-cols-4 gap-3" data-testid="library-stats">
            <div className="border border-[var(--ff-border)] bg-[var(--ff-surface)] rounded-sm p-3">
              <div className="font-mono text-[10px] uppercase tracking-widest text-[var(--ff-text-dim)]">Stock library</div>
              <div className="text-lg text-[var(--ff-text)]">{stats.library_count} clips</div>
              <div className="text-xs text-[var(--ff-text-muted)]">Saved once, reused first — never downloaded twice</div>
            </div>
            <div className="border border-[var(--ff-border)] bg-[var(--ff-surface)] rounded-sm p-3">
              <div className="font-mono text-[10px] uppercase tracking-widest text-[var(--ff-text-dim)]">Library size</div>
              <div className="text-lg text-[var(--ff-text)]">{stats.library_mb} MB</div>
            </div>
            <div className="border border-[var(--ff-border)] bg-[var(--ff-surface)] rounded-sm p-3">
              <div className="font-mono text-[10px] uppercase tracking-widest text-[var(--ff-text-dim)]">My uploads</div>
              <div className="text-lg text-[var(--ff-text)]">{stats.my_uploads_count} files</div>
              <div className="text-xs text-[var(--ff-text-muted)]">Private to you, used before stock</div>
            </div>
            <div className="border border-[var(--ff-border)] bg-[var(--ff-surface)] rounded-sm p-3">
              <div className="font-mono text-[10px] uppercase tracking-widest text-[var(--ff-text-dim)]">My uploads size</div>
              <div className="text-lg text-[var(--ff-text)]">{stats.my_uploads_mb} MB</div>
            </div>
          </div>
        )}
        <div className="flex border border-[var(--ff-border)] rounded-sm overflow-hidden w-fit">
          {FILTERS.map((f) => (
            <button
              key={f.id}
              data-testid={`asset-filter-${f.id}`}
              onClick={() => setFilter(f.id)}
              className={`px-4 py-2 font-mono text-[10px] uppercase tracking-widest transition-colors ${
                filter === f.id ? "bg-[#B08D57] text-black" : "text-[var(--ff-text-muted)] hover:text-[var(--ff-text)] hover:bg-[var(--ff-surface-2)]"
              }`}
            >
              {f.label}
            </button>
          ))}
        </div>

        {visible.length === 0 ? (
          <div className="border border-[var(--ff-border)] border-dashed p-10 text-center rounded-sm">
            <Boxes size={24} strokeWidth={1.2} className="mx-auto mb-3 text-[var(--ff-text-dim)]" />
            <p className="text-sm text-[var(--ff-text-muted)]">
              {filter === "mine" ? "No uploads yet. Open a project and use “Upload clip” in the scenes area — long clips are sliced into 10-second pieces for you." : `No ${filter === "all" ? "assets" : filter} yet. Generate thumbnail concepts or use "Find Assets" on a scene.`}
            </p>
          </div>
        ) : (
          <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-4">
            {visible.map((a) => {
              const meta = TYPE_META[a.asset_type] || { label: a.asset_type, color: "#949DA8" };
              const isStock = a.asset_type === "stock_video" || a.asset_type === "stock_image";
              const isVoiceover = a.asset_type === "voiceover_audio";
              const isThumbnailImage = a.asset_type === "generated_thumbnail";
              return (
                <div
                  key={a.id}
                  data-testid={`asset-card-${a.id}`}
                  className="border border-[var(--ff-border)] bg-[var(--ff-surface)] rounded-sm overflow-hidden flex flex-col"
                >
                  {isStock && a.preview_url ? (
                    <div className="relative aspect-video bg-[var(--ff-surface-2)] overflow-hidden">
                      <img
                        src={a.preview_url}
                        alt={a.name || ""}
                        className="w-full h-full object-cover"
                        loading="lazy"
                        referrerPolicy="no-referrer"
                      />
                      <span
                        className="absolute top-2 left-2 font-mono text-[9px] uppercase tracking-widest px-1.5 py-0.5 rounded-sm border"
                        style={{
                          color: meta.color,
                          background: meta.color + "15",
                          borderColor: meta.color + "4D",
                        }}
                      >
                        {meta.label}
                      </span>
                      {a.duration ? (
                        <span className="absolute top-2 right-2 font-mono text-[9px] text-white bg-black/70 px-1.5 py-0.5 rounded-sm">
                          {a.duration}s
                        </span>
                      ) : null}
                    </div>
                  ) : isThumbnailImage && a.preview_url ? (
                    <div className="relative aspect-video bg-[var(--ff-surface-2)] overflow-hidden">
                      <img
                        src={a.preview_url}
                        alt={a.name || ""}
                        className="w-full h-full object-cover"
                        loading="lazy"
                      />
                      <span
                        className="absolute top-2 left-2 font-mono text-[9px] uppercase tracking-widest px-1.5 py-0.5 rounded-sm border"
                        style={{
                          color: meta.color,
                          background: meta.color + "15",
                          borderColor: meta.color + "4D",
                        }}
                      >
                        {meta.label}
                      </span>
                    </div>
                  ) : isVoiceover ? (
                    <div className="relative bg-[var(--ff-surface-2)] p-4 space-y-2">
                      <span
                        className="inline-block font-mono text-[9px] uppercase tracking-widest px-1.5 py-0.5 rounded-sm border"
                        style={{
                          color: meta.color,
                          background: meta.color + "15",
                          borderColor: meta.color + "4D",
                        }}
                      >
                        {meta.label}
                      </span>
                      <audio controls src={a.preview_url} className="w-full h-9" preload="metadata" />
                    </div>
                  ) : (
                    <div className="aspect-video bg-[var(--ff-surface-2)] flex items-center justify-center">
                      <span
                        className="font-mono text-[10px] uppercase tracking-widest px-2 py-1 rounded-sm border"
                        style={{ color: meta.color, borderColor: meta.color + "4D" }}
                      >
                        {meta.label}
                      </span>
                    </div>
                  )}

                  <div className="p-4 space-y-2 flex-1">
                    <div className="flex items-start justify-between gap-2">
                      <h4 className="text-sm font-semibold text-[var(--ff-text)] truncate flex-1">{a.name}</h4>
                      <span className="font-mono text-[10px] uppercase tracking-widest text-[var(--ff-success)]">
                        {a.status}
                      </span>
                    </div>
                    <div className="font-mono text-[10px] uppercase tracking-widest text-[var(--ff-text-dim)]">
                      {a.projectName}
                      {a.sceneNumber && (
                        <> · <span className="text-[var(--ff-accent)]">Scene {String(a.sceneNumber).padStart(2, "0")}</span></>
                      )}
                    </div>
                    {a.attribution_name && (
                      <div className="font-mono text-[10px] text-[var(--ff-text-dim)]">
                        by <span className="text-[#D4AF37]">{a.attribution_name}</span>
                        {a.width && a.height ? (
                          <span className="text-[var(--ff-text-dim)]"> · {a.width}×{a.height}</span>
                        ) : null}
                      </div>
                    )}
                    {a.brief?.thumbnail_title_text && (
                      <div className="pt-2 border-t border-[var(--ff-border)] text-xs text-[var(--ff-text)]">
                        "{a.brief.thumbnail_title_text}"
                      </div>
                    )}
                  </div>

                  <div className="px-4 py-2 border-t border-[var(--ff-border)] flex items-center gap-2">
                    <Link
                      to={`/app/projects/${a.projectId}`}
                      data-testid={`asset-open-project-${a.id}`}
                      className="flex-1 text-center font-mono text-[10px] uppercase tracking-widest text-[var(--ff-text-muted)] hover:text-[var(--ff-accent)] px-2 py-1.5 rounded-sm transition-colors"
                    >
                      Open project
                    </Link>
                    {a.source_url && (
                      <a
                        href={a.source_url}
                        target="_blank"
                        rel="noreferrer"
                        data-testid={`asset-source-${a.id}`}
                        className="font-mono text-[10px] uppercase tracking-widest text-[var(--ff-text-muted)] hover:text-[var(--ff-accent)] border border-[var(--ff-border)] hover:border-[var(--ff-accent)] px-2 py-1.5 rounded-sm transition-colors flex items-center gap-1"
                      >
                        <ExternalLink size={11} strokeWidth={1.5} /> Source
                      </a>
                    )}
                    {canEdit && (isStock || isVoiceover) && (
                      <button
                        data-testid={`asset-remove-${a.id}`}
                        onClick={() => remove(a.projectId, a)}
                        disabled={removing === a.id}
                        className="font-mono text-[10px] uppercase tracking-widest text-[var(--ff-text-muted)] hover:text-[var(--ff-error)] border border-[var(--ff-border)] hover:border-[#F46E7A] px-2 py-1.5 rounded-sm transition-colors flex items-center gap-1 disabled:opacity-50"
                      >
                        {removing === a.id ? <Loader2 size={11} className="animate-spin" /> : <Trash2 size={11} strokeWidth={1.5} />}
                      </button>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>
    </AppShell>
  );
}
