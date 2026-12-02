"""Validation coverage for the env.yml loader."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from elrikpiro_mcp.config import Config, load_config
from elrikpiro_mcp.errors import AdapterError, AdapterErrorKind

VALID = "base_url: https://tasks.example.com/api/v1\nbearer_token: s3cret-token\n"


def _write(directory: Path, content: str | bytes, name: str = "env.yml") -> Path:
    path = directory / name
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")
    return path


def _load(content: str | bytes) -> Config:
    with tempfile.TemporaryDirectory() as directory:
        return load_config(_write(Path(directory), content))


def _kind(content: str | bytes) -> AdapterErrorKind:
    try:
        _load(content)
    except AdapterError as error:
        return error.kind
    raise AssertionError("expected AdapterError")


def _url_config(url: str) -> Config:
    return _load(f"base_url: {url}\nbearer_token: tok\n")


class ConfigLoadTest(unittest.TestCase):
    def test_valid_minimal_config(self) -> None:
        config = _load(VALID)
        self.assertEqual(config.host, "tasks.example.com")
        self.assertIsNone(config.port)
        self.assertEqual(config.prefix, "/api/v1")
        self.assertEqual(config.bearer_token, "s3cret-token")
        self.assertNotIn("s3cret-token", repr(config))

    def test_proxy_prefix_and_port(self) -> None:
        config = _load(
            "base_url: https://127.0.0.1:8443/mount/manager/api/v1/\n"
            "bearer_token: tok\n"
        )
        self.assertEqual(config.host, "127.0.0.1")
        self.assertEqual(config.port, 8443)
        self.assertEqual(config.prefix, "/mount/manager/api/v1")

    def test_single_trailing_slash_is_normalized(self) -> None:
        config = _load(
            "base_url: https://host.example/api/v1/\nbearer_token: tok\n"
        )
        self.assertEqual(config.prefix, "/api/v1")

    def test_missing_file_is_missing_kind(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(AdapterError) as captured:
                load_config(Path(directory) / "env.yml")
        self.assertIs(captured.exception.kind, AdapterErrorKind.CONFIG_MISSING)

    def test_directory_path_is_invalid(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(AdapterError) as captured:
                load_config(Path(directory))
        self.assertIs(captured.exception.kind, AdapterErrorKind.CONFIG_INVALID)

    def test_oversized_file_is_invalid(self) -> None:
        padding = "#" + "x" * (16 * 1024)
        self.assertIs(
            _kind(f"{VALID}{padding}\n"), AdapterErrorKind.CONFIG_INVALID
        )

    def test_malformed_yaml_is_invalid(self) -> None:
        self.assertIs(_kind("base_url: [unclosed\n"), AdapterErrorKind.CONFIG_INVALID)

    def test_duplicate_keys_are_invalid(self) -> None:
        self.assertIs(
            _kind("base_url: https://a.example/api/v1\n"
                  "base_url: https://b.example/api/v1\n"
                  "bearer_token: tok\n"),
            AdapterErrorKind.CONFIG_INVALID,
        )

    def test_non_map_documents_are_invalid(self) -> None:
        for content in ("", "- just\n- a\n- list\n", "a plain string\n", "42\n"):
            with self.subTest(content=content):
                self.assertIs(_kind(content), AdapterErrorKind.CONFIG_INVALID)

    def test_unknown_or_missing_keys_are_invalid(self) -> None:
        self.assertIs(
            _kind("base_url: https://a.example/api/v1\n"),
            AdapterErrorKind.CONFIG_INVALID,
        )
        self.assertIs(
            _kind("base_url: https://a.example/api/v1\n"
                  "bearer_token: tok\nextra: nope\n"),
            AdapterErrorKind.CONFIG_INVALID,
        )

    def test_empty_values_are_invalid(self) -> None:
        self.assertIs(
            _kind("base_url: ''\nbearer_token: tok\n"),
            AdapterErrorKind.CONFIG_INVALID,
        )
        self.assertIs(
            _kind("base_url: https://a.example/api/v1\nbearer_token: ''\n"),
            AdapterErrorKind.CONFIG_INVALID,
        )

    def test_token_must_be_printable_nonspace_ascii(self) -> None:
        for token in ("has space", "tab\there", "caf\u00e9"):
            with self.subTest(token=token):
                self.assertIs(
                    _kind(f"base_url: https://a.example/api/v1\nbearer_token: {token}\n"),
                    AdapterErrorKind.CONFIG_INVALID,
                )
        self.assertIs(
            _kind("base_url: https://a.example/api/v1\nbearer_token:\n"),
            AdapterErrorKind.CONFIG_INVALID,
        )


class ConfigUrlTest(unittest.TestCase):
    def _url_kind(self, url: str) -> AdapterErrorKind:
        return _kind(f"base_url: {url}\nbearer_token: tok\n")

    def test_valid_hosts(self) -> None:
        for url in (
            "https://example.com/api/v1",
            "https://EXAMPLE.com/api/v1",
            "https://127.0.0.1/api/v1",
            "https://[::1]/api/v1",
            "https://a-b.example-domain.co.uk/deep/prefix/api/v1",
            "https://single-label/api/v1",
            "https://under-score.example/api/v1",
        ):
            with self.subTest(url=url):
                self.assertIsNone(_url_config(url).port)

    def test_scheme_must_be_https(self) -> None:
        for url in (
            "http://example.com/api/v1",
            "ftp://example.com/api/v1",
            "//example.com/api/v1",
            "example.com/api/v1",
        ):
            with self.subTest(url=url):
                self.assertIs(self._url_kind(url), AdapterErrorKind.CONFIG_INVALID)

    def test_userinfo_query_fragment_backslash_rejected(self) -> None:
        for url in (
            "https://user@example.com/api/v1",
            "https://user:pass@example.com/api/v1",
            "https://example.com/api/v1?x=1",
            "https://example.com/api/v1#frag",
            "https://example.com\\api/v1",
            "https://example.com/api/v1\\",
        ):
            with self.subTest(url=url):
                self.assertIs(self._url_kind(url), AdapterErrorKind.CONFIG_INVALID)

    def test_whitespace_and_controls_rejected(self) -> None:
        for url in (
            '" https://example.com/api/v1"',
            '"https://example.com/api/v1 "',
            "https://example.com /api/v1",
            "https://example.com/api\tv1",
            "https://example.com/api\x01v1",
        ):
            with self.subTest(url=url):
                self.assertIs(self._url_kind(url), AdapterErrorKind.CONFIG_INVALID)

    def test_ports(self) -> None:
        self.assertEqual(_url_config("https://example.com:8443/api/v1").port, 8443)
        for url in (
            "https://example.com:0/api/v1",
            "https://example.com:65536/api/v1",
            "https://example.com:abc/api/v1",
            "https://example.com:/api/v1",
        ):
            with self.subTest(url=url):
                self.assertIs(self._url_kind(url), AdapterErrorKind.CONFIG_INVALID)

    def test_host_validation(self) -> None:
        for url in (
            "https://ex\u00e4mple.com/api/v1",
            "https://-bad.example/api/v1",
            "https://bad-.example/api/v1",
            "https://double..dot/api/v1",
            "https://.leading/api/v1",
            "https://trailing./api/v1",
            "https:///api/v1",
        ):
            with self.subTest(url=url):
                self.assertIs(self._url_kind(url), AdapterErrorKind.CONFIG_INVALID)

    def test_path_validation(self) -> None:
        for url in (
            "https://example.com",
            "https://example.com/",
            "https://example.com/api",
            "https://example.com/v1",
            "https://example.com/api/v2",
            "https://example.com/api/v1/extra",
            "https://example.com//api/v1",
            "https://example.com/api//v1",
            "https://example.com/api/v1//",
            "https://example.com/a/../api/v1",
            "https://example.com/a/./api/v1",
            "https://example.com/a b/api/v1",
            "https://example.com/api/v1;x/api/v1",
        ):
            with self.subTest(url=url):
                self.assertIs(self._url_kind(url), AdapterErrorKind.CONFIG_INVALID)

    def test_path_rejects_percent_encoding(self) -> None:
        self.assertIs(
            self._url_kind("https://example.com/%61pi/v1"),
            AdapterErrorKind.CONFIG_INVALID,
        )

    def test_malformed_bracketed_host_rejected(self) -> None:
        for url in (
            "https://[::1]garbage/api/v1",
            "https://[::1]x/api/v1",
            "https://[::1]garbage:443/api/v1",
            "https://[::1]]/api/v1",
            "https://[[::1]/api/v1",
        ):
            with self.subTest(url=url):
                self.assertIs(self._url_kind(url), AdapterErrorKind.CONFIG_INVALID)

    def test_scoped_and_percent_hosts_rejected(self) -> None:
        for url in (
            "https://[fe80::1%25eth0]/api/v1",
            "https://[::1%25eth0]/api/v1",
            "https://%65xample.com/api/v1",
        ):
            with self.subTest(url=url):
                self.assertIs(self._url_kind(url), AdapterErrorKind.CONFIG_INVALID)


if __name__ == "__main__":
    unittest.main()
