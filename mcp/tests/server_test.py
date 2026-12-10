"""Server surface coverage: tool registration and safe error mapping."""

from __future__ import annotations

import tempfile
import unittest
import warnings
from pathlib import Path
from typing import Any
from unittest import mock

from mcp.server.fastmcp.exceptions import ToolError

from elrikpiro_mcp.config import Config
from elrikpiro_mcp.errors import AdapterError, AdapterErrorKind
from elrikpiro_mcp.server import create_server


class _FakeRestClient:
    result: dict = {}
    error: Exception | None = None
    calls: list[tuple] = []

    def __init__(self, config: Config) -> None:
        self.config = config

    def _record(self, *args: Any) -> dict:
        type(self).calls.append(args)
        if type(self).error is not None:
            raise type(self).error
        return type(self).result

    def agenda(self, day: str | None = None) -> dict:
        return self._record("agenda", day)

    def list_tasks(self, page: int = 1, page_size: int = 5) -> dict:
        return self._record("list", page, page_size)

    def search_tasks(
        self, terms: list[str], page: int = 1, page_size: int = 5
    ) -> dict:
        return self._record("search", tuple(terms), page, page_size)

    def read_task(self, task_id: str) -> dict:
        return self._record("read", task_id)


class ServerTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        # unittest's runner resets warning filters around the whole run;
        # set this inside each test so the SDK's cosmetic warning stays quiet.
        warnings.filterwarnings(
            "ignore", message=".*has an incomplete definition.*"
        )
        _FakeRestClient.result = {"day": "2026-10-04"}
        _FakeRestClient.error = None
        _FakeRestClient.calls = []
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.config_path = Path(self.directory.name) / "env.yml"
        self.server = create_server(self.config_path)

    def _patch_dependencies(self) -> None:
        config = Config("h.example", None, "/api/v1", "tok")
        patcher_config = mock.patch(
            "elrikpiro_mcp.server.load_config", return_value=config
        )
        patcher_client = mock.patch(
            "elrikpiro_mcp.server.RestClient", _FakeRestClient
        )
        patcher_config.start()
        patcher_client.start()
        self.addCleanup(patcher_config.stop)
        self.addCleanup(patcher_client.stop)

    async def test_read_tools_keep_read_only_annotations(self) -> None:
        tools = (await self.server.list_tools())[:4]
        self.assertEqual(
            [tool.name for tool in tools], ["agenda", "list", "search_tasks", "read_task"]
        )
        for tool in tools:
            with self.subTest(tool=tool.name):
                annotations = tool.annotations
                self.assertIsNotNone(annotations)
                assert annotations is not None
                self.assertTrue(annotations.readOnlyHint)
                self.assertFalse(annotations.destructiveHint)
                self.assertTrue(annotations.idempotentHint)
                self.assertTrue(annotations.openWorldHint)

    async def test_agenda_call_returns_result(self) -> None:
        self._patch_dependencies()
        result = await self.server.call_tool("agenda", {"day": "2026-10-04"})
        self.assertEqual(_FakeRestClient.calls, [("agenda", "2026-10-04")])
        encoded = str(result)
        self.assertIn("2026-10-04", encoded)

    async def test_agenda_call_without_day(self) -> None:
        self._patch_dependencies()
        await self.server.call_tool("agenda", {})
        self.assertEqual(_FakeRestClient.calls, [("agenda", None)])

    async def test_list_call_defaults_and_explicit_pagination(self) -> None:
        self._patch_dependencies()
        await self.server.call_tool("list", {})
        await self.server.call_tool("list", {"page": 2, "page_size": 10})
        self.assertEqual(_FakeRestClient.calls, [("list", 1, 5), ("list", 2, 10)])

    async def test_list_rejects_non_integer_pagination(self) -> None:
        self._patch_dependencies()
        for arguments in ({"page": True}, {"page_size": "5"}, {"page": 1.5}):
            with self.subTest(arguments=arguments):
                with self.assertRaises(ToolError):
                    await self.server.call_tool("list", arguments)
        self.assertEqual(_FakeRestClient.calls, [])

    async def test_search_tasks_call_wiring(self) -> None:
        self._patch_dependencies()
        await self.server.call_tool(
            "search_tasks",
            {"terms": ["alpha", "beta"], "page": 2, "page_size": 10},
        )
        self.assertEqual(
            _FakeRestClient.calls, [("search", ("alpha", "beta"), 2, 10)]
        )

    async def test_search_tasks_defaults(self) -> None:
        self._patch_dependencies()
        await self.server.call_tool("search_tasks", {"terms": ["x"]})
        self.assertEqual(_FakeRestClient.calls, [("search", ("x",), 1, 5)])

    async def test_read_task_call_wiring(self) -> None:
        self._patch_dependencies()
        await self.server.call_tool("read_task", {"task_id": "task /%é"})
        self.assertEqual(_FakeRestClient.calls, [("read", "task /%é")])

    async def test_search_rejects_non_strict_integers(self) -> None:
        self._patch_dependencies()
        for arguments in (
            {"terms": ["x"], "page": True},
            {"terms": ["x"], "page": "2"},
            {"terms": ["x"], "page": 1.5},
            {"terms": ["x"], "page_size": False},
            {"terms": ["x"], "page_size": "5"},
            {"terms": "not-a-list"},
            {"terms": ["x", 5]},
        ):
            with self.subTest(arguments=arguments):
                with self.assertRaises(ToolError) as captured:
                    await self.server.call_tool("search_tasks", arguments)
                self.assertEqual(
                    str(captured.exception),
                    "Invalid tool arguments or tool execution failed.",
                )
        self.assertEqual(_FakeRestClient.calls, [])

    async def test_read_task_rejects_non_string_id(self) -> None:
        self._patch_dependencies()
        for arguments in ({"task_id": 5}, {"task_id": None}, {}):
            with self.subTest(arguments=arguments):
                with self.assertRaises(ToolError) as captured:
                    await self.server.call_tool("read_task", arguments)
                self.assertEqual(
                    str(captured.exception),
                    "Invalid tool arguments or tool execution failed.",
                )
        self.assertEqual(_FakeRestClient.calls, [])

    async def test_new_tools_map_adapter_errors(self) -> None:
        self._patch_dependencies()
        _FakeRestClient.error = AdapterError(AdapterErrorKind.NOT_FOUND)
        with self.assertRaises(ToolError) as captured:
            await self.server.call_tool("read_task", {"task_id": "gone"})
        self.assertEqual(
            str(captured.exception), "The requested resource was not found."
        )
        _FakeRestClient.error = AdapterError(AdapterErrorKind.INVALID_ARGUMENT)
        with self.assertRaises(ToolError) as captured:
            await self.server.call_tool("search_tasks", {"terms": []})
        self.assertEqual(
            str(captured.exception), "The tool arguments are invalid."
        )

    async def test_adapter_error_maps_to_fixed_message(self) -> None:
        self._patch_dependencies()
        _FakeRestClient.error = AdapterError(AdapterErrorKind.CONFIG_MISSING)
        with self.assertRaises(ToolError) as captured:
            await self.server.call_tool("agenda", {})
        self.assertEqual(
            str(captured.exception), "The configuration file could not be found."
        )

    async def test_arbitrary_errors_map_to_generic_message(self) -> None:
        self._patch_dependencies()
        _FakeRestClient.error = RuntimeError("leaky internals https://x/?token=1")
        with self.assertRaises(ToolError) as captured:
            await self.server.call_tool("agenda", {})
        message = str(captured.exception)
        self.assertEqual(message, "Invalid tool arguments or tool execution failed.")
        self.assertNotIn("leaky", message)
        self.assertNotIn("token", message)

    async def test_invalid_arguments_map_to_generic_message(self) -> None:
        self._patch_dependencies()
        with self.assertRaises(ToolError) as captured:
            await self.server.call_tool("agenda", {"day": 123})
        self.assertEqual(
            str(captured.exception), "Invalid tool arguments or tool execution failed."
        )

    async def test_unknown_tool_maps_to_generic_message(self) -> None:
        with self.assertRaises(ToolError) as captured:
            await self.server.call_tool("does-not-exist", {})
        self.assertEqual(
            str(captured.exception), "Invalid tool arguments or tool execution failed."
        )


if __name__ == "__main__":
    unittest.main()
