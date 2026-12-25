#!/usr/bin/env python3
"""Single-entry MCP gateway for the complete academic research toolchain.

The gateway owns each backend's stdio session, exposes non-conflicting tool names,
and forwards calls without changing the backend implementations or credentials.
"""

import asyncio
import copy
import json
import math
import os
import sys
from collections import OrderedDict
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.shared.exceptions import McpError
from mcp.server.lowlevel.server import Server
from mcp.server.stdio import stdio_server
import mcp.types as types


BACKENDS = (
    "openalex",
    "semantic-scholar",
    "pubmed",
    "arxiv",
    "crossref",
    "core",
    "europepmc",
    "openaire",
    "datacite",
    "unpaywall",
    "opencitations",
    "tavily",
    "serper",
)
TOOL_PREFIXES = {
    "openalex": "openalex",
    "semantic-scholar": "semantic_scholar",
    "pubmed": "pubmed",
    "arxiv": "arxiv",
    "crossref": "crossref",
    # These independent services already carry their data-source names.
    "core": "",
    "europepmc": "",
    "openaire": "",
    "datacite": "",
    "unpaywall": "",
    "opencitations": "",
    "tavily": "tavily",
    "serper": "serper",
}
ROOT = Path(__file__).resolve().parent.parent


def _default_config_path():
    """The working config when a checkout has one, else the shipped zero-credential template.

    An installed package never carries the working config, so the template is what makes
    a fresh `pip install` start with no credentials and no manual file copying.
    """
    working = ROOT / "config" / "mcp.servers.json"
    return working if working.exists() else ROOT / "config" / "mcp.servers.template.json"


def _positive_env_float(name, default):
    """Read a positive finite float env var; blank or invalid values fall back to default."""
    raw = (os.environ.get(name) or "").strip()
    try:
        value = float(raw) if raw else default
    except ValueError:
        return float(default)
    return value if math.isfinite(value) and value > 0 else float(default)


CONFIG_PATH = Path(os.environ.get("ACADEMIC_MCP_CONFIG") or _default_config_path())
STARTUP_TIMEOUT = _positive_env_float("ACADEMIC_GATEWAY_STARTUP_TIMEOUT", 60)
CALL_TIMEOUT = _positive_env_float("ACADEMIC_GATEWAY_CALL_TIMEOUT", 120)
# Minimal plan_id execution guard (routing.3). Default 0 keeps existing explicit
# tool calls backward compatible; the Qoder test registration sets it to 1.
ROUTE_ENFORCE = os.environ.get("ACADEMIC_ROUTE_ENFORCE", "0") == "1"
MAX_REGISTERED_PLANS = 128
GATEWAY_META_PARAMS = ("plan_id", "route_reason")

sys.path.insert(0, str(ROOT / "servers"))
import academic_credentials
import academic_setup
import academic_routing as routing
import route_decision


def _console_python():
    """pythonw has no console, so backends and the setup page use its sibling python.exe."""
    executable = sys.executable or ""
    path = Path(executable)
    if sys.platform == "win32" and path.name.lower() == "pythonw.exe":
        sibling = path.with_name("python.exe")
        if sibling.is_file():
            return str(sibling)
    return executable


def _warn(message):
    """pythonw leaves sys.stderr as None; print() would then fall back to sys.stdout and
    corrupt the MCP channel, so a missing stderr just drops the line."""
    if sys.stderr is not None:
        print(message, file=sys.stderr, flush=True)


def _is_connection_closed(exc: Exception) -> bool:
    if isinstance(exc, (anyio.ClosedResourceError, anyio.BrokenResourceError, anyio.EndOfStream)):
        return True
    return isinstance(exc, McpError) and (
        getattr(exc.error, "code", None) == types.CONNECTION_CLOSED
        or "Connection closed" in str(exc)
    )


def _render(value):
    """Resolve package placeholders against the current plugin install root."""
    return (
        str(value)
        .replace("__PYTHON__", _console_python())
        .replace("__ROOT__", str(ROOT))
        .replace("__HOME__", str(Path.home()))
        .replace("__MCP_CONFIG__", str(CONFIG_PATH))
    )


