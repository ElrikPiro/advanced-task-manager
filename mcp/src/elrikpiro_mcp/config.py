"""Strict loading of the sibling env.yml configuration file."""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

import yaml

from .errors import AdapterError, AdapterErrorKind

_MAX_CONFIG_BYTES = 16 * 1024
_REQUIRED_KEYS = frozenset({"base_url", "bearer_token"})
_PATH_SEGMENT = re.compile(r"[A-Za-z0-9._~-]+")
_DNS_LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")
_NETLOC = re.compile(r"(?:\[[^\[\]]+\]|[^:\[\]]+)(?::[0-9]+)?")
_API_SUFFIX = ("api", "v1")


@dataclass(frozen=True)
class Config:
    """Validated connection settings; the token is excluded from repr."""

    host: str
    port: int | None
    prefix: str
    bearer_token: str = field(repr=False)


def _construct_mapping(loader: yaml.Loader, node: yaml.Node, deep: bool = False) -> dict:
    if not isinstance(node, yaml.MappingNode):
        return yaml.constructor.SafeConstructor.construct_mapping(loader, node, deep=deep)
    loader.flatten_mapping(node)
    mapping: dict = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=True)
        try:
            hash(key)
        except TypeError as error:
            raise yaml.constructor.ConstructorError(
                "while constructing a mapping",
                node.start_mark,
                "found unacceptable key",
                key_node.start_mark,
            ) from error
        if key in mapping:
            raise yaml.constructor.ConstructorError(
                "while constructing a mapping",
                node.start_mark,
                "duplicate key",
                key_node.start_mark,
            )
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


class _StrictSafeLoader(yaml.SafeLoader):
    """SafeLoader that rejects duplicate mapping keys."""


_StrictSafeLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping
)


def _invalid() -> AdapterError:
    return AdapterError(AdapterErrorKind.CONFIG_INVALID)


def _validate_host(hostname: str) -> str:
    if "%" in hostname:
        raise _invalid()
    try:
        ipaddress.ip_address(hostname)
        return hostname
    except ValueError:
        pass
    if not hostname.isascii() or len(hostname) > 253:
        raise _invalid()
    labels = hostname.split(".")
    if any(_DNS_LABEL.fullmatch(label) is None for label in labels):
        raise _invalid()
    return hostname


def _validate_path(path: str) -> str:
    if not path.startswith("/"):
        raise _invalid()
    if path.endswith("/"):
        path = path[:-1]
    segments = path.split("/")[1:]
    if not segments:
        raise _invalid()
    for segment in segments:
        if _PATH_SEGMENT.fullmatch(segment) is None:
            raise _invalid()
        if set(segment) == {"."}:
            raise _invalid()
    if tuple(segments[-2:]) != _API_SUFFIX:
        raise _invalid()
    return "/" + "/".join(segments)


def _parse_base_url(value: str) -> tuple[str, int | None, str]:
    if not value or any(not "!" <= char <= "~" for char in value):
        raise _invalid()
    if "\\" in value or "?" in value or "#" in value:
        raise _invalid()
    try:
        parts = urlsplit(value)
        port = parts.port
        hostname = parts.hostname
    except ValueError:
        raise _invalid() from None
    if parts.scheme.lower() != "https":
        raise _invalid()
    if parts.username is not None or parts.password is not None:
        raise _invalid()
    if not hostname or parts.netloc.endswith(":"):
        raise _invalid()
    if _NETLOC.fullmatch(parts.netloc) is None:
        raise _invalid()
    if port is not None and not 1 <= port <= 65535:
        raise _invalid()
    host = _validate_host(hostname)
    prefix = _validate_path(parts.path)
    return host, port, prefix


def load_config(path: Path) -> Config:
    """Load and validate env.yml, raising AdapterError on any problem."""
    try:
        with path.open("rb") as stream:
            payload = stream.read(_MAX_CONFIG_BYTES + 1)
    except (FileNotFoundError, NotADirectoryError):
        raise AdapterError(AdapterErrorKind.CONFIG_MISSING) from None
    except OSError:
        raise _invalid() from None
    if len(payload) > _MAX_CONFIG_BYTES:
        raise _invalid()
    try:
        document = yaml.load(payload, Loader=_StrictSafeLoader)
    except (yaml.YAMLError, UnicodeDecodeError, RecursionError):
        raise _invalid() from None
    if not isinstance(document, dict) or set(document) != _REQUIRED_KEYS:
        raise _invalid()
    base_url = document["base_url"]
    token = document["bearer_token"]
    if not isinstance(base_url, str) or not base_url:
        raise _invalid()
    if not isinstance(token, str) or not token or not re.fullmatch(r"[!-~]+", token):
        raise _invalid()
    host, port, prefix = _parse_base_url(base_url)
    return Config(host=host, port=port, prefix=prefix, bearer_token=token)
