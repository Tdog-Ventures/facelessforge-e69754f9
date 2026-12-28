import axios from "axios";

const BACKEND_URL = process.env.REACT_APP_BACKEND_URL || "";
export const API = `${BACKEND_URL}/api`;
export { BACKEND_URL };

export const api = axios.create({
  baseURL: API,
  withCredentials: true,
});

// Access tokens live 24h. On a 401, exchange the refresh cookie once and
// retry the original request, so a long session does not die mid-work.
let refreshInFlight = null;
api.interceptors.response.use(
  (response) => response,
  async (error) => {
    const config = error?.config;
    const url = String(config?.url || "");
    if (error?.response?.status !== 401 || !config || config._ffRetried ||
        url.includes("/auth/")) {
      throw error;
    }
    config._ffRetried = true;
    try {
      if (!refreshInFlight) {
        refreshInFlight = api.post("/auth/refresh").finally(() => {
          refreshInFlight = null;
        });
      }
      await refreshInFlight;
    } catch {
      throw error;
    }
    return api(config);
  },
);

// Generation jobs: the backend runs long work and reports a terminal state.
// The UI stays in its working state until the backend says completed or
// failed — a lost poll or a slow attempt is never shown as a failure.
export async function runGenerationJob(projectId, kind, body = {}, { onStage } = {}) {
  const { data: job } = await api.post(`/projects/${projectId}/jobs`, { kind, ...body });
  return pollGenerationJob(projectId, job.id, { onStage });
}

export async function pollGenerationJob(projectId, jobId, { onStage } = {}) {
  let missedPolls = 0;
  for (;;) {
    await new Promise((r) => setTimeout(r, 3000));
    let job;
    try {
      const { data } = await api.get(`/projects/${projectId}/jobs/${jobId}`);
      job = data;
      missedPolls = 0;
    } catch {
      missedPolls += 1;
      if (missedPolls >= 20) {
        throw new Error("Lost contact with the server for over a minute. Your work may still be running — refresh the page to re-attach.");
      }
      continue;
    }
    if (onStage) onStage(job);
    if (job.status === "completed") return job;
    if (job.status === "failed") {
      const err = new Error(job.error || "Generation failed");
      err.job = job;
      throw err;
    }
  }
}

export async function resumeGenerationJob(projectId, kind, { onStage } = {}) {
  try {
    const { data } = await api.get(`/projects/${projectId}/jobs/latest`, { params: { kind } });
    const job = data?.job;
    if (job && job.status === "running") {
      return pollGenerationJob(projectId, job.id, { onStage });
    }
  } catch { /* nothing to resume */ }
  return null;
}

const KNOWN_ERROR_CODES = {
  circuit_breaker_paused: (d) =>
    `Render is paused by the spend guard (recorded spend A$${d.spend_aud ?? "?"} of A$${d.cap_aud ?? "?"} cap).`,
  spend_cap_exceeded: (d) =>
    `Monthly spend cap reached (${d.used ?? "?"} of ${d.cap ?? "?"}).`,
  credits_exhausted: () => "Credits exhausted.",
  voice_correction_exhausted: (d) =>
    d.message || "Voiceover correction budget exhausted for this script.",
};

export function formatApiError(detail) {
  if (detail == null) return "Something went wrong. Please try again.";
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    return detail
      .map((e) => (e && typeof e.msg === "string" ? e.msg : JSON.stringify(e)))
      .filter(Boolean)
      .join(" ");
  }
  if (detail && typeof detail.msg === "string") return detail.msg;
  // Object details (e.g. { message, issues }) used to render as "[object Object]".
  if (detail && typeof detail.message === "string") {
    return detail.issues ? detail.message + ": " + detail.issues.join(" · ") : detail.message;
  }
  if (detail && typeof detail.error === "string") return detail.error;
  if (Array.isArray(detail?.issues)) {
    return detail.issues.join(" · ");
  }
  if (detail && typeof detail.code === "string" && KNOWN_ERROR_CODES[detail.code]) {
    return KNOWN_ERROR_CODES[detail.code](detail);
  }
  if (detail && typeof detail === "object") {
    try {
      return JSON.stringify(detail);
    } catch {
      return "Something went wrong. Please try again.";
    }
  }
  return String(detail);
}
