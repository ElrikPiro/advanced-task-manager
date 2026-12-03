"""Operation builder and outcome-mapping coverage; no network access."""

from __future__ import annotations

import json
import unittest
from typing import Any, Callable
from uuid import UUID

from elrikpiro_mcp.errors import AdapterError, AdapterErrorKind
from elrikpiro_mcp.operations import (
    complete_operation,
    create_operation,
    edit_operation,
    submit_task_operation,
)


def _task(task_id: str = "task-1", status: str = "open") -> dict[str, Any]:
    return {
        "id": task_id,
        "description": "x",
        "context": "inbox",
        "start": "2026-10-04T09:00:00+02:00",
        "due": "2026-10-04T17:00:00+02:00",
        "status": status,
    }


def _doc_for(body: bytes) -> dict[str, Any]:
    """Build a valid 201 receipt document echoing the request identity."""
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
    return {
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


def _accept(
    body: bytes, mutate: Callable[[dict[str, Any]], None] | None = None
) -> tuple[int, str, dict[str, Any]]:
    document = _doc_for(body)
    if mutate is not None:
        mutate(document)
    return 201, "application/hal+json", document


def _problem(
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


class _StubClient:
    """Records calls and returns canned read/submit outcomes."""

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

    def read_task(self, task_id: str) -> dict[str, Any]:
        self.read_calls.append(task_id)
        if self._read is not None:
            return self._read(task_id)
        return _task(task_id)

    def submit_operation(
        self, body: bytes
    ) -> tuple[int, str, dict[str, Any]]:
        self.submit_calls.append(body)
        if self._submit is not None:
            return self._submit(body)
        return _accept(body)


def _invalid_call(fn: Callable[[], Any]) -> None:
    with unittest.TestCase().assertRaises(AdapterError) as captured:
        fn()
    unittest.TestCase().assertIs(
        captured.exception.kind, AdapterErrorKind.INVALID_ARGUMENT
    )


class OperationBuildersTest(unittest.TestCase):
    def _body(self, operation: Any) -> dict[str, Any]:
        body = json.loads(operation.body)
        UUID(body["id"])
        return body

    def test_create_minimal_and_full(self) -> None:
        minimal = create_operation({"description": "  buy milk  "})
        body = self._body(minimal)
        self.assertEqual(body["type"], "create-task")
        self.assertEqual(body["target"], {"kind": "tasks"})
        self.assertEqual(
            body["parameters"], {"description": "buy milk"}
        )
        self.assertIsNone(minimal.task_id)
        self.assertEqual(minimal.target, {"kind": "tasks"})

        full = create_operation(
            {
                "description": "x",
                "context": "work",
                "totalCost": {"value": "2.5", "unit": "pomodoro"},
            }
        )
        body = self._body(full)
        self.assertEqual(
            body["parameters"],
            {
                "description": "x",
                "context": "work",
                "totalCost": {"value": "2.5", "unit": "pomodoro"},
            },
        )

    def test_create_rejects_bad_parameters(self) -> None:
        bad = (
            {},
            {"description": "x", "extra": 1},
            {"description": "x", "context": "c"},
            {"description": "x", "totalCost": {"value": "1", "unit": "pomodoro"}},
            {"description": "  "},
            {"description": 5},
            {"description": "x", "context": "c", "totalCost": {"value": "1", "unit": "hour"}},
            {"description": "x", "context": "c", "totalCost": {"value": "1.2.3", "unit": "pomodoro"}},
            {"description": "x", "context": "c", "totalCost": {"value": "1e5", "unit": "pomodoro"}},
            {"description": "x", "context": "c", "totalCost": {"value": "9" * 65, "unit": "pomodoro"}},
            {"description": "x" * (1024 * 1024)},
        )
        for parameters in bad:
            with self.subTest(parameters=str(parameters)[:60]):
                _invalid_call(lambda: create_operation(parameters))

    def test_edit_valid_shapes(self) -> None:
        operation = edit_operation(
            "task-1",
            {
                "changes": {
                    "description": "new",
                    "context": "home",
                    "start": "2026-10-05",
                    "due": "2026-10-06T10:00:00+02:00",
                    "severity": 2.5,
                    "totalCost": {"value": "3", "unit": "pomodoro"},
                    "calm": True,
                    "waited": None,
                    "raised": "release",
                },
                "effortDelta": "1:30",
            },
        )
        body = self._body(operation)
        self.assertEqual(body["type"], "edit-task")
        self.assertEqual(
            body["target"], {"kind": "task", "id": "task-1"}
        )
        parameters = body["parameters"]
        self.assertEqual(parameters["changes"]["waited"], None)
        self.assertEqual(parameters["effortDelta"], "1:30")

        pomodoro = edit_operation(
            "task-1",
            {"effortDelta": {"value": "0.5", "unit": "pomodoro"}},
        )
        self.assertEqual(
            json.loads(pomodoro.body)["parameters"]["effortDelta"],
            {"value": "0.5", "unit": "pomodoro"},
        )

        empty_changes_with_delta = edit_operation(
            "task-1", {"changes": {}, "effortDelta": "2h"}
        )
        self.assertEqual(
            json.loads(empty_changes_with_delta.body)["parameters"],
            {"changes": {}, "effortDelta": "2h"},
        )

    def test_edit_rejects_bad_parameters(self) -> None:
        bad = (
            ("..", {"changes": {"description": "x"}}),
            ("", {"changes": {"description": "x"}}),
            ("task-1", {}),
            ("task-1", {"changes": {}}),
            ("task-1", {"unknown": 1}),
            ("task-1", {"changes": {"bogus": 1}}),
            ("task-1", {"changes": {"description": "  "}}),
            ("task-1", {"changes": {"raised": 5}}),
            ("task-1", {"changes": {"calm": "yes"}}),
            ("task-1", {"changes": {"severity": True}}),
            ("task-1", {"changes": {"severity": float("nan")}}),
            ("task-1", {"changes": {"severity": float("inf")}}),
            ("task-1", {"changes": {"severity": 10**400}}),
            ("task-1", {"effortDelta": "bogus"}),
            ("task-1", {"effortDelta": "1h30m"}),
            ("task-1", {"effortDelta": "9" * 65}),
            ("task-1", {"effortDelta": {"value": "1", "unit": "hour"}}),
        )
        for task_id, parameters in bad:
            with self.subTest(task_id=task_id, parameters=str(parameters)[:50]):
                _invalid_call(lambda: edit_operation(task_id, parameters))

    def test_complete_shape(self) -> None:
        operation = complete_operation("task-1")
        body = self._body(operation)
        self.assertEqual(body["type"], "complete-task")
        self.assertEqual(body["target"], {"kind": "task", "id": "task-1"})
        self.assertEqual(body["parameters"], {})
        _invalid_call(lambda: complete_operation("."))


class SubmitOutcomeTest(unittest.TestCase):
    def test_create_success(self) -> None:
        client = _StubClient()
        operation = create_operation({"description": "x"})
        result = submit_task_operation(client, operation)
        self.assertEqual(result["outcome"], "succeeded")
        self.assertEqual(result["taskId"], "task-new")
        self.assertEqual(result["affectedIds"], ["task-new"])
        self.assertEqual(result["operationId"], operation.id)
        self.assertEqual(client.read_calls, [])
        self.assertEqual(len(client.submit_calls), 1)

    def test_edit_and_complete_resolve_exact_id(self) -> None:
        client = _StubClient()
        edit = edit_operation("task-1", {"changes": {"description": "n"}})
        result = submit_task_operation(client, edit)
        self.assertEqual(result["outcome"], "succeeded")
        self.assertEqual(client.read_calls, ["task-1"])

        client = _StubClient()
        complete = complete_operation("task-1")
        result = submit_task_operation(client, complete)
        self.assertEqual(result["outcome"], "succeeded")
        self.assertEqual(result["taskId"], "task-1")
        self.assertEqual(result["affectedIds"], ["task-1", "task-waiting"])
        self.assertEqual(client.read_calls, ["task-1"])

    def _uncertain(self, operation: Any, submit: Any) -> dict[str, Any]:
        client = _StubClient(submit=submit)
        result = submit_task_operation(client, operation)
        self.assertEqual(result["outcome"], "uncertain")
        self.assertEqual(result["effectsState"], "unknown")
        self.assertEqual(result["operationId"], operation.id)
        self.assertEqual(len(client.submit_calls), 1)
        return result

    def test_receipt_mismatches_are_uncertain(self) -> None:
        operation = create_operation({"description": "x"})
        cases = {
            "outer id": lambda d: d.update(id="other"),
            "outer type": lambda d: d.update(type="edit-task"),
            "outer target": lambda d: d.update(target={"kind": "task", "id": "t"}),
            "status": lambda d: d.update(status="failed"),
            "failure non-null": lambda d: d.update(failure={"code": "x"}),
            "failure missing": lambda d: d.pop("failure"),
            "result not dict": lambda d: d.update(result="x"),
            "result type": lambda d: d["result"].update(type="edit-task"),
            "result target": lambda d: d["result"].update(target={"kind": "tasks", "id": "x"}),
            "effectsState": lambda d: d["result"].update(effectsState="partial"),
            "value broken": lambda d: d["result"].update(value={"id": "x"}),
            "affected not list": lambda d: d["result"].update(affectedIds="x"),
            "affected dupes": lambda d: d["result"].update(affectedIds=["task-new", "task-new"]),
            "task id absent": lambda d: d["result"].update(affectedIds=["other"]),
            "create non-open": lambda d: d["result"]["value"].update(status="completed"),
        }
        for name, mutate in cases.items():
            with self.subTest(case=name):
                self._uncertain(
                    operation, lambda body: _accept(body, mutate)
                )

    def test_edit_and_complete_receipt_constraints(self) -> None:
        edit = edit_operation("task-1", {"changes": {"description": "n"}})
        self._uncertain(
            edit,
            lambda body: _accept(
                body,
                lambda d: d["result"]["value"].update(id="other"),
            ),
        )
        self._uncertain(
            edit,
            lambda body: _accept(
                body,
                lambda d: d["result"].update(
                    affectedIds=["task-1", "task-2"]
                ),
            ),
        )
        complete = complete_operation("task-1")
        self._uncertain(
            complete,
            lambda body: _accept(
                body,
                lambda d: d["result"]["value"].update(status="open"),
            ),
        )

    def test_problems_map_to_safe_outcomes(self) -> None:
        operation = create_operation({"description": "x"})
        cases = (
            (400, "invalid-field", "none", "rejected", "invalid-request"),
            (401, "authentication-required", "none", "rejected", "authentication-failed"),
            (403, "access-denied", "none", "rejected", "access-denied"),
            (404, "not-found", "none", "rejected", "not-found"),
            (409, "conflict", "none", "rejected", "conflict"),
            (503, "service-unavailable", "none", "rejected", "service-unavailable"),
            (500, "internal-error", "none", "rejected", "operation-failed"),
            (400, "invalid-field", "partial", "partial", "invalid-request"),
            (500, "operation-failed", "unknown", "uncertain", "operation-failed"),
        )
        for status, code, effects, outcome, category in cases:
            with self.subTest(status=status, code=code, effects=effects):
                client = _StubClient(
                    submit=lambda body: _problem(
                        body, status, code, effects=effects
                    )
                )
                result = submit_task_operation(client, operation)
                self.assertEqual(result["outcome"], outcome)
                self.assertEqual(result["effectsState"], effects)
                self.assertEqual(result["category"], category)
                self.assertNotIn("S3NT1NEL", str(result))

    def test_problem_without_operation_id_only_for_auth(self) -> None:
        operation = create_operation({"description": "x"})
        # 401 authentication-required may lack operationId when auth fails
        # before the body is parsed.
        client = _StubClient(
            submit=lambda body: _problem(
                body, 401, "authentication-required", operation_id=None
            )
        )
        result = submit_task_operation(client, operation)
        self.assertEqual(result["outcome"], "rejected")
        self.assertEqual(result["category"], "authentication-failed")

        for status, code in ((400, "invalid-field"), (404, "not-found")):
            with self.subTest(status=status):
                client = _StubClient(
                    submit=lambda body: _problem(
                        body, status, code, operation_id=None
                    )
                )
                result = submit_task_operation(client, operation)
                self.assertEqual(result["outcome"], "uncertain")

        client = _StubClient(
            submit=lambda body: _problem(
                body, 400, "invalid-field", operation_id="other-id"
            )
        )
        result = submit_task_operation(client, operation)
        self.assertEqual(result["outcome"], "uncertain")

    def test_malformed_problem_is_uncertain(self) -> None:
        operation = create_operation({"description": "x"})
        bad_docs = (
            lambda d: d.update(status="400"),
            lambda d: d.update(type="urn:other:problem:invalid-field"),
            lambda d: d.update(code="BAD CODE!"),
            lambda d: d.update(detail=5),
            lambda d: d.pop("requestId"),
            lambda d: d.update(effectsState="bogus"),
        )
        for mutate in bad_docs:
            with self.subTest(mutate=mutate):
                client = _StubClient(
                    submit=lambda body: _problem(
                        body, 400, "invalid-field", mutate=mutate
                    )
                )
                result = submit_task_operation(client, operation)
                self.assertEqual(result["outcome"], "uncertain")

    def test_transport_error_is_uncertain_without_replay(self) -> None:
        def boom(body: bytes):
            raise AdapterError(AdapterErrorKind.TRANSPORT_ERROR)

        client = _StubClient(submit=boom)
        operation = create_operation({"description": "x"})
        result = submit_task_operation(client, operation)
        self.assertEqual(result["outcome"], "uncertain")
        self.assertEqual(len(client.submit_calls), 1)

    def test_target_resolution_failure_never_posts(self) -> None:
        def missing(task_id: str):
            raise AdapterError(AdapterErrorKind.NOT_FOUND)

        client = _StubClient(read=missing)
        operation = edit_operation("task-gone", {"changes": {"description": "n"}})
        with self.assertRaises(AdapterError) as captured:
            submit_task_operation(client, operation)
        self.assertIs(captured.exception.kind, AdapterErrorKind.NOT_FOUND)
        self.assertEqual(client.submit_calls, [])


if __name__ == "__main__":
    unittest.main()
