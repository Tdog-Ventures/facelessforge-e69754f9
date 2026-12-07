import { Link } from "react-router-dom";
import { PublicFooter, PublicHeader, SkipLink, focus } from "../components/PublicChrome";
import { SUPPORT_EMAIL } from "../marketing/content";
import { usePageMeta } from "../marketing/meta";

export default function LicensePage() {
  usePageMeta(
    "License and attribution — FacelessForge",
    "Stock footage attribution for Pexels, Pixabay, and Unsplash, and the FacelessForge app license.",
  );

  return (
    <div className="min-h-screen bg-[var(--ff-bg)] text-[var(--ff-text)]">
      <SkipLink />
      <PublicHeader showSectionLinks={false} />
      <main id="main" className="max-w-3xl mx-auto px-5 py-12 space-y-8">
        <p className="font-mono text-[11px] uppercase tracking-[0.18em] text-[#00E5FF]">License and attribution · 9 September 2026</p>
        <h1 className="text-3xl md:text-4xl font-semibold tracking-tight">License and attribution</h1>

        <section className="space-y-3">
          <h2 className="text-xl font-semibold">Stock footage</h2>
          <p className="leading-relaxed text-[var(--ff-text-muted)]">
            FacelessForge searches stock footage on Pexels, and falls back to Pixabay and Unsplash when a search needs another source. Each result keeps the source, the creator's name, and links to the creator and the original page. Attribution is shown in the app. It is not burned into the video file. Add credits in the YouTube description if you want to go beyond what the licence requires.
          </p>
          <p className="leading-relaxed text-[var(--ff-text-muted)]">
            Pexels photos and videos are free to use on YouTube. Attribution is not required, but it is appreciated. Do not sell unaltered copies, do not imply the creator endorses you, and do not use identifiable people in a defamatory way. Read the{" "}
            <a className={"underline " + focus} href="https://www.pexels.com/license/" target="_blank" rel="noreferrer">Pexels licence</a>,
            the{" "}
            <a className={"underline " + focus} href="https://pixabay.com/service/license/" target="_blank" rel="noreferrer">Pixabay licence</a>,
            and the{" "}
            <a className={"underline " + focus} href="https://unsplash.com/license" target="_blank" rel="noreferrer">Unsplash licence</a>.
            You are responsible for checking the licence before you publish.
          </p>
        </section>

        <section className="space-y-3">
          <h2 className="text-xl font-semibold">YouTube</h2>
          <p className="leading-relaxed text-[var(--ff-text-muted)]">
            Connecting YouTube is optional. When you connect, FacelessForge asks for permission to upload videos to your channel, and uses it only for videos you generated. You can disconnect in the app at any time. You must follow the{" "}
            <a className={"underline " + focus} href="https://developers.google.com/youtube/terms/api-services-terms-of-service" target="_blank" rel="noreferrer">YouTube API Services Terms of Service</a>{" "}
            and the{" "}
            <a className={"underline " + focus} href="https://www.youtube.com/t/terms" target="_blank" rel="noreferrer">YouTube Terms of Service</a>.
            FacelessForge is not affiliated with YouTube.
          </p>
        </section>

        <section className="space-y-3">
          <h2 className="text-xl font-semibold">Your content and the software</h2>
          <p className="leading-relaxed text-[var(--ff-text-muted)]">
            You keep the rights to the prompts, scripts, and videos you create. ETHINX Systems keeps the rights to the FacelessForge software.
          </p>
        </section>

        <section className="space-y-3">
          <h2 className="text-xl font-semibold">Payments and privacy</h2>
          <p className="leading-relaxed text-[var(--ff-text-muted)]">
            Plans are sold through the payment provider named in the <Link to="/terms" className={"underline " + focus}>terms of service</Link>, which also covers refunds of unused credits.
            What we store, and how to ask for deletion, is in the <Link to="/privacy" className={"underline " + focus}>privacy policy</Link>.
            Questions: <a className={"underline " + focus} href={`mailto:${SUPPORT_EMAIL}`}>{SUPPORT_EMAIL}</a>.
          </p>
        </section>
      </main>
      <PublicFooter />
    </div>
  );
}
