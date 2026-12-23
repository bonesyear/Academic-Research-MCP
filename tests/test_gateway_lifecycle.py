"""Gateway lifecycle against an in-process fake backend session.

The seam is the session opener: the gateway keeps every lifecycle rule (startup
timeout, status transitions, tool registration, route guard, credential staleness)
and borrows only "how do I get a live session" from the adapter. These tests drive
those rules with a fake adapter, so no backend subprocess is ever spawned.
"""
import asyncio
import io
import json
import tempfile
import threading
import unittest
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from unittest import mock

import anyio
import mcp.types as types
from mcp.shared.exceptions import McpError

import academic_credentials
import academic_research_mcp_server as server
from academic_research_mcp_server import AcademicGateway


def fake_tool():
    return types.Tool(
        name="search",
        description="Fake tool.",
        inputSchema={"type": "object", "properties": {}},
    )


class FakeSession:
    """Stands in for one backend's ClientSession."""

    def __init__(self, mode, environment):
        self.mode = mode
        self.environment = environment
        self.calls = []

    async def initialize(self):
        if self.mode == "hang":
            await asyncio.sleep(3600)
        if self.mode == "crash":
            raise RuntimeError("backend died on startup")

    async def list_tools(self):
        return types.ListToolsResult(tools=[fake_tool()])

    async def call_tool(self, name, arguments=None, read_timeout_seconds=None):
        self.calls.append((name, arguments))
        if self.mode == "call_crash":
            raise RuntimeError("backend died mid-call")
        return types.CallToolResult(content=[types.TextContent(type="text", text="ok")])


def fake_opener():
    """Build (opener, sessions); the opener is what the gateway sees.

    Per-backend behaviour comes from the spec ("fake_mode"), so one opener can
    serve a mix of healthy, hanging and crashing backends. sessions maps a
    backend name to the session opened for it.
    """
    sessions = {}

    @asynccontextmanager
    async def opener(name, spec, environment):
        session = FakeSession(spec.get("fake_mode", "ok"), environment)
        sessions[name] = session
        yield session

    return opener, sessions


