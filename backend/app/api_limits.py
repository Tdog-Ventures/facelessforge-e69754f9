"""Configurable per-operation API request and spending limits.

All limits are environment-driven so an operator can tighten them without a
code change.  The test suite (``backend/tests/conftest.py``) sets
``FF_ALLOW_PAID_API_CALLS=0`` for the whole session: a live key that happens
to be present in the environment can never turn a test run into a paid API
run by accident.  Explicit authorisation is opt-in via
``FF_TEST_AUTHORISE_PAID_API_CALLS=1`` (for fully mocked provider tests) or
``FF_ALLOW_PAID_API_CALLS=1`` in a deployment.

Environment variables
---------------------
FF_MAX_API_REQUESTS_PER_OPERATION   int   default 12  (one scene-attach operation)
FF_MAX_STOCK_PAGES_PER_QUERY        int   default 3
FF_MAX_JUDGED_CANDIDATES_PER_SCENE  int   default 48
FF_MAX_PAID_CALLS_PER_OPERATION     int   default 300 (whole auto-attach request)
FF_MAX_API_SPEND_USD_PER_OPERATION  float default 3.00 (whole auto-attach request)
FF_ESTIMATED_USD_PER_PAID_CALL      float default 0.01
FF_ALLOW_PAID_API_CALLS             bool  default true (production)
FF_JUDGE_CAP_FLOOR                  int   default 120 (min judge calls per attach op)
FF_JUDGE_CAP_PER_SCENE              int   default 3   (judge calls per scene needing footage)
FF_JUDGE_DAILY_WARN_AUD             float default 0.50 (per-project daily judge+QA warn)
FF_JUDGE_RUN_BUDGET_AUD             float default 0.50 (per-run judge+QA spend ceiling, AUD;
                                          0 disables). A run is one attach op plus the
                                          render QA that follows it for the same project.
FF_JUDGE_PROVIDER                   str   gemini | ollama | auto (default auto: Gemini
                                          first, latch to the local Ollama judge when the
                                          provider reports quota/balance exhaustion)

The judge cap (Troy, 13 Dec 2026) bounds Gemini relevance-judge calls per
attach operation at max(FF_JUDGE_CAP_FLOOR, scenes_needing_footage *
FF_JUDGE_CAP_PER_SCENE). It exists because failure loops (recovery tiers
re-judging pools) burned ~7,700 judge-call equivalents in four days while
a normal 90s video needs ~18. Setting both cap values to 0 disables it.
"""
from __future__ import annotations

import contextvars
import os
from dataclasses import dataclass, field

_DEFAULTS = {
    "FF_MAX_API_REQUESTS_PER_OPERATION": 12,
    "FF_MAX_STOCK_PAGES_PER_QUERY": 3,
    "FF_MAX_JUDGED_CANDIDATES_PER_SCENE": 48,
    "FF_MAX_PAID_CALLS_PER_OPERATION": 300,
    "FF_MAX_API_SPEND_USD_PER_OPERATION": 3.00,
    "FF_ESTIMATED_USD_PER_PAID_CALL": 0.01,
    "FF_JUDGE_CAP_FLOOR": 120,
    "FF_JUDGE_CAP_PER_SCENE": 3,
    "FF_JUDGE_DAILY_WARN_AUD": 0.50,
    "FF_JUDGE_RUN_BUDGET_AUD": 0.50,
}


def _env_int(name: str, *, low: int = 0, high: int = 1_000_000) -> int:
    try:
        value = int(os.getenv(name, str(_DEFAULTS[name])))
    except (TypeError, ValueError):
        value = int(_DEFAULTS[name])
    return max(low, min(high, value))


def _env_float(name: str, *, low: float = 0.0, high: float = 1e6) -> float:
    try:
        value = float(os.getenv(name, str(_DEFAULTS[name])))
    except (TypeError, ValueError):
        value = float(_DEFAULTS[name])
    return max(low, min(high, value))


