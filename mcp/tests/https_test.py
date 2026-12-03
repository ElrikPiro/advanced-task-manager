"""Loopback HTTPS coverage using throwaway OpenSSL certificates."""

from __future__ import annotations

import json
import os
import shutil
import ssl
import subprocess
import tempfile
import threading
import unittest
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from unittest import mock

from elrikpiro_mcp.config import Config
from elrikpiro_mcp.errors import AdapterError, AdapterErrorKind
from elrikpiro_mcp.operations import (
    complete_operation,
    create_operation,
    edit_operation,
    submit_task_operation,
)
from elrikpiro_mcp.rest import RestClient

OPENSSL = shutil.which("openssl")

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
    "heuristicValue": 1.5,
}

AGENDA = {
    "day": "2026-10-04",
    "timeZone": "Europe/Madrid",
    "_embedded": {
        "activeUrgentTasks": [TASK],
        "plannedUrgentTasks": [],
        "plannedTasksByDate": {},
        "otherTasks": [],
    },
}

SEARCH = {
    "total": 1,
    "page": 1,
    "pageSize": 5,
    "totalPages": 1,
    "_embedded": {"tasks": [TASK]},
}


def _receipt_body(request_body: bytes, value: dict) -> bytes:
    """Build a 201 operation receipt document echoing the request identity."""
    operation = json.loads(request_body)
    document = {
        "id": operation["id"],
        "type": operation["type"],
        "target": operation["target"],
        "status": "succeeded",
        "failure": None,
        "result": {
            "type": operation["type"],
            "target": operation["target"],
            "affectedIds": [value["id"]],
            "effectsState": "complete",
            "value": value,
        },
    }
    return json.dumps(document).encode()


def _problem_body(
    status: int, code: str, *, operation_id: str | None = "self"
) -> tuple[int, dict[str, str], bytes]:
    document: dict[str, Any] = {
        "type": f"urn:elrikpiro:problem:{code}",
        "title": "Request failed",
        "status": status,
        "detail": "The request could not be completed",
        "instance": "/api/v1/operations",
        "code": code,
        "requestId": "req-1",
        "effectsState": "none",
    }
    if operation_id == "self":
        document["operationId"] = "filled-by-handler"
    elif operation_id is not None:
        document["operationId"] = operation_id
    return (
        status,
        {"Content-Type": "application/problem+json"},
        json.dumps(document).encode(),
    )


def _json(body: Any) -> tuple[int, dict[str, str], bytes]:
    return 200, {"Content-Type": "application/hal+json"}, json.dumps(body).encode()


class _Handler(BaseHTTPRequestHandler):
    def _handle(self) -> None:
        site: _Site = self.server.site  # type: ignore[attr-defined]
        received = b""
        length = self.headers.get("Content-Length")
        if length is not None:
            try:
                size = int(length)
            except ValueError:
                size = -1
            if 0 <= size <= 2 * 1024 * 1024:
                received = self.rfile.read(size)
        site.requests.append(
            {
                "method": self.command,
                "path": self.path,
                "headers": {k.lower(): v for k, v in self.headers.items()},
                "body": received,
            }
        )
        status, headers, body = site.handler(self.command, self.path)
        if status is None:
            # Simulate a lost reply: the handler already ran, then the
            # connection closes without any response bytes.
            self.close_connection = True
            return
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = _handle
    do_CONNECT = _handle
    do_POST = _handle

    def log_message(self, format: str, *args: Any) -> None:
        pass


class _Site:
    """One-shot loopback HTTP(S) server recording every request."""

    def __init__(self, context: ssl.SSLContext | None = None) -> None:
        self.requests: list[dict[str, Any]] = []
        self.handler: Callable[
            [str, str], tuple[int | None, dict[str, str], bytes]
        ] = lambda method, path: (404, {}, b"")
        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._httpd.site = self  # type: ignore[attr-defined]
        if context is not None:
            self._httpd.socket = context.wrap_socket(
                self._httpd.socket, server_side=True
            )
        self._thread = threading.Thread(
            target=self._httpd.serve_forever, daemon=True
        )
        self._thread.start()

    @property
    def port(self) -> int:
        return int(self._httpd.server_address[1])

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=5)


