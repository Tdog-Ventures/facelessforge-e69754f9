import React, { useState } from "react";
import { useNavigate, Link, useSearchParams } from "react-router-dom";
import { useAuth } from "../lib/auth";
import { Loader2, ArrowRight } from "lucide-react";
import { postAuthPath, rememberPendingPlan } from "../lib/planCheckout";

export default function RegisterPage() {
  const { register } = useAuth();
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const [form, setForm] = useState({ name: "", email: "", password: "", role: "creator" });
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const plan = params.get("plan") || "";
  const next = params.get("next") || "";

  const update = (k) => (e) => setForm({ ...form, [k]: e.target.value });

  const submit = async (e) => {
    e.preventDefault();
    setError("");
    setLoading(true);
    const res = await register(form);
    setLoading(false);
    if (res.ok) {
      if (plan) rememberPendingPlan(plan);
      navigate(postAuthPath({ next, plan }));
    } else setError(res.error);
  };

  return (
    <div className="min-h-screen ff-grid bg-[var(--ff-surface)] text-[var(--ff-text)] flex items-center justify-center px-6">
      <div className="w-full max-w-md">
        <div className="mb-8 text-center">
          <h1 className="text-3xl md:text-4xl font-bold tracking-tight mb-3">
            Create your studio
          </h1>
          <p className="text-sm text-[var(--ff-text-muted)]">
            You'll be set up as a Creator. Admins can promote you later.
          </p>
        </div>

        <form
          onSubmit={submit}
          data-testid="register-form"
          className={`border border-[var(--ff-border)] bg-[var(--ff-surface)] p-7 rounded-sm space-y-5 ${error ? "ff-shake" : ""}`}
        >
          <div className="space-y-2">
            <label className="font-mono text-[10px] uppercase tracking-widest text-[var(--ff-text-dim)]">Name</label>
            <input data-testid="register-name" required value={form.name} onChange={update("name")}
              className="w-full bg-[var(--ff-surface)] border border-[var(--ff-border)] px-3 py-2.5 text-sm rounded-sm focus:border-[var(--ff-accent)]" />
          </div>
          <div className="space-y-2">
            <label className="font-mono text-[10px] uppercase tracking-widest text-[var(--ff-text-dim)]">Email</label>
            <input data-testid="register-email" type="email" required value={form.email} onChange={update("email")}
              className="w-full bg-[var(--ff-surface)] border border-[var(--ff-border)] px-3 py-2.5 text-sm rounded-sm focus:border-[var(--ff-accent)]" />
          </div>
          <div className="space-y-2">
            <label className="font-mono text-[10px] uppercase tracking-widest text-[var(--ff-text-dim)]">Password</label>
            <input data-testid="register-password" type="password" minLength={12} required value={form.password} onChange={update("password")}
              className="w-full bg-[var(--ff-surface)] border border-[var(--ff-border)] px-3 py-2.5 text-sm rounded-sm focus:border-[var(--ff-accent)]" />
            <p className="text-[11px] text-[var(--ff-text-muted)]">At least 12 characters — a short phrase works well.</p>
          </div>
          <div className="space-y-2">
            <label className="font-mono text-[10px] uppercase tracking-widest text-[var(--ff-text-dim)]">Role</label>
            <select data-testid="register-role" value={form.role} onChange={update("role")}
              className="w-full bg-[var(--ff-surface)] border border-[var(--ff-border)] px-3 py-2.5 text-sm rounded-sm focus:border-[var(--ff-accent)]">
              <option value="creator">Creator</option>
              <option value="editor">Editor</option>
              <option value="viewer">Viewer</option>
            </select>
          </div>

          {error && <div data-testid="register-error" className="text-[var(--ff-error)] text-sm font-mono">{error}</div>}

          <button
            data-testid="register-submit"
            type="submit"
            disabled={loading}
            className="w-full bg-[#B08D57] text-black font-semibold text-sm py-2.5 rounded-sm hover:bg-[#D4AF37] disabled:opacity-60 flex items-center justify-center gap-2 transition-colors"
          >
            {loading ? <Loader2 size={14} className="animate-spin" /> : <ArrowRight size={14} strokeWidth={2} />}
            {loading ? "Creating" : "Create account"}
          </button>

          <div className="pt-2 border-t border-[var(--ff-border)] text-center">
            <span className="text-xs text-[var(--ff-text-dim)]">Already have one? </span>
            <Link to={plan || next ? `/login?${params.toString()}` : "/login"} className="text-xs text-[var(--ff-accent)] hover:text-[#D4AF37]" data-testid="goto-login">
              Sign in
            </Link>
          </div>
        </form>
      </div>
    </div>
  );
}
