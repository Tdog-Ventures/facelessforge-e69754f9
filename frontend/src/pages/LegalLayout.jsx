import { PublicFooter, PublicHeader, SkipLink } from "../components/PublicChrome";
import { usePageMeta } from "../marketing/meta";

export default function LegalLayout({ title, updated, sections }) {
  usePageMeta(`${title} — FacelessForge`, `${title} for FacelessForge, operated by ETHINX Systems in Adelaide, South Australia.`);

  return (
    <div className="min-h-screen bg-[var(--ff-bg)] text-[var(--ff-text)]">
      <SkipLink />
      <PublicHeader showSectionLinks={false} />
      <main id="main" className="max-w-3xl mx-auto px-5 py-12">
        <h1 className="text-4xl font-semibold tracking-tight">{title}</h1>
        <p className="mt-2 text-sm text-[var(--ff-text-muted)]">Last updated {updated}</p>
        {sections.map(([heading, body]) => (
          <section key={heading} className="mt-8">
            <h2 className="text-xl font-semibold">{heading}</h2>
            <p className="mt-2 leading-relaxed text-[var(--ff-text-muted)]">{body}</p>
          </section>
        ))}
      </main>
      <PublicFooter />
    </div>
  );
}