@unittest.skipUnless(OPENSSL, "the openssl CLI is required for TLS fixtures")
class LoopbackHttpsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls._tmp.cleanup)
        root = Path(cls._tmp.name)
        ca_exts = (
            "-addext", "basicConstraints=critical,CA:TRUE",
            "-addext", "keyUsage=critical,keyCertSign,cRLSign",
            "-addext", "subjectKeyIdentifier=hash",
        )
        cls._run_openssl(root, "req", "-x509", "-newkey", "rsa:2048",
                         "-keyout", "ca.key", "-out", "ca.crt", "-days", "2",
                         "-nodes", "-subj", "/CN=elrikpiro-loopback-ca",
                         *ca_exts)
        cls._run_openssl(root, "req", "-x509", "-newkey", "rsa:2048",
                         "-keyout", "other-ca.key", "-out", "other-ca.crt",
                         "-days", "2", "-nodes", "-subj", "/CN=other-ca",
                         *ca_exts)
        cls._run_openssl(root, "req", "-newkey", "rsa:2048",
                         "-keyout", "server.key", "-out", "server.csr",
                         "-nodes", "-subj", "/CN=localhost")
        # A dNSName SAN disables the CN fallback in OpenSSL's hostname check,
        # so "localhost" cannot match through the subject CN.
        (root / "san.ext").write_text(
            "subjectAltName=IP:127.0.0.1,DNS:unrelated.example.com\n"
        )
        cls._run_openssl(root, "x509", "-req", "-in", "server.csr",
                         "-CA", "ca.crt", "-CAkey", "ca.key",
                         "-CAcreateserial", "-out", "server.crt", "-days", "2",
                         "-extfile", "san.ext")
        cls.ca_crt = root / "ca.crt"
        cls.other_ca_crt = root / "other-ca.crt"
        cls.server_crt = root / "server.crt"
        cls.server_key = root / "server.key"

    @staticmethod
    def _run_openssl(root: Path, *args: str) -> None:
        subprocess.run(
            [OPENSSL, *args],
            check=True,
            capture_output=True,
            cwd=root,
        )

    def setUp(self) -> None:
        self._env_keys = (
            "SSL_CERT_FILE",
            "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
            "http_proxy", "https_proxy", "all_proxy",
        )
        self._saved_env = {key: os.environ.get(key) for key in self._env_keys}
        self.addCleanup(self._restore_env)
        self._sites: list[_Site] = []
        self.addCleanup(self._close_sites)

    def _restore_env(self) -> None:
        for key, value in self._saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def _close_sites(self) -> None:
        for site in self._sites:
            site.close()

    def _tls_context(self) -> ssl.SSLContext:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(self.server_crt, self.server_key)
        return context

    def _tls_site(self) -> _Site:
        site = _Site(self._tls_context())
        self._sites.append(site)
        return site

    def _client(self, host: str, port: int) -> RestClient:
        return RestClient(Config(host, port, "/api/v1", "test-token"))

    def test_trusted_certificate_allows_reads(self) -> None:
        site = self._tls_site()
        site.handler = lambda method, path: _json(AGENDA)
        with mock.patch.dict(os.environ, {"SSL_CERT_FILE": str(self.ca_crt)}):
            result = self._client("127.0.0.1", site.port).agenda("2026-10-04")
        self.assertEqual(result["day"], "2026-10-04")
        self.assertEqual(len(result["activeUrgentTasks"]), 1)
        self.assertEqual(len(site.requests), 1)
        request = site.requests[0]
        self.assertEqual(request["method"], "GET")
        self.assertEqual(request["path"], "/api/v1/agenda?day=2026-10-04")
        self.assertEqual(
            request["headers"].get("authorization"), "Bearer test-token"
        )
        self.assertEqual(
            request["headers"].get("accept"), "application/hal+json"
        )

    def test_search_and_read_over_tls(self) -> None:
        site = self._tls_site()

        def respond(method: str, path: str):
            if "?" in path:
                return _json(SEARCH)
            if path.endswith("/tasks/task-1"):
                return _json(TASK)
            return 404, {}, b""

        site.handler = respond
        with mock.patch.dict(os.environ, {"SSL_CERT_FILE": str(self.ca_crt)}):
            client = self._client("127.0.0.1", site.port)
            found = client.search_tasks(["marker"], page=1, page_size=5)
            detail = client.read_task("task-1")
        self.assertEqual(found["total"], 1)
        self.assertEqual(found["tasks"][0]["id"], "task-1")
        self.assertEqual(detail["id"], "task-1")
        self.assertEqual(detail["timeZone"], "Europe/Madrid")
        paths = [request["path"] for request in site.requests]
        self.assertIn("/api/v1/tasks?search=marker&page=1&pageSize=5", paths)
        self.assertIn("/api/v1/tasks/task-1", paths)
        self.assertTrue(all(request["method"] == "GET" for request in site.requests))

    def test_untrusted_certificate_rejected(self) -> None:
        site = self._tls_site()
        site.handler = lambda method, path: _json(AGENDA)
        with mock.patch.dict(
            os.environ, {"SSL_CERT_FILE": str(self.other_ca_crt)}
        ):
            with self.assertRaises(AdapterError) as captured:
                self._client("127.0.0.1", site.port).agenda()
        self.assertIs(captured.exception.kind, AdapterErrorKind.TLS_ERROR)
        self.assertEqual(site.requests, [])

    def test_hostname_mismatch_rejected(self) -> None:
        site = self._tls_site()
        site.handler = lambda method, path: _json(AGENDA)
        # The certificate's only DNS SAN is unrelated.example.com; connecting
        # as "localhost" must fail hostname verification even though the CA
        # is trusted and the IP SAN would match a 127.0.0.1 connection.
        with mock.patch.dict(os.environ, {"SSL_CERT_FILE": str(self.ca_crt)}):
            with self.assertRaises(AdapterError) as captured:
                self._client("localhost", site.port).agenda()
        self.assertIs(captured.exception.kind, AdapterErrorKind.TLS_ERROR)
        self.assertEqual(site.requests, [])

    def test_redirect_is_not_followed(self) -> None:
        sink = _Site(self._tls_context())
        self._sites.append(sink)
        sink.handler = lambda method, path: _json(AGENDA)
        origin = self._tls_site()
        location = f"https://127.0.0.1:{sink.port}/api/v1/agenda"
        origin.handler = lambda method, path: (
            302,
            {"Location": location},
            b"",
        )
        with mock.patch.dict(os.environ, {"SSL_CERT_FILE": str(self.ca_crt)}):
            with self.assertRaises(AdapterError) as captured:
                self._client("127.0.0.1", origin.port).agenda()
        self.assertIs(captured.exception.kind, AdapterErrorKind.INVALID_RESPONSE)
        self.assertEqual(len(origin.requests), 1)
        self.assertEqual(sink.requests, [])

    def test_ambient_proxy_settings_are_ignored(self) -> None:
        sink = _Site()  # plain HTTP; a proxy-aware client would hit this
        self._sites.append(sink)
        site = self._tls_site()
        site.handler = lambda method, path: _json(AGENDA)
        proxy = f"http://127.0.0.1:{sink.port}"
        env = {
            "SSL_CERT_FILE": str(self.ca_crt),
            "HTTP_PROXY": proxy,
            "HTTPS_PROXY": proxy,
            "ALL_PROXY": proxy,
            "http_proxy": proxy,
            "https_proxy": proxy,
            "all_proxy": proxy,
        }
        with mock.patch.dict(os.environ, env):
            result = self._client("127.0.0.1", site.port).agenda()
        self.assertEqual(result["day"], "2026-10-04")
        self.assertEqual(sink.requests, [])
        self.assertEqual(len(site.requests), 1)

    def test_error_status_never_relays_body(self) -> None:
        sentinel = "S3NT1NEL-B0DY-MU5T-N0T-1EAK"
        site = self._tls_site()
        for status, kind in (
            (503, AdapterErrorKind.UNAVAILABLE),
            (401, AdapterErrorKind.AUTHENTICATION_FAILED),
        ):
            with self.subTest(status=status):
                site.handler = lambda method, path: (
                    status,
                    {"Content-Type": "application/problem+json"},
                    sentinel.encode(),
                )
                with mock.patch.dict(
                    os.environ, {"SSL_CERT_FILE": str(self.ca_crt)}
                ):
                    with self.assertRaises(AdapterError) as captured:
                        self._client("127.0.0.1", site.port).agenda()
                self.assertIs(captured.exception.kind, kind)
                self.assertNotIn(sentinel, str(captured.exception))

    def test_submit_operation_posts_exact_request_over_tls(self) -> None:
        site = self._tls_site()
        created = dict(TASK, id="task-new", description="buy milk")

        def respond(method: str, path: str):
            if method == "POST" and path == "/api/v1/operations":
                return (
                    201,
                    {"Content-Type": "application/hal+json"},
                    _receipt_body(site.requests[-1]["body"], created),
                )
            return 404, {}, b""

        site.handler = respond
        operation = create_operation({"description": "  buy milk  "})
        with mock.patch.dict(os.environ, {"SSL_CERT_FILE": str(self.ca_crt)}):
            result = submit_task_operation(
                self._client("127.0.0.1", site.port), operation
            )
        self.assertEqual(result["outcome"], "succeeded")
        self.assertEqual(result["taskId"], "task-new")
        self.assertEqual(len(site.requests), 1)
        request = site.requests[0]
        self.assertEqual(request["method"], "POST")
        self.assertEqual(request["path"], "/api/v1/operations")
        self.assertEqual(
            request["headers"].get("authorization"), "Bearer test-token"
        )
        self.assertEqual(
            request["headers"].get("accept"), "application/hal+json"
        )
        self.assertEqual(
            request["headers"].get("content-type"), "application/json"
        )
        body = json.loads(request["body"])
        uuid.UUID(body["id"])
        self.assertEqual(body["type"], "create-task")
        self.assertEqual(body["target"], {"kind": "tasks"})
        self.assertEqual(
            body["parameters"], {"description": "buy milk"}
        )

    def test_edit_and_complete_use_exact_id_resolution(self) -> None:
        site = self._tls_site()

        def respond(method: str, path: str):
            if method == "GET" and path == "/api/v1/tasks/task-1":
                return _json(TASK)
            if method == "POST" and path == "/api/v1/operations":
                operation = json.loads(site.requests[-1]["body"])
                value = dict(
                    TASK,
                    status=(
                        "completed"
                        if operation["type"] == "complete-task"
                        else "open"
                    ),
                )
                document = {
                    "id": operation["id"],
                    "type": operation["type"],
                    "target": operation["target"],
                    "status": "succeeded",
                    "failure": None,
                    "result": {
                        "type": operation["type"],
                        "target": operation["target"],
                        "affectedIds": [value["id"]],
                        "effectsState": "complete",
                        "value": value,
                    },
                }
                return (
                    201,
                    {"Content-Type": "application/hal+json"},
                    json.dumps(document).encode(),
                )
            return 404, {}, b""

        site.handler = respond
        with mock.patch.dict(os.environ, {"SSL_CERT_FILE": str(self.ca_crt)}):
            client = self._client("127.0.0.1", site.port)
            edited = submit_task_operation(
                client,
                edit_operation(
                    "task-1",
                    {"changes": {"description": "renamed"}},
                ),
            )
            completed = submit_task_operation(
                client, complete_operation("task-1")
            )
        self.assertEqual(edited["outcome"], "succeeded")
        self.assertEqual(completed["outcome"], "succeeded")
        self.assertEqual(completed["taskId"], "task-1")
        methods = [(r["method"], r["path"]) for r in site.requests]
        self.assertEqual(
            methods,
            [
                ("GET", "/api/v1/tasks/task-1"),
                ("POST", "/api/v1/operations"),
                ("GET", "/api/v1/tasks/task-1"),
                ("POST", "/api/v1/operations"),
            ],
        )
        edit_body = json.loads(site.requests[1]["body"])
        self.assertEqual(edit_body["type"], "edit-task")
        self.assertEqual(
            edit_body["target"], {"kind": "task", "id": "task-1"}
        )
        self.assertEqual(
            edit_body["parameters"],
            {"changes": {"description": "renamed"}},
        )
        complete_body = json.loads(site.requests[3]["body"])
        self.assertEqual(complete_body["type"], "complete-task")
        self.assertEqual(complete_body["parameters"], {})

    def test_missing_task_refuses_before_any_post(self) -> None:
        site = self._tls_site()
        site.handler = lambda method, path: (
            404,
            {"Content-Type": "application/problem+json"},
            _problem_body(404, "not-found", operation_id=None)[2],
        )
        with mock.patch.dict(os.environ, {"SSL_CERT_FILE": str(self.ca_crt)}):
            with self.assertRaises(AdapterError) as captured:
                submit_task_operation(
                    self._client("127.0.0.1", site.port),
                    edit_operation("task-gone", {"changes": {"description": "x"}}),
                )
        self.assertIs(captured.exception.kind, AdapterErrorKind.NOT_FOUND)
        self.assertTrue(
            all(r["method"] == "GET" for r in site.requests)
        )

    def test_dropped_response_still_uncertain_and_state_applied(
        self,
    ) -> None:
        site = self._tls_site()
        applied: dict[str, Any] = {}

        def respond(method: str, path: str):
            if method == "POST" and path == "/api/v1/operations":
                operation = json.loads(site.requests[-1]["body"])
                applied["task"] = dict(
                    TASK,
                    id="task-new",
                    description=operation["parameters"]["description"],
                )
                return None, {}, b""
            if method == "GET" and path == "/api/v1/tasks/task-new":
                if "task" in applied:
                    return _json(applied["task"])
                return 404, {}, b""
            return 404, {}, b""

        site.handler = respond
        with mock.patch.dict(os.environ, {"SSL_CERT_FILE": str(self.ca_crt)}):
            client = self._client("127.0.0.1", site.port)
            result = submit_task_operation(
                client, create_operation({"description": "applied anyway"})
            )
            detail = client.read_task("task-new")
        self.assertEqual(result["outcome"], "uncertain")
        self.assertEqual(result["effectsState"], "unknown")
        self.assertEqual(
            len([r for r in site.requests if r["method"] == "POST"]), 1
        )
        self.assertEqual(detail["description"], "applied anyway")

    def test_problem_response_maps_to_safe_outcome(self) -> None:
        site = self._tls_site()

        def respond(method: str, path: str):
            if method == "POST" and path == "/api/v1/operations":
                status, headers, body = _problem_body(
                    400, "invalid-field"
                )
                document = json.loads(body)
                document["operationId"] = json.loads(
                    site.requests[-1]["body"]
                )["id"]
                return status, headers, json.dumps(document).encode()
            return 404, {}, b""

        site.handler = respond
        with mock.patch.dict(os.environ, {"SSL_CERT_FILE": str(self.ca_crt)}):
            result = submit_task_operation(
                self._client("127.0.0.1", site.port),
                create_operation({"description": "x"}),
            )
        self.assertEqual(result["outcome"], "rejected")
        self.assertEqual(result["effectsState"], "none")
        self.assertEqual(result["category"], "invalid-request")
        self.assertEqual(
            result["message"], "The task service reported no effects."
        )

    def test_redirect_cannot_forward_credentials(self) -> None:
        sink = self._tls_site()
        sink.handler = lambda method, path: _json(AGENDA)
        origin = self._tls_site()
        origin.handler = lambda method, path: (
            307,
            {"Location": f"https://127.0.0.1:{sink.port}/api/v1/operations"},
            b"",
        )
        with mock.patch.dict(os.environ, {"SSL_CERT_FILE": str(self.ca_crt)}):
            result = submit_task_operation(
                self._client("127.0.0.1", origin.port),
                create_operation({"description": "x"}),
            )
        self.assertEqual(result["outcome"], "uncertain")
        self.assertEqual(len(origin.requests), 1)
        self.assertEqual(sink.requests, [])


if __name__ == "__main__":
    unittest.main()
