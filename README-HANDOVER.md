# FacelessForge — Handover & Deploy Guide
Last updated: 15 Dec 2026 (sale-readiness snapshot). Owner: Troy Napier, EthinX Solutions (ABN 60 578 933 517).

## What it is
FacelessForge turns one idea into a finished YouTube-ready video: script, scenes, stock/AI visuals, voiceover, subtitles, render, QA gate, optional YouTube upload. Live at https://facelessforge.ethinx.solutions (subdomain of ethinx.solutions — transfers with the domain; see Transfer below).

## Architecture
- Backend: FastAPI (Python) in `deploy/backend/` — API, generation pipeline, QA (`app/video_qa.py`), billing (`app/billing_dodo.py`), YouTube upload.
- Frontend: React (Create React App) in `deploy/frontend/` — builds to `frontend/build`, served by the backend container.
- Data: MongoDB (`facelessforge` DB: users, projects, render_jobs, youtube_tokens), Redis (credits/queues).
- Media: renders on host volume; public files served from build root (e.g. `/og-image.png`).
- Payments: Dodo Payments (subscriptions A$29/A$85/A$299, 7-day trial card-required, credits 6/7/23 by length, top-ups A$19/100 + A$49/300, single A$9).
- Providers: Gemini (judge/QA primary), Ollama local fallback judge (zero-cost lane), DeepSeek, Anthropic, ElevenLabs (TTS), Kokoro (local TTS), Pexels/Pixabay (stock), FFmpeg (render).
- QA gate: `VIDEO_QA_ENABLED=true`; Gemini judge with automatic Ollama fallback on quota depletion (`mark_gemini_depleted` in `video_qa.py`); per-attach judge cap `max(120, scenes*3)`; spend brake `FF_JUDGE_RUN_BUDGET_AUD`.

## Runtime (current host)
- Host: Hetzner `ubuntu-8gb-nbg1-1` (91.99.162.243; Tailscale 100.118.236.68). App container `facelessforge-app` on 127.0.0.1:7001 → 8080, behind Caddy + Cloudflare Tunnel.
- Live image at snapshot: `facelessforge-app:robot-20261215`. Rollback containers kept stopped: `facelessforge-app-pre-robot-20261215` (rebrand-20261215b), `facelessforge-app-pre-rebrand-20261215` (release-20261214-ep0fix4).
- Source of truth: `/opt/facelessforge/deploy/` (this repo). The `/opt/facelessforge/backend` + `/frontend` trees at repo root are STALE fallbacks — never deploy from them. Live code imports `deploy.backend` first.
- Env file: `/opt/facelessforge/.env.facelessforge.live` (600 perms; never committed — `.gitignore` covers `.env*`).

## Deploy (proven pattern)
1. Back up any file you will overwrite: `cp file file.bak-YYYYMMDD-label` BEFORE editing.
2. Frontend: `cd deploy/frontend && npm run build` (run `npm run check`/type-check where available; Vite build alone does not type-check).
3. Build image with context `deploy/`: `docker build -t facelessforge-app:<tag> /opt/facelessforge/deploy`.
4. Swap: stop current container, rename it `facelessforge-app-pre-<tag>` (keep stopped as rollback), start new container with the exact prior config (env file, networks incl. the Mongo network `facelessforge-deploy_facelessforge_net`, port 127.0.0.1:7001). Files copied to the host land root-owned 640 — `chown`/`chmod 644` anything the app user must read.
5. Verify live: `curl https://facelessforge.ethinx.solutions/api/health` → `{"status":"ok",...}`; landing 200; container logs clean; one test render if pipeline touched.
Rollback: `docker stop facelessforge-app && docker rm facelessforge-app && docker rename facelessforge-app-pre-<tag> facelessforge-app && docker start facelessforge-app`, then re-verify health.