@asynccontextmanager
async def _stdio_session(name: str, spec: dict, environment: dict):
    """Production session: the backend runs as its own child process (ADR-0010).

    This is the seam. The gateway keeps every lifecycle rule (startup timeout,
    status transitions, tool registration, route guard, credential staleness) and
    borrows only "how do I get a live session" from the adapter, so a test can
    inject an in-process fake instead of spawning thirteen subprocesses.
    """
    parameters = StdioServerParameters(
        command=_render(spec["command"]),
        args=[_render(arg) for arg in spec.get("args") or []],
        env=environment,
        cwd=_render(spec.get("cwd") or ROOT),
    )
    async with stdio_client(parameters) as (read_stream, write_stream):
        async with ClientSession(
            read_stream,
            write_stream,
            read_timeout_seconds=timedelta(seconds=CALL_TIMEOUT),
        ) as session:
            yield session


@dataclass
class BackendState:
    name: str
    spec: dict
    status: str = "pending"
    detail: str = ""
    session: ClientSession | None = None
    tools: list[types.Tool] = field(default_factory=list)
    public_tools: list[str] = field(default_factory=list)
    ready: asyncio.Event = field(default_factory=asyncio.Event)
    stop: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task | None = None


@dataclass(frozen=True)
class ToolRoute:
    backend: str
    remote_name: str