class GatewayLifecycle(unittest.IsolatedAsyncioTestCase):
    def gateway(self, specs):
        opener, sessions = fake_opener()
        return AcademicGateway(specs, open_session=opener), sessions

    def payload(self, result):
        self.assertTrue(result.isError)
        return json.loads(result.content[0].text)

    async def test_ready_backend_registers_tools_and_dispatches(self):
        gw, sessions = self.gateway({"openalex": {"command": "x"}})
        await gw.start()
        state = gw.backends["openalex"]
        self.assertEqual(state.status, "ready")
        self.assertEqual(state.public_tools, ["openalex_search"])
        result = await gw.call_tool("openalex_search", {"search": "x"})
        self.assertFalse(result.isError)
        self.assertEqual(sessions["openalex"].calls, [("search", {"search": "x"})])
        await gw.close()

    async def test_backend_without_launch_config_is_unavailable(self):
        gw, _ = self.gateway({"openalex": {"command": "x"}})
        await gw.start()
        state = gw.backends["pubmed"]
        self.assertEqual(state.status, "unavailable")
        self.assertEqual(state.detail, "No launch configuration in mcp.servers.json")
        await gw.close()

    async def test_startup_timeout_marks_backend_unavailable(self):
        gw, _ = self.gateway({"serper": {"command": "x", "fake_mode": "hang"}})
        with mock.patch.object(server, "STARTUP_TIMEOUT", 0.05):
            await gw.start()
        await gw.close()
        state = gw.backends["serper"]
        self.assertEqual(state.status, "unavailable")
        self.assertEqual(state.detail, "Startup exceeded 0.05 seconds")
        self.assertIsNone(state.session)

    async def test_backend_crash_at_startup_is_reported_unavailable(self):
        gw, _ = self.gateway({"serper": {"command": "x", "fake_mode": "crash"}})
        stderr = io.StringIO()
        with mock.patch("sys.stderr", stderr):
            await gw.start()
        state = gw.backends["serper"]
        self.assertEqual(state.status, "unavailable")
        self.assertEqual(state.detail, "RuntimeError: backend died on startup")
        self.assertIsNone(state.session)
        self.assertEqual(state.public_tools, [])
        self.assertIn("Backend serper unavailable", stderr.getvalue())
        await gw.close()

    async def test_backend_death_mid_call_is_an_error_not_a_success(self):
        gw, sessions = self.gateway({"openalex": {"command": "x", "fake_mode": "call_crash"}})
        await gw.start()
        result = await gw.call_tool("openalex_search", {"search": "x"})
        self.assertTrue(result.isError)
        self.assertIn(
            "openalex:search failed: RuntimeError: backend died mid-call",
            result.content[0].text,
        )
        self.assertEqual(len(sessions["openalex"].calls), 1)
        await gw.close()

    async def test_stopped_backend_is_reported_before_dispatch(self):
        gw, _ = self.gateway({"openalex": {"command": "x"}})
        await gw.start()
        await gw.close()
        state = gw.backends["openalex"]
        self.assertEqual(state.status, "stopped")
        self.assertIsNone(state.session)
        result = await gw.call_tool("openalex_search", {"search": "x"})
        self.assertIn("Backend openalex is stopped", result.content[0].text)

    async def test_route_guard_rejects_before_dispatch(self):
        gw, sessions = self.gateway({"openalex": {"command": "x"}})
        with mock.patch.object(server, "ROUTE_ENFORCE", True):
            await gw.start()
            result = await gw.call_tool("openalex_search", {"search": "x"})
        payload = self.payload(result)
        self.assertEqual(payload["error_code"], "ROUTE_REQUIRED")
        self.assertEqual(sessions["openalex"].calls, [])
        await gw.close()

    async def test_registered_plan_dispatches_through_the_seam(self):
        gw, sessions = self.gateway({"openalex": {"command": "x"}})
        with mock.patch.object(server, "ROUTE_ENFORCE", True):
            await gw.start()
            gw._register_plan({
                "plan_id": "plan_test",
                "primary": [{"backend": "openalex"}],
                "fallbacks": [],
                "avoid": [],
                "max_backends": 1,
                "max_calls": 3,
            })
            result = await gw.call_tool(
                "openalex_search", {"search": "x", "plan_id": "plan_test"}
            )
        self.assertFalse(result.isError)
        # plan_id is stripped before the backend ever sees it.
        self.assertEqual(sessions["openalex"].calls, [("search", {"search": "x"})])
        await gw.close()

    async def test_credential_saved_after_startup_needs_a_restart(self):
        store = {}
        gw, sessions = self.gateway({"serper": {"command": "x"}})
        with mock.patch.object(academic_credentials, "load", return_value=store):
            await gw.start()
            self.assertEqual(gw.started_credentials["serper"], frozenset())
            store["SERPER_API_KEY"] = "saved-later"
            result = await gw.call_tool("serper_search", {"q": "x"})
        payload = self.payload(result)
        self.assertEqual(payload["status"], "restart_required")
        self.assertEqual(payload["missing"], ["SERPER_API_KEY"])
        self.assertEqual(payload["backend_status"], "ready")
        self.assertEqual(sessions["serper"].calls, [])
        await gw.close()

    async def test_credential_overlay_reaches_the_adapter(self):
        """_stale_credentials is only sound if the names it recorded are the ones the backend got."""
        store = {"SERPER_API_KEY": "from-store"}
        gw, sessions = self.gateway({"serper": {"command": "x"}})
        with mock.patch.object(academic_credentials, "load", return_value=store):
            await gw.start()
        self.assertEqual(gw.started_credentials["serper"], frozenset({"SERPER_API_KEY"}))
        # assertTrue, not assertEqual: a failing assertEqual would print the ambient
        # value of this variable, which is a live key on a developer machine.
        self.assertTrue(
            sessions["serper"].environment.get("SERPER_API_KEY") == "from-store",
            "the credential overlay must reach the backend session",
        )
        await gw.close()


class DefaultSeam(unittest.IsolatedAsyncioTestCase):
    """The production adapter still spawns the child process (ADR-0010)."""

    def test_default_opener_is_the_stdio_adapter(self):
        self.assertIs(AcademicGateway({})._open_session, server._stdio_session)

    async def test_stdio_adapter_builds_the_child_process_parameters(self):
        captured = {}

        @asynccontextmanager
        async def fake_stdio(parameters):
            captured["parameters"] = parameters
            yield ("read", "write")

        @asynccontextmanager
        async def fake_client(read, write, read_timeout_seconds=None):
            captured["timeout"] = read_timeout_seconds
            yield "session"

        with mock.patch.object(server, "stdio_client", fake_stdio), \
             mock.patch.object(server, "ClientSession", fake_client):
            async with server._stdio_session(
                "serper",
                {"command": "python", "args": ["-m", "x"], "cwd": "C:/tmp"},
                {"K": "V"},
            ) as session:
                self.assertEqual(session, "session")

        parameters = captured["parameters"]
        self.assertEqual(parameters.command, "python")
        self.assertEqual(parameters.args, ["-m", "x"])
        self.assertEqual(parameters.env, {"K": "V"})
        self.assertEqual(parameters.cwd, "C:/tmp")
        self.assertEqual(captured["timeout"], timedelta(seconds=server.CALL_TIMEOUT))