def _env_flag(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class ApiLimits:
    max_requests_per_operation: int
    max_pages_per_query: int
    max_judged_candidates: int
    max_paid_calls_per_operation: int
    max_spend_usd_per_operation: float
    estimated_usd_per_paid_call: float
    allow_paid_calls: bool
    judge_cap_floor: int
    judge_cap_per_scene: int
    judge_daily_warn_aud: float
    judge_run_budget_aud: float


def current_limits() -> ApiLimits:
    """Read limits fresh from the environment (so tests can monkeypatch them)."""
    return ApiLimits(
        max_requests_per_operation=_env_int("FF_MAX_API_REQUESTS_PER_OPERATION", low=1),
        max_pages_per_query=_env_int("FF_MAX_STOCK_PAGES_PER_QUERY", low=1, high=100),
        max_judged_candidates=_env_int("FF_MAX_JUDGED_CANDIDATES_PER_SCENE", low=1),
        max_paid_calls_per_operation=_env_int("FF_MAX_PAID_CALLS_PER_OPERATION"),
        max_spend_usd_per_operation=_env_float("FF_MAX_API_SPEND_USD_PER_OPERATION"),
        estimated_usd_per_paid_call=_env_float("FF_ESTIMATED_USD_PER_PAID_CALL"),
        allow_paid_calls=_env_flag("FF_ALLOW_PAID_API_CALLS", True),
        judge_cap_floor=_env_int("FF_JUDGE_CAP_FLOOR"),
        judge_cap_per_scene=_env_int("FF_JUDGE_CAP_PER_SCENE"),
        judge_daily_warn_aud=_env_float("FF_JUDGE_DAILY_WARN_AUD"),
        judge_run_budget_aud=_env_float("FF_JUDGE_RUN_BUDGET_AUD"),
    )


def paid_calls_enabled(limits: ApiLimits | None = None) -> bool:
    """Master switch. When false, no paid API call may leave the process."""
    cfg = limits or current_limits()
    return bool(
        cfg.allow_paid_calls
        and cfg.max_paid_calls_per_operation > 0
        and cfg.max_spend_usd_per_operation > 0
    )


@dataclass
class OperationBudget:
    """Counters and hard caps for one attach/plan operation."""

    limits: ApiLimits = field(default_factory=current_limits)
    requests: int = 0
    paid_calls: int = 0
    spend_usd: float = 0.0
    exhausted_reason: str | None = None
    judge_calls: int = 0
    judge_cap: int | None = None
    judge_cap_hit: bool = False
    judge_scenes_needing: int = 0

    def take_request(self) -> bool:
        if self.requests >= self.limits.max_requests_per_operation:
            self.exhausted_reason = "api_request_limit"
            return False
        self.requests += 1
        return True

    def can_paid(self, count: int = 1) -> bool:
        if not paid_calls_enabled(self.limits):
            self.exhausted_reason = "paid_api_not_authorised"
            return False
        if self.paid_calls + count > self.limits.max_paid_calls_per_operation:
            self.exhausted_reason = "paid_call_limit"
            return False
        projected = self.spend_usd + count * self.limits.estimated_usd_per_paid_call
        if projected > self.limits.max_spend_usd_per_operation + 1e-9:
            self.exhausted_reason = "api_spend_limit"
            return False
        return True

    def record_paid(self, count: int = 1) -> None:
        self.paid_calls += count
        self.spend_usd += count * self.limits.estimated_usd_per_paid_call

    def set_judge_cap(self, scenes_needing_footage: int) -> int | None:
        """Scale the judge cap to this operation's footage shortfall.

        cap = max(floor, scenes_needing * per_scene). A computed cap of 0
        (both env values 0) disables the cap entirely.
        """
        self.judge_scenes_needing = max(0, int(scenes_needing_footage or 0))
        cap = max(
            int(self.limits.judge_cap_floor),
            self.judge_scenes_needing * int(self.limits.judge_cap_per_scene),
        )
        self.judge_cap = cap if cap > 0 else None
        return self.judge_cap

    def take_judge_call(self) -> bool:
        """Reserve one judge call against the cap and the run spend ceiling.

        The slot is taken before the API call, so attempted calls count:
        a billed-but-failed call still spent money. Judge API failures
        are handled separately by the fast-fail in asset_relevance.
        The run ceiling (FF_JUDGE_RUN_BUDGET_AUD) is checked against
        real recorded spend for this project run (attach + render QA),
        so a run stops judging before the balance does — Troy, 14 Dec
        2026, after two balance exhaustions in a day.
        """
        if self.judge_cap is not None and self.judge_calls >= self.judge_cap:
            self.judge_cap_hit = True
            self.exhausted_reason = "judge_budget_exhausted"
            return False
        if run_budget_exhausted():
            self.judge_cap_hit = True
            self.exhausted_reason = "judge_budget_exhausted"
            return False
        self.judge_calls += 1
        return True

    @property
    def judge_exhausted(self) -> bool:
        return self.judge_cap is not None and self.judge_calls >= self.judge_cap

    def judge_snapshot(self) -> dict:
        return {
            "cap": self.judge_cap,
            "calls_used": self.judge_calls,
            "cap_hit": bool(self.judge_cap_hit or self.judge_exhausted),
            "scenes_needing_footage": self.judge_scenes_needing,
            "floor": self.limits.judge_cap_floor,
            "per_scene": self.limits.judge_cap_per_scene,
            "daily_warn_aud": self.limits.judge_daily_warn_aud,
            "run_budget": run_budget_snapshot(),
            "judge_provider": judge_provider(),
        }

    def snapshot(self) -> dict:
        return {
            "requests": self.requests,
            "paid_calls": self.paid_calls,
            "spend_usd": round(self.spend_usd, 6),
            "exhausted_reason": self.exhausted_reason,
            "judge": self.judge_snapshot(),
            "limits": {
                "max_requests": self.limits.max_requests_per_operation,
                "max_pages": self.limits.max_pages_per_query,
                "max_judged": self.limits.max_judged_candidates,
                "max_paid_calls": self.limits.max_paid_calls_per_operation,
                "max_spend_usd": self.limits.max_spend_usd_per_operation,
                "allow_paid_calls": self.limits.allow_paid_calls,
                "judge_cap_floor": self.limits.judge_cap_floor,
                "judge_cap_per_scene": self.limits.judge_cap_per_scene,
            },
        }


# The budget bound for the current async task. Using a ContextVar keeps the
# per-operation limits available at the actual network call sites without
# changing the signatures of the whole selection pipeline.
_current_budget: contextvars.ContextVar[OperationBudget | None] = contextvars.ContextVar(
    "ff_api_operation_budget", default=None
)


def bind_budget(budget: OperationBudget):
    return _current_budget.set(budget)


def unbind_budget(token) -> None:
    _current_budget.reset(token)


def current_budget() -> OperationBudget | None:
    return _current_budget.get()


def paid_call_permitted(count: int = 1) -> bool:
    """Gate every paid outbound call. Returns False with zero paid calls."""
    budget = current_budget()
    if budget is not None:
        return budget.can_paid(count)
    return paid_calls_enabled()


def record_paid_call(count: int = 1) -> None:
    budget = current_budget()
    if budget is not None:
        budget.record_paid(count)


def judge_call_permitted() -> bool:
    """Reserve one judge call against the operation cap + run ceiling.

    With no operation budget bound (render-time QA) the call cap does
    not apply, but the per-run spend ceiling still does: attach and
    render QA share one run budget per project.
    """
    if run_budget_exhausted():
        return False
    budget = current_budget()
    if budget is None:
        return True
    return budget.take_judge_call()


def judge_budget_exhausted() -> bool:
    budget = current_budget()
    return bool(budget is not None and budget.judge_exhausted) or run_budget_exhausted()


# ---------------------------------------------------------------------------
# Judge provider selection + per-run spend brake (Troy, 14 Dec 2026).
#
# FF_JUDGE_PROVIDER: "gemini" (paid only), "ollama" (local only, $0), or
# "auto" (Gemini first; once the provider reports quota/balance exhaustion
# the process latches to the local judge instead of retrying a dead
# balance). The run brake accumulates REAL recorded judge+QA spend per
# project run (attach op + following render QA) and stops judging at
# FF_JUDGE_RUN_BUDGET_AUD with the existing judge_budget_exhausted reason.
# Local judging costs A$0 and therefore never trips the ceiling; the call
# cap still bounds CPU time.
# ---------------------------------------------------------------------------

_gemini_depleted = False
_run_spend_aud: dict[str, float] = {}
_run_project: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "ff_judge_run_project", default=None
)


