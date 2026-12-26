# Mixed scenes staging package — 26 December 2026

Remotion is a first-class editorial shot engine. Generation allocates exact-frame graphic shots **before** stock search, independently of footage availability, while retaining relevance-screened stock for filmable narration. Render uses the ordered plan, composes actual H.264 Remotion clips with verified footage and the existing captions/voiceover assembly, records output evidence, and rejects required actual-evidence shots without a verified binding. It does not fabricate geographic maps or quantitative charts from unsourced prose.

## Staging only

This is an additive recovery package, not a master-branch deployment. The known live image and repository diverge. The generation/render anchor patch was compile-tested against the 26 Dec cost-recovery candidate; the route patch was compile-tested against the older repository route file. Neither has been exercised in a running application. Do not replace an entire backend with the repository master. Apply transformers to an isolated copy of the exact running source (or a verified staged cost-cap predecessor), fail on anchor mismatch, and compare both application trees. Back up before any deployment. Do not resume spend. Require an explicit production approval.

1. Copy the package into an isolated staging directory. Install renderer dependencies using `npm ci --prefix remotion-renderer --no-audit --no-fund`. Provide installed Chrome via `FF_REMOTION_BROWSER`.
2. Render smoke spec: `FF_REMOTION_BROWSER=/usr/bin/google-chrome node remotion-renderer/render.mjs proof/smoke-spec.json proof/smoke-output`. Verify frames, aspect ratio and decoded sample changes with Python media_receipt.
3. Run `python -m unittest discover -s tests -v`. This is a unit suite, not TestSprite.
4. On a copied active source tree run `python apply_mixed_integration.py /path/to/copy`; copy additive Python modules and pinned renderer, and stage the route transformer separately. Review all diffs. The API repair preserves narration/scene IDs, backs up prior rows and uses content leases. It refuses stale or mismatching revisions.
5. Build a dedicated candidate image with Node and Chrome; test QA, security, budget reservations, stock attach count and existing commercial mode. Never update both live source trees or restart until approved. The existing stock attachment route requires additional reconciliation against live source to use planned stock counts and preserve prior operation billing. UI integration and exact shot-level actual-evidence binding remain unfinished.