## Required environment variables (names only — values live in the env file / provider consoles)
Core: FACELESSFORGE_ENV, JWT_SECRET, DB_NAME, MONGODB_URI, REDIS host/port, ALLOWED_ORIGINS, CORS_ORIGINS, FRONTEND_URL, ADMIN_EMAILS, ADMIN_PASSWORD, AUTH_MODE, BYOK_ENCRYPTION_KEY.
AI/providers: GOOGLE_GENAI_API_KEY (Gemini), GOOGLE_API_KEY, ANTHROPIC_API_KEY, ANTHROPIC_MODEL, DEEPSEEK_API_KEY, DEEPSEEK_MODEL, ELEVENLABS_API_KEY + ELEVENLABS_VOICE_* IDs, OLLAMA_URL, OLLAMA_MODEL, PEXELS_API_KEY, PIXABAY_API_KEY, KIMI_API_KEY.
QA: VIDEO_QA_ENABLED, VIDEO_QA_PROVIDER, FF_JUDGE_RUN_BUDGET_AUD.
Payments: DODO_PAYMENTS_API_KEY, DODO_PAYMENTS_ENVIRONMENT, DODO_PAYMENTS_WEBHOOK_SECRET, DODO_PAYMENTS_RETURN_URL, DODO_PRODUCT_STARTER/PRO/CREATOR/TOPUP_100/TOPUP_300, DODO_CREDITS_*.
YouTube/social: YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET, AUTO_POST_ENABLED, FACEBOOK_PAGE_ID, FACEBOOK_PAGE_ACCESS_TOKEN, INSTAGRAM_BUSINESS_ACCOUNT_ID, INSTAGRAM_ACCESS_TOKEN.
Ops: ALERTS_ENABLED, GOTIFY_URL, GOTIFY_TOKEN, EXTERNAL_RENDER_ENABLED, EXTERNAL_RENDER_API_KEY, FORGE_SCHEDULER_ENABLED, INVITE_CODE, BANK_* (invoice details).
Full list: `docker exec facelessforge-app printenv | cut -d= -f1 | sort`.

## Proofs on record (15 Dec 2026)
- YouTube upload: private video `kRs5gKPMMtc` ("Adelaide Bakery — FacelessForge upload proof (private test)") on channel UCo4SpYyaayLKafva18PHTqA, published 12 Dec 2026 — verified live via YouTube API 15 Dec 2026. Auto-post is OFF by owner choice until the quality loop is proven, not by inability.
- QA gate: 43 of 254 render jobs at `release_eligible=true` (Mongo, checked 15 Dec 2026); Flying Doctor proof render reached release_eligible at A$0 on 15 Dec.
- Unit cost (zero-cost lane): ≈A$0.011/video API + ElevenLabs characters; per-video cap under A$1 per 90s. Cost telemetry undercounts Google billing ~4-5x — reconcile to provider billing.

## Backups
- Mongo backups: AES256-encrypted to R2 + Hetzner; restore proven 14 Dec 2026 (14,051 docs).
- Website/source snapshots: `/home/maus/backups/` on host + off-host copies in the operator workspace.
- Rollback images/containers listed above; do not prune without owner approval.

## Transfer checklist (for a buyer)
- Domain ethinx.solutions (registrar + Cloudflare zone 621b8332a9118d9f68ad5376c8f045c0) — FacelessForge is a subdomain; transfer the domain or delegate the subdomain + tunnel.
- GitHub repo: Tdog-Ventures/facelessforge-e69754f9 (this repo's origin).
- Accounts to transfer or re-key: Google Cloud project (Gemini + YouTube OAuth), Dodo merchant account (troy@ethinx.solutions), ElevenLabs, Anthropic, DeepSeek, Pexels, Pixabay, R2 bucket, Hetzner host (or redeploy from this repo + env names above).
- Rotate ALL keys on transfer. Known pending hygiene: Aikido flagged 5 exposed secrets (Dec 2026) — rotation list to be completed by owner before diligence.
- Google Cloud: postpay account in credit at 14 Dec 2026; two closed accounts owing A$43.92 + A$93.12 (owner to settle/close); Project DYAD suspended, appeal pending owner.
