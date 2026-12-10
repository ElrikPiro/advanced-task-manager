"""Typed task-operation builders and guarded submission for MCP writes."""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from typing import Any, Literal, Protocol
from uuid import uuid4

from .errors import AdapterError, AdapterErrorKind
from .rest import RestClient, _task_summary, is_task_id

OperationType = Literal["create-task", "edit-task", "complete-task"]

_DECIMAL = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?")
_DURATION = re.compile(
    r"(?:[+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)[wdhmps]|[0-9]+:[0-5][0-9])"
)
_CATEGORIES = {
    400: "invalid-request",
    401: "authentication-failed",
    403: "access-denied",
    404: "not-found",
    409: "conflict",
    503: "service-unavailable",
}
_INSPECT = (
    "Inspect current task state with the read tools or task manager before "
    "trying another write. Do not automatically retry."
)


@dataclass(frozen=True)
class TaskOperation:
    id: str
    type: OperationType
    task_id: str | None
    body: bytes

    @property
    def target(self) -> dict[str, str]:
        return (
            {"kind": "tasks"}
            if self.task_id is None
            else {"kind": "task", "id": self.task_id}
        )


def _invalid() -> AdapterError:
    return AdapterError(AdapterErrorKind.INVALID_ARGUMENT)


def _text(value: Any, *, nonblank: bool = True) -> str:
    if not isinstance(value, str) or (nonblank and not value.strip()):
        raise _invalid()
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise _invalid() from None
    return value


def _amount(value: Any) -> dict[str, str]:
    if (
        not isinstance(value, dict)
        or set(value) != {"value", "unit"}
        or value["unit"] != "pomodoro"
    ):
        raise _invalid()
    amount = value["value"]
    if (
        not isinstance(amount, str)
        or len(amount) > 64
        or not _DECIMAL.fullmatch(amount)
    ):
        raise _invalid()
    return {"value": amount, "unit": "pomodoro"}