class AcademicGateway:
    def __init__(self, specs: dict[str, dict], open_session=None):
        self.backends = {
            name: BackendState(name=name, spec=specs.get(name, {})) for name in BACKENDS
        }
        # The session seam: `open_session(name, spec, environment)` yields a live
        # backend session. Production spawns a child process (ADR-0010); tests inject
        # an in-process fake. The lifecycle rules below are the same either way.
        self._open_session = open_session or _stdio_session
        self.routes: dict[str, ToolRoute] = {}
        self.exposed_tools: dict[str, types.Tool] = {}
        self.plans: "OrderedDict[str, dict]" = OrderedDict()
        # Credential names each backend subprocess actually received, so a credential saved
        # after startup can be reported as needing a restart instead of silently failing.
        self.started_credentials: dict[str, frozenset] = {}
        self._start_lock = asyncio.Lock()
        self._started = False

    async def start(self):
        """Start all backends concurrently; a failed backend does not block others."""
        async with self._start_lock:
            if self._started:
                return
            self._started = True
            for state in self.backends.values():
                state.status = "starting"
                state.task = asyncio.create_task(
                    self._run_backend(state), name=f"academic-backend-{state.name}"
                )
            await asyncio.gather(
                *(self._wait_until_ready(state) for state in self.backends.values())
            )

    async def _wait_until_ready(self, state: BackendState):
        try:
            await asyncio.wait_for(state.ready.wait(), timeout=STARTUP_TIMEOUT)
        except asyncio.TimeoutError:
            state.status = "unavailable"
            state.detail = f"Startup exceeded {STARTUP_TIMEOUT:g} seconds"
            if state.task and not state.task.done():
                state.task.cancel()

    async def _run_backend(self, state: BackendState):
        """Own a backend's async contexts in one task for reliable Windows cleanup."""
        try:
            if not state.spec.get("command"):
                state.status = "unavailable"
                state.detail = "No launch configuration in mcp.servers.json"
                state.ready.set()
                return
            environment = os.environ.copy()
            environment.update({
                str(key): _render(value)
                for key, value in (state.spec.get("env") or {}).items()
            })
            # The credential store is the layer the setup page writes, so it wins over
            # shell environment and packaged defaults.
            overlay = academic_credentials.resolve_env(state.name)
            environment.update(overlay)
            self.started_credentials[state.name] = frozenset(overlay)
            async with self._open_session(state.name, state.spec, environment) as session:
                state.session = session
                await session.initialize()
                result = await session.list_tools()
                state.tools = list(result.tools)
                self._register_tools(state)
                state.status = "ready"
                state.detail = f"{len(state.public_tools)} tools available"
                state.ready.set()
                await state.stop.wait()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            state.status = "unavailable"
            state.detail = f"{type(exc).__name__}: {exc}"[:500]
            _warn(f"[academic-research] Backend {state.name} unavailable: {state.detail}")
        finally:
            state.session = None
            state.ready.set()
            if state.status == "ready":
                state.status = "stopped"

    def _register_tools(self, state: BackendState):
        prefix = TOOL_PREFIXES[state.name]
        for remote_tool in state.tools:
            remote_name = remote_tool.name
            if prefix and not remote_name.startswith(prefix + "_"):
                public_name = f"{prefix}_{remote_name}"
            else:
                public_name = remote_name
            if public_name in self.routes:
                # Deterministic last-resort namespace if a backend adds a collision.
                public_name = f"{state.name.replace('-', '_')}_{remote_name}"
            if public_name in self.routes:
                _warn(f"[academic-research] Skipping duplicate tool {state.name}:{remote_name}")
                continue
            description = remote_tool.description or f"Call {remote_name}."
            public_description = f"[{state.name}] {description}"
            public_tool = remote_tool.model_copy(
                update={
                    "name": public_name,
                    "description": public_description,
                }
            )
            if ROUTE_ENFORCE:
                # Deep-copy ONLY the gateway public schema; the backend remote schema
                # is never modified. plan_id becomes required; route_reason optional.
                schema = copy.deepcopy(public_tool.inputSchema)
                props = schema.setdefault("properties", {})
                props["plan_id"] = {
                    "type": "string",
                    "description": (
                        "Registered plan_id returned by academic_route (required when "
                        "ACADEMIC_ROUTE_ENFORCE=1). Call academic_route first; the gateway "
                        "rejects backend calls without a valid registered plan_id."
                    ),
                }
                props["route_reason"] = {
                    "type": "string",
                    "description": (
                        "Optional for primary backends; REQUIRED non-empty for fallback "
                        "backends (e.g. upstream failure, insufficient coverage, cross-check)."
                    ),
                }
                required = schema.setdefault("required", [])
                if "plan_id" not in required:
                    required.append("plan_id")
                public_tool = public_tool.model_copy(
                    update={
                        "inputSchema": schema,
                        "description": public_description
                        + " [route-enforced: pass a registered plan_id from academic_route; "
                        "route_reason required for fallback backends]",
                    }
                )
            self.routes[public_name] = ToolRoute(state.name, remote_name)
            self.exposed_tools[public_name] = public_tool
            state.public_tools.append(public_name)

    def list_tools(self) -> list[types.Tool]:
        status_tool = types.Tool(
            name="academic_status",
            title="Academic engine status",
            description=(
                "Show the unified academic gateway status, available engines, discovered "
                "tool counts, and each backend's credential_state (ready / degraded / "
                "unconfigured) with the apply URL for a missing credential. Process "
                "readiness and credential configuration are separate facts. Does not "
                "expose credentials."
            ),
            inputSchema={"type": "object", "properties": {}, "additionalProperties": False},
        )
        route_tool = types.Tool(
            name="academic_route",
            title="Academic retrieval planner",
            description=(
                "Plan a retrieval strategy for a natural-language academic question "
                "using deterministic rules. Returns intent, subgoals, primary/fallback "
                "backends (by ID and capability), query strategy, execution steps, stop "
                "conditions and evidence requirements. Makes NO upstream calls and does "
                "not execute searches; the Agent reviews the plan and calls real tools. "
                "Also returns tool_availability: a per-tool credential state with the "
                "apply URL, which the Agent must review before executing. Backend health "
                "reflects process readiness only, not live upstream health."
            ),
            inputSchema=routing.ROUTE_INPUT_SCHEMA,
        )
        return [status_tool, route_tool] + [
            self.exposed_tools[name] for name in sorted(self.exposed_tools)
        ]

    def _tool_availability(self) -> dict:
        """Tool-level availability with the apply entry attached (ADR-0020, D3)."""
        routes = {name: route.backend for name, route in self.routes.items()}
        out = {}
        for tool, entry in academic_credentials.availability(routes).items():
            info = academic_credentials.source_info(entry["backend"])
            out[tool] = {**entry, "kind": info["kind"], "apply_url": info["apply_url"]}
        return out

    def _credential_view(self) -> dict:
        """Per-backend credential state (A3); process readiness is a separate fact."""
        probe = {name: name for name in self.backends}
        view = {}
        for name, entry in academic_credentials.availability(probe).items():
            info = academic_credentials.source_info(name)
            view[name] = {
                "credential_state": entry["state"],
                "missing": list(entry["missing"]),
                "apply_url": info["apply_url"],
                "anonymous_tools": list(info["anonymous_tools"]),
            }
        return view

    def _stale_credentials(self, backend: str, tool: str) -> tuple:
        """Required credential names the store now holds but this subprocess never received."""
        info = academic_credentials.source_info(backend)
        if not info["required"] or tool in info["anonymous_tools"]:
            return ()
        started = self.started_credentials.get(backend, frozenset())
        # Only the backend's own declared credential names block on restart; a shared
        # contact email also present in resolve_env must not stall tool calls here.
        declared = set(info["env"])
        return tuple(sorted(
            n for n in (set(academic_credentials.resolve_env(backend)) - started)
            if n in declared
        ))

    def status(self) -> dict:
        credentials = self._credential_view()
        return {
            "server": "academic-research",
            "enabled_entry_points": 1,
            "backend_count": len(self.backends),
            "ready_backend_count": sum(
                state.status == "ready" for state in self.backends.values()
            ),
            "tool_count": len(self.exposed_tools),
            "public_tool_count": len(self.exposed_tools) + 2,
            "gateway_tools": ["academic_status", "academic_route"],
            "route_enforcement": ROUTE_ENFORCE,
            "route_call_budgets": True,
            "registered_plan_count": len(self.plans),
            "credential_note": (
                "process status != credential_state: a ready backend without a credential "
                "cannot reach its upstream API"
            ),
            "backends": {
                name: {
                    "status": state.status,
                    "tools": len(state.public_tools),
                    "detail": state.detail,
                    **credentials[name],
                }
                for name, state in self.backends.items()
            },
        }

    async def call_tool(self, name: str, arguments: dict) -> types.CallToolResult:
        await self.start()
        if name == "academic_status":
            return types.CallToolResult(
                content=[
                    types.TextContent(
                        type="text",
                        text=json.dumps(self.status(), ensure_ascii=False, indent=2),
                    )
                ]
            )
        if name == "academic_route":
            health = {b: st.status for b, st in self.backends.items()}
            allowed = ("question", "subject", "from_date", "to_date",
                       "needs_fulltext", "resource_type", "max_backends", "allow_paid_web")
            args = arguments or {}
            kwargs = {k: args[k] for k in allowed if k in args}
            try:
                plan = routing.build_plan(backend_health=health, **kwargs)
            except Exception as exc:
                return _error_result(
                    f"academic_route planning failed: {type(exc).__name__}: {exc}"
                )
            if "error" not in plan:
                # Availability is attached AFTER build_plan so it never enters plan_core and
                # plan_id stays identical across credential states (D4/D5).
                plan["tool_availability"] = self._tool_availability()
                credentials = self._credential_view()
                unavailable = {
                    name: {"status": st.status, "detail": st.detail, **credentials[name]}
                    for name, st in self.backends.items()
                    if not st.public_tools
                }
                if unavailable:
                    plan["unavailable_backends"] = unavailable
                self._register_plan(plan)
            return types.CallToolResult(
                content=[
                    types.TextContent(
                        type="text",
                        text=json.dumps(plan, ensure_ascii=False, indent=2),
                    )
                ],
                isError="error" in plan,
            )
        route = self.routes.get(name)
        if not route:
            return _error_result(f"Unknown academic tool: {name}")
        state = self.backends[route.backend]
        avail = academic_credentials.availability({name: route.backend})[name]
        unconfigured = avail["state"] == "unconfigured"
        if state.status != "ready" or state.session is None:
            if unconfigured:
                # A backend that cannot even start for lack of a credential is still a
                # configuration state, not a process crash (D1).
                return _credential_result(
                    name, route.backend, "unconfigured", avail["missing"], state.status
                )
            return _error_result(
                f"Backend {route.backend} is {state.status}: {state.detail}"
            )
        # Gateway meta-params are stripped and NEVER forwarded to the backend.
        forwarded = dict(arguments or {})
        plan_id = forwarded.pop("plan_id", None)
        route_reason = forwarded.pop("route_reason", None)
        if ROUTE_ENFORCE:
            guard_error = self._guard_check(route.backend, plan_id, route_reason)
            if guard_error is not None:
                return guard_error
        # Backstop AFTER the guards (D9): guards keep their order and codes, and an
        # unconfigured or restart_required call that passes them still consumes its call budget.
        if unconfigured:
            return _credential_result(
                name, route.backend, "unconfigured", avail["missing"], state.status
            )
        stale = self._stale_credentials(route.backend, name)
        if stale:
            return _credential_result(
                name, route.backend, "restart_required", stale, state.status
            )
        try:
            return await state.session.call_tool(
                route.remote_name,
                forwarded,
                read_timeout_seconds=timedelta(seconds=CALL_TIMEOUT),
            )
        except Exception as exc:
            if _is_connection_closed(exc):
                # The stdio pipe is gone: stop reporting a dead backend as ready.
                state.status = "unavailable"
                state.detail = f"Backend connection closed ({type(exc).__name__})"
                state.session = None
            return _error_result(
                f"{route.backend}:{route.remote_name} failed: {type(exc).__name__}: {exc}"
            )

    def _register_plan(self, plan: dict):
        """Register a successfully built plan in a bounded in-memory LRU registry.

        No persistence of the user question, no database, no telemetry. An identical
        deterministic plan_id reuses the same entry (and its used-backend AND used-call
        state, so re-planning cannot reset either budget while the entry stays in the
        128-entry LRU). Once eviction pushes the oldest entry out, its plan_id is invalid
        and a fresh plan registration starts with its own budgets. State lives only for
        this gateway process.
        """
        plan_id = plan.get("plan_id")
        if not plan_id:
            return
        if plan_id in self.plans:
            self.plans.move_to_end(plan_id)
            return
        if len(self.plans) >= MAX_REGISTERED_PLANS:
            self.plans.popitem(last=False)
        self.plans[plan_id] = {"plan": plan, "used_backends": set(), "used_calls": 0}

    def _guard_check(self, backend: str, plan_id, route_reason):
        # touch refreshes LRU even on a g3-g7 rejection (plan located); rejection occupies no budget.
        entry = self.plans.get(plan_id) if isinstance(plan_id, str) and plan_id.strip() else None
        verdict, new_entry = route_decision.decide(plan_id, entry, backend, route_reason)
        if verdict.touch:
            self.plans.move_to_end(plan_id)
        if not verdict.allowed:
            return _route_error(verdict.code, verdict.message, **verdict.extra)
        self.plans[plan_id] = new_entry
        return None

    async def close(self):
        for state in self.backends.values():
            state.stop.set()
        tasks = [state.task for state in self.backends.values() if state.task]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


