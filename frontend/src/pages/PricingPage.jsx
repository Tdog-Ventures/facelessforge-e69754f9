import React, { useState, useEffect, useRef } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { Check, Loader2, Crown, Zap, Building } from "lucide-react";
import { toast } from "sonner";
import { useAuth } from "../lib/auth";
import { createDodoCheckout, DODO_PRODUCT_IDS } from "../lib/dodo";
import { api, BACKEND_URL, formatApiError } from "../lib/api";
import AppShell from "../components/AppShell";
import TopBar from "../components/TopBar";
import InfoTip, { USD_TIP, VOICE_COST_LINE, AFFILIATE_DISCLOSURE } from "../components/InfoTip";
import { clearPendingPlan, normalizePlanKey, readPendingPlan, rememberPendingPlan } from "../lib/planCheckout";

const FALLBACK_PLANS = [
  {
    key: "basic",
    name: "Basic",
    priceMonthly: "$29",
    priceYearly: "$290",
    credits: 150,
    desc: "150 credits, 10-second scenes, 3+ clips each",
    icon: Zap,
    product_id: DODO_PRODUCT_IDS.basic,
    features: ["150 credits / mo", "10-second scenes, 3+ clips each", "7d trial · monthly/yearly"],
  },
  {
    key: "pro",
    name: "Pro",
    priceMonthly: "$85",
    priceYearly: "$850",
    credits: 600,
    desc: "600 credits, 4K, all features",
    icon: Crown,
    hero: true,
    product_id: DODO_PRODUCT_IDS.pro,
    features: ["600 credits / mo", "4K assets", "Priority stock", "7d trial"],
  },
  {
    key: "advanced",
    name: "Advanced",
    priceMonthly: "$299",
    priceYearly: "$2990",
    credits: 2000,
    desc: "2000 credits + white-label",
    icon: Building,
    product_id: DODO_PRODUCT_IDS.advanced,
    features: ["2000 credits / mo", "White-label", "Team seats", "7d trial"],
  },
];