def judge_provider() -> str:
    """Effective judge provider: gemini | ollama | operator (auto resolves the latch)."""
    raw = (os.getenv("FF_JUDGE_PROVIDER") or "auto").strip().lower()
    if raw in {"ollama", "local"}:
        return "ollama"
    if raw == "operator":
        return "operator"
    if raw in {"gemini", "google", "paid"}:
        return "gemini"
    return "ollama" if _gemini_depleted else "gemini"


def mark_gemini_depleted() -> None:
    """Latch auto mode to the local judge after a quota/balance failure."""
    global _gemini_depleted
    _gemini_depleted = True


def gemini_depleted() -> bool:
    return _gemini_depleted


def begin_run(project_id: str | None) -> None:
    """Start a fresh spend run for a project (called at attach start)."""
    pid = str(project_id or "")
    if pid:
        _run_spend_aud[pid] = 0.0
    _run_project.set(pid or None)


def bind_run_project(project_id: str | None):
    """Bind the run project for render QA without resetting its spend."""
    pid = str(project_id or "")
    if pid and pid not in _run_spend_aud:
        _run_spend_aud[pid] = 0.0
    return _run_project.set(pid or None)


def unbind_run_project(token) -> None:
    _run_project.reset(token)


def record_run_spend(cost_aud: float, project_id: str | None = None) -> None:
    pid = str(project_id or _run_project.get() or "")
    if not pid:
        return
    try:
        amount = float(cost_aud or 0.0)
    except (TypeError, ValueError):
        return
    if amount > 0:
        _run_spend_aud[pid] = round(_run_spend_aud.get(pid, 0.0) + amount, 8)


def run_spend_aud(project_id: str | None = None) -> float:
    pid = str(project_id or _run_project.get() or "")
    return float(_run_spend_aud.get(pid, 0.0)) if pid else 0.0


def run_budget_exhausted(project_id: str | None = None) -> bool:
    ceiling = current_limits().judge_run_budget_aud
    if ceiling <= 0:
        return False
    return run_spend_aud(project_id) >= ceiling


def run_budget_snapshot(project_id: str | None = None) -> dict:
    ceiling = current_limits().judge_run_budget_aud
    spent = run_spend_aud(project_id)
    return {
        "ceiling_aud": ceiling,
        "spent_aud": round(spent, 6),
        "exhausted": bool(ceiling > 0 and spent >= ceiling),
        "project_id": str(project_id or _run_project.get() or "") or None,
    }
