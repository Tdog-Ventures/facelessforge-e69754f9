import { Link } from "react-router-dom";
import { SUPPORT_EMAIL } from "../marketing/content";

export const focus =
  "focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--ff-focus-ring)]";

export function Wordmark() {
  return (
    <Link to="/" className={"inline-flex items-center gap-2.5 font-semibold tracking-tight text-[var(--ff-text)] min-h-11 " + focus}>
      <span
        aria-hidden="true"
        className="w-8 h-8 flex items-center justify-center bg-[#00E5FF] text-[#0f141f] font-black font-mono text-lg"
        style={{ clipPath: "polygon(0 0, 100% 0, 100% 70%, 85% 100%, 0 100%)" }}
      >
        F
      </span>
      FacelessForge
    </Link>
  );
}

export function SkipLink() {
  return (
    <a href="#main" className="skip-link">
      Skip to content
    </a>
  );
}

export function PublicHeader({ showSectionLinks = true }) {
  return (
    <header className="sticky top-0 z-40 border-b border-[var(--ff-border)] bg-[var(--ff-bg)]/90 backdrop-blur">
      <div className="max-w-6xl mx-auto px-5 py-3 flex flex-wrap items-center justify-between gap-x-6 gap-y-2">
        <Wordmark />
        <nav aria-label="Primary" className="flex flex-wrap items-center gap-x-4 gap-y-1 text-sm">
          {showSectionLinks && (
            <a href="/#how-it-works" className={"text-[var(--ff-text-muted)] hover:text-[var(--ff-text)] min-h-11 inline-flex items-center " + focus}>
              How it works
            </a>
          )}
          <Link to="/pricing" className={"text-[var(--ff-text-muted)] hover:text-[var(--ff-text)] min-h-11 inline-flex items-center " + focus}>
            Pricing
          </Link>
          {showSectionLinks && (
            <a href="/#faq" className={"text-[var(--ff-text-muted)] hover:text-[var(--ff-text)] min-h-11 inline-flex items-center " + focus}>
              FAQ
            </a>
          )}
          <Link to="/login" className={"text-[var(--ff-text)] hover:text-[#00E5FF] min-h-11 inline-flex items-center px-1 " + focus}>
            Log in
          </Link>
          <Link
            to="/register"
            className={"ff-btn-primary min-h-11 inline-flex items-center px-4 rounded-sm font-semibold " + focus}
          >
            Create an account
          </Link>
        </nav>
      </div>
    </header>
  );
}

export function PublicFooter() {
  return (
    <footer className="border-t border-[var(--ff-border)]">
      <div className="max-w-6xl mx-auto px-5 py-10 flex flex-wrap justify-between gap-8 text-sm text-[var(--ff-text-muted)]">
        <div className="space-y-2 max-w-md">
          <div className="text-[var(--ff-text)] font-semibold">FacelessForge</div>
          <p>ETHINX Systems, Adelaide, South Australia.</p>
          <p>© 2026 ETHINX Systems</p>
          <p>
            <a className={"underline " + focus} href={`mailto:${SUPPORT_EMAIL}`}>
              {SUPPORT_EMAIL}
            </a>
          </p>
          <p className="text-xs leading-relaxed">
            Sign-in uses a cookie on this site. The site is served through Cloudflare.
          </p>
        </div>
        <nav aria-label="Footer" className="flex flex-col gap-1">
          <Link to="/pricing" className={"underline min-h-11 inline-flex items-center " + focus}>Pricing</Link>
          <Link to="/privacy" className={"underline min-h-11 inline-flex items-center " + focus}>Privacy policy</Link>
          <Link to="/terms" className={"underline min-h-11 inline-flex items-center " + focus}>Terms of service</Link>
          <Link to="/license" className={"underline min-h-11 inline-flex items-center " + focus}>License</Link>
        </nav>
      </div>
    </footer>
  );
}
