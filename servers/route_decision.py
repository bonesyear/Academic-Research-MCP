"""Pure routing decision core: seven guards + budget transition (no MCP, no gateway, no I/O)."""
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Verdict:
    allowed: bool
    code: str | None = None
    message: str = ""
    extra: dict = field(default_factory=dict)
    touch: bool = False  # plan located (g2 passed); shell refreshes LRU even on a g3-g7 rejection


def decide(plan_id, entry, backend, route_reason):
    """Return (Verdict, entry'): new dict on pass, same entry on g3-g7 rejection, None on g1/g2."""
    if not isinstance(plan_id, str) or not plan_id.strip():
        return Verdict(False, "ROUTE_REQUIRED",
            "plan_id is required. Call academic_route first to obtain a registered "
            "plan_id, then pass it with this backend call.",
            {"backend": backend}, touch=False), None
    if entry is None:
        return Verdict(False, "ROUTE_PLAN_INVALID",
            "plan_id is not registered (unknown, forged, or evicted). Call "
            "academic_route to register a current plan; plans do not survive a "
            "gateway restart.",
            {"backend": backend}, touch=False), None
    plan = entry["plan"]
    primary = {p["backend"] for p in plan.get("primary", [])}
    fallbacks = {f["backend"] for f in plan.get("fallbacks", [])}
    allowed = primary | fallbacks
    avoid = {a["backend"] for a in plan.get("avoid", [])}
    if backend in avoid and backend not in allowed:
        return Verdict(False, "ROUTE_BACKEND_FORBIDDEN",
            f"Backend '{backend}' is in this plan's avoid list and not an allowed "
            "route. Choose a primary/fallback backend from the plan.",
            {"backend": backend}, touch=True), entry
    if backend not in allowed:
        return Verdict(False, "ROUTE_BACKEND_NOT_IN_PLAN",
            f"Backend '{backend}' is not in this plan's primary/fallbacks. Re-plan "
            "with academic_route if a different backend is genuinely needed.",
            {"backend": backend}, touch=True), entry
    if backend not in primary:
        reason = route_reason if isinstance(route_reason, str) else ""
        if not reason.strip():
            return Verdict(False, "ROUTE_FALLBACK_REASON_REQUIRED",
                f"Backend '{backend}' is a fallback; a non-empty route_reason is "
                "required (upstream failure, insufficient coverage, or cross-check).",
                {"backend": backend}, touch=True), entry
    used = entry["used_backends"]
    max_backends = plan.get("max_backends", 2)
    if backend not in used and len(used) + 1 > max_backends:
        return Verdict(False, "ROUTE_BUDGET_EXCEEDED",
            f"Adding backend '{backend}' would exceed this plan's max_backends="
            f"{max_backends} (already used: {sorted(used)}). Stop or re-plan.",
            {"backend": backend}, touch=True), entry
    used_calls = entry["used_calls"]
    max_calls = plan.get("max_calls", 3)
    if used_calls + 1 > max_calls:
        return Verdict(False, "ROUTE_CALL_BUDGET_EXCEEDED",
            f"Backend '{backend}' call would exceed this plan's server-bound "
            f"max_calls={max_calls} (used_calls={used_calls}). Stop calling backends "
            "and synthesize the answer from evidence already gathered; note unfinished "
            "items. Do not re-plan to expand the budget or bypass via host tools. "
            "A guard rejection is not an upstream failure or a real call success.",
            {"backend": backend, "used_calls": used_calls, "max_calls": max_calls},
            touch=True), entry
    new_entry = {"plan": plan, "used_backends": used | {backend}, "used_calls": used_calls + 1}
    return Verdict(True, None, "", {}, touch=True), new_entry