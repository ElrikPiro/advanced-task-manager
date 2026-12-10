"""Write-tool coverage: tool discovery, argument guard, and typed results."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import unittest
import warnings
from pathlib import Path
from typing import Any
from unittest import mock
from uuid import UUID

from mcp.server.fastmcp.exceptions import ToolError
from mcp.shared.memory import create_connected_server_and_client_session

from elrikpiro_mcp.errors import AdapterError, AdapterErrorKind
from elrikpiro_mcp.server import create_server

MCP_ROOT = Path(__file__).resolve().parents[1]

_GENERIC = "Invalid tool arguments or tool execution failed."
_TOOL_NAMES = [
    "agenda",
    "list",
    "search_tasks",
    "read_task",
    "create_task",
    "edit_task",
    "complete_task",
    "list_projects",
    "read_project",
    "new_project",
    "set_project",
    "edit_project",
]
_WRITE_TOOL_NAMES = {
    "create_task",
    "edit_task",
    "complete_task",
    "new_project",
    "set_project",
    "edit_project",
}


def _task(task_id: str, status: str = "open") -> dict[str, Any]:
    return {
        "id": task_id,
        "description": "x",
        "context": "inbox",
        "start": "2026-10-04T09:00:00+02:00",
        "due": "2026-10-04T17:00:00+02:00",
        "status": status,
    }


def _receipt(body: bytes) -> tuple[int, str, dict[str, Any]]:
    """Build a valid 201 receipt for the operation described by body."""
    operation = json.loads(body)
    if operation["type"] == "create-task":
        value = _task("task-new")
        affected = ["task-new"]
    else:
        target_id = operation["target"]["id"]
        value = _task(
            target_id,
            "completed" if operation["type"] == "complete-task" else "open",
        )
        affected = [target_id]
        if operation["type"] == "complete-task":
            affected.append("task-waiting")
    document = {
        "id": operation["id"],
        "type": operation["type"],
        "target": operation["target"],
        "status": "succeeded",
        "failure": None,
        "result": {
            "type": operation["type"],
            "target": operation["target"],
            "affectedIds": affected,
            "effectsState": "complete",
            "value": value,
        },
    }
    return 201, "application/hal+json", document


class _FakeBackend:
    """Stand-in RestClient recording reads and operation submissions."""

    def __init__(
        self,
        *,
        read_error: AdapterError | None = None,
        submit: Any = None,
    ) -> None:
        self.read_error = read_error
        self._submit = submit or (lambda body: _receipt(body))
        self.read_calls: list[str] = []
        self.submit_calls: list[bytes] = []

    def read_task(self, task_id: str) -> dict[str, Any]:
        self.read_calls.append(task_id)
        if self.read_error is not None:
            raise self.read_error
        return _task(task_id)

    def submit_operation(
        self, body: bytes
    ) -> tuple[int, str, dict[str, Any]]:
        self.submit_calls.append(body)
        return self._submit(body)


class WriteToolsTest(unittest.IsolatedAsyncioTestCase):
    """In-memory session coverage for the three typed write tools."""

    def setUp(self) -> None:
        warnings.filterwarnings(
            "ignore", message=".*has an incomplete definition.*"
        )
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.config_path = Path(self._tmp.name) / "env.yml"
        self.server = create_server(self.config_path)

    def _patch_backend(self, backend: _FakeBackend) -> Any:
        return (
            mock.patch(
                "elrikpiro_mcp.server.load_config", return_value=mock.Mock()
            ),
            mock.patch(
                "elrikpiro_mcp.server.RestClient", return_value=backend
            ),
        )

    async def test_twelve_tools_with_write_guidance(self) -> None:
        tools = await self.server.list_tools()
        self.assertEqual([tool.name for tool in tools], _TOOL_NAMES)
        writes = {
            tool.name: tool
            for tool in tools
            if tool.name in _WRITE_TOOL_NAMES
        }
        for name, noun in (
            ("create_task", "task creation"),
            ("edit_task", "task edit"),
            ("complete_task", "task completion"),
            ("new_project", "project creation"),
            ("set_project", "project status change"),
            ("edit_project", "project content edit"),
        ):
            with self.subTest(tool=name):
                tool = writes[name]
                annotations = tool.annotations
                self.assertIsNotNone(annotations)
                assert annotations is not None
                self.assertFalse(annotations.readOnlyHint)
                self.assertTrue(annotations.destructiveHint)
                self.assertFalse(annotations.idempotentHint)
                self.assertTrue(annotations.openWorldHint)
                description = " ".join((tool.description or "").split())
                self.assertIn("explicitly confirms", description)
                self.assertIn(noun, description)
                self.assertIn("does not verify confirmation", description)

    async def test_write_argument_shapes_rejected(self) -> None:
        async with create_connected_server_and_client_session(
            self.server
        ) as client:
            bad_calls = (
                ("create_task", {"parameters": {"description": "x"}, "approve": True}),
                ("create_task", {"parameters": {"description": "x"}, "consent": "yes"}),
                ("create_task", {}),
                ("edit_task", {"task_id": "t", "parameters": {}, "approve": True}),
                ("edit_task", {"parameters": {"changes": {"description": "x"}}}),
                ("edit_task", {"task_id": "t"}),
                ("edit_task", {}),
                ("complete_task", {"task_id": "t", "approve": True}),
                ("complete_task", {"task_id": "t", "parameters": {}}),
                ("complete_task", {}),
                ("new_project", {"description": "x"}),
                ("new_project", {"name": "p", "approve": True}),
                ("set_project", {"name": "p"}),
                ("set_project", {"name": "p", "status": "open", "approve": True}),
                ("edit_project", {"name": "p"}),
                ("edit_project", {"name": "p", "parameters": {}, "consent": "yes"}),
            )
            for name, arguments in bad_calls:
                with self.subTest(tool=name, arguments=arguments):
                    result = await client.call_tool(name, arguments)
                    self.assertTrue(result.isError)
                    self.assertEqual(result.content[0].text, _GENERIC)

    async def test_write_argument_shapes_rejected_in_process(self) -> None:
        for name, arguments in (
            ("create_task", {"parameters": {"description": "x"}, "approve": True}),
            ("edit_task", {"task_id": "t", "parameters": {}, "extra": 1}),
            ("complete_task", {"parameters": {}}),
        ):
            with self.subTest(tool=name, arguments=arguments):
                with self.assertRaises(ToolError) as captured:
                    await self.server.call_tool(name, arguments)
                self.assertEqual(str(captured.exception), _GENERIC)

    async def test_invalid_parameters_never_load_or_submit(self) -> None:
        spy_load = mock.Mock(side_effect=AssertionError("load_config called"))
        spy_rest = mock.Mock(side_effect=AssertionError("RestClient called"))
        bad_calls = (
            ("create_task", {"parameters": {"description": "  "}}),
            ("create_task", {"parameters": {"description": "x", "context": "c"}}),
            ("edit_task", {"task_id": "t", "parameters": {}}),
            ("edit_task", {"task_id": "t", "parameters": {"changes": {"bogus": 1}}}),
            ("edit_task", {"task_id": "..", "parameters": {"changes": {"description": "x"}}}),
            ("complete_task", {"task_id": "."}),
        )
        async with create_connected_server_and_client_session(
            self.server
        ) as client:
            with (
                mock.patch("elrikpiro_mcp.server.load_config", spy_load),
                mock.patch("elrikpiro_mcp.server.RestClient", spy_rest),
            ):
                for name, arguments in bad_calls:
                    with self.subTest(tool=name, arguments=arguments):
                        result = await client.call_tool(name, arguments)
                        self.assertTrue(result.isError)
        spy_load.assert_not_called()
        spy_rest.assert_not_called()

    async def test_create_returns_receipt_without_read(self) -> None:
        backend = _FakeBackend()
        load_patch, rest_patch = self._patch_backend(backend)
        async with create_connected_server_and_client_session(
            self.server
        ) as client:
            with load_patch, rest_patch:
                result = await client.call_tool(
                    "create_task",
                    {
                        "parameters": {
                            "description": "buy milk",
                            "context": "home",
                            "totalCost": {"value": "2", "unit": "pomodoro"},
                        }
                    },
                )
        self.assertFalse(result.isError)
        content = result.structuredContent
        self.assertEqual(content["outcome"], "succeeded")
        self.assertEqual(content["taskId"], "task-new")
        self.assertEqual(content["affectedIds"], ["task-new"])
        self.assertEqual(backend.read_calls, [])
        self.assertEqual(len(backend.submit_calls), 1)
        body = json.loads(backend.submit_calls[0])
        UUID(body["id"])
        self.assertEqual(body["type"], "create-task")
        self.assertEqual(body["target"], {"kind": "tasks"})
        self.assertEqual(
            body["parameters"],
            {
                "description": "buy milk",
                "context": "home",
                "totalCost": {"value": "2", "unit": "pomodoro"},
            },
        )

    async def test_edit_and_complete_resolve_exact_id(self) -> None:
        backend = _FakeBackend()
        load_patch, rest_patch = self._patch_backend(backend)
        async with create_connected_server_and_client_session(
            self.server
        ) as client:
            with load_patch, rest_patch:
                edited = await client.call_tool(
                    "edit_task",
                    {
                        "task_id": "task-1",
                        "parameters": {
                            "changes": {"description": "renamed", "waited": None},
                            "effortDelta": "1:30",
                        },
                    },
                )
                completed = await client.call_tool(
                    "complete_task", {"task_id": "task-1"}
                )
        self.assertFalse(edited.isError)
        self.assertEqual(edited.structuredContent["outcome"], "succeeded")
        self.assertFalse(completed.isError)
        self.assertEqual(completed.structuredContent["taskId"], "task-1")
        self.assertEqual(backend.read_calls, ["task-1", "task-1"])
        self.assertEqual(len(backend.submit_calls), 2)
        edit_body = json.loads(backend.submit_calls[0])
        self.assertEqual(edit_body["type"], "edit-task")
        self.assertEqual(
            edit_body["target"], {"kind": "task", "id": "task-1"}
        )
        self.assertEqual(
            edit_body["parameters"],
            {
                "changes": {"description": "renamed", "waited": None},
                "effortDelta": "1:30",
            },
        )
        complete_body = json.loads(backend.submit_calls[1])
        self.assertEqual(complete_body["type"], "complete-task")
        self.assertEqual(complete_body["parameters"], {})
        self.assertEqual(
            completed.structuredContent["affectedIds"],
            ["task-1", "task-waiting"],
        )

    async def test_missing_task_refuses_before_post(self) -> None:
        backend = _FakeBackend(
            read_error=AdapterError(AdapterErrorKind.NOT_FOUND)
        )
        load_patch, rest_patch = self._patch_backend(backend)
        async with create_connected_server_and_client_session(
            self.server
        ) as client:
            with load_patch, rest_patch:
                for name, arguments in (
                    (
                        "edit_task",
                        {
                            "task_id": "task-gone",
                            "parameters": {"changes": {"description": "x"}},
                        },
                    ),
                    ("complete_task", {"task_id": "task-gone"}),
                ):
                    with self.subTest(tool=name):
                        result = await client.call_tool(name, arguments)
                        self.assertTrue(result.isError)
                        self.assertEqual(
                            result.content[0].text,
                            "The requested resource was not found.",
                        )
        self.assertEqual(backend.submit_calls, [])

    async def test_reads_still_reach_backend_path(self) -> None:
        sentinel = {"day": "2026-10-04", "groups": []}
        fake_client = mock.Mock()
        fake_client.agenda.return_value = sentinel
        with (
            mock.patch(
                "elrikpiro_mcp.server.load_config", return_value=mock.Mock()
            ),
            mock.patch(
                "elrikpiro_mcp.server.RestClient", return_value=fake_client
            ),
        ):
            async with create_connected_server_and_client_session(
                self.server
            ) as client:
                result = await client.call_tool("agenda", {})
        self.assertFalse(result.isError)
        self.assertEqual(result.structuredContent, sentinel)
        fake_client.agenda.assert_called_once_with(None)


class _JsonRpc:
    """Minimal newline-delimited JSON-RPC peer over a subprocess stdio."""

    def __init__(self, process: asyncio.subprocess.Process) -> None:
        self.process = process
        self._next_id = 0

    async def send(self, method: str, params: dict | None = None) -> int:
        self._next_id += 1
        message: dict[str, Any] = {
            "jsonrpc": "2.0",
            "id": self._next_id,
            "method": method,
        }
        if params is not None:
            message["params"] = params
        assert self.process.stdin is not None
        self.process.stdin.write(json.dumps(message).encode() + b"\n")
        await self.process.stdin.drain()
        return self._next_id

    async def notify(self, method: str) -> None:
        assert self.process.stdin is not None
        self.process.stdin.write(
            json.dumps({"jsonrpc": "2.0", "method": method}).encode() + b"\n"
        )
        await self.process.stdin.drain()

    async def read(self, timeout: float = 15.0) -> dict:
        assert self.process.stdout is not None
        line = await asyncio.wait_for(self.process.stdout.readline(), timeout)
        if not line:
            raise AssertionError("server closed stdout")
        return json.loads(line)


class StdioWriteTest(unittest.IsolatedAsyncioTestCase):
    """Raw stdio smoke: ordinary no-args launch lists read and write tools."""

    async def test_no_args_launch_lists_writes_and_fails_safely(
        self,
    ) -> None:
        env = dict(os.environ)
        env["PYTHONPATH"] = str(MCP_ROOT / "src")
        with tempfile.TemporaryDirectory() as cwd:
            process = await asyncio.create_subprocess_exec(
                sys.executable,
                str(MCP_ROOT / "launcher.py"),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=cwd,
                env=env,
            )
            peer = _JsonRpc(process)
            try:
                init_id = await peer.send(
                    "initialize",
                    {
                        "protocolVersion": "2025-11-25",
                        "capabilities": {},
                        "clientInfo": {
                            "name": "stdio-write-test",
                            "version": "0",
                        },
                    },
                )
                response = await peer.read()
                self.assertEqual(response["id"], init_id)
                self.assertEqual(
                    response["result"]["protocolVersion"], "2025-11-25"
                )
                await peer.notify("notifications/initialized")

                list_id = await peer.send("tools/list")
                listing = await peer.read()
                self.assertEqual(listing["id"], list_id)
                tools = listing["result"]["tools"]
                self.assertEqual(
                    [tool["name"] for tool in tools], _TOOL_NAMES
                )
                descriptions = {
                    tool["name"]: " ".join(
                        (tool.get("description") or "").split()
                    )
                    for tool in tools
                    if tool["name"] in _WRITE_TOOL_NAMES
                }
                for name, description in descriptions.items():
                    self.assertIn("explicitly confirms", description)
                    self.assertIn(
                        "does not verify confirmation", description
                    )

                call_id = await peer.send(
                    "tools/call",
                    {
                        "name": "create_task",
                        "arguments": {
                            "parameters": {"description": "stdio probe"}
                        },
                    },
                )
                # The next frame must be the call result itself: the server
                # sends no elicitation/create or any other request first.
                result = await peer.read()
                self.assertEqual(result.get("id"), call_id)
                call_result = result["result"]
                # No configuration file exists in this cwd: the write fails
                # closed with the fixed configuration error, never a POST.
                self.assertTrue(call_result.get("isError", False))
            finally:
                if process.stdin is not None:
                    process.stdin.close()
                try:
                    await asyncio.wait_for(process.wait(), 10)
                except (asyncio.TimeoutError, ProcessLookupError):
                    process.kill()
                    await process.wait()
                stderr = await process.stderr.read() if process.stderr else b""
                self.assertEqual(stderr, b"")


if __name__ == "__main__":
    unittest.main()
