import React, { useEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { toast } from "sonner";
import { api, formatApiError } from "../lib/api";

// Post-checkout success page. Dodo redirects here with subscription_id /
// payment_id in the query; we confirm the payment with the backend once
// (the endpoint is idempotent by payment_id, so a double call is safe) and
// show the granted plan + credits.
export default function BillingSuccessPage() {
  const [params] = useSearchParams();
  const [state, setState] = useState("confirming");
  const [result, setResult] = useState(null);
  const [error, setError] = useState(null);
  const called = useRef(false);

  useEffect(() => {
    if (called.current) return;
    called.current = true;
    const payment_id = params.get("payment_id");
    const subscription_id = params.get("subscription_id");
    if (!payment_id && !subscription_id) {
      setState("error");
      setError("No payment or subscription reference in the checkout return URL.");
      return;
    }
    (async () => {
      try {
        const { data } = await api.post("/billing/dodo/confirm", {
          ...(payment_id ? { payment_id } : {}),
          ...(subscription_id ? { subscription_id } : {}),
        });
        setResult(data);
        setState("done");
      } catch (e) {
        const detail = e.response?.data?.detail;
        setError(formatApiError(detail) || e.message);
        setState("error");
        toast.error("Could not confirm your payment", { description: formatApiError(detail) || e.message });
      }
    })();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  return (
    <div className="min-h-screen flex items-center justify-center p-8">
      <div className="max-w-md w-full text-center space-y-4">
        <h1 className="text-2xl font-bold tracking-tight">Checkout complete</h1>
        {state === "confirming" && (
          <p className="text-sm text-[var(--ff-text-muted)]">Confirming your payment and adding your credits…</p>
        )}
        {state === "done" && (
          <div className="space-y-2">
            <p className="text-sm text-[var(--ff-text)]">
              {result?.status === "already_fulfilled"
                ? "Your payment was already confirmed."
                : "Your subscription is active."}
            </p>
            {result?.plan && (
              <p className="font-mono text-sm text-[var(--ff-success)]">
                Plan: {result.plan} · {result.credits_granted} credits granted
              </p>
            )}
          </div>
        )}
        {state === "error" && (
          <div className="space-y-2">
            <p className="text-sm text-[var(--ff-error)]">Something went wrong while confirming your payment.</p>
            {error && <p className="text-xs text-[var(--ff-text-muted)]">{error}</p>}
            <p className="text-xs text-[var(--ff-text-dim)]">If you were charged, your credits will appear once the payment syncs — contact support@facelessforge.ethinx.solutions if they don’t.</p>
          </div>
        )}
        <div className="pt-2">
          <Link to="/pricing" className="text-xs font-mono uppercase tracking-widest px-4 py-2 rounded-sm bg-[#00E5FF] text-black inline-block">
            Back to pricing
          </Link>
        </div>
      </div>
    </div>
  );
}
