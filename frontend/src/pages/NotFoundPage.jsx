import { Link } from "react-router-dom";
import { PublicFooter, PublicHeader, SkipLink, focus } from "../components/PublicChrome";
import { usePageMeta } from "../marketing/meta";

export default function NotFoundPage() {
  usePageMeta("Page not found — FacelessForge", "This FacelessForge page does not exist.");

  return (
    <div className="min-h-screen bg-[var(--ff-bg)] text-[var(--ff-text)]">
      <SkipLink />
      <PublicHeader showSectionLinks={false} />
      <main id="main" className="max-w-3xl mx-auto px-5 py-20">
        <p className="font-mono text-[11px] uppercase tracking-[0.18em] text-[#00E5FF]">404</p>
        <h1 className="mt-3 text-4xl font-semibold tracking-tight">This page does not exist.</h1>
        <p className="mt-4 text-[var(--ff-text-muted)]">The link may be out of date. Docs are not published at this address.</p>
        <p className="mt-8">
          <Link to="/" className={"ff-btn-primary min-h-11 inline-flex items-center px-5 rounded-sm font-semibold " + focus}>
            Back to FacelessForge
          </Link>
        </p>
      </main>
      <PublicFooter />
    </div>
  );
}
