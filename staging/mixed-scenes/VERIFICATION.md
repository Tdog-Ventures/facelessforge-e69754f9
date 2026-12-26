# Hetzner staging verification — 26 Dec 2026

Code commit tested: `7d6442b468a97bb3e865838145e2d26d74d4746d`. Production image remained `facelessforge-app:pricingA-20261223` and was not modified or restarted.

- Remotion dependencies installed on the host; 9/9 planner and routing unit tests passed locally and on Hetzner.
- Three actual Chrome/Remotion H.264 outputs verified by FFprobe and sampled decoded RGB frames: all 90 frames at 30fps, two 640x360 landscape and one 360x640 portrait, moving/nonflat samples. Artifact SHA256: diagram 4ebdfca601952177270bd357c2c57f7fce5210af58cf18648cb9132ea92ad66a; steps 26afb2a37bb8e4532741b4ad162a994be06d1f322fefaca3fe3edc730b0025c1; checklist 9a6d67b0b5d4e084758acda9e3eadbe6c606c4059bb21c2b255c3553dbd6f823.
- Mixed resolver real-render test: mocked empty stock response, planned footage became a disclosed illustration, preplanned checklist was rendered as a normal unlabelled Remotion shot, both receipts verified.
- Mixed resolver real-render test: mocked resolver returned a local MP4 stand-in for stock; ordered output was footage, then planned Remotion checklist. The checklist rendered even with available stock. This is not a live stock-provider integration test.
- An initial patch against the running source and staged cost candidate refused a different newer footage-floor anchor; a revised transformer matched actual candidate source. Generation/render/API/mixed-probe/stock-slot Python patches compiled against a fresh isolated copy of the staged cost-recovery backend. Both ScenePlanner.jsx and format.js parsed with Babel against isolated copies of the server frontend. Not full frontend build, DB integration, or complete worker render.
- No paid provider calls or production data mutations initiated. The actual project requires a subsequent approved release and guarded repair.

**Release blockers:** Production container has neither Node nor Chrome (host does), so build a separate candidate image on the exact cost-protected base with both runtimes and Remotion modules, verify both import trees, no paid egress, actual DB lease/idempotency/stock accounting tests, complete render assembly and quality gates, and frontend build. TestSprite not run. Actual shot-level evidence bindings for required authentic footage are intentionally fail-closed until implemented. No release until owner approves exact image and cost constraints. No spend-cap reset.

Patch order: apply_mixed_integration.py, apply_mixed_routes.py, apply_mixed_stock.py, apply_mixed_probe.py against an isolated cost candidate copy; apply_mixed_ui.py against an isolated corresponding frontend. Never deploy this staging directory as-is.
