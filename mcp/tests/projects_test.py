"""Project tool coverage: reads, operation bodies, and guarded writes."""

from __future__ import annotations

import http.client
import json
import tempfile
import unittest
import warnings
from pathlib import Path
from typing import Any, Callable
from unittest import mock
from uuid import UUID

from mcp.server.fastmcp.exceptions import ToolError
from mcp.shared.memory import create_connected_server_and_client_session

from elrikpiro_mcp.config import Config
from elrikpiro_mcp.errors import AdapterError, AdapterErrorKind
from elrikpiro_mcp.project_operations import (
    create_project_operation,
    edit_project_operation,
    set_project_operation,
    submit_project_operation,
)
from elrikpiro_mcp.rest import RestClient
from elrikpiro_mcp.server import create_server

CONFIG = Config(
    host="tasks.example.com",
    port=None,
    prefix="/api/v1",
    bearer_token="test-token",
)

JSON_PROJECT = {
    "name": "Atlas",
    "status": "open",
    "description": "Q1 plan",
    "timeZone": "Europe/Madrid",
    "observedAt": "2026-10-04T12:00:00+02:00",
    "path": "/srv/vault/projects/atlas.json",
    "_links": {"self": {"href": "/api/v1/projects/Atlas"}},
    "actions": [{"name": "close-project"}],
}

MARKDOWN_PROJECT = {
    "name": "Vault",
    "status": "on-hold",
    "content": "# Notes\n\nLine one.\n",
    "timeZone": "Europe/Madrid",
    "observedAt": "2026-10-04T12:00:00+02:00",
    "path": "/srv/vault/Vault.md",
    "_links": {"self": {"href": "/api/v1/projects/Vault"}},
    "actions": [{"name": "edit-project-content"}],
}

_GENERIC = "Invalid tool arguments or tool execution failed."
_PROJECT_INSPECT = (
    "Inspect current project state with read_project before trying another "
    "write. Do not automatically retry."
)


def projects_document(
    status: str = "open",
    projects: list[dict[str, Any]] | None = None,
    **overrides: Any,
) -> dict[str, Any]:
    items = list(projects or [])
    document: dict[str, Any] = {
        "status": status,
        "total": len(items),
        "timeZone": "Europe/Madrid",
        "observedAt": "2026-10-04T12:00:00+02:00",
        "actions": [{"name": "open-project"}],
        "_links": {"self": {"href": f"/api/v1/projects?status={status}"}},
        "_embedded": {"projects": items},
    }
    document.update(overrides)
    return document


def not_found_problem(**overrides: Any) -> dict[str, Any]:
    document: dict[str, Any] = {
        "type": "urn:elrikpiro:problem:not-found",
        "title": "Resource not found",
        "status": 404,
        "detail": "The requested resource or retained result was not found",
        "instance": "/api/v1",
        "code": "not-found",
        "requestId": "req-1",
        "effectsState": "none",
    }
    document.update(overrides)
    return document


class _FakeResponse:
    def __init__(
        self,
        status: int = 200,
        body: bytes = b"",
        content_type: str | None = "application/hal+json",
    ) -> None:
        self.status = status
        self._body = body
        self._headers = {} if content_type is None else {"Content-Type": content_type}
        self.read_called = False

    def getheader(self, name: str, default: Any = None) -> Any:
        return self._headers.get(name, default)

    def read(self, amt: int | None = None) -> bytes:
        self.read_called = True
        if amt is None:
            data, self._body = self._body, b""
        else:
            data, self._body = self._body[:amt], self._body[amt:]
        return data


class _FakeConnection:
    """Stands in for http.client.HTTPSConnection; never touches a socket."""

    responses: list[Any] = []
    created: list["_FakeConnection"] = []

    def __init__(self, host: str, port: int | None, **kwargs: Any) -> None:
        self.host = host
        self.port = port
        self.kwargs = kwargs
        self.requests: list[tuple[str, str, dict[str, str], bytes | None]] = []
        self.closed = False
        type(self).created.append(self)

    def request(
        self,
        method: str,
        target: str,
        headers: dict[str, str] | None = None,
        **kwargs: Any,
    ) -> None:
        self.requests.append(
            (method, target, dict(headers or {}), kwargs.get("body"))
        )

    def getresponse(self) -> _FakeResponse:
        item = type(self).responses.pop(0)
        if callable(item):
            return item(self.requests[-1])
        return item

    def close(self) -> None:
        self.closed = True


