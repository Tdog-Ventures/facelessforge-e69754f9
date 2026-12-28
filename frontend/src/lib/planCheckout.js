const PLAN_KEY = "ff_pending_plan";
const ALLOWED = new Set(["basic", "pro", "advanced"]);

export function normalizePlanKey(value) {
  const key = String(value || "").trim().toLowerCase();
  return ALLOWED.has(key) ? key : "";
}

export function rememberPendingPlan(plan) {
  const key = normalizePlanKey(plan);
  try {
    if (key) sessionStorage.setItem(PLAN_KEY, key);
    else sessionStorage.removeItem(PLAN_KEY);
  } catch { /* private mode */ }
  return key;
}

export function readPendingPlan() {
  try {
    return normalizePlanKey(sessionStorage.getItem(PLAN_KEY));
  } catch {
    return "";
  }
}

export function clearPendingPlan() {
  try { sessionStorage.removeItem(PLAN_KEY); } catch { /* ignore */ }
}

export function postAuthPath({ next, plan } = {}) {
  const planKey = normalizePlanKey(plan) || readPendingPlan();
  if (planKey) return `/pricing?plan=${encodeURIComponent(planKey)}&checkout=1`;
  if (typeof next === "string" && next.startsWith("/") && !next.startsWith("//")) return next;
  return "/app";
}
