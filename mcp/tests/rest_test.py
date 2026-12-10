"""Coverage for the task read client using a fake HTTPS transport."""

from __future__ import annotations

import http.client
import json
import socket
import ssl
import unittest
from typing import Any
from unittest import mock

from elrikpiro_mcp.config import Config
from elrikpiro_mcp.errors import AdapterError, AdapterErrorKind
from elrikpiro_mcp.rest import RestClient

CONFIG = Config(
    host="tasks.example.com",
    port=None,
    prefix="/api/v1",
    bearer_token="test-token",
)

TASK = {
    "id": "task-1",
    "timeZone": "Europe/Madrid",
    "description": "Write tests",
    "context": "work",
    "originalContext": "work",
    "start": "2026-10-04T09:00:00+02:00",
    "due": "2026-10-04T17:00:00+02:00",
    "severity": 2.5,
    "totalCost": {"value": "8.0", "unit": "pomodoro"},
    "investedEffort": {"value": "2.0", "unit": "pomodoro"},
    "status": "open",
    "calm": False,
    "project": "demo",
    "waited": None,
    "raised": "release",
    "observedAt": "2026-10-04T12:00:00+02:00",
    "heuristics": [],
    "metadata": None,
    "heuristicValue": 1.5,
    "_links": {"self": {"href": "/api/v1/tasks/task-1"}},
    "actions": [{"name": "done", "href": "/api/v1/operations"}],
}


def hal_document(**overrides: Any) -> dict[str, Any]:
    document = {
        "day": "2026-10-04",
        "timeZone": "Europe/Madrid",
        "heuristic": "Remaining Effort(1)",
        "observedAt": "2026-10-04T12:00:00+02:00",
        "_links": {"self": {"href": "/api/v1/agenda"}},
        "_embedded": {
            "activeUrgentTasks": [TASK],
            "plannedUrgentTasks": [],
            "plannedTasksByDate": {"2026-10-05": [dict(TASK, id="task-2")]},
            "otherTasks": [],
        },
    }
    document.update(overrides)
    return document


def search_document(**overrides: Any) -> dict[str, Any]:
    document = {
        "total": 1,
        "page": 1,
        "pageSize": 5,
        "totalPages": 1,
        "algorithm": {"name": "GTD Algorithm"},
        "heuristic": "Remaining Effort(1)",
        "filters": [],
        "search": ["alpha"],
        "observedAt": "2026-10-04T12:00:00+02:00",
        "actions": [{"name": "create-task"}],
        "_links": {"self": {"href": "/api/v1/tasks"}},
        "_embedded": {"tasks": [TASK]},
    }
    document.update(overrides)
    return document


class _FakeResponse:
    def __init__(
        self,
        status: int = 200,
        body: bytes = b"",
        content_type: str | None = "application/hal+json",
        read_error: Exception | None = None,
    ) -> None:
        self.status = status
        self._body = body
        self._headers = {} if content_type is None else {"Content-Type": content_type}
        self._read_error = read_error
        self.read_called = False

    def getheader(self, name: str, default: Any = None) -> Any:
        return self._headers.get(name, default)

    def read(self, amt: int | None = None) -> bytes:
        self.read_called = True
        if self._read_error is not None:
            raise self._read_error
        if amt is None:
            data, self._body = self._body, b""
        else:
            data, self._body = self._body[:amt], self._body[amt:]
        return data


class _FakeConnection:
    "" "Stands in for http.client.HTTPSConnection; never touches a socket."""

    response: _FakeResponse | None = None
    request_error: Exception | None = None
    response_error: Exception | None = None
    created: list["_FakeConnection"] = []

    def __init__(self, host: str, port: int | None, **kwargs: Any) -> None:
        self.host = host
        self.port = port
        self.kwargs = kwargs
        self.requests: list[tuple[str, str, dict[str, str]]] = []
        self.closed = False
        type(self).created.append(self)

    def request(self, method: str, target: str, headers: dict[str, str] | None = None, **kwargs: Any) -> None:
        if type(self).request_error is not None:
            raise type(self).request_error
        self.requests.append((method, target, dict(headers or {})))

    def getresponse(self) -> _FakeResponse:
        if type(self).response_error is not None:
            raise type(self).response_error
        assert type(self).response is not None
        return type(self).response

    def close(self) -> None:
        self.closed = True


