import React, { useEffect, useRef } from "react";
import { Link } from "react-router-dom";
import { Captions, Clapperboard, FileText, Mic, Upload } from "lucide-react";
import { PublicFooter, PublicHeader, SkipLink, focus } from "../components/PublicChrome";
import {
  CREDIT_LINE,
  FAQS,
  HERO_BODY,
  HERO_CAPTION,
  HERO_TITLE,
  PAGE_DESCRIPTION,
  PAGE_TITLE,
  PLANS,
  STAGES,
} from "../marketing/content";
import { usePageMeta } from "../marketing/meta";

const STEP_ICONS = [FileText, Mic, Clapperboard, Captions, Upload];

function PrimaryLink({ to, children, className = "" }) {
  return (
    <Link
      to={to}
      className={
        "ff-btn-primary min-h-12 inline-flex items-center justify-center px-6 rounded-md text-base font-semibold " +
        focus +
        " " +
        className
      }
    >
      {children}
    </Link>
  );
}

function SecondaryLink({ to, children }) {
  return (
    <Link
      to={to}
      className={
        "min-h-12 inline-flex items-center justify-center px-6 rounded-md text-base font-semibold border border-[var(--ff-border-strong)] text-[var(--ff-text)] hover:border-[#00E5FF] " +
        focus
      }
    >
      {children}
    </Link>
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
        <section className="relative overflow-hidden bg-[var(--ff-bg)]">
          <div aria-hidden="true" className="pointer-events-none absolute -right-16 top-8 h-[28rem] w-[28rem] rounded-full bg-[#00E5FF]/10 blur-3xl" />
          <div className="relative max-w-6xl mx-auto px-5 pt-12 pb-16 md:pt-20 md:pb-24 grid grid-cols-1 md:grid-cols-[1.15fr_0.85fr] gap-10 md:gap-14 items-center">
            <div>
              <p className="font-mono text-[11px] uppercase tracking-[0.22em] text-[#00E5FF]">For faceless channels</p>
              <h1 className="mt-4 text-4xl sm:text-5xl md:text-6xl font-extrabold tracking-tight leading-[1.02]">
                {HERO_TITLE}
              </h1>
              <p className="mt-6 max-w-xl text-lg md:text-xl leading-relaxed text-[var(--ff-text-muted)]">{HERO_BODY}</p>
              <div className="mt-8 flex flex-wrap items-center gap-3">
                <PrimaryLink to="/register">Create an account</PrimaryLink>
                <SecondaryLink to="/pricing">View pricing</SecondaryLink>
              </div>
            </div>

            <figure className="mx-auto w-full max-w-[300px] md:max-w-[340px] md:justify-self-end">
              <div className="rounded-[2rem] bg-[#070b14] p-2.5 shadow-[0_30px_80px_-24px_rgba(0,229,255,0.45)] ring-1 ring-[#00E5FF]/40">
                <div className="ff-hero-screen">
                  <video
                    ref={videoRef}
                    poster="/hero-poster.jpg"
                    autoPlay
                    muted
                    loop
                    playsInline
                    preload="metadata"
                    src="/hero-render.mp4"
                    aria-labelledby="hero-caption"
                  />
                </div>
              </div>
              <figcaption id="hero-caption" className="mt-4 text-center text-sm font-medium text-[var(--ff-text)]">
                {HERO_CAPTION}
              </figcaption>
            </figure>
          </div>
        </section>

        <section id="how-it-works" className="bg-[var(--ff-surface)]">
          <div className="max-w-6xl mx-auto px-5 py-16 md:py-20">
            <p className="font-mono text-[11px] uppercase tracking-[0.22em] text-[#00E5FF]">How it works</p>
            <h2 className="mt-3 max-w-2xl text-3xl md:text-4xl font-extrabold tracking-tight">From a topic to a video on your channel</h2>
            <p className="mt-4 max-w-2xl text-lg text-[var(--ff-text-muted)]">Five steps. You stay off camera the whole way.</p>
            <ol className="mt-10 grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 gap-4">
              {STAGES.map(([name, body], index) => {
                const Icon = STEP_ICONS[index];
                return (
                  <li
                    key={name}
                    className="rounded-2xl border border-[var(--ff-border)] bg-[var(--ff-bg)] p-5 shadow-[0_18px_40px_-28px_rgba(0,0,0,0.85)]"
                  >
                    <div className="flex items-center justify-between">
                      <span className="flex h-11 w-11 items-center justify-center rounded-xl bg-[#00E5FF]/15 text-[#00E5FF]">
                        <Icon size={22} strokeWidth={1.75} aria-hidden="true" />
                      </span>
                      <span className="font-mono text-xs text-[#00E5FF]">{String(index + 1).padStart(2, "0")}</span>
                    </div>
                    <h3 className="mt-4 text-lg font-bold">{name}</h3>
                    <p className="mt-2 text-sm leading-relaxed text-[var(--ff-text-muted)]">{body}</p>
                  </li>
                );
              })}
            </ol>
          </div>
        </section>

        <section id="pricing" className="bg-[var(--ff-bg)]">
          <div className="max-w-6xl mx-auto px-5 py-16 md:py-20">
            <div className="flex flex-wrap items-end justify-between gap-4">
              <div>
                <p className="font-mono text-[11px] uppercase tracking-[0.22em] text-[#00E5FF]">Pricing</p>
                <h2 className="mt-3 text-3xl md:text-4xl font-extrabold tracking-tight">A plan for the pace you post</h2>
                <p className="mt-4 max-w-2xl text-lg text-[var(--ff-text-muted)]">{CREDIT_LINE}</p>
              </div>
              <Link to="/pricing" className={"underline text-sm font-medium min-h-11 inline-flex items-center " + focus}>
                Full pricing
              </Link>
            </div>
            <div className="mt-10 grid grid-cols-1 md:grid-cols-3 gap-5 md:items-stretch">
              {PLANS.map((plan) => (
                <article
                  key={plan.key}
                  className={
                    plan.featured
                      ? "relative flex flex-col rounded-2xl border-2 border-[#00E5FF] bg-[var(--ff-surface)] p-6 shadow-[0_28px_70px_-22px_rgba(0,229,255,0.55)] md:-translate-y-3"
                      : "flex flex-col rounded-2xl border border-[var(--ff-border)] bg-[var(--ff-surface)] p-6 shadow-[0_18px_40px_-28px_rgba(0,0,0,0.85)]"
                  }
                >
                  <div className="flex items-center justify-between gap-2">
                    <h3 className="text-lg font-bold">{plan.name}</h3>
                    {plan.featured && (
                      <span className="font-mono text-[10px] uppercase tracking-widest text-[#0f141f] bg-[#00E5FF] px-2 py-1 rounded-md">
                        Recommended
                      </span>
                    )}
                  </div>
                  <p className="mt-5 text-4xl font-extrabold tracking-tight">
                    {plan.priceMonthly}
                    <span className="text-base font-medium text-[var(--ff-text-muted)]"> / month</span>
                  </p>
                  <p className="mt-1 text-sm text-[var(--ff-text-muted)]">{plan.priceYearly} a year</p>
                  <ul className="mt-5 space-y-2 text-sm text-[var(--ff-text-muted)] flex-1">
                    {plan.features.map((feature) => (
                      <li key={feature}>{feature}</li>
                    ))}
                  </ul>
                  <div className="mt-6">
                    <PrimaryLink to="/register" className="w-full">Create an account</PrimaryLink>
                  </div>
                </article>
              ))}
            </div>
          </div>
        </section>

        <section id="youtube" className="bg-[var(--ff-surface)]">
          <div className="max-w-6xl mx-auto px-5 py-16 md:py-20">
            <div className="max-w-3xl rounded-2xl border border-[var(--ff-border)] bg-[var(--ff-bg)] p-8 md:p-10 shadow-[0_18px_40px_-28px_rgba(0,0,0,0.85)]">
              <p className="font-mono text-[11px] uppercase tracking-[0.22em] text-[#00E5FF]">Your channel</p>
              <h2 className="mt-3 text-3xl md:text-4xl font-extrabold tracking-tight">You decide what gets uploaded</h2>
              <p className="mt-5 text-lg leading-relaxed text-[var(--ff-text-muted)]">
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
          </div>
        </section>

        <section id="faq" className="bg-[var(--ff-bg)]">
          <div className="max-w-3xl mx-auto px-5 py-16 md:py-20">
            <p className="font-mono text-[11px] uppercase tracking-[0.22em] text-[#00E5FF]">FAQ</p>
            <h2 className="mt-3 text-3xl md:text-4xl font-extrabold tracking-tight">Questions, answered</h2>
            <div className="mt-8 rounded-2xl border border-[var(--ff-border)] bg-[var(--ff-surface)] px-5 shadow-[0_18px_40px_-28px_rgba(0,0,0,0.85)]">
              {FAQS.map(([question, answer]) => (
                <details key={question} className="border-b border-[var(--ff-border)] last:border-b-0 group">
                  <summary className={"cursor-pointer min-h-12 py-4 font-semibold list-none flex items-center justify-between gap-4 " + focus}>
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

        <section className="bg-[#00E5FF] text-[#0f141f]">
          <div className="max-w-4xl mx-auto px-5 py-16 md:py-24 text-center">
            <h2 className="text-4xl md:text-5xl font-extrabold tracking-tight leading-[1.05]">
              Your next video can start with a topic.
            </h2>
            <p className="mt-4 text-lg md:text-xl text-[#0f141f]/80">
              Create an account, or look at the plans first. Same prices either way.
            </p>
            <div className="mt-8 flex flex-wrap items-center justify-center gap-3">
              <Link
                to="/register"
                className={"min-h-12 inline-flex items-center justify-center px-7 rounded-md bg-[#0f141f] text-white text-base font-semibold hover:bg-[#1a2233] " + focus}
              >
                Create an account
              </Link>
              <Link
                to="/pricing"
                className={"min-h-12 inline-flex items-center justify-center px-7 rounded-md border border-[#0f141f]/30 text-[#0f141f] text-base font-semibold hover:bg-[#0f141f]/10 " + focus}
              >
                View pricing
              </Link>
            </div>
          </div>
        </section>
      </main>
      <PublicFooter />
    </div>
  );
}
