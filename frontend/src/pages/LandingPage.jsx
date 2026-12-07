import React, { useEffect, useRef } from "react";
import { Link } from "react-router-dom";
import { PublicFooter, PublicHeader, SkipLink, focus } from "../components/PublicChrome";
import {
  CREDIT_LINE,
  FAQS,
  HERO_BODY,
  HERO_TITLE,
  PAGE_DESCRIPTION,
  PAGE_TITLE,
  PLANS,
  STAGES,
} from "../marketing/content";
import { usePageMeta } from "../marketing/meta";

function PrimaryLink({ to, children }) {
  return (
    <Link to={to} className={"ff-btn-primary min-h-11 inline-flex items-center px-5 rounded-sm font-semibold " + focus}>
      {children}
    </Link>
  );
}

function SecondaryLink({ to, children }) {
  return (
    <Link
      to={to}
      className={"min-h-11 inline-flex items-center px-5 rounded-sm font-semibold border border-[var(--ff-border-strong)] text-[var(--ff-text)] hover:border-[#00E5FF] " + focus}
    >
      {children}
    </Link>
  );
}

function SampleVideo({ videoRef }) {
  return (
    <figure className="mx-auto w-full max-w-[260px]">
      <div className="rounded-sm border border-[var(--ff-border)] bg-black p-1" aria-hidden="true">
        <video
          ref={videoRef}
          poster="/hero-poster.jpg"
          autoPlay
          muted
          loop
          playsInline
          preload="metadata"
          src="/hero-render.mp4"
          className="w-full block rounded-sm bg-[var(--ff-bg)]"
          style={{ aspectRatio: "9 / 16", objectFit: "contain" }}
        />
      </div>
      <figcaption className="mt-3 text-sm leading-relaxed text-center text-[var(--ff-text-muted)]">
        Sample video included with FacelessForge. It plays muted, and the whole frame is shown.
      </figcaption>
    </figure>
  );
}

