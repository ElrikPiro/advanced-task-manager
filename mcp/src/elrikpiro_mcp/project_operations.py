"""Typed project-operation builders and guarded submission for MCP writes."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Literal
from uuid import uuid4

from .errors import AdapterError, AdapterErrorKind
from .operations import _invalid, _problem, _text, _uncertain
from .rest import (
    PROJECT_STATUSES,
    ProjectStatus,
    RestClient,
    _project_summary,
    is_project_name,
)

ProjectOperationType = Literal[
    "open-project", "close-project", "hold-project", "edit-project-content"
]

_PROJECT_INSPECT = (
    "Inspect current project state with read_project before trying another "
    "write. Do not automatically retry."
)
_OPERATION_FOR_STATUS: dict[str, ProjectOperationType] = {
    "open": "open-project",
    "closed": "close-project",
    "on-hold": "hold-project",
}
_EXPECTED_STATUS: dict[str, str] = {
    "open-project": "open",
    "close-project": "closed",
    "hold-project": "on-hold",
}
_MARKDOWN_ACTIONS = ("insert", "replace", "delete")


@dataclass(frozen=True)
class ProjectOperation:
    id: str
    type: ProjectOperationType
    name: str
    body: bytes
    preflight: Literal["absent", "present"] | None

    @property
    def target(self) -> dict[str, str]:
        return {"kind": "project", "id": self.name}


def _build(
    kind: ProjectOperationType,
    name: str,
    parameters: dict[str, Any],
    preflight: Literal["absent", "present"] | None = None,
) -> ProjectOperation:
    if not is_project_name(name):
        raise _invalid()
    operation_id = str(uuid4())
    body = json.dumps(
        {
            "id": operation_id,
            "type": kind,
            "target": {"kind": "project", "id": name},
            "parameters": parameters,
        },
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    if len(body) > 1024 * 1024:
        raise _invalid()
    return ProjectOperation(operation_id, kind, name, body, preflight)


def create_project_operation(
    name: str, description: str | None = None
) -> ProjectOperation:
    """Build a validated open-project operation requiring the name be absent."""
    parameters = (
        {}
        if description is None
        else {"description": _text(description, nonblank=False)}
    )
    return _build("open-project", name, parameters, "absent")


def set_project_operation(
    name: str, status: ProjectStatus
) -> ProjectOperation:
    """Build a status-change operation for an existing project."""
    if status not in PROJECT_STATUSES:
        raise _invalid()
    return _build(
        _OPERATION_FOR_STATUS[status],
        name,
        {},
        "present" if status == "open" else None,
    )


def edit_project_operation(
    name: str, parameters: dict[str, Any]
) -> ProjectOperation:
    """Build a validated edit-project-content operation.

    Accepts exactly one of a JSON description edit, a Markdown line delete
    ({action, line}), or a Markdown insert/replace ({action, line, content}).
    """
    if not isinstance(parameters, dict):
        raise _invalid()
    keys = set(parameters)
    if keys == {"description"}:
        values: dict[str, Any] = {
            "description": _text(parameters["description"], nonblank=False)
        }
    elif keys in ({"action", "line"}, {"action", "line", "content"}):
        action = parameters["action"]
        line = parameters["line"]
        if (
            not isinstance(action, str)
            or action not in _MARKDOWN_ACTIONS
            or type(line) is not int
            or line < 1
        ):
            raise _invalid()
        if "content" not in keys:
            if action != "delete":
                raise _invalid()
            values = {"action": action, "line": line}
        else:
            if action == "delete":
                raise _invalid()
            values = {
                "action": action,
                "line": line,
                "content": _text(parameters["content"], nonblank=False),
            }
    else:
        raise _invalid()
    return _build("edit-project-content", name, values)


def _project_success(
    operation: ProjectOperation, document: dict[str, Any]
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
        or result.get("affectedIds") != [operation.name]
    ):
        return _uncertain(operation, inspect=_PROJECT_INSPECT)
    project = _project_summary(result.get("value"))
    expected = _EXPECTED_STATUS.get(operation.type)
    if project["name"] != operation.name or (
        expected is not None and project["status"] != expected
    ):
        return _uncertain(operation, inspect=_PROJECT_INSPECT)
    return {
        "operationId": operation.id,
        "outcome": "succeeded",
        "projectName": operation.name,
        "status": project["status"],
    }


def submit_project_operation(
    client: RestClient, operation: ProjectOperation
) -> dict[str, Any]:
    """Run any existence preflight, submit once, and map a safe outcome."""
    if operation.preflight == "absent":
        try:
            client.read_project(operation.name)
        except AdapterError as error:
            if error.kind is not AdapterErrorKind.NOT_FOUND:
                raise
        else:
            raise AdapterError(AdapterErrorKind.ALREADY_EXISTS)
    elif operation.preflight == "present":
        client.read_project(operation.name)
    try:
        status, media, document = client.submit_operation(operation.body)
        if status == 201 and media == "application/hal+json":
            return _project_success(operation, document)
        if media == "application/problem+json":
            return _problem(
                operation, status, document, inspect=_PROJECT_INSPECT
            )
    except AdapterError:
        pass
    return _uncertain(operation, inspect=_PROJECT_INSPECT)