def _json_response(
    document: dict[str, Any],
    status: int = 200,
    content_type: str | None = "application/hal+json",
) -> _FakeResponse:
    return _FakeResponse(
        status=status,
        body=json.dumps(document).encode("utf-8"),
        content_type=content_type,
    )


class ProjectReadsTest(unittest.TestCase):
    """RestClient project reads against the fake transport."""

    def setUp(self) -> None:
        _FakeConnection.responses = []
        _FakeConnection.created = []
        patcher = mock.patch.object(
            http.client, "HTTPSConnection", _FakeConnection
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = RestClient(CONFIG)

    def _serve(
        self, document: Any = None, **kwargs: Any
    ) -> _FakeResponse:
        if isinstance(document, _FakeResponse):
            response = document
        else:
            body = (
                document
                if isinstance(document, bytes)
                else json.dumps(document).encode("utf-8")
            )
            response = _FakeResponse(body=body, **kwargs)
        _FakeConnection.responses.append(response)
        return response

    # --- list_projects ---

    def test_list_projects_defaults_to_open(self) -> None:
        self._serve(projects_document("open", [JSON_PROJECT]))
        result = self.client.list_projects()
        self.assertEqual(len(_FakeConnection.created), 1)
        [(method, target, headers, _)] = _FakeConnection.created[0].requests
        self.assertEqual(
            (method, target), ("GET", "/api/v1/projects?status=open")
        )
        self.assertEqual(headers["Authorization"], "Bearer test-token")
        self.assertEqual(
            result,
            {
                "status": "open",
                "total": 1,
                "projects": [
                    {"name": "Atlas", "status": "open", "description": "Q1 plan"}
                ],
            },
        )

    def test_list_projects_all_status_values(self) -> None:
        for status in ("open", "closed", "on-hold"):
            with self.subTest(status=status):
                self._serve(
                    projects_document(
                        status, [dict(JSON_PROJECT, status=status)]
                    )
                )
                result = self.client.list_projects(status)  # type: ignore[arg-type]
                _, target, _, _ = _FakeConnection.created[-1].requests[0]
                self.assertEqual(
                    target, f"/api/v1/projects?status={status}"
                )
                self.assertEqual(result["status"], status)
                self.assertEqual(
                    result["projects"][0]["status"], status
                )

    def test_list_projects_rejects_invalid_status_before_request(
        self,
    ) -> None:
        for status in ("bogus", "", "OPEN", ["open"], None, 5):
            with self.subTest(status=status):
                with self.assertRaises(AdapterError) as captured:
                    self.client.list_projects(status)  # type: ignore[arg-type]
                self.assertIs(
                    captured.exception.kind, AdapterErrorKind.INVALID_ARGUMENT
                )
        self.assertEqual(_FakeConnection.created, [])

    def test_list_projects_rejects_malformed_documents(self) -> None:
        bad_documents = [
            {},
            {"_embedded": {"projects": []}, "total": 0},
            projects_document("closed", []),
            projects_document("open", [], _embedded={}),
            projects_document("open", [], _embedded={"projects": "nope"}),
            projects_document("open", [], total=1),
            projects_document("open", [{"name": "A", "status": "closed"}]),
            projects_document(
                "open",
                [
                    {"name": "A", "status": "open"},
                    {"name": "A", "status": "open"},
                ],
            ),
            projects_document("open", [{"name": " ", "status": "open"}]),
            projects_document("open", [{"name": "A"}]),
            projects_document("open", [{"name": "A", "status": "gone"}]),
        ]
        for document in bad_documents:
            with self.subTest(document=str(document)[:70]):
                self._serve(document)
                with self.assertRaises(AdapterError) as captured:
                    self.client.list_projects()
                self.assertIs(
                    captured.exception.kind, AdapterErrorKind.INVALID_RESPONSE
                )

    def test_list_projects_drops_unknown_fields(self) -> None:
        self._serve(projects_document("open", [JSON_PROJECT]))
        result = self.client.list_projects()
        for key in ("_links", "actions", "observedAt", "timeZone", "path"):
            self.assertNotIn(key, result)
        entry = result["projects"][0]
        for key in ("_links", "actions", "observedAt", "timeZone", "path"):
            self.assertNotIn(key, entry)

    def test_list_projects_404_uses_plain_status_mapping(self) -> None:
        response = self._serve(b"{}", status=404)
        with self.assertRaises(AdapterError) as captured:
            self.client.list_projects()
        self.assertIs(captured.exception.kind, AdapterErrorKind.NOT_FOUND)
        self.assertFalse(response.read_called)

    # --- read_project ---

    def test_read_project_json_shape_and_projection(self) -> None:
        self._serve(JSON_PROJECT)
        result = self.client.read_project("Atlas")
        [(method, target, _, _)] = _FakeConnection.created[0].requests
        self.assertEqual((method, target), ("GET", "/api/v1/projects/Atlas"))
        self.assertEqual(
            result,
            {"name": "Atlas", "status": "open", "description": "Q1 plan"},
        )

    def test_read_project_markdown_content(self) -> None:
        self._serve(MARKDOWN_PROJECT)
        result = self.client.read_project("Vault")
        self.assertEqual(
            result,
            {
                "name": "Vault",
                "status": "on-hold",
                "content": "# Notes\n\nLine one.\n",
            },
        )

    def test_read_project_quotes_opaque_name(self) -> None:
        name = "New project / & %é"
        self._serve(dict(JSON_PROJECT, name=name))
        self.client.read_project(name)
        _, target, _, _ = _FakeConnection.created[0].requests[0]
        self.assertEqual(
            target,
            "/api/v1/projects/New%20project%20%2F%20%26%20%25%C3%A9",
        )

    def test_read_project_rejects_name_mismatch(self) -> None:
        self._serve(dict(JSON_PROJECT, name="Other"))
        with self.assertRaises(AdapterError) as captured:
            self.client.read_project("Atlas")
        self.assertIs(
            captured.exception.kind, AdapterErrorKind.INVALID_RESPONSE
        )

    def test_read_project_requires_exactly_one_content_key(self) -> None:
        neither = dict(JSON_PROJECT)
        del neither["description"]
        both = dict(JSON_PROJECT, content="# Notes")
        for document in (neither, both):
            with self.subTest(document=str(document)[:50]):
                self._serve(document)
                with self.assertRaises(AdapterError) as captured:
                    self.client.read_project("Atlas")
                self.assertIs(
                    captured.exception.kind, AdapterErrorKind.INVALID_RESPONSE
                )

    def test_read_project_rejects_invalid_names_before_request(self) -> None:
        for name in (
            "",
            "   ",
            ".",
            "..",
            "a\nb",
            "a\x00b",
            "a\ud800b",
            123,
            None,
            ["p"],
        ):
            with self.subTest(name=name):
                with self.assertRaises(AdapterError) as captured:
                    self.client.read_project(name)  # type: ignore[arg-type]
                self.assertIs(
                    captured.exception.kind, AdapterErrorKind.INVALID_ARGUMENT
                )
        self.assertEqual(_FakeConnection.created, [])

    # --- strict not-found handling ---

    def test_valid_problem_404_maps_to_not_found(self) -> None:
        self._serve(
            _json_response(
                not_found_problem(),
                status=404,
                content_type="application/problem+json",
            )
        )
        with self.assertRaises(AdapterError) as captured:
            self.client.read_project("missing")
        self.assertIs(captured.exception.kind, AdapterErrorKind.NOT_FOUND)

    def test_proxy_404_is_not_a_definite_not_found(self) -> None:
        self._serve(
            _FakeResponse(
                status=404, body=b"<html>proxy</html>", content_type="text/html"
            )
        )
        with self.assertRaises(AdapterError) as captured:
            self.client.read_project("missing")
        self.assertIs(
            captured.exception.kind, AdapterErrorKind.INVALID_RESPONSE
        )

    def test_404_with_wrong_media_is_invalid(self) -> None:
        self._serve(_json_response(not_found_problem(), status=404))
        with self.assertRaises(AdapterError) as captured:
            self.client.read_project("missing")
        self.assertIs(
            captured.exception.kind, AdapterErrorKind.INVALID_RESPONSE
        )

    def test_404_problem_shape_must_match(self) -> None:
        missing_request_id = not_found_problem()
        del missing_request_id["requestId"]
        bad_documents = [missing_request_id] + [
            not_found_problem(**overrides)
            for overrides in (
                {"status": "404"},
                {"status": 403},
                {"code": "gone"},
                {"type": "urn:elrikpiro:problem:gone"},
                {"effectsState": "unknown"},
                {"effectsState": "partial"},
                {"title": ""},
                {"detail": 5},
                {"instance": ""},
                {"requestId": None},
                {"detail": "The requested resource was not found"},
            )
        ]
        for document in bad_documents:
            with self.subTest(document=str(document)[:70]):
                self._serve(
                    _json_response(
                        document,
                        status=404,
                        content_type="application/problem+json",
                    )
                )
                with self.assertRaises(AdapterError) as captured:
                    self.client.read_project("missing")
                self.assertIs(
                    captured.exception.kind, AdapterErrorKind.INVALID_RESPONSE
                )

    def test_route_level_404_blocks_creation_without_post(self) -> None:
        """An otherwise-valid route-level 404 is not a definite absence."""
        self._serve(
            _json_response(
                not_found_problem(
                    detail="The requested resource was not found"
                ),
                status=404,
                content_type="application/problem+json",
            )
        )
        with self.assertRaises(AdapterError) as captured:
            submit_project_operation(
                self.client, create_project_operation("Atlas")
            )
        self.assertIs(
            captured.exception.kind, AdapterErrorKind.INVALID_RESPONSE
        )
        requests = [
            request
            for connection in _FakeConnection.created
            for request in connection.requests
        ]
        self.assertEqual(len(requests), 1)
        self.assertEqual(
            requests[0][:2], ("GET", "/api/v1/projects/Atlas")
        )


class _StubProjectClient:
    """Records project reads and submissions with canned outcomes."""

    def __init__(
        self,
        *,
        read: Callable[[str], dict[str, Any]] | None = None,
        submit: Callable[[bytes], tuple[int, str, dict[str, Any]]] | None = None,
    ) -> None:
        self._read = read
        self._submit = submit
        self.read_calls: list[str] = []
        self.submit_calls: list[bytes] = []

    def read_project(self, name: str) -> dict[str, Any]:
        self.read_calls.append(name)
        if self._read is not None:
            return self._read(name)
        return {"name": name, "status": "open", "description": "x"}

    def submit_operation(
        self, body: bytes
    ) -> tuple[int, str, dict[str, Any]]:
        self.submit_calls.append(body)
        if self._submit is not None:
            return self._submit(body)
        return _accept(body)


def _receipt(body: bytes) -> tuple[int, str, dict[str, Any]]:
    """Build a valid 201 receipt echoing the project operation."""
    operation = json.loads(body)
    name = operation["target"]["id"]
    value = {
        "name": name,
        "status": {
            "open-project": "open",
            "close-project": "closed",
            "hold-project": "on-hold",
        }.get(operation["type"], "open"),
    }
    return (
        201,
        "application/hal+json",
        {
            "id": operation["id"],
            "type": operation["type"],
            "target": operation["target"],
            "status": "succeeded",
            "failure": None,
            "result": {
                "type": operation["type"],
                "target": operation["target"],
                "affectedIds": [name],
                "effectsState": "complete",
                "value": value,
            },
        },
    )


def _accept(
    body: bytes, mutate: Callable[[dict[str, Any]], None] | None = None
) -> tuple[int, str, dict[str, Any]]:
    document = _receipt(body)[2]
    if mutate is not None:
        mutate(document)
    return 201, "application/hal+json", document


def _problem_reply(
    body: bytes,
    status: int,
    code: str,
    *,
    effects: str = "none",
    operation_id: str | None = "self",
    mutate: Callable[[dict[str, Any]], None] | None = None,
) -> tuple[int, str, dict[str, Any]]:
    operation = json.loads(body)
    document: dict[str, Any] = {
        "type": f"urn:elrikpiro:problem:{code}",
        "title": "Request failed",
        "status": status,
        "detail": "S3NT1NEL detail must not leak",
        "instance": "/api/v1/operations",
        "code": code,
        "requestId": "req-1",
        "effectsState": effects,
    }
    if operation_id == "self":
        document["operationId"] = operation["id"]
    elif operation_id is not None:
        document["operationId"] = operation_id
    if mutate is not None:
        mutate(document)
    return status, "application/problem+json", document


def _post_receipt(
    request: tuple[str, str, dict[str, str], bytes | None],
) -> _FakeResponse:
    body = request[3]
    assert body is not None
    return _json_response(_receipt(body)[2], status=201)


def _invalid_call(fn: Callable[[], Any]) -> None:
    with unittest.TestCase().assertRaises(AdapterError) as captured:
        fn()
    unittest.TestCase().assertIs(
        captured.exception.kind, AdapterErrorKind.INVALID_ARGUMENT
    )


class ProjectOperationBuildersTest(unittest.TestCase):
    def _body(self, operation: Any) -> dict[str, Any]:
        body = json.loads(operation.body)
        UUID(body["id"])
        return body

    def test_create_minimal_and_description(self) -> None:
        minimal = create_project_operation("Atlas")
        body = self._body(minimal)
        self.assertEqual(body["type"], "open-project")
        self.assertEqual(
            body["target"], {"kind": "project", "id": "Atlas"}
        )
        self.assertEqual(body["parameters"], {})
        self.assertEqual(minimal.preflight, "absent")
        self.assertEqual(minimal.target, {"kind": "project", "id": "Atlas"})

        described = create_project_operation("Atlas", "  First draft. ")
        self.assertEqual(
            json.loads(described.body)["parameters"],
            {"description": "  First draft. "},
        )

    def test_create_rejects_bad_names_and_description(self) -> None:
        for name in ("", "  ", ".", "..", "a\nd", "x\ud800", 5, None):
            with self.subTest(name=name):
                _invalid_call(
                    lambda: create_project_operation(name)  # type: ignore[arg-type]
                )
        _invalid_call(
            lambda: create_project_operation("A", 5)  # type: ignore[arg-type]
        )
        _invalid_call(
            lambda: create_project_operation("A", "x" * (1024 * 1024))
        )

    def test_set_project_status_mapping(self) -> None:
        cases = {
            "open": ("open-project", "present"),
            "closed": ("close-project", None),
            "on-hold": ("hold-project", None),
        }
        for status, (kind, preflight) in cases.items():
            with self.subTest(status=status):
                operation = set_project_operation("Atlas", status)  # type: ignore[arg-type]
                body = self._body(operation)
                self.assertEqual(body["type"], kind)
                self.assertEqual(body["parameters"], {})
                self.assertEqual(operation.preflight, preflight)
        for status in ("bogus", "", "Open", 5, None, ["open"]):
            with self.subTest(status=status):
                _invalid_call(
                    lambda: set_project_operation("Atlas", status)  # type: ignore[arg-type]
                )

    def test_edit_valid_shapes(self) -> None:
        description = edit_project_operation("Atlas", {"description": "new"})
        self.assertEqual(
            json.loads(description.body)["parameters"],
            {"description": "new"},
        )
        self.assertIsNone(description.preflight)
        for action in ("insert", "replace"):
            with self.subTest(action=action):
                operation = edit_project_operation(
                    "Atlas", {"action": action, "line": 2, "content": "x"}
                )
                self.assertEqual(
                    json.loads(operation.body)["parameters"],
                    {"action": action, "line": 2, "content": "x"},
                )
        deleted = edit_project_operation(
            "Atlas", {"action": "delete", "line": 1}
        )
        self.assertEqual(
            json.loads(deleted.body)["parameters"],
            {"action": "delete", "line": 1},
        )

    def test_edit_rejects_invalid_shapes(self) -> None:
        bad = (
            ("Atlas", None),
            ("Atlas", "description"),
            ("Atlas", {}),
            ("Atlas", {"description": "x", "action": "delete", "line": 1}),
            ("Atlas", {"extra": 1}),
            ("Atlas", {"description": 5}),
            ("Atlas", {"description": "x", "extra": 1}),
            ("Atlas", {"action": "delete"}),
            ("Atlas", {"action": "delete", "line": 1, "content": "x"}),
            ("Atlas", {"action": "insert", "line": 1}),
            ("Atlas", {"action": "bogus", "line": 1}),
            ("Atlas", {"action": "replace", "line": 1, "content": None}),
            ("Atlas", {"action": "replace", "line": 0, "content": "x"}),
            ("Atlas", {"action": "replace", "line": -2, "content": "x"}),
            ("Atlas", {"action": "replace", "line": 1.5, "content": "x"}),
            ("Atlas", {"action": "replace", "line": "2", "content": "x"}),
            ("Atlas", {"action": "replace", "line": True, "content": "x"}),
            ("..", {"description": "x"}),
            ("", {"action": "delete", "line": 1}),
        )
        for name, parameters in bad:
            with self.subTest(name=name, parameters=str(parameters)[:50]):
                _invalid_call(
                    lambda: edit_project_operation(name, parameters)  # type: ignore[arg-type]
                )


class SubmitProjectOperationTest(unittest.TestCase):
    def test_create_succeeds_after_definite_not_found(self) -> None:
        def missing(name: str) -> dict[str, Any]:
            raise AdapterError(AdapterErrorKind.NOT_FOUND)

        client = _StubProjectClient(read=missing)
        operation = create_project_operation("Atlas")
        result = submit_project_operation(client, operation)
        self.assertEqual(
            result,
            {
                "operationId": operation.id,
                "outcome": "succeeded",
                "projectName": "Atlas",
                "status": "open",
            },
        )
        self.assertEqual(client.read_calls, ["Atlas"])
        self.assertEqual(len(client.submit_calls), 1)

    def test_create_refuses_existing_project(self) -> None:
        client = _StubProjectClient()
        with self.assertRaises(AdapterError) as captured:
            submit_project_operation(client, create_project_operation("Atlas"))
        self.assertIs(
            captured.exception.kind, AdapterErrorKind.ALREADY_EXISTS
        )
        self.assertEqual(
            str(captured.exception),
            "A project with that name already exists.",
        )
        self.assertEqual(client.submit_calls, [])

    def test_create_propagates_preflight_failures(self) -> None:
        for kind in (
            AdapterErrorKind.INVALID_RESPONSE,
            AdapterErrorKind.UNAVAILABLE,
            AdapterErrorKind.TIMEOUT,
        ):
            with self.subTest(kind=kind):
                def fail(name: str) -> dict[str, Any]:
                    raise AdapterError(kind)

                client = _StubProjectClient(read=fail)
                with self.assertRaises(AdapterError) as captured:
                    submit_project_operation(
                        client, create_project_operation("Atlas")
                    )
                self.assertIs(captured.exception.kind, kind)
                self.assertEqual(client.submit_calls, [])

    def test_reopen_requires_existing_project(self) -> None:
        client = _StubProjectClient()
        result = submit_project_operation(
            client, set_project_operation("Atlas", "open")
        )
        self.assertEqual(result["outcome"], "succeeded")
        self.assertEqual(result["status"], "open")
        self.assertEqual(client.read_calls, ["Atlas"])

        def missing(name: str) -> dict[str, Any]:
            raise AdapterError(AdapterErrorKind.NOT_FOUND)

        client = _StubProjectClient(read=missing)
        with self.assertRaises(AdapterError) as captured:
            submit_project_operation(
                client, set_project_operation("Ghost", "open")
            )
        self.assertIs(captured.exception.kind, AdapterErrorKind.NOT_FOUND)
        self.assertEqual(client.submit_calls, [])

    def test_close_hold_and_edit_skip_preflight(self) -> None:
        operations = [
            set_project_operation("Atlas", "closed"),
            set_project_operation("Atlas", "on-hold"),
            edit_project_operation("Atlas", {"description": "x"}),
            edit_project_operation("Atlas", {"action": "delete", "line": 2}),
        ]
        for operation in operations:
            with self.subTest(type=operation.type):
                client = _StubProjectClient()
                result = submit_project_operation(client, operation)
                self.assertEqual(result["outcome"], "succeeded")
                self.assertEqual(client.read_calls, [])
                self.assertEqual(len(client.submit_calls), 1)

    def _uncertain(
        self, operation: Any, submit: Any
    ) -> dict[str, Any]:
        client = _StubProjectClient(submit=submit)
        result = submit_project_operation(client, operation)
        self.assertEqual(
            set(result),
            {"operationId", "outcome", "effectsState", "message"},
        )
        self.assertEqual(result["outcome"], "uncertain")
        self.assertEqual(result["effectsState"], "unknown")
        self.assertEqual(result["operationId"], operation.id)
        self.assertEqual(result["message"], _PROJECT_INSPECT)
        self.assertEqual(len(client.submit_calls), 1)
        return result

    def test_receipt_mismatches_are_uncertain(self) -> None:
        operation = set_project_operation("Atlas", "closed")
        cases = {
            "outer id": lambda d: d.update(id="other"),
            "outer type": lambda d: d.update(type="hold-project"),
            "outer target": lambda d: d.update(
                target={"kind": "project", "id": "Other"}
            ),
            "status": lambda d: d.update(status="failed"),
            "failure non-null": lambda d: d.update(failure={"code": "x"}),
            "failure missing": lambda d: d.pop("failure"),
            "result not dict": lambda d: d.update(result="x"),
            "result type": lambda d: d["result"].update(type="hold-project"),
            "result target": lambda d: d["result"].update(
                target={"kind": "project", "id": "Other"}
            ),
            "effectsState": lambda d: d["result"].update(
                effectsState="partial"
            ),
            "value broken": lambda d: d["result"].update(
                value={"name": "Atlas"}
            ),
            "affected not list": lambda d: d["result"].update(
                affectedIds="Atlas"
            ),
            "affected wrong": lambda d: d["result"].update(
                affectedIds=["Other"]
            ),
            "affected extra": lambda d: d["result"].update(
                affectedIds=["Atlas", "Other"]
            ),
            "name mismatch": lambda d: d["result"]["value"].update(
                name="Other"
            ),
            "wrong status": lambda d: d["result"]["value"].update(
                status="open"
            ),
        }
        for name, mutate in cases.items():
            with self.subTest(case=name):
                self._uncertain(
                    operation, lambda body: _accept(body, mutate)
                )

    def test_problems_map_to_safe_outcomes(self) -> None:
        operation = set_project_operation("Atlas", "closed")
        cases = (
            (400, "invalid-field", "none", "rejected", "invalid-request"),
            (404, "not-found", "none", "rejected", "not-found"),
            (409, "conflict", "none", "rejected", "conflict"),
            (503, "service-unavailable", "none", "rejected", "service-unavailable"),
            (400, "invalid-field", "partial", "partial", "invalid-request"),
            (500, "operation-failed", "unknown", "uncertain", "operation-failed"),
        )
        for status, code, effects, outcome, category in cases:
            with self.subTest(status=status, code=code, effects=effects):
                client = _StubProjectClient(
                    submit=lambda body: _problem_reply(
                        body, status, code, effects=effects
                    )
                )
                result = submit_project_operation(client, operation)
                self.assertEqual(result["outcome"], outcome)
                self.assertEqual(result["effectsState"], effects)
                self.assertEqual(result["category"], category)
                self.assertNotIn("S3NT1NEL", str(result))
                if effects != "none":
                    self.assertIn("read_project", result["message"])

    def test_malformed_problem_is_uncertain(self) -> None:
        operation = set_project_operation("Atlas", "closed")
        bad_docs = (
            lambda d: d.update(status="400"),
            lambda d: d.update(type="urn:other:problem:invalid-field"),
            lambda d: d.update(code="BAD CODE!"),
            lambda d: d.update(detail=5),
            lambda d: d.pop("requestId"),
            lambda d: d.update(effectsState="bogus"),
            lambda d: d.update(operationId="other-id"),
        )
        for mutate in bad_docs:
            with self.subTest(mutate=mutate):
                self._uncertain(
                    operation,
                    lambda body: _problem_reply(
                        body, 400, "invalid-field", mutate=mutate
                    ),
                )

    def test_lost_reply_is_uncertain_with_single_post(self) -> None:
        def boom(body: bytes):
            raise AdapterError(AdapterErrorKind.TRANSPORT_ERROR)

        client = _StubProjectClient(submit=boom)
        operation = set_project_operation("Atlas", "closed")
        result = submit_project_operation(client, operation)
        self.assertEqual(result["outcome"], "uncertain")
        self.assertEqual(result["message"], _PROJECT_INSPECT)
        self.assertEqual(len(client.submit_calls), 1)

    def test_malformed_post_response_is_uncertain(self) -> None:
        def bad(body: bytes):
            raise AdapterError(AdapterErrorKind.INVALID_RESPONSE)

        self._uncertain(set_project_operation("Atlas", "closed"), bad)


class ProjectServerWiringTest(unittest.IsolatedAsyncioTestCase):
    """Server-level argument rejection and one full GET -> POST roundtrip."""

    def setUp(self) -> None:
        warnings.filterwarnings(
            "ignore", message=".*has an incomplete definition.*"
        )
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.config_path = Path(self._tmp.name) / "env.yml"
        self.server = create_server(self.config_path)

    async def test_project_read_tools_have_read_only_annotations(
        self,
    ) -> None:
        tools = await self.server.list_tools()
        by_name = {tool.name: tool for tool in tools}
        for name in ("list_projects", "read_project"):
            with self.subTest(name=name):
                annotations = by_name[name].annotations
                self.assertIsNotNone(annotations)
                assert annotations is not None
                self.assertTrue(annotations.readOnlyHint)
                self.assertFalse(annotations.destructiveHint)
                self.assertTrue(annotations.idempotentHint)

    async def test_project_read_arguments_rejected_without_request(
        self,
    ) -> None:
        spy = mock.Mock(side_effect=AssertionError("RestClient called"))
        bad_calls = (
            ("list_projects", {"status": "open", "page": 1}),
            ("list_projects", {"bogus": 1}),
            ("read_project", {}),
            ("read_project", {"name": "p", "extra": 1}),
        )
        with mock.patch("elrikpiro_mcp.server.RestClient", spy):
            for name, arguments in bad_calls:
                with self.subTest(name=name, arguments=arguments):
                    with self.assertRaises(ToolError) as captured:
                        await self.server.call_tool(name, arguments)
                    self.assertEqual(str(captured.exception), _GENERIC)
        spy.assert_not_called()

    async def test_project_write_arguments_rejected_before_transport(
        self,
    ) -> None:
        spy = mock.Mock(side_effect=AssertionError("RestClient called"))
        bad_calls = (
            ("new_project", {"name": "p", "status": "open"}),
            ("set_project", {"name": "p", "status": "bogus"}),
            ("edit_project", {"name": "p", "parameters": {}}),
            (
                "edit_project",
                {"name": "p", "parameters": {"action": "delete", "line": True}},
            ),
            (
                "edit_project",
                {
                    "name": "p",
                    "parameters": {"description": "x", "extra": 1},
                },
            ),
        )
        with (
            mock.patch("elrikpiro_mcp.server.RestClient", spy),
            mock.patch(
                "elrikpiro_mcp.server.load_config", return_value=CONFIG
            ),
        ):
            for name, arguments in bad_calls:
                with self.subTest(name=name, arguments=arguments):
                    with self.assertRaises(ToolError):
                        await self.server.call_tool(name, arguments)
        spy.assert_not_called()

    async def test_new_project_roundtrip_get_404_then_post(self) -> None:
        _FakeConnection.responses = [
            _json_response(
                not_found_problem(),
                status=404,
                content_type="application/problem+json",
            ),
            _post_receipt,
        ]
        _FakeConnection.created = []
        with (
            mock.patch(
                "elrikpiro_mcp.server.load_config", return_value=CONFIG
            ),
            mock.patch.object(
                http.client, "HTTPSConnection", _FakeConnection
            ),
        ):
            async with create_connected_server_and_client_session(
                self.server
            ) as client:
                result = await client.call_tool(
                    "new_project", {"name": "Atlas"}
                )
        self.assertFalse(result.isError)
        content = result.structuredContent
        self.assertEqual(content["outcome"], "succeeded")
        self.assertEqual(content["projectName"], "Atlas")
        self.assertEqual(content["status"], "open")
        requests = [
            request
            for connection in _FakeConnection.created
            for request in connection.requests
        ]
        self.assertEqual(len(requests), 2)
        self.assertEqual(
            requests[0][:2], ("GET", "/api/v1/projects/Atlas")
        )
        self.assertEqual(
            requests[1][:2], ("POST", "/api/v1/operations")
        )
        operation = json.loads(requests[1][3])
        UUID(operation["id"])
        self.assertEqual(operation["type"], "open-project")
        self.assertEqual(
            operation["target"], {"kind": "project", "id": "Atlas"}
        )
        self.assertEqual(operation["parameters"], {})


if __name__ == "__main__":
    unittest.main()