export default function LandingPage() {
  const videoRef = useRef(null);
  usePageMeta(PAGE_TITLE, PAGE_DESCRIPTION);

  useEffect(() => {
    try { localStorage.setItem("forge_invite", "FORGE"); } catch (e) {}
    const reduce = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (reduce && videoRef.current) videoRef.current.pause();
  }, []);

  return (
    <div className="min-h-screen bg-[var(--ff-bg)] text-[var(--ff-text)]">
      <SkipLink />
      <PublicHeader />
      <main id="main">
        <section className="max-w-6xl mx-auto px-5 pt-12 pb-14 md:pt-20 md:pb-16">
          <p className="font-mono text-[11px] uppercase tracking-[0.18em] text-[#00E5FF]">Faceless YouTube</p>
          <h1 className="mt-4 max-w-3xl text-4xl md:text-5xl font-semibold tracking-tight leading-[1.08]">
            {HERO_TITLE}
          </h1>
          <p className="mt-5 max-w-2xl text-lg leading-relaxed text-[var(--ff-text-muted)]">{HERO_BODY}</p>
          <div className="mt-8 flex flex-wrap items-center gap-3">
            <PrimaryLink to="/register">Create an account</PrimaryLink>
            <SecondaryLink to="/pricing">View pricing</SecondaryLink>
          </div>
        </section>

        <section id="sample" className="border-t border-[var(--ff-border)]">
          <div className="max-w-6xl mx-auto px-5 py-14 grid gap-10 md:grid-cols-[1fr_280px] md:items-center">
            <div>
              <h2 className="text-2xl md:text-3xl font-semibold tracking-tight">Sample output</h2>
              <p className="mt-4 max-w-xl leading-relaxed text-[var(--ff-text-muted)]">
                This is the sample video included with FacelessForge. It plays muted, and the whole frame is shown. There is no caption track on the file.
              </p>
            </div>
            <SampleVideo videoRef={videoRef} />
          </div>
        </section>

        <section id="how-it-works" className="border-t border-[var(--ff-border)]">
          <div className="max-w-6xl mx-auto px-5 py-14">
            <h2 className="text-2xl md:text-3xl font-semibold tracking-tight">What happens between your topic and your channel</h2>
            <p className="mt-3 max-w-2xl text-[var(--ff-text-muted)]">Five steps, in this order.</p>
            <ol className="mt-10 grid grid-cols-1 sm:grid-cols-2 md:grid-cols-5 gap-8">
              {STAGES.map(([name, body], index) => (
                <li key={name}>
                  <div className="font-mono text-xs text-[#00E5FF]">{String(index + 1).padStart(2, "0")}</div>
                  <h3 className="mt-2 font-semibold">{name}</h3>
                  <p className="mt-2 text-sm leading-relaxed text-[var(--ff-text-muted)]">{body}</p>
                </li>
              ))}
            </ol>
          </div>
        </section>

        <section id="pricing" className="border-t border-[var(--ff-border)]">
          <div className="max-w-6xl mx-auto px-5 py-14">
            <div className="flex flex-wrap items-end justify-between gap-4">
              <div>
                <h2 className="text-2xl md:text-3xl font-semibold tracking-tight">Pricing</h2>
                <p className="mt-3 max-w-2xl text-[var(--ff-text-muted)]">{CREDIT_LINE}</p>
              </div>
              <Link to="/pricing" className={"underline text-sm min-h-11 inline-flex items-center " + focus}>
                Full pricing
              </Link>
            </div>
            <div className="mt-8 grid grid-cols-1 md:grid-cols-3 gap-4">
              {PLANS.map((plan) => (
                <article
                  key={plan.key}
                  className={`border rounded-sm p-5 bg-[var(--ff-surface)] ${plan.featured ? "border-[#00E5FF]" : "border-[var(--ff-border)]"}`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <h3 className="font-semibold">{plan.name}</h3>
                    {plan.featured && (
                      <span className="font-mono text-[10px] uppercase tracking-widest text-[#0f141f] bg-[#00E5FF] px-1.5 py-0.5 rounded-sm">
                        Most popular
                      </span>
                    )}
                  </div>
                  <p className="mt-4 text-3xl font-semibold tracking-tight">
                    {plan.priceMonthly}
                    <span className="text-sm font-normal text-[var(--ff-text-muted)]"> / month</span>
                  </p>
                  <p className="mt-1 text-sm text-[var(--ff-text-muted)]">{plan.priceYearly} a year</p>
                  <p className="mt-3 text-sm text-[var(--ff-text)]">{plan.credits.toLocaleString("en-US")} credits a month</p>
                </article>
              ))}
            </div>
          </div>
        </section>

        <section id="youtube" className="border-t border-[var(--ff-border)]">
          <div className="max-w-3xl mx-auto px-5 py-14">
            <h2 className="text-2xl md:text-3xl font-semibold tracking-tight">How FacelessForge uses your YouTube account</h2>
            <p className="mt-5 leading-relaxed text-[var(--ff-text-muted)]">
              When you connect YouTube, FacelessForge asks for one permission: to upload videos to your channel. It uses that permission only to upload videos you generated, either when you press upload or on a schedule you turn on.
            </p>
            <p className="mt-4 leading-relaxed text-[var(--ff-text-muted)]">
              It does not read your watch history, your subscriptions or any other part of your Google account. You can disconnect inside the app at any time, and you can also remove access at myaccount.google.com/permissions.
            </p>
            <p className="mt-4 leading-relaxed text-[var(--ff-text-muted)]">
              FacelessForge use and transfer of information received from Google APIs adheres to the{" "}
              <a className={"underline " + focus} href="https://developers.google.com/terms/api-services-user-data-policy">
                Google API Services User Data Policy
              </a>
              , including the Limited Use requirements.
            </p>
          </div>
        </section>

        <section id="faq" className="border-t border-[var(--ff-border)]">
          <div className="max-w-3xl mx-auto px-5 py-14">
            <h2 className="text-2xl md:text-3xl font-semibold tracking-tight">Questions</h2>
            <div className="mt-8 border-t border-[var(--ff-border)]">
              {FAQS.map(([question, answer]) => (
                <details key={question} className="border-b border-[var(--ff-border)] group">
                  <summary className={"cursor-pointer min-h-11 py-3 font-medium list-none flex items-center justify-between gap-4 " + focus}>
                    {question}
                    <span aria-hidden="true" className="font-mono text-xs text-[var(--ff-text-muted)] group-open:hidden">+</span>
                    <span aria-hidden="true" className="font-mono text-xs text-[var(--ff-text-muted)] hidden group-open:inline">–</span>
                  </summary>
                  <p className="pb-4 text-sm leading-relaxed text-[var(--ff-text-muted)]">{answer}</p>
                </details>
              ))}
            </div>
            <p className="mt-6 text-sm text-[var(--ff-text-muted)]">
              Refunds are also in the <Link to="/terms" className={"underline " + focus}>terms of service</Link>.
              Footage licences are on the <Link to="/license" className={"underline " + focus}>license page</Link>.
            </p>
          </div>
        </section>

        {/*
          TODO(owner): Proof section.
          Add testimonials, customer counts, ratings, results, or logos only when
          they are real and you can stand behind them. Do not invent them.
          This section is intentionally absent until that data exists.
        */}

        <section className="border-t border-[var(--ff-border)]">
          <div className="max-w-6xl mx-auto px-5 py-14">
            <div className="border border-[var(--ff-border)] bg-[var(--ff-surface)] rounded-sm p-8 md:p-10 flex flex-wrap items-center justify-between gap-6">
              <div className="max-w-xl">
                <h2 className="text-2xl font-semibold tracking-tight">Start with a topic</h2>
                <p className="mt-2 text-[var(--ff-text-muted)]">Create an account, or read the plan details first.</p>
              </div>
              <div className="flex flex-wrap gap-3">
                <PrimaryLink to="/register">Create an account</PrimaryLink>
                <SecondaryLink to="/pricing">View pricing</SecondaryLink>
              </div>
            </div>
          </div>
        </section>
      </main>
      <PublicFooter />
    </div>
  );
}