def _build(
    kind: OperationType, task_id: str | None, parameters: dict[str, Any]
) -> TaskOperation:
    if kind != "create-task" and not is_task_id(task_id):
        raise _invalid()
    operation_id = str(uuid4())
    target = (
        {"kind": "tasks"}
        if task_id is None
        else {"kind": "task", "id": task_id}
    )
    body = json.dumps(
        {
            "id": operation_id,
            "type": kind,
            "target": target,
            "parameters": parameters,
        },
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    if len(body) > 1024 * 1024:
        raise _invalid()
    return TaskOperation(operation_id, kind, task_id, body)


def create_operation(parameters: dict[str, Any]) -> TaskOperation:
    """Build a validated create-task operation; backend defaults apply."""
    keys = set(parameters)
    if keys not in ({"description"}, {"description", "context", "totalCost"}):
        raise _invalid()
    values: dict[str, Any] = {
        "description": _text(parameters["description"]).strip()
    }
    if "context" in parameters:
        values.update(
            context=_text(parameters["context"]),
            totalCost=_amount(parameters["totalCost"]),
        )
    return _build("create-task", None, values)


def edit_operation(task_id: str, parameters: dict[str, Any]) -> TaskOperation:
    """Build a validated edit-task operation for one exact task ID."""
    if not parameters or set(parameters) - {"changes", "effortDelta"}:
        raise _invalid()
    values: dict[str, Any] = {}
    if "changes" in parameters:
        changes = parameters["changes"]
        if not isinstance(changes, dict) or (
            not changes and "effortDelta" not in parameters
        ):
            raise _invalid()
        validated: dict[str, Any] = {}
        for name, value in changes.items():
            if name == "description":
                validated[name] = _text(value)
            elif name in {"context", "start", "due"}:
                validated[name] = _text(value)
            elif name in {"raised", "waited"}:
                validated[name] = (
                    None if value is None else _text(value, nonblank=False)
                )
            elif name == "totalCost":
                validated[name] = _amount(value)
            elif name == "calm" and type(value) is bool:
                validated[name] = value
            elif name == "severity" and type(value) in (int, float):
                try:
                    finite = math.isfinite(value)
                except OverflowError:
                    finite = False
                if not finite:
                    raise _invalid()
                validated[name] = value
            else:
                raise _invalid()
        values["changes"] = validated
    if "effortDelta" in parameters:
        delta = parameters["effortDelta"]
        if isinstance(delta, str):
            if len(delta) > 64 or not _DURATION.fullmatch(delta):
                raise _invalid()
        else:
            delta = _amount(delta)
        values["effortDelta"] = delta
    return _build("edit-task", task_id, values)


def complete_operation(task_id: str) -> TaskOperation:
    """Build a complete-task operation; it carries no parameters."""
    return _build("complete-task", task_id, {})


class _IdentifiedOperation(Protocol):
    @property
    def id(self) -> str: ...


def _uncertain(
    operation: _IdentifiedOperation, *, inspect: str = _INSPECT
) -> dict[str, Any]:
    return {
        "operationId": operation.id,
        "outcome": "uncertain",
        "effectsState": "unknown",
        "message": inspect,
    }


def _success(
    operation: TaskOperation, document: dict[str, Any]
) -> dict[str, Any]:
    result = document.get("result")
    if (
        document.get("id") != operation.id
        or document.get("type") != operation.type
        or document.get("target") != operation.target
        or document.get("status") != "succeeded"
        or "failure" not in document
        or document["failure"] is not None
        or not isinstance(result, dict)
        or result.get("type") != operation.type
        or result.get("target") != operation.target
        or result.get("effectsState") != "complete"
    ):
        return _uncertain(operation)
    value = _task_summary(result.get("value"))
    ids = result.get("affectedIds")
    task_id = value["id"]
    if (
        not isinstance(ids, list)
        or not all(is_task_id(item) for item in ids)
        or len(set(ids)) != len(ids)
        or task_id not in ids
        or (operation.task_id is not None and operation.task_id != task_id)
        or (operation.type != "complete-task" and ids != [task_id])
        or (operation.type == "complete-task" and value["status"] != "completed")
        or (operation.type == "create-task" and value["status"] != "open")
    ):
        return _uncertain(operation)
    return {
        "operationId": operation.id,
        "outcome": "succeeded",
        "taskId": task_id,
        "affectedIds": ids,
    }


def _problem(
    operation: _IdentifiedOperation,
    status: int,
    document: dict[str, Any],
    *,
    inspect: str = _INSPECT,
) -> dict[str, Any]:
    code = document.get("code")
    effects = document.get("effectsState")
    if (
        not 400 <= status <= 599
        or type(document.get("status")) is not int
        or document["status"] != status
        or not isinstance(code, str)
        or not re.fullmatch(r"[a-z0-9-]{1,64}", code)
        or document.get("type") != f"urn:elrikpiro:problem:{code}"
        or any(
            not isinstance(document.get(key), str) or not document[key]
            for key in ("title", "detail", "instance", "requestId")
        )
        or effects not in ("none", "partial", "unknown")
    ):
        return _uncertain(operation, inspect=inspect)
    if document.get("operationId") != operation.id and not (
        "operationId" not in document
        and status == 401
        and code == "authentication-required"
        and effects == "none"
    ):
        return _uncertain(operation, inspect=inspect)
    category = _CATEGORIES.get(status, "operation-failed")
    return {
        "operationId": operation.id,
        "outcome": {"none": "rejected", "partial": "partial", "unknown": "uncertain"}[
            effects
        ],
        "effectsState": effects,
        "category": category,
        "message": (
            "The task service reported no effects."
            if effects == "none"
            else inspect
        ),
    }


def submit_task_operation(
    client: RestClient, operation: TaskOperation
) -> dict[str, Any]:
    """Submit one operation once and map the reply to a safe outcome."""
    if operation.task_id is not None:
        # Resolve exact target before the write; no search rank fallback.
        client.read_task(operation.task_id)
    try:
        status, media, document = client.submit_operation(operation.body)
        if status == 201 and media == "application/hal+json":
            return _success(operation, document)
        if media == "application/problem+json":
            return _problem(operation, status, document)
    except AdapterError:
        pass
    return _uncertain(operation)