export default function PricingPage() {
  const [yearly, setYearly] = useState(false);
  const [loading, setLoading] = useState(null);
  const [plans, setPlans] = useState(FALLBACK_PLANS);
  const [providerInfo, setProviderInfo] = useState(null);
  const [balance, setBalance] = useState(null);
  const [managing, setManaging] = useState(false);
  const { user } = useAuth();
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const checkoutStarted = useRef(false);

  // Backend plan labels (billing/balance) -> pricing card keys.
  const PLAN_KEY_BY_LABEL = { starter: "basic", creator: "pro", pro: "advanced" };
  const currentPlanKey = balance?.plan ? PLAN_KEY_BY_LABEL[balance.plan] || null : null;

  useEffect(() => {
    let cancelled = false;
    async function loadRealProducts() {
      try {
        // Dodo is the live provider. Plans come from FALLBACK_PLANS with
        // Dodo test product ids (lib/dodo); provider flag from backend.
        const providerRes = await api.get("/billing/provider").then(r => r.data).catch(() => null);
        if (!cancelled && providerRes) setProviderInfo(providerRes);
        // Current plan (for the "Current plan" badge + manage row). Guests get
        // a 401 here — balance stays null and the page renders as before.
        const balanceRes = await api.get("/billing/balance").then(r => r.data).catch(() => null);
        if (!cancelled && balanceRes) setBalance(balanceRes);
      } catch {}
    }
    loadRealProducts();
    return () => { cancelled = true; };
  }, []);

  const handleManage = async () => {
    setManaging(true);
    try {
      const { data } = await api.get("/billing/dodo/portal");
      if (data?.portal_url) window.open(data.portal_url, "_blank");
      else toast.error("Manage subscription failed", { description: "No portal URL returned" });
    } catch (e) {
      toast.error("Manage subscription failed", { description: formatApiError(e.response?.data?.detail) || e.message });
    } finally {
      setManaging(false);
    }
  };

  const handleCancel = async () => {
    if (!window.confirm("Cancel your subscription? Your credits stay usable until the end of the current period.")) return;
    setManaging(true);
    try {
      await api.post("/billing/dodo/cancel");
      toast.success("Subscription cancelled");
      const balanceRes = await api.get("/billing/balance").then(r => r.data).catch(() => null);
      if (balanceRes) setBalance(balanceRes);
    } catch (e) {
      toast.error("Cancel failed", { description: formatApiError(e.response?.data?.detail) || e.message });
    } finally {
      setManaging(false);
    }
  };

  const handleCheckout = async (plan) => {
    if (!user) {
      rememberPendingPlan(plan.key);
      navigate(`/register?plan=${encodeURIComponent(plan.key)}&next=${encodeURIComponent(`/pricing?plan=${plan.key}&checkout=1`)}`);
      return;
    }
    setLoading(plan.key);
    try {
      const { checkout_url } = await createDodoCheckout(plan.product_id, 1);
      clearPendingPlan();
      toast.success(`Redirecting to checkout for ${plan.name} ${yearly ? "Yearly" : "Monthly"}`);
      window.location.href = checkout_url;
    } catch (e) {
      toast.error("Checkout failed", { description: formatApiError(e?.response?.data?.detail) || e?.message || String(e) });
    } finally {
      setLoading(null);
    }
  };

  useEffect(() => {
    if (!user || checkoutStarted.current) return;
    const planKey = normalizePlanKey(searchParams.get("plan")) || readPendingPlan();
    const shouldCheckout = searchParams.get("checkout") === "1";
    if (!shouldCheckout || !planKey) return;
    const plan = plans.find((p) => p.key === planKey);
    if (!plan) return;
    checkoutStarted.current = true;
    handleCheckout(plan);
    const next = new URLSearchParams(searchParams);
    next.delete("checkout");
    setSearchParams(next, { replace: true });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [user, plans, searchParams]);

  const page = (
    <>
      {user ? <TopBar title="Pricing" subtitle={`${providerInfo?.provider || "Dodo"} · 3 plans · 7d trial`} /> : (
        <header className="border-b border-[var(--ff-border)] px-6 py-4 flex items-center justify-between">
          <Link to="/" className="font-semibold tracking-tight">FacelessForge</Link>
          <div className="flex items-center gap-3 text-xs">
            <Link to="/login" className="text-[var(--ff-text-muted)] hover:text-[var(--ff-text)]">Sign in</Link>
            <Link to="/register" className="bg-[#B08D57] text-black font-semibold px-3 py-1.5 rounded-sm">Create account</Link>
          </div>
        </header>
      )}
      <div className="p-8 space-y-6">
        <div className="max-w-5xl mx-auto text-center space-y-3">
          <h1 className="text-3xl font-bold tracking-tight">Choose your plan</h1>
          <p className="text-[var(--ff-text-muted)] text-sm">{providerInfo ? `${providerInfo.provider} · live` : "Dodo"} · 3 plans · 7d trial · credits for 3s assets {providerInfo?.provider ? `· ${providerInfo.provider}` : ""}</p>
          <div className="flex items-center justify-center gap-3 pt-2">
            <span className={`text-xs ${!yearly ? "text-[var(--ff-text)]" : "text-[var(--ff-text-dim)]"}`}>Monthly</span>
            <button
              data-testid="billing-toggle"
              onClick={() => setYearly(!yearly)}
              className={`w-12 h-6 rounded-full p-1 transition-colors ${yearly ? "bg-[#B08D57]" : "bg-[var(--ff-track)]"}`}
            >
              <div className={`w-4 h-4 bg-white rounded-full transition-transform ${yearly ? "translate-x-6" : ""}`} />
            </button>
            <span className={`text-xs ${yearly ? "text-[var(--ff-text)]" : "text-[var(--ff-text-dim)]"}`}>Yearly</span>
          </div>
        </div>

        {balance && balance.plan && balance.plan !== "free" && (
          <div className="max-w-5xl mx-auto flex items-center justify-center gap-3">
            <span className="text-xs text-[var(--ff-text-muted)]">Current plan: {balance.plan} · {balance.credits ?? balance.remaining ?? 0} credits</span>
            <button
              data-testid="manage-subscription"
              onClick={handleManage}
              disabled={managing}
              className="text-xs font-mono uppercase tracking-widest px-3 py-1.5 rounded-sm border border-[var(--ff-border)] text-[var(--ff-text)] hover:border-[var(--ff-accent)] hover:text-[var(--ff-accent)] disabled:opacity-60"
            >
              Manage subscription
            </button>
            <button
              data-testid="cancel-subscription"
              onClick={handleCancel}
              disabled={managing}
              className="text-xs font-mono uppercase tracking-widest px-3 py-1.5 rounded-sm border border-[var(--ff-border)] text-[var(--ff-text-muted)] hover:border-rose-500 hover:text-[var(--ff-error)] disabled:opacity-60"
            >
              Cancel subscription
            </button>
          </div>
        )}

        <div className="max-w-5xl mx-auto grid grid-cols-1 md:grid-cols-3 gap-4">
          {plans.map((p) => (
            <div key={p.key} data-testid={`pricing-card-${p.key}`} className={`border rounded-sm p-6 space-y-4 flex flex-col ${p.hero ? "border-[var(--ff-accent)] bg-[#B08D57]/5 shadow-lg" : "border-[var(--ff-border)] bg-[var(--ff-surface)]"}`}>
              <div className="flex items-center gap-2">
                <p.icon size={18} className={p.hero ? "text-[var(--ff-accent)]" : "text-[var(--ff-text-muted)]"} strokeWidth={1.5} />
                <h3 className="font-semibold">{p.name}</h3>
                {currentPlanKey === p.key && <span className="ml-auto text-[9px] uppercase bg-[#10B981] text-black px-1.5 py-0.5 rounded-sm">Current plan</span>}
                {currentPlanKey !== p.key && p.hero && <span className="ml-auto text-[9px] uppercase bg-[#B08D57] text-black px-1.5 py-0.5 rounded-sm">Most Popular</span>}
              </div>
              <div className="flex items-baseline gap-1">
                <span className="text-3xl font-bold">{yearly ? p.priceYearly : p.priceMonthly}</span>
                <span className="text-xs text-[var(--ff-text-dim)]">/{yearly ? "yr" : "mo"}</span>
              </div>
              <div className="text-xs text-[var(--ff-text-muted)]">{p.desc}</div>
              <div className="font-mono text-[11px] text-[var(--ff-success)]">{p.credits} credits</div>
              <ul className="space-y-2 pt-2 border-t border-[var(--ff-border)] flex-1">
                {p.features.map((f) => (
                  <li key={f} className="flex items-center gap-2 text-xs text-[var(--ff-text)]">
                    <Check size={12} className="text-[var(--ff-success)]" strokeWidth={2} /> {f}
                  </li>
                ))}
              </ul>
              <button
                data-testid={`pricing-choose-${p.key}`}
                onClick={() => handleCheckout(p)}
                disabled={!!loading || currentPlanKey === p.key}
                className={`w-full flex items-center justify-center gap-2 font-mono text-[11px] uppercase tracking-widest px-4 py-2 rounded-sm transition-colors disabled:opacity-60 ${p.hero ? "bg-[#B08D57] text-black hover:bg-[#D4AF37]" : "border border-[var(--ff-border)] text-[var(--ff-text)] hover:border-[var(--ff-accent)] hover:text-[var(--ff-accent)]"}`}
              >
                {loading === p.key ? <Loader2 size={12} className="animate-spin" /> : null}
                {currentPlanKey === p.key ? "Current plan" : yearly ? `Choose ${p.name} Yearly` : `Choose ${p.name}`}
              </button>
            </div>
          ))}
        </div>

        <div className="max-w-5xl mx-auto border border-[var(--ff-border)] bg-[var(--ff-surface)] rounded-sm p-4" data-testid="voice-cost-note">
          <div className="font-mono text-[10px] uppercase tracking-widest text-[var(--ff-text-dim)] mb-1">Voices &amp; voice cloning</div>
          <p className="text-xs text-[var(--ff-text-muted)]">
            {VOICE_COST_LINE}<InfoTip text={USD_TIP} label="About US dollar pricing" />
          </p>
          <p className="text-xs text-[var(--ff-text-muted)] mt-1">
            Your FacelessForge plan covers the video tools; voice cloning and rendering in your own voice use your ElevenLabs credits.{" "}
            <a href="https://try.elevenlabs.io/xxsv7adtmcgq" target="_blank" rel="noreferrer" className="underline">Get an ElevenLabs account</a>
            {" "}· {AFFILIATE_DISCLOSURE}
          </p>
        </div>

        <div className="max-w-5xl mx-auto text-center">
          {user ? (
            <Link to="/app/projects" className="text-xs text-[var(--ff-text-dim)] hover:text-[var(--ff-text)]">← Back to projects</Link>
          ) : (
            <Link to="/" className="text-xs text-[var(--ff-text-dim)] hover:text-[var(--ff-text)]">← Back to home</Link>
          )}
        </div>
      </div>
    </>
  );

  if (user) return <AppShell>{page}</AppShell>;
  return <div className="min-h-screen bg-[var(--ff-bg)] text-[var(--ff-text)]">{page}</div>;
}
