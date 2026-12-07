import React, { useState } from "react";
import { useNavigate, Link } from "react-router-dom";
import { useAuth } from "../lib/auth";
import { Loader2, ArrowRight } from "lucide-react";
import { SkipLink, Wordmark, focus } from "../components/PublicChrome";
import { usePageMeta } from "../marketing/meta";

export default function LoginPage() {
  const { login } = useAuth();
  const navigate = useNavigate();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  usePageMeta("Log in — FacelessForge", "Log in to FacelessForge.");

  const submit = async (e) => {
    e.preventDefault();
    setError("");
    setLoading(true);
    const res = await login(email, password);
    setLoading(false);
    if (res.ok) navigate("/app");
    else setError(res.error);
  };

  return (
    <div className="min-h-screen ff-grid bg-[var(--ff-input-bg)] text-[var(--ff-text)] flex items-center justify-center px-6 py-12">
      <SkipLink />
      <div className="w-full max-w-md">
        <div className="mb-10 text-center">
          <div className="inline-flex justify-center mb-6">
            <Wordmark />
          </div>
          <h1 className="text-3xl md:text-4xl font-semibold tracking-tight mb-3">
            Sign in to your studio
          </h1>
          <p className="text-sm text-[var(--ff-text-muted)]">
            Turn any idea into a YouTube-ready content package.
          </p>
        </div>

        <form onSubmit={submit} data-testid="login-form" className={`border border-[var(--ff-border)] bg-[var(--ff-surface)] p-7 rounded-sm space-y-5 ${error ? "ff-shake" : ""}`}>
          <div className="space-y-2">
            <label htmlFor="login-email" className="font-mono text-[10px] uppercase tracking-widest text-[var(--ff-text-muted)]">Email</label>
            <input
              id="login-email"
              data-testid="login-email"
              type="email"
              required
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              className="w-full bg-[var(--ff-input-bg)] border border-[var(--ff-border)] px-3 py-2.5 text-sm rounded-sm min-h-11 focus:border-[#00E5FF]"
              autoComplete="email"
              aria-invalid={error ? "true" : undefined}
            />
          </div>
          <div className="space-y-2">
            <div className="flex items-center justify-between gap-3">
              <label htmlFor="login-password" className="font-mono text-[10px] uppercase tracking-widest text-[var(--ff-text-muted)]">Password</label>
              <Link to="/forgot-password" data-testid="login-forgot-link" className={"text-sm text-[var(--ff-text-muted)] hover:text-[#00E5FF] min-h-11 inline-flex items-center " + focus}>
                Forgot?
              </Link>
            </div>
            <div className="flex gap-2">
              <input
                id="login-password"
                data-testid="login-password"
                type={showPassword ? "text" : "password"}
                required
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                className="flex-1 bg-[var(--ff-input-bg)] border border-[var(--ff-border)] px-3 py-2.5 text-sm rounded-sm min-h-11 focus:border-[#00E5FF]"
                autoComplete="current-password"
                aria-invalid={error ? "true" : undefined}
              />
              <button
                type="button"
                className={"min-h-11 px-3 rounded-sm border border-[var(--ff-border)] text-sm text-[var(--ff-text-muted)] hover:text-[var(--ff-text)] " + focus}
                aria-pressed={showPassword}
                onClick={() => setShowPassword((value) => !value)}
              >
                {showPassword ? "Hide" : "Show"}
              </button>
            </div>
          </div>

          {error && (
            <div data-testid="login-error" role="alert" className="text-[#FF3366] text-sm font-mono">
              {error}
            </div>
          )}

          <button
            data-testid="login-submit"
            type="submit"
            disabled={loading}
            className={"w-full ff-btn-primary font-semibold text-sm min-h-11 rounded-sm disabled:opacity-60 flex items-center justify-center gap-2 " + focus}
          >
            {loading ? <Loader2 size={14} className="animate-spin" aria-hidden="true" /> : <ArrowRight size={14} strokeWidth={2} aria-hidden="true" />}
            {loading ? "Signing in" : "Sign in"}
          </button>

          <div className="pt-2 border-t border-[var(--ff-border)] text-center">
            <span className="text-xs text-[var(--ff-text-muted)]">New here? </span>
            <Link to="/register" className={"text-sm text-[#00E5FF] hover:text-[#33EFFF] min-h-11 inline-flex items-center " + focus} data-testid="goto-register">
              Create an account
            </Link>
          </div>
        </form>
      </div>
    </div>
  );
}