def _error_result(message: str) -> types.CallToolResult:
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=message)], isError=True
    )


def _route_error(code: str, message: str, **extra) -> types.CallToolResult:
    """Structured, credential-free guard rejection (MCP isError=true)."""
    payload = {"source": "academic_route_guard", "error_code": code, "message": message}
    payload.update(extra)
    return types.CallToolResult(
        content=[
            types.TextContent(type="text", text=json.dumps(payload, ensure_ascii=False))
        ],
        isError=True,
    )


def _credential_result(tool, backend, status, missing, backend_status) -> types.CallToolResult:
    """Structured credential state (D1/D2): never an upstream failure, never an empty result."""
    info = academic_credentials.source_info(backend)
    if status == "restart_required":
        message = (
            f"{backend} received new credentials after this process started, so the running "
            f"subprocess still lacks {', '.join(missing)}. Restart the MCP connector, then call again."
        )
    else:
        message = (
            f"{backend} has no credential configured (missing {', '.join(missing)}). Apply at "
            f"{info['apply_url']}, then run setup_command (the link opens a usage intro page "
            "first; click the button to enter the credential form, or append &step=form to the "
            "URL to go straight there) or edit credentials_path. This is a configuration state, "
            "not an upstream failure and not an empty result; do not retry it."
        )
    payload = {
        "source": "academic_credentials",
        "status": status,
        "tool": tool,
        "backend": backend,
        "backend_status": backend_status,
        "missing": list(missing),
        "apply_url": info["apply_url"],
        "credentials_path": str(academic_credentials.STORE_PATH),
        "setup_command": f'"{_console_python()}" "{ROOT / "servers" / "academic_setup.py"}"',
        "message": message,
    }
    return types.CallToolResult(
        content=[
            types.TextContent(
                type="text", text=json.dumps(payload, ensure_ascii=False, indent=2)
            )
        ],
        isError=True,
    )


