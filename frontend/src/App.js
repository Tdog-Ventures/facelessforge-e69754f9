import React, { Suspense, lazy } from "react";
import { BrowserRouter, Routes, Route, Navigate } from "react-router-dom";
import { Toaster } from "sonner";
import { ThemeProvider } from "next-themes";
import "@/App.css";

import { AuthProvider, useAuth } from "@/lib/auth";
import { ConfirmProvider } from "@/components/ConfirmDialog";

class ErrorBoundary extends React.Component {
  constructor(props) {
    super(props);
    this.state = { hasError: false, error: null };
  }
  static getDerivedStateFromError(error) {
    return { hasError: true, error };
  }
  componentDidCatch(error, info) {
    console.error("FacelessForge ErrorBoundary caught", error, info);
  }
  render() {
    if (this.state.hasError) {
      return (
        <div className="min-h-screen bg-[var(--ff-bg)] text-[var(--ff-text-muted)] flex flex-col items-center justify-center p-8 font-mono text-sm">
          <h2 className="text-red-400 text-lg mb-2">Something went wrong</h2>
          <p className="text-[var(--ff-text-muted)] text-xs max-w-md text-center mb-4">{String(this.state.error?.message || this.state.error || "Unknown error")}</p>
          <button onClick={() => this.setState({ hasError: false, error: null })} className="border border-[var(--ff-border)] text-[var(--ff-text)] px-4 py-1 text-xs hover:border-[var(--ff-primary)] hover:text-[var(--ff-primary)]">Try again</button>
        </div>
      );
    }
    return this.props.children;
  }
}
import LandingPage from "@/pages/LandingPage";
import NotFoundPage from "@/pages/NotFoundPage";

const LoginPage = lazy(() => import("@/pages/LoginPage"));
const RegisterPage = lazy(() => import("@/pages/RegisterPage"));
const DashboardPage = lazy(() => import("@/pages/DashboardPage"));
const AppShell = lazy(() => import("@/components/AppShell"));
const ClientDashboard = lazy(() => import("@/components/ClientDashboard"));
const ProjectsPage = lazy(() => import("@/pages/ProjectsPage"));
const CreateProjectPage = lazy(() => import("@/pages/CreateProjectPage"));
const ProjectDetailPage = lazy(() => import("@/pages/ProjectDetailPage"));
const AnalyticsPage = lazy(() => import("@/pages/AnalyticsPage"));
const SettingsPage = lazy(() => import("@/pages/SettingsPage"));
const AssetLibraryPage = lazy(() => import("@/pages/AssetLibraryPage"));
const AdminUsersPage = lazy(() => import("@/pages/AdminUsersPage"));
const AdminDiagnosticsPage = lazy(() => import("@/pages/AdminDiagnosticsPage"));
const PublicSharePage = lazy(() => import("@/pages/PublicSharePage"));
const ForgotPasswordPage = lazy(() => import("@/pages/ForgotPasswordPage"));
const ResetPasswordPage = lazy(() => import("@/pages/ResetPasswordPage"));
const PricingPage = lazy(() => import("@/pages/PricingPage"));
const AutomationPage = lazy(() => import("@/pages/AutomationPage"));
const PHPage = lazy(() => import("@/pages/PHPage"));
const PrivacyPage = lazy(() => import("@/pages/PrivacyPage"));
const TermsPage = lazy(() => import("@/pages/TermsPage"));
const LicensePage = lazy(() => import("@/pages/LicensePage"));
const BillingBankTransfer = lazy(() => import("@/components/BillingBankTransfer"));

function WaitlistGate({ children }) {
  const hasInvite = typeof window !== "undefined" && !!localStorage.getItem("forge_invite");
  if (!hasInvite) return <Navigate to="/" replace />;
  return children;
}

function Protected({ children, adminOnly = false }) {
  const { user, loadSession } = useAuth();
  React.useEffect(() => { loadSession(); }, [loadSession]);
  // handle ?invite=FORGE on any /app route — sets localStorage before gate check
  if (typeof window !== "undefined") {
    const params = new URLSearchParams(window.location.search);
    const invite = params.get("invite");
    if (invite && invite.toUpperCase() === "FORGE") {
      localStorage.setItem("forge_invite", "FORGE");
      // clean url
      params.delete("invite");
      const clean = window.location.pathname + (params.toString() ? `?${params.toString()}` : "") + window.location.hash;
      window.history.replaceState({}, "", clean);
    }
  }
  if (user === null) {
    return (
      <div className="min-h-screen bg-[var(--ff-bg)] text-[var(--ff-text-dim)] font-mono text-sm flex items-center justify-center">
        Loading…
      </div>
    );
  }
  if (!user) return <Navigate to="/login" replace />;
  if (adminOnly && user.role !== "admin") return <Navigate to="/app" replace />;
  // waitlist gate for /app — strict per task, but allow bypass if REACT_APP_DISABLE_WAITLIST=true
  const disableGate = process.env.REACT_APP_DISABLE_WAITLIST === "true";
  const hasInvite = typeof window !== "undefined" && !!localStorage.getItem("forge_invite");
  if (!disableGate && !hasInvite && typeof window !== "undefined" && window.location.pathname.startsWith("/app")) {
    return <Navigate to="/" replace />;
  }
  return children;
}

