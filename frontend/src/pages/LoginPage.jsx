import React, { useState } from "react";
import { useNavigate, Link, useSearchParams } from "react-router-dom";
import { useAuth } from "../lib/auth";
import { Loader2, ArrowRight } from "lucide-react";
import { postAuthPath, rememberPendingPlan } from "../lib/planCheckout";

export default function LoginPage() {
  const { login } = useAuth();
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const plan = params.get("plan") || "";
  const next = params.get("next") || "";

  const submit = async (e) => {
    e.preventDefault();
    setError("");
    setLoading(true);
    const res = await login(email, password);
    setLoading(false);
    if (res.ok) {
      if (plan) rememberPendingPlan(plan);
      navigate(postAuthPath({ next, plan }));
    } else setError(res.error);
  };

  return (
    <main className="min-h-screen ff-grid bg-[var(--ff-surface)] text-[var(--ff-text)] flex items-center justify-center px-6">
      <div className="w-full max-w-md">
        <div className="mb-10 text-center">
          <div className="inline-flex items-center gap-3 mb-6">
            <div
              className="w-10 h-10 flex items-center justify-center bg-[#B08D57] text-black font-black font-mono text-xl"
              style={{ clipPath: "polygon(0 0, 100% 0, 100% 70%, 85% 100%, 0 100%)" }}
            >
              F
            </div>
            <span className="text-xl font-semibold tracking-tight">FacelessForge</span>
          </div>
          <h1 className="text-3xl md:text-4xl font-bold tracking-tight mb-3">
            Sign in to your studio
          </h1>
          <p className="text-sm text-[var(--ff-text-muted)]">
            Turn any idea into a YouTube-ready content package.
          </p>
        </div>

        <form onSubmit={submit} data-testid="login-form" className={`border border-[var(--ff-border)] bg-[var(--ff-surface)] p-7 rounded-sm space-y-5 ${error ? "ff-shake" : ""}`}>
          <div className="space-y-2">
            <label htmlFor="login-email" className="font-mono text-[10px] uppercase tracking-widest text-[var(--ff-text-dim)]">Email</label>
            <input
              id="login-email" data-testid="login-email"
              type="email"
              required
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              className="w-full bg-[var(--ff-surface)] border border-[var(--ff-border)] px-3 py-2.5 text-sm rounded-sm focus:border-[var(--ff-accent)]"
              autoComplete="email"
            />
          </div>
          <div className="space-y-2">
            <label htmlFor="login-password" className="font-mono text-[10px] uppercase tracking-widest text-[var(--ff-text-dim)] flex items-center justify-between">
              <span>Password</span>
              <Link to="/forgot-password" data-testid="login-forgot-link" className="normal-case tracking-normal text-[var(--ff-text-muted)] hover:text-[var(--ff-accent)] transition-colors">
                Forgot?
              </Link>
            </label>
            <input
              id="login-password" data-testid="login-password"
              type="password"
              required
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              className="w-full bg-[var(--ff-surface)] border border-[var(--ff-border)] px-3 py-2.5 text-sm rounded-sm focus:border-[var(--ff-accent)]"
              autoComplete="current-password"
            />
          </div>

          {error && (
            <div data-testid="login-error" className="text-[var(--ff-error)] text-sm font-mono">
              {error}
            </div>
          )}

          <button
            data-testid="login-submit"
            type="submit"
            disabled={loading}
            className="w-full bg-[#B08D57] text-black font-semibold text-sm py-2.5 rounded-sm hover:bg-[#D4AF37] disabled:opacity-60 flex items-center justify-center gap-2 transition-colors"
          >
            {loading ? <Loader2 size={14} className="animate-spin" /> : <ArrowRight size={14} strokeWidth={2} />}
            {loading ? "Signing in" : "Sign in"}
          </button>

          <div className="pt-2 border-t border-[var(--ff-border)] text-center">
            <span className="text-xs text-[var(--ff-text-dim)]">New here? </span>
            <Link to={plan || next ? `/register?${params.toString()}` : "/register"} className="text-xs text-[var(--ff-accent)] hover:text-[#D4AF37]" data-testid="goto-register">
              Create an account
            </Link>
          </div>

        </form>
      </div>
    </main>
  );
}