class RestClientTest(unittest.TestCase):
    def setUp(self) -> None:
        _FakeConnection.created = []
        _FakeConnection.response = None
        _FakeConnection.request_error = None
        _FakeConnection.response_error = None
        patcher = mock.patch.object(http.client, "HTTPSConnection", _FakeConnection)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = RestClient(CONFIG)

    def _serve(self, document: Any = None, **kwargs: Any) -> _FakeResponse:
        if isinstance(document, _FakeResponse):
            response = document
        else:
            if isinstance(document, bytes):
                body = document
            elif document is None:
                body = json.dumps(hal_document()).encode("utf-8")
            else:
                body = json.dumps(document).encode("utf-8")
            response = _FakeResponse(body=body, **kwargs)
        _FakeConnection.response = response
        return response

    def _kind(self, **kwargs: Any) -> AdapterErrorKind:
        try:
            if "day" in kwargs:
                self.client.agenda(kwargs["day"])
            else:
                self.client.agenda()
        except AdapterError as error:
            return error.kind
        raise AssertionError("expected AdapterError")

    def test_agenda_projects_hal_document(self) -> None:
        self._serve()
        result = self.client.agenda()
        self.assertEqual(result["day"], "2026-10-04")
        self.assertEqual(result["timeZone"], "Europe/Madrid")
        self.assertEqual(len(result["activeUrgentTasks"]), 1)
        self.assertEqual(result["plannedUrgentTasks"], [])
        self.assertEqual(list(result["plannedTasksByDate"]), ["2026-10-05"])
        self.assertEqual(result["otherTasks"], [])
        task = result["activeUrgentTasks"][0]
        self.assertEqual(task["id"], "task-1")
        self.assertEqual(task["description"], "Write tests")
        self.assertEqual(task["status"], "open")
        self.assertEqual(task["totalCost"], {"value": "8.0", "unit": "pomodoro"})
        self.assertNotIn("_links", task)
        self.assertNotIn("actions", task)
        self.assertNotIn("heuristics", task)
        self.assertNotIn("metadata", task)
        self.assertNotIn("observedAt", task)
        self.assertNotIn("timeZone", task)

    def test_request_shape_and_headers(self) -> None:
        self._serve()
        self.client.agenda("2026-10-04")
        self.assertEqual(len(_FakeConnection.created), 1)
        connection = _FakeConnection.created[0]
        self.assertEqual(connection.host, "tasks.example.com")
        self.assertIsNone(connection.port)
        self.assertEqual(connection.kwargs.get("timeout"), 5)
        self.assertIsInstance(connection.kwargs.get("context"), ssl.SSLContext)
        method, target, headers = connection.requests[0]
        self.assertEqual(method, "GET")
        self.assertEqual(target, "/api/v1/agenda?day=2026-10-04")
        self.assertEqual(headers["Authorization"], "Bearer test-token")
        self.assertEqual(headers["Accept"], "application/hal+json")
        self.assertTrue(connection.closed)

    def test_day_omitted_sends_no_query(self) -> None:
        self._serve()
        self.client.agenda()
        _, target, _ = _FakeConnection.created[0].requests[0]
        self.assertEqual(target, "/api/v1/agenda")

    def test_prefixed_base_url(self) -> None:
        client = RestClient(Config("h.example", 8443, "/mount/manager/api/v1", "tok"))
        self._serve()
        client.agenda()
        connection = _FakeConnection.created[0]
        self.assertEqual(connection.port, 8443)
        _, target, _ = connection.requests[0]
        self.assertEqual(target, "/mount/manager/api/v1/agenda")

    def test_invalid_day_rejected_before_network(self) -> None:
        for day in ("2026-13-40", "2026-1-1", "2026-W40-1", "tomorrow", "", 123):
            with self.subTest(day=day):
                with self.assertRaises(AdapterError) as captured:
                    self.client.agenda(day)  # type: ignore[arg-type]
                self.assertIs(captured.exception.kind, AdapterErrorKind.INVALID_ARGUMENT)
        self.assertEqual(_FakeConnection.created, [])

    def test_empty_groups_are_valid(self) -> None:
        document = hal_document()
        document["_embedded"] = {
            "activeUrgentTasks": [],
            "plannedUrgentTasks": [],
            "plannedTasksByDate": {},
            "otherTasks": [],
        }
        self._serve(document)
        result = self.client.agenda()
        self.assertEqual(result["activeUrgentTasks"], [])
        self.assertEqual(result["plannedTasksByDate"], {})

    def test_status_mapping_and_no_body_read(self) -> None:
        cases = {
            401: AdapterErrorKind.AUTHENTICATION_FAILED,
            403: AdapterErrorKind.ACCESS_DENIED,
            404: AdapterErrorKind.NOT_FOUND,
            500: AdapterErrorKind.UNAVAILABLE,
            502: AdapterErrorKind.UNAVAILABLE,
            503: AdapterErrorKind.UNAVAILABLE,
            301: AdapterErrorKind.INVALID_RESPONSE,
            302: AdapterErrorKind.INVALID_RESPONSE,
            400: AdapterErrorKind.INVALID_RESPONSE,
            405: AdapterErrorKind.INVALID_RESPONSE,
        }
        for status, kind in cases.items():
            with self.subTest(status=status):
                response = self._serve(b"{}", status=status)
                self.assertIs(self._kind(), kind)
                self.assertFalse(response.read_called)
                self.assertEqual(len(_FakeConnection.created), 1)
                _FakeConnection.created.clear()

    def test_redirect_is_not_followed(self) -> None:
        self._serve(b"{}", status=302)
        self.assertIs(self._kind(), AdapterErrorKind.INVALID_RESPONSE)
        self.assertEqual(len(_FakeConnection.created), 1)
        self.assertEqual(len(_FakeConnection.created[0].requests), 1)

    def test_content_type_validation(self) -> None:
        for content_type in (None, "application/json", "text/html", "application/problem+json"):
            with self.subTest(content_type=content_type):
                self._serve(content_type=content_type)
                self.assertIs(self._kind(), AdapterErrorKind.INVALID_RESPONSE)
                _FakeConnection.created.clear()
        self._serve(content_type="Application/HAL+JSON; charset=utf-8")
        self.assertEqual(self.client.agenda()["day"], "2026-10-04")

    def test_oversized_body_rejected(self) -> None:
        self._serve(b" " * (1024 * 1024 + 1))
        self.assertIs(self._kind(), AdapterErrorKind.INVALID_RESPONSE)

    def test_malformed_bodies_rejected(self) -> None:
        bodies = [
            b"\xff\xfe invalid utf8",
            b"{not json",
            b'{"a": 1, "a": 2}',
            b'{"x": NaN}',
            b'{"x": Infinity}',
            b"[1, 2, 3]",
            b'"just a string"',
            b"null",
            b"[" * 100000 + b"]" * 100000,
        ]
        for body in bodies:
            with self.subTest(body=body[:30]):
                self._serve(body)
                self.assertIs(self._kind(), AdapterErrorKind.INVALID_RESPONSE)
                _FakeConnection.created.clear()

    def test_projection_rejects_invalid_documents(self) -> None:
        bad_documents = [
            {},
            {"day": "2026-10-04", "timeZone": "UTC"},
            hal_document(_embedded={}),
            hal_document(_embedded={
                "activeUrgentTasks": [],
                "plannedUrgentTasks": [],
                "plannedTasksByDate": {},
            }),
            hal_document(day="10/04/2026"),
            hal_document(day="2026-W40-5"),
            hal_document(timeZone=""),
            hal_document(_embedded={
                "activeUrgentTasks": [dict(TASK, id="")],
                "plannedUrgentTasks": [],
                "plannedTasksByDate": {},
                "otherTasks": [],
            }),
            hal_document(_embedded={
                "activeUrgentTasks": [dict(TASK, status="done-ish")],
                "plannedUrgentTasks": [],
                "plannedTasksByDate": {},
                "otherTasks": [],
            }),
            hal_document(_embedded={
                "activeUrgentTasks": [dict(TASK, start="2026-10-04T09:00:00")],
                "plannedUrgentTasks": [],
                "plannedTasksByDate": {},
                "otherTasks": [],
            }),
            hal_document(_embedded={
                "activeUrgentTasks": [],
                "plannedUrgentTasks": [],
                "plannedTasksByDate": {"notaday": []},
                "otherTasks": [],
            }),
            hal_document(_embedded={
                "activeUrgentTasks": "nope",
                "plannedUrgentTasks": [],
                "plannedTasksByDate": {},
                "otherTasks": [],
            }),
        ]
        for document in bad_documents:
            with self.subTest(document=str(document)[:60]):
                self._serve(document)
                self.assertIs(self._kind(), AdapterErrorKind.INVALID_RESPONSE)
                _FakeConnection.created.clear()

    def test_unknown_task_fields_are_not_relayed(self) -> None:
        document = hal_document()
        document["_embedded"]["activeUrgentTasks"][0]["unexpectedField"] = "surprise"
        document["unexpectedTop"] = {"nested": True}
        self._serve(document)
        result = self.client.agenda()
        self.assertNotIn("unexpectedField", result["activeUrgentTasks"][0])
        self.assertNotIn("unexpectedTop", result)
        self.assertNotIn("heuristic", result)
        self.assertNotIn("observedAt", result)
        self.assertNotIn("_links", result)

    def test_optional_task_fields(self) -> None:
        task = dict(TASK)
        for field in ("originalContext", "severity", "totalCost", "investedEffort",
                      "calm", "project", "waited", "raised", "heuristicValue"):
            task.pop(field, None)
        document = hal_document()
        document["_embedded"]["activeUrgentTasks"] = [task]
        document["_embedded"]["plannedTasksByDate"] = {}
        self._serve(document)
        result = self.client.agenda()
        summary = result["activeUrgentTasks"][0]
        for field in ("originalContext", "severity", "totalCost", "investedEffort",
                      "calm", "project", "waited", "raised", "heuristicValue"):
            self.assertIn(field, summary)
            self.assertIsNone(summary[field])

    # --- list_tasks ---

    def test_list_request_shape_and_projection(self) -> None:
        self._serve(search_document(page=2, pageSize=10, totalPages=4))
        result = self.client.list_tasks(page=2, page_size=10)
        self.assertEqual(len(_FakeConnection.created), 1)
        [(method, target, _)] = _FakeConnection.created[0].requests
        self.assertEqual((method, target), ("GET", "/api/v1/tasks?page=2&pageSize=10"))
        self.assertEqual(
            set(result), {"total", "page", "pageSize", "totalPages", "tasks"}
        )
        self.assertEqual((result["page"], result["pageSize"], result["totalPages"]), (2, 10, 4))
        self.assertEqual([task["id"] for task in result["tasks"]], ["task-1"])
        self.assertNotIn("_links", result["tasks"][0])

    def test_list_rejects_nonpositive_pagination_before_network(self) -> None:
        for page, page_size in ((0, 5), (1, -1)):
            with self.subTest(page=page, page_size=page_size):
                with self.assertRaises(AdapterError) as captured:
                    self.client.list_tasks(page, page_size)
                self.assertIs(captured.exception.kind, AdapterErrorKind.INVALID_ARGUMENT)
        self.assertEqual(_FakeConnection.created, [])

    # --- search_tasks ---

    def test_search_request_shape_and_projection(self) -> None:
        self._serve(search_document())
        result = self.client.search_tasks(["alpha&beta", "two words", "café"])
        self.assertEqual(len(_FakeConnection.created), 1)
        _, target, headers = _FakeConnection.created[0].requests[0]
        self.assertEqual(
            target,
            "/api/v1/tasks?search=alpha%26beta&search=two+words"
            "&search=caf%C3%A9&page=1&pageSize=5",
        )
        self.assertEqual(headers["Authorization"], "Bearer test-token")
        self.assertEqual(headers["Accept"], "application/hal+json")
        self.assertEqual(
            set(result), {"total", "page", "pageSize", "totalPages", "tasks"}
        )
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["page"], 1)
        self.assertEqual(result["pageSize"], 5)
        self.assertEqual(result["totalPages"], 1)
        self.assertEqual(len(result["tasks"]), 1)
        self.assertEqual(result["tasks"][0]["id"], "task-1")
        self.assertNotIn("_links", result["tasks"][0])
        self.assertNotIn("actions", result["tasks"][0])
        self.assertNotIn("search", result)
        self.assertNotIn("algorithm", result)
        self.assertNotIn("observedAt", result)

    def test_search_explicit_pagination(self) -> None:
        self._serve(search_document(page=2, pageSize=10, totalPages=4))
        result = self.client.search_tasks(["x"], page=2, page_size=10)
        _, target, _ = _FakeConnection.created[0].requests[0]
        self.assertTrue(target.endswith("page=2&pageSize=10"))
        self.assertEqual(result["page"], 2)
        self.assertEqual(result["pageSize"], 10)
        self.assertEqual(result["totalPages"], 4)

    def test_search_makes_exactly_one_request(self) -> None:
        self._serve(search_document(total=99, totalPages=20))
        self.client.search_tasks(["x"])
        self.assertEqual(len(_FakeConnection.created), 1)
        self.assertEqual(len(_FakeConnection.created[0].requests), 1)

    def test_search_empty_result_is_valid(self) -> None:
        document = search_document(total=0, page=1, pageSize=5, totalPages=0)
        document["_embedded"] = {"tasks": []}
        self._serve(document)
        result = self.client.search_tasks(["nothing-matches"])
        self.assertEqual(result["total"], 0)
        self.assertEqual(result["tasks"], [])

    def test_search_rejects_invalid_arguments_before_network(self) -> None:
        bad_calls = [
            ([], 1, 5),
            ("not-a-list", 1, 5),
            ([""], 1, 5),
            (["   "], 1, 5),
            (["ok", 5], 1, 5),
            (["ok", None], 1, 5),
            (["ok", "bad\ud800term"], 1, 5),
            (["x"], 0, 5),
            (["x"], -1, 5),
            (["x"], True, 5),
            (["x"], "2", 5),
            (["x"], 1.5, 5),
            (["x"], 1, 0),
            (["x"], 1, -3),
            (["x"], 1, True),
            (["x"], 1, "5"),
        ]
        for terms, page, page_size in bad_calls:
            with self.subTest(terms=terms, page=page, page_size=page_size):
                with self.assertRaises(AdapterError) as captured:
                    self.client.search_tasks(terms, page, page_size)  # type: ignore[arg-type]
                self.assertIs(
                    captured.exception.kind, AdapterErrorKind.INVALID_ARGUMENT
                )
        self.assertEqual(_FakeConnection.created, [])

    def test_search_rejects_malformed_documents(self) -> None:
        bad_documents = [
            {},
            {"total": 0},
            search_document(_embedded={}),
            search_document(_embedded={"tasks": "nope"}),
            search_document(total="1"),
            search_document(total=1.5),
            search_document(total=True),
            search_document(page=0),
            search_document(page="1"),
            search_document(pageSize=0),
            search_document(totalPages=-1),
            search_document(totalPages=None),
            search_document(_embedded={"tasks": [dict(TASK, id="")]}),
            search_document(_embedded={"tasks": [dict(TASK, status="done")]}),
        ]
        for document in bad_documents:
            with self.subTest(document=str(document)[:70]):
                self._serve(document)
                with self.assertRaises(AdapterError) as captured:
                    self.client.search_tasks(["x"])
                self.assertIs(
                    captured.exception.kind, AdapterErrorKind.INVALID_RESPONSE
                )
                _FakeConnection.created.clear()

    def test_search_status_errors_still_apply(self) -> None:
        self._serve(b"{}", status=503)
        with self.assertRaises(AdapterError) as captured:
            self.client.search_tasks(["x"])
        self.assertIs(captured.exception.kind, AdapterErrorKind.UNAVAILABLE)

    # --- read_task ---

    def test_read_task_request_shape_and_projection(self) -> None:
        self._serve(dict(TASK, id="task /%é"))
        result = self.client.read_task("task /%é")
        _, target, headers = _FakeConnection.created[0].requests[0]
        self.assertEqual(target, "/api/v1/tasks/task%20%2F%25%C3%A9")
        self.assertEqual(headers["Accept"], "application/hal+json")
        self.assertEqual(result["id"], "task /%é")
        self.assertEqual(result["timeZone"], "Europe/Madrid")
        self.assertEqual(result["description"], "Write tests")
        self.assertNotIn("_links", result)
        self.assertNotIn("actions", result)
        self.assertNotIn("observedAt", result)
        self.assertNotIn("heuristics", result)

    def test_read_task_id_roundtrip(self) -> None:
        self._serve(TASK)
        result = self.client.read_task("task-1")
        self.assertEqual(result["id"], "task-1")
        _, target, _ = _FakeConnection.created[0].requests[0]
        self.assertEqual(target, "/api/v1/tasks/task-1")

    def test_read_task_rejects_id_mismatch(self) -> None:
        self._serve(dict(TASK, id="different-id"))
        with self.assertRaises(AdapterError) as captured:
            self.client.read_task("task-1")
        self.assertIs(captured.exception.kind, AdapterErrorKind.INVALID_RESPONSE)

    def test_read_task_requires_time_zone(self) -> None:
        document = dict(TASK)
        document.pop("timeZone")
        self._serve(document)
        with self.assertRaises(AdapterError) as captured:
            self.client.read_task("task-1")
        self.assertIs(captured.exception.kind, AdapterErrorKind.INVALID_RESPONSE)

    def test_read_task_rejects_invalid_ids_before_network(self) -> None:
        bad_ids = [
            "",
            "   ",
            ".",
            "..",
            "...",
            "a\nb",
            "a\x00b",
            "a\x7fb",
            "a\ud800b",
            123,
            None,
            ["task-1"],
        ]
        for task_id in bad_ids:
            with self.subTest(task_id=task_id):
                with self.assertRaises(AdapterError) as captured:
                    self.client.read_task(task_id)  # type: ignore[arg-type]
                self.assertIs(
                    captured.exception.kind, AdapterErrorKind.INVALID_ARGUMENT
                )
        self.assertEqual(_FakeConnection.created, [])

    def test_read_task_not_found_is_distinct(self) -> None:
        response = self._serve(b"{}", status=404)
        with self.assertRaises(AdapterError) as captured:
            self.client.read_task("missing-task")
        self.assertIs(captured.exception.kind, AdapterErrorKind.NOT_FOUND)
        self.assertFalse(response.read_called)

    def test_read_task_percent_encodes_segment(self) -> None:
        self._serve(dict(TASK, id="a+b/c d"))
        self.client.read_task("a+b/c d")
        _, target, _ = _FakeConnection.created[0].requests[0]
        self.assertEqual(target, "/api/v1/tasks/a%2Bb%2Fc%20d")

    def test_transport_errors(self) -> None:
        cases = [
            (ssl.SSLError("cert verify failed"), AdapterErrorKind.TLS_ERROR),
            (ssl.SSLCertVerificationError("bad cert"), AdapterErrorKind.TLS_ERROR),
            (TimeoutError("timed out"), AdapterErrorKind.TIMEOUT),
            (socket.timeout("timed out"), AdapterErrorKind.TIMEOUT),
            (ConnectionRefusedError("refused"), AdapterErrorKind.TRANSPORT_ERROR),
            (OSError("network down"), AdapterErrorKind.TRANSPORT_ERROR),
            (http.client.BadStatusLine("garbage"), AdapterErrorKind.TRANSPORT_ERROR),
            (http.client.IncompleteRead(b"partial"), AdapterErrorKind.TRANSPORT_ERROR),
        ]
        for error, kind in cases:
            with self.subTest(error=type(error).__name__):
                _FakeConnection.request_error = error
                self.assertIs(self._kind(), kind)
                _FakeConnection.request_error = None
                _FakeConnection.created.clear()
        # Read-phase failures map the same way.
        for error, kind in (
            (ssl.SSLError("reset"), AdapterErrorKind.TLS_ERROR),
            (TimeoutError("slow"), AdapterErrorKind.TIMEOUT),
            (http.client.IncompleteRead(b"x"), AdapterErrorKind.TRANSPORT_ERROR),
        ):
            with self.subTest(read_error=type(error).__name__):
                self._serve(_FakeResponse(read_error=error))
                self.assertIs(self._kind(), kind)
                _FakeConnection.created.clear()

    def test_error_messages_are_fixed_and_safe(self) -> None:
        _FakeConnection.request_error = ssl.SSLError("secret-host-details")
        try:
            self.client.agenda()
        except AdapterError as error:
            self.assertEqual(
                str(error), "The secure connection to the task service failed."
            )
            self.assertNotIn("secret-host-details", str(error))
        else:
            self.fail("expected AdapterError")


if __name__ == "__main__":
    unittest.main()
