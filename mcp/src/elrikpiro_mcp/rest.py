"""HTTPS client and strict projection for task reads and operations."""

from __future__ import annotations

import contextlib
import datetime
import http.client
import json
import math
import ssl
import unicodedata
from collections.abc import Iterator, Sequence
from typing import Any, Literal
from urllib.parse import quote, urlencode

from .config import Config
from .errors import AdapterError, AdapterErrorKind

_TIMEOUT_SECONDS = 5
_MAX_BODY_BYTES = 1024 * 1024
_ACCEPT = "application/hal+json"


def _invalid_response() -> AdapterError:
    return AdapterError(AdapterErrorKind.INVALID_RESPONSE)


def _mapping(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise _invalid_response()
    return value


def _text(value: Any, *, nonempty: bool = False) -> str:
    if not isinstance(value, str):
        raise _invalid_response()
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise _invalid_response() from None
    if nonempty and not value.strip():
        raise _invalid_response()
    return value


def _optional_text(value: Any) -> str | None:
    return None if value is None else _text(value)


def _number(value: Any) -> int | float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _invalid_response()
    if isinstance(value, float) and not math.isfinite(value):
        raise _invalid_response()
    return value


def _flag(value: Any) -> bool | None:
    if value is None:
        return None
    if not isinstance(value, bool):
        raise _invalid_response()
    return value


def _integer(value: Any, minimum: int) -> int:
    if type(value) is not int or value < minimum:
        raise _invalid_response()
    return value


def _civil_day(value: Any) -> str:
    text = _text(value)
    try:
        canonical = datetime.date.fromisoformat(text).isoformat()
    except ValueError:
        raise _invalid_response() from None
    if canonical != text:
        raise _invalid_response()
    return text


def _timestamp(value: Any) -> str:
    text = _text(value, nonempty=True)
    try:
        parsed = datetime.datetime.fromisoformat(text)
    except ValueError:
        raise _invalid_response() from None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise _invalid_response()
    return text


def _amount(value: Any) -> dict[str, str] | None:
    if value is None:
        return None
    amount = _mapping(value)
    return {
        "value": _text(amount.get("value")),
        "unit": _text(amount.get("unit")),
    }


def _status(value: Any) -> str:
    if value not in ("open", "completed"):
        raise _invalid_response()
    return value


def _task_summary(value: Any) -> dict[str, Any]:
    task = _mapping(value)
    return {
        "id": _text(task.get("id"), nonempty=True),
        "description": _text(task.get("description")),
        "context": _text(task.get("context")),
        "originalContext": _optional_text(task.get("originalContext")),
        "start": _timestamp(task.get("start")),
        "due": _timestamp(task.get("due")),
        "severity": _number(task.get("severity")),
        "totalCost": _amount(task.get("totalCost")),
        "investedEffort": _amount(task.get("investedEffort")),
        "status": _status(task.get("status")),
        "calm": _flag(task.get("calm")),
        "project": _optional_text(task.get("project")),
        "waited": _optional_text(task.get("waited")),
        "raised": _optional_text(task.get("raised")),
        "heuristicValue": _number(task.get("heuristicValue")),
    }


def _task_list(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        raise _invalid_response()
    return [_task_summary(item) for item in value]


def _planned_groups(value: Any) -> dict[str, list[dict[str, Any]]]:
    groups = _mapping(value)
    return {_civil_day(day): _task_list(items) for day, items in groups.items()}


def _project_agenda(document: dict[str, Any]) -> dict[str, Any]:
    embedded = _mapping(document.get("_embedded"))
    return {
        "day": _civil_day(document.get("day")),
        "timeZone": _text(document.get("timeZone"), nonempty=True),
        "activeUrgentTasks": _task_list(embedded.get("activeUrgentTasks")),
        "plannedUrgentTasks": _task_list(embedded.get("plannedUrgentTasks")),
        "plannedTasksByDate": _planned_groups(embedded.get("plannedTasksByDate")),
        "otherTasks": _task_list(embedded.get("otherTasks")),
    }


def _project_task_page(document: dict[str, Any]) -> dict[str, Any]:
    embedded = _mapping(document.get("_embedded"))
    return {
        "total": _integer(document.get("total"), 0),
        "page": _integer(document.get("page"), 1),
        "pageSize": _integer(document.get("pageSize"), 1),
        "totalPages": _integer(document.get("totalPages"), 0),
        "tasks": _task_list(embedded.get("tasks")),
    }


def _project_summary(value: Any) -> dict[str, Any]:
    project = _mapping(value)
    name = project.get("name")
    status = project.get("status")
    if not is_project_name(name) or status not in PROJECT_STATUSES:
        raise _invalid_response()
    summary: dict[str, Any] = {"name": name, "status": status}
    if "description" in project:
        summary["description"] = _text(project.get("description"))
    return summary


def _project_list(document: dict[str, Any], status: str) -> dict[str, Any]:
    if document.get("status") != status:
        raise _invalid_response()
    embedded = _mapping(document.get("_embedded"))
    entries = embedded.get("projects")
    if not isinstance(entries, list):
        raise _invalid_response()
    total = _integer(document.get("total"), 0)
    if total != len(entries):
        raise _invalid_response()
    projects = [_project_summary(item) for item in entries]
    if any(project["status"] != status for project in projects):
        raise _invalid_response()
    names = [project["name"] for project in projects]
    if len(set(names)) != len(names):
        raise _invalid_response()
    return {"status": status, "total": total, "projects": projects}


def _object_without_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate object key")
        result[key] = value
    return result


def _reject_constant(value: str) -> None:
    raise ValueError(f"non-finite number {value}")


def is_task_id(task_id: Any) -> bool:
    """Return whether a value is a usable task identifier."""
    return (
        isinstance(task_id, str)
        and bool(task_id.strip())
        and set(task_id) != {"."}
        and not any(
            unicodedata.category(char) in {"Cc", "Cs"} for char in task_id
        )
    )


ProjectStatus = Literal["open", "closed", "on-hold"]
PROJECT_STATUSES: tuple[ProjectStatus, ...] = ("open", "closed", "on-hold")


def is_project_name(value: Any) -> bool:
    """Return whether a value is a usable opaque project name."""
    return (
        isinstance(value, str)
        and bool(value.strip())
        and value not in (".", "..")
        and not any(
            unicodedata.category(char) in {"Cc", "Cs"} for char in value
        )
    )


def _media_type(response: http.client.HTTPResponse) -> str:
    return (response.getheader("Content-Type") or "").split(";", 1)[0].strip().lower()


def _require_not_found_problem(document: dict[str, Any]) -> None:
    # The REST adapter uses the same code for an unmatched route.
    if (
        type(document.get("status")) is not int
        or document["status"] != 404
        or document.get("code") != "not-found"
        or document.get("type") != "urn:elrikpiro:problem:not-found"
        or document.get("effectsState") != "none"
        or document.get("detail")
        != "The requested resource or retained result was not found"
        or any(
            not isinstance(document.get(key), str) or not document[key]
            for key in ("title", "instance", "requestId")
        )
    ):
        raise _invalid_response()


class RestClient:
    """Fixed-route HTTPS client for task reads and typed operations."""

    def __init__(self, config: Config) -> None:
        self._config = config

    def agenda(self, day: str | None = None) -> dict[str, Any]:
        """Return the projected agenda, optionally for one civil day."""
        query: list[tuple[str, str]] = []
        if day is not None:
            try:
                canonical = datetime.date.fromisoformat(day).isoformat()
            except (TypeError, ValueError):
                raise AdapterError(AdapterErrorKind.INVALID_ARGUMENT) from None
            if canonical != day:
                raise AdapterError(AdapterErrorKind.INVALID_ARGUMENT)
            query.append(("day", day))
        document = self._get(f"{self._config.prefix}/agenda", query)
        return _project_agenda(document)

    def list_tasks(self, page: int = 1, page_size: int = 5) -> dict[str, Any]:
        """Return one page of the backend's default active-task view."""
        if (
            type(page) is not int
            or page < 1
            or type(page_size) is not int
            or page_size < 1
        ):
            raise AdapterError(AdapterErrorKind.INVALID_ARGUMENT)
        try:
            query = [("page", str(page)), ("pageSize", str(page_size))]
        except ValueError:
            raise AdapterError(AdapterErrorKind.INVALID_ARGUMENT) from None
        return _project_task_page(self._get(f"{self._config.prefix}/tasks", query))

    def search_tasks(
        self, terms: list[str], page: int = 1, page_size: int = 5
    ) -> dict[str, Any]:
        """Return one page of task search results; content is data."""
        if (
            not isinstance(terms, list)
            or not terms
            or any(not isinstance(term, str) or not term.strip() for term in terms)
            or type(page) is not int
            or page < 1
            or type(page_size) is not int
            or page_size < 1
        ):
            raise AdapterError(AdapterErrorKind.INVALID_ARGUMENT)
        query = [("search", term) for term in terms]
        try:
            query.extend((("page", str(page)), ("pageSize", str(page_size))))
            for term in terms:
                term.encode("utf-8")
        except (ValueError, UnicodeError):
            raise AdapterError(AdapterErrorKind.INVALID_ARGUMENT) from None
        return _project_task_page(self._get(f"{self._config.prefix}/tasks", query))

    def read_task(self, task_id: str) -> dict[str, Any]:
        """Return the projected detail for one task identifier."""
        if not is_task_id(task_id):
            raise AdapterError(AdapterErrorKind.INVALID_ARGUMENT)
        segment = quote(task_id, safe="")
        document = self._get(f"{self._config.prefix}/tasks/{segment}")
        result = _task_summary(document)
        if result["id"] != task_id:
            raise _invalid_response()
        result["timeZone"] = _text(document.get("timeZone"), nonempty=True)
        return result

    def list_projects(self, status: ProjectStatus = "open") -> dict[str, Any]:
        """Return the projected project collection for one status filter."""
        if status not in PROJECT_STATUSES:
            raise AdapterError(AdapterErrorKind.INVALID_ARGUMENT)
        document = self._get(
            f"{self._config.prefix}/projects", [("status", status)]
        )
        return _project_list(document, status)

    def read_project(self, name: str) -> dict[str, Any]:
        """Return the projected detail for one exact project name."""
        if not is_project_name(name):
            raise AdapterError(AdapterErrorKind.INVALID_ARGUMENT)
        segment = quote(name, safe="")
        document = self._get(
            f"{self._config.prefix}/projects/{segment}",
            strict_project_not_found=True,
        )
        content_keys = {"description", "content"} & set(document)
        if len(content_keys) != 1:
            raise _invalid_response()
        result = _project_summary(document)
        if result["name"] != name:
            raise _invalid_response()
        if "content" in document:
            result["content"] = _text(document.get("content"))
        return result

    def _get(
        self,
        route: str,
        query: Sequence[tuple[str, str]] = (),
        *,
        strict_project_not_found: bool = False,
    ) -> dict[str, Any]:
        target = route if not query else f"{route}?{urlencode(query)}"
        with self._response("GET", target) as response:
            if strict_project_not_found and response.status == 404:
                if _media_type(response) != "application/problem+json":
                    raise _invalid_response()
                _require_not_found_problem(
                    self._decode_document(self._read_body(response))
                )
            kind = self._status_kind(response.status)
            if kind is not None:
                raise AdapterError(kind)
            if _media_type(response) != _ACCEPT:
                raise _invalid_response()
            body = self._read_body(response)
        return self._decode_document(body)

    def submit_operation(self, body: bytes) -> tuple[int, str, dict[str, Any]]:
        """POST one operation body to the fixed operations route."""
        with self._response(
            "POST", f"{self._config.prefix}/operations", body=body
        ) as response:
            status = response.status
            media = _media_type(response)
            if not (
                (status == 201 and media == "application/hal+json")
                or (400 <= status <= 599 and media == "application/problem+json")
            ):
                raise _invalid_response()
            document = self._decode_document(self._read_body(response))
        return status, media, document

    @contextlib.contextmanager
    def _response(
        self, method: str, target: str, *, body: bytes | None = None
    ) -> Iterator[http.client.HTTPResponse]:
        try:
            connection = http.client.HTTPSConnection(
                self._config.host,
                self._config.port,
                timeout=_TIMEOUT_SECONDS,
                context=ssl.create_default_context(),
            )
        except ssl.SSLError:
            raise AdapterError(AdapterErrorKind.TLS_ERROR) from None
        except OSError:
            raise AdapterError(AdapterErrorKind.TRANSPORT_ERROR) from None
        with contextlib.closing(connection):
            try:
                headers = {
                    "Authorization": f"Bearer {self._config.bearer_token}",
                    "Accept": _ACCEPT,
                }
                if body is None:
                    connection.request(method, target, headers=headers)
                else:
                    headers["Content-Type"] = "application/json"
                    connection.request(method, target, body=body, headers=headers)
                response = connection.getresponse()
            except ssl.SSLError:
                raise AdapterError(AdapterErrorKind.TLS_ERROR) from None
            except TimeoutError:
                raise AdapterError(AdapterErrorKind.TIMEOUT) from None
            except (OSError, http.client.HTTPException):
                raise AdapterError(AdapterErrorKind.TRANSPORT_ERROR) from None
            yield response

    @staticmethod
    def _status_kind(status: int) -> AdapterErrorKind | None:
        if status == 200:
            return None
        if status == 401:
            return AdapterErrorKind.AUTHENTICATION_FAILED
        if status == 403:
            return AdapterErrorKind.ACCESS_DENIED
        if status == 404:
            return AdapterErrorKind.NOT_FOUND
        if 500 <= status <= 599:
            return AdapterErrorKind.UNAVAILABLE
        return AdapterErrorKind.INVALID_RESPONSE

    @staticmethod
    def _read_body(response: http.client.HTTPResponse) -> bytes:
        try:
            body = response.read(_MAX_BODY_BYTES + 1)
        except ssl.SSLError:
            raise AdapterError(AdapterErrorKind.TLS_ERROR) from None
        except TimeoutError:
            raise AdapterError(AdapterErrorKind.TIMEOUT) from None
        except (OSError, http.client.HTTPException):
            raise AdapterError(AdapterErrorKind.TRANSPORT_ERROR) from None
        if len(body) > _MAX_BODY_BYTES:
            raise _invalid_response()
        return body

    @staticmethod
    def _decode_document(body: bytes) -> dict[str, Any]:
        try:
            text = body.decode("utf-8")
        except UnicodeDecodeError:
            raise _invalid_response() from None
        try:
            document = json.loads(
                text,
                object_pairs_hook=_object_without_duplicates,
                parse_constant=_reject_constant,
            )
        except (ValueError, RecursionError):
            raise _invalid_response() from None
        if not isinstance(document, dict):
            raise _invalid_response()
        return document