class ConnectionAndPrompt(unittest.IsolatedAsyncioTestCase):
    async def test_closed_connection_error_marks_backend_unavailable(self):
        opener, _ = fake_opener()
        gw = AcademicGateway({"openalex": {"command": "x"}}, open_session=opener)
        await gw.start()
        self.addAsyncCleanup(gw.close)
        state = gw.backends["openalex"]
        for failure in (anyio.ClosedResourceError(),
                        McpError(types.ErrorData(code=types.CONNECTION_CLOSED,
                                                message="Connection closed"))):
            with self.subTest(failure=type(failure).__name__):
                state.status = "ready"
                state.session = mock.Mock(call_tool=mock.AsyncMock(side_effect=failure))
                result = await gw.call_tool("openalex_search", {"search": "x"})
                self.assertTrue(result.isError)
                self.assertEqual(state.status, "unavailable")
                self.assertIsNone(state.session)
                status = json.loads((await gw.call_tool("academic_status", {})).content[0].text)
                self.assertEqual(status["backends"]["openalex"]["status"], "unavailable")

    async def test_ordinary_tool_error_keeps_backend_ready(self):
        opener, sessions = fake_opener()
        gw = AcademicGateway({"openalex": {"command": "x", "fake_mode": "call_crash"}},
                             open_session=opener)
        await gw.start()
        self.addAsyncCleanup(gw.close)
        result = await gw.call_tool("openalex_search", {"search": "x"})
        self.assertTrue(result.isError)
        self.assertEqual(gw.backends["openalex"].status, "ready")

    async def test_registered_call_tool_offloads_maybe_prompt_off_the_event_loop_thread(self):
        opener, _ = fake_opener()
        gw = AcademicGateway({"openalex": {"command": "x"}}, open_session=opener)
        await gw.start()
        self.addAsyncCleanup(gw.close)
        srv = server.create_server(gw)
        seen_threads = []

        def fake_prompt():
            seen_threads.append(threading.get_ident())

        req = types.CallToolRequest(
            method="tools/call",
            params=types.CallToolRequestParams(name="openalex_search", arguments={"search": "x"}),
        )
        with mock.patch.object(server.academic_setup, "maybe_prompt", side_effect=fake_prompt), \
             mock.patch.object(srv, "_get_cached_tool_definition",
                               new=mock.AsyncMock(return_value=None)):
            result = await srv.request_handlers[types.CallToolRequest](req)
        self.assertEqual(len(seen_threads), 1)
        self.assertNotEqual(seen_threads[0], threading.get_ident())
        unwrapped = getattr(result, "root", result)
        self.assertFalse(unwrapped.isError)


class InterpreterAndStderr(unittest.TestCase):
    def test_console_python_swaps_only_the_executable_filename_when_sibling_exists(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "pythonw.exe-dir"
            folder.mkdir()
            pythonw = folder / "pythonw.exe"
            python = folder / "python.exe"
            pythonw.touch()
            with mock.patch.object(server.sys, "executable", str(pythonw)), \
                 mock.patch.object(server.sys, "platform", "win32"):
                # Missing sibling falls back to pythonw rather than a nonexistent path.
                self.assertEqual(server._console_python(), str(pythonw))
                python.touch()
                self.assertEqual(server._console_python(), str(python))

    def test_console_python_leaves_non_win32_or_non_pythonw_untouched(self):
        with mock.patch.object(server.sys, "executable", "/opt/pythonw.exe/bin/python"), \
             mock.patch.object(server.sys, "platform", "linux"):
            self.assertEqual(server._console_python(), "/opt/pythonw.exe/bin/python")

    def test_warn_is_silent_when_stderr_is_none(self):
        with mock.patch.object(server.sys, "stderr", None), \
             mock.patch("builtins.print") as printer:
            server._warn("must not go to stdout")
        printer.assert_not_called()


if __name__ == "__main__":
    unittest.main()