function GuestOnly({ children }) {
  const { user, loadSession } = useAuth();
  React.useEffect(() => { loadSession(); }, [loadSession]);
  if (user === null) {
    return (
      <div className="min-h-screen bg-[var(--ff-bg)] text-[var(--ff-text-dim)] font-mono text-sm flex items-center justify-center">
        Loading…
      </div>
    );
  }
  if (user) return <Navigate to="/app" replace />;
  return children;
}

function ProductHuntRedirect() {
  // Global redirect: if utm_source=producthunt or referrer producthunt.com -> /ph
  React.useEffect(() => {
    try {
      const params = new URLSearchParams(window.location.search);
      const utm = (params.get("utm_source") || params.get("utm_medium") || "").toLowerCase();
      const isPHParam = utm.includes("producthunt") || params.get("ref") === "producthunt" || params.has("ph");
      const isPHReferrer = typeof document !== "undefined" && document.referrer && document.referrer.toLowerCase().includes("producthunt.com");
      const alreadyPH = window.location.pathname === "/ph";
      if (!alreadyPH && (isPHParam || isPHReferrer)) {
        window.history.replaceState({}, "", "/ph" + window.location.search + window.location.hash);
        window.location.replace("/ph");
      }
    } catch {}
  }, []);
  return null;
}

export default function App() {
  return (
    <div className="App">
      <ThemeProvider defaultTheme="dark" attribute="data-theme" storageKey="theme">
        <AuthProvider>
          <ConfirmProvider>
            <BrowserRouter>
            <ProductHuntRedirect />
            <ErrorBoundary>
            <Suspense fallback={<div className="min-h-screen bg-[var(--ff-bg)] text-[var(--ff-text-muted)] font-mono text-sm flex items-center justify-center">Loading…</div>}>
            <Routes>
            <Route path="/" element={<LandingPage />} />
            <Route path="/ph" element={<PHPage />} />
            <Route path="/privacy" element={<PrivacyPage />} />
            <Route path="/terms" element={<TermsPage />} />
            <Route path="/license" element={<LicensePage />} />
            <Route path="/s/:token" element={<PublicSharePage />} />
            <Route path="/login" element={<GuestOnly><LoginPage /></GuestOnly>} />
            <Route path="/register" element={<GuestOnly><RegisterPage /></GuestOnly>} />
            <Route path="/forgot-password" element={<GuestOnly><ForgotPasswordPage /></GuestOnly>} />
            <Route path="/reset-password" element={<GuestOnly><ResetPasswordPage /></GuestOnly>} />

            <Route path="/app" element={<Protected><DashboardPage /></Protected>} />
            <Route path="/app/client-dashboard" element={<Protected><AppShell><ClientDashboard /></AppShell></Protected>} />
            <Route path="/app/projects" element={<Protected><ProjectsPage /></Protected>} />
            <Route path="/app/projects/new" element={<Protected><CreateProjectPage /></Protected>} />
            <Route path="/app/projects/:id" element={<Protected><ProjectDetailPage /></Protected>} />
            <Route path="/app/analytics" element={<Protected><AnalyticsPage /></Protected>} />
            <Route path="/app/settings" element={<Protected><SettingsPage /></Protected>} />
            <Route path="/app/assets" element={<Protected><AssetLibraryPage /></Protected>} />
            <Route path="/app/admin/users" element={<Protected adminOnly><AdminUsersPage /></Protected>} />
            <Route path="/app/admin/diagnostics" element={<Protected adminOnly><AdminDiagnosticsPage /></Protected>} />
            <Route path="/pricing" element={<PricingPage />} />
            <Route path="/app/pricing" element={<Protected><PricingPage /></Protected>} />
            <Route path="/app/automation" element={<Protected><AutomationPage /></Protected>} />
            <Route path="/billing" element={<Navigate to="/app/billing" replace />} />
            <Route path="/app/billing" element={<Protected><BillingBankTransfer /></Protected>} />

            <Route path="*" element={<NotFoundPage />} />
          </Routes>
          </Suspense>
          </ErrorBoundary>
          <Toaster
            position="top-right"
            toastOptions={{
              style: {
                background: "var(--ff-surface)",
                border: "1px solid var(--ff-border)",
                color: "var(--ff-text)",
                borderRadius: 2,
                fontFamily: "'JetBrains Mono', monospace",
                fontSize: 12,
              },
            }}
          />
        </BrowserRouter>
        </ConfirmProvider>
      </AuthProvider>
      </ThemeProvider>
    </div>
  );
}
