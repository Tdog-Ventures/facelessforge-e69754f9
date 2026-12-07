import React, { useState } from "react";
import { useNavigate, Link } from "react-router-dom";
import { useAuth } from "../lib/auth";
import { Loader2, ArrowRight } from "lucide-react";
import { SkipLink, Wordmark, focus } from "../components/PublicChrome";
import { usePageMeta } from "../marketing/meta";

export default function RegisterPage() {
  const { register } = useAuth();
  const navigate = useNavigate();
  const [form, setForm] = useState({ name: "", email: "", password: "", role: "creator" });
  const [showPassword, setShowPassword] = useState(false);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  usePageMeta("Create an account — FacelessForge", "Create a FacelessForge account.");

  const update = (k) => (e) => setForm({ ...form, [k]: e.target.value });

  const submit = async (e) => {
    e.preventDefault();
    setError("");
    setLoading(true);
    const res = await register(form);
    setLoading(false);
    if (res.ok) navigate("/app");
    else setError(res.error);
  };

  return (
    <div className="min-h-screen ff-grid bg-[var(--ff-input-bg)] text-[var(--ff-text)] flex items-center justify-center px-6 py-12">
      <SkipLink />
      <div className="w-full max-w-md">
        <div className="mb-8 text-center">
          <div className="inline-flex justify-center mb-6">
            <Wordmark />
          </div>
          <h1 className="text-3xl md:text-4xl font-semibold tracking-tight mb-3">
            Create your studio
          </h1>
          <p className="text-sm text-[var(--ff-text-muted)]">
            Create an account to start a channel.
          </p>
        </div>

        <form
          onSubmit={submit}
          data-testid="register-form"
          className={`border border-[var(--ff-border)] bg-[var(--ff-surface)] p-7 rounded-sm space-y-5 ${error ? "ff-shake" : ""}`}
        >
          <div className="space-y-2">
            <label htmlFor="register-name" className="font-mono text-[10px] uppercase tracking-widest text-[var(--ff-text-muted)]">Name</label>
            <input id="register-name" data-testid="register-name" required value={form.name} onChange={update("name")} autoComplete="name"
              className="w-full bg-[var(--ff-input-bg)] border border-[var(--ff-border)] px-3 py-2.5 text-sm rounded-sm min-h-11 focus:border-[#00E5FF]" />
          </div>
          <div className="space-y-2">
            <label htmlFor="register-email" className="font-mono text-[10px] uppercase tracking-widest text-[var(--ff-text-muted)]">Email</label>
            <input id="register-email" data-testid="register-email" type="email" required value={form.email} onChange={update("email")} autoComplete="email"
              className="w-full bg-[var(--ff-input-bg)] border border-[var(--ff-border)] px-3 py-2.5 text-sm rounded-sm min-h-11 focus:border-[#00E5FF]" />
          </div>
          <div className="space-y-2">
            <label htmlFor="register-password" className="font-mono text-[10px] uppercase tracking-widest text-[var(--ff-text-muted)]">Password</label>
            <div className="flex gap-2">
              <input id="register-password" data-testid="register-password" type={showPassword ? "text" : "password"} minLength={6} required value={form.password} onChange={update("password")} autoComplete="new-password"
                className="flex-1 bg-[var(--ff-input-bg)] border border-[var(--ff-border)] px-3 py-2.5 text-sm rounded-sm min-h-11 focus:border-[#00E5FF]" />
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

          {error && <div data-testid="register-error" role="alert" className="text-[#FF3366] text-sm font-mono">{error}</div>}

          <button
            data-testid="register-submit"
            type="submit"
            disabled={loading}
            className={"w-full ff-btn-primary font-semibold text-sm min-h-11 rounded-sm disabled:opacity-60 flex items-center justify-center gap-2 " + focus}
          >
            {loading ? <Loader2 size={14} className="animate-spin" aria-hidden="true" /> : <ArrowRight size={14} strokeWidth={2} aria-hidden="true" />}
            {loading ? "Creating" : "Create account"}
          </button>

          <div className="pt-2 border-t border-[var(--ff-border)] text-center">
            <span className="text-xs text-[var(--ff-text-muted)]">Already have one? </span>
            <Link to="/login" className={"text-sm text-[#00E5FF] hover:text-[#33EFFF] min-h-11 inline-flex items-center " + focus} data-testid="goto-login">
              Sign in
            </Link>
          </div>
        </form>
      </div>
    </div>
  );
}
