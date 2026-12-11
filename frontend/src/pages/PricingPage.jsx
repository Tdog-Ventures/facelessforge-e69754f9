import React, { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { Check, Loader2 } from "lucide-react";
import { toast } from "sonner";
import { useAuth } from "../lib/auth";
import { createDodoCheckout, DODO_PRODUCT_IDS } from "../lib/dodo";
import AppShell from "../components/AppShell";
import TopBar from "../components/TopBar";
import { PublicFooter, PublicHeader, SkipLink, focus } from "../components/PublicChrome";
import { CREDIT_LINE, PLANS } from "../marketing/content";
import { usePageMeta } from "../marketing/meta";

const PRODUCT_IDS = {
  basic: DODO_PRODUCT_IDS.basic,
  pro: DODO_PRODUCT_IDS.pro,
  advanced: DODO_PRODUCT_IDS.advanced,
};

const PRICING_DESCRIPTION =
  "FacelessForge plans: Basic $29 a month, Pro $85 a month, and Advanced $299 a month. Render costs depend on length, from 6 credits.";

export default function PricingPage() {
  const [yearly, setYearly] = useState(false);
  const [loading, setLoading] = useState(null);
  const { user, loadSession } = useAuth();
  usePageMeta("Pricing — FacelessForge", PRICING_DESCRIPTION);

  useEffect(() => {
    loadSession();
  }, [loadSession]);

  const signedIn = !!user && typeof user === "object";

  const handleCheckout = async (plan) => {
    setLoading(plan.key);
    try {
      const { checkout_url } = await createDodoCheckout(PRODUCT_IDS[plan.key], 1);
      toast.success(`Redirecting to checkout for ${plan.name}`);
      window.location.href = checkout_url;
    } catch (e) {
      const msg = e?.response?.data?.detail || e?.message || String(e);
      toast.error("Checkout failed", { description: msg });
    } finally {
      setLoading(null);
    }
  };

  const body = (
    <div className="max-w-5xl mx-auto px-5 py-12 space-y-8">
      <div className="space-y-3">
        <h1 className="text-3xl md:text-4xl font-semibold tracking-tight">Choose a plan</h1>
        <p className="text-[var(--ff-text-muted)] max-w-2xl leading-relaxed">
          {CREDIT_LINE} Basic includes 150 credits a month, Pro 600, and Advanced 2,000.
          Each plan lists a monthly price and a yearly price. You finish payment at checkout.
        </p>
        <p className="text-sm text-[var(--ff-text-muted)]">
          Unused credits can be refunded within 14 days of purchase. Used credits are not refundable.
          See the <Link to="/terms" className={"underline " + focus}>terms of service</Link>.
        </p>
      </div>

      <div className="flex items-center gap-3">
        <span className={`text-sm ${!yearly ? "text-[var(--ff-text)]" : "text-[var(--ff-text-muted)]"}`}>Monthly</span>
        <button
          type="button"
          data-testid="billing-toggle"
          aria-pressed={yearly}
          onClick={() => setYearly(!yearly)}
          className={"w-12 h-7 rounded-full p-1 transition-colors " + focus + (yearly ? " bg-[#00E5FF]" : " bg-[var(--ff-surface-2)]")}
        >
          <span className="sr-only">{yearly ? "Showing yearly prices" : "Showing monthly prices"}</span>
          <span className={`block w-5 h-5 bg-white rounded-full transition-transform ${yearly ? "translate-x-5" : ""}`} />
        </button>
        <span className={`text-sm ${yearly ? "text-[var(--ff-text)]" : "text-[var(--ff-text-muted)]"}`}>Yearly</span>
      </div>

      <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
        {PLANS.map((plan) => (
          <article
            key={plan.key}
            data-testid={`pricing-card-${plan.key}`}
            className={`border rounded-sm p-6 flex flex-col gap-4 bg-[var(--ff-surface)] ${plan.featured ? "border-[#00E5FF]" : "border-[var(--ff-border)]"}`}
          >
            <div className="flex items-center gap-2">
              <h2 className="font-semibold text-lg">{plan.name}</h2>
              {plan.featured && (
                <span className="ml-auto font-mono text-[10px] uppercase tracking-widest bg-[#00E5FF] text-[#0f141f] px-1.5 py-0.5 rounded-sm">
                  Most popular
                </span>
              )}
            </div>
            <div>
              <div className="flex items-baseline gap-1">
                <span className="text-3xl font-semibold">{yearly ? plan.priceYearly : plan.priceMonthly}</span>
                <span className="text-sm text-[var(--ff-text-muted)]">/{yearly ? "year" : "month"}</span>
              </div>
              <p className="mt-1 text-sm text-[var(--ff-text-muted)]">
                {yearly ? `${plan.priceMonthly} a month` : `${plan.priceYearly} a year`}
              </p>
            </div>
            <p className="text-sm">{plan.credits.toLocaleString("en-US")} credits a month</p>
            <ul className="space-y-2 border-t border-[var(--ff-border)] pt-4 flex-1">
              {plan.features.map((feature) => (
                <li key={feature} className="flex items-start gap-2 text-sm">
                  <Check size={14} className="mt-1 shrink-0 text-[#00E5FF]" aria-hidden="true" />
                  <span>{feature}</span>
                </li>
              ))}
            </ul>
            {signedIn ? (
              <button
                type="button"
                data-testid={`pricing-choose-${plan.key}`}
                onClick={() => handleCheckout(plan)}
                disabled={!!loading}
                className={"ff-btn-primary min-h-11 w-full rounded-sm font-semibold inline-flex items-center justify-center gap-2 disabled:opacity-60 " + focus}
              >
                {loading === plan.key ? <Loader2 size={14} className="animate-spin" aria-hidden="true" /> : null}
                Continue to checkout
              </button>
            ) : (
              <Link
                to="/register"
                data-testid={`pricing-choose-${plan.key}`}
                className={"ff-btn-primary min-h-11 w-full rounded-sm font-semibold inline-flex items-center justify-center " + focus}
              >
                Create an account
              </Link>
            )}
          </article>
        ))}
      </div>
    </div>
  );

  if (signedIn) {
    return (
      <AppShell>
        <TopBar title="Pricing" subtitle="Plans and credits" />
        <main id="main">{body}</main>
      </AppShell>
    );
  }

  return (
    <div className="min-h-screen bg-[var(--ff-bg)] text-[var(--ff-text)]">
      <SkipLink />
      <PublicHeader showSectionLinks={false} />
      <main id="main">{body}</main>
      <PublicFooter />
    </div>
  );
}