def load_backend_specs() -> dict[str, dict]:
    try:
        config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RuntimeError(
            f"Backend configuration unreadable or invalid at {CONFIG_PATH} ({type(exc).__name__}). "
            "Reinstall the package, or point ACADEMIC_MCP_CONFIG at a valid config file."
        ) from exc
    if not isinstance(config, dict) or not isinstance(config.get("mcpServers") or {}, dict):
        raise RuntimeError(
            f"Backend configuration at {CONFIG_PATH} must be a JSON object with an mcpServers object."
        )
    servers = config.get("mcpServers") or {}
    specs = {}
    for name in BACKENDS:
        spec = servers.get(name)
        if isinstance(spec, dict) and spec.get("command"):
            specs[name] = spec
        else:
            # One unconfigured backend must not take down the other twelve.
            _warn(f"[academic-research] Backend {name} has no launch configuration; "
                  "it will be reported unavailable.")
    return specs


def create_server(gateway: AcademicGateway) -> Server:
    server = Server(
        "academic-research",
        version="1.1.1",
        instructions=(
            "Unified academic research gateway. For academic questions, call "
            "academic_route first to get a deterministic retrieval plan (intent, "
            "subgoals, primary/fallback backends, stop conditions), then review it and "
            "execute the real backend tools by capability and live inputSchema. Skip "
            "routing only when the user names a specific tool or asks a simple status "
            "query. The plan is not evidence: final answers must come from real tool "
            "returns, and record the plan_id plus any out-of-plan call reason. "
            "academic_status reports process health; ready does not guarantee upstream "
            "API success. Tool descriptions identify their backend."
            " academic_route also returns tool_availability: the per-tool credential "
            "state (ready / degraded / unconfigured) with the apply URL. Review it before "
            "executing. An unconfigured tool returns a structured credential state "
            "(source=academic_credentials, status=unconfigured) carrying the apply URL and "
            "a setup command; that is neither an upstream failure nor an empty result, so "
            "report it to the user with the apply URL instead of retrying or silently "
            "substituting another source. Credentials saved after the gateway started need "
            "an MCP connector restart to take effect."
            + (
                " ROUTE ENFORCEMENT IS ON (ACADEMIC_ROUTE_ENFORCE=1): every backend tool "
                "requires a registered plan_id from academic_route, and fallback backends "
                "also require a non-empty route_reason. Calls with no/invalid plan, "
                "out-of-plan or avoided backends, missing fallback reasons, exceeding "
                "the plan's max_backends (distinct backends), or exceeding the plan's "
                "server-bound max_calls (total calls, ROUTE_CALL_BUDGET_EXCEEDED) are "
                "rejected before any upstream request. max_calls is set by the server, "
                "cannot be requested via academic_route, and is not reset by re-planning "
                "the same plan_id (plans live in a 128-entry LRU; an evicted plan_id is "
                "rejected, never silently re-admitted). academic_status and academic_route are exempt; "
                "plan_id/route_reason are stripped before forwarding. On a call-budget "
                "rejection, stop and synthesize existing evidence; do not re-plan to "
                "expand the budget or bypass via host tools. Respect the plan's "
                "stop_conditions; prefer batch lookups over per-item fan-out."
                if ROUTE_ENFORCE else ""
            )
        ),
    )

    @server.list_tools()
    async def list_tools() -> list[types.Tool]:
        await gateway.start()
        return gateway.list_tools()

    @server.call_tool(validate_input=False)
    async def call_tool(name: str, arguments: dict) -> types.CallToolResult:
        # The prompt spawns and waits (up to 5s for the child to bind); never block the event loop.
        await asyncio.to_thread(academic_setup.maybe_prompt)
        return await gateway.call_tool(name, arguments)

    return server


async def main():
    gateway = AcademicGateway(load_backend_specs())
    server = create_server(gateway)
    try:
        async with stdio_server() as (read_stream, write_stream):
            await server.run(
                read_stream,
                write_stream,
                server.create_initialization_options(),
                raise_exceptions=False,
            )
    finally:
        await gateway.close()


if __name__ == "__main__":
    anyio.run(main)
