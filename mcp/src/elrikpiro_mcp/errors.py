"""Fixed, credential-safe error categories for the adapter."""

from __future__ import annotations

from enum import Enum


class AdapterErrorKind(Enum):
    """Stable failure categories; messages never interpolate request data."""

    CONFIG_MISSING = "The configuration file could not be found."
    CONFIG_INVALID = "The configuration file is invalid."
    INVALID_ARGUMENT = "The tool arguments are invalid."
    AUTHENTICATION_FAILED = "Authentication with the task service failed."
    ACCESS_DENIED = "The task service denied access."
    NOT_FOUND = "The requested resource was not found."
    ALREADY_EXISTS = "A project with that name already exists."
    UNAVAILABLE = "The task service is unavailable."
    INVALID_RESPONSE = "The task service returned an invalid response."
    TIMEOUT = "The request to the task service timed out."
    TLS_ERROR = "The secure connection to the task service failed."
    TRANSPORT_ERROR = "The request to the task service could not be completed."


class AdapterError(Exception):
    """Expected adapter failure; str() always yields a fixed safe message."""

    def __init__(self, kind: AdapterErrorKind) -> None:
        if not isinstance(kind, AdapterErrorKind):
            raise TypeError("AdapterError requires an AdapterErrorKind")
        super().__init__(kind.value)
        self.kind = kind
