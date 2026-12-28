"""Shared bounded HTTPS requests and private file access."""
import http.client
import json
import os
from pathlib import Path
import stat
from decimal import Decimal
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler

MAX_BODY = 1024 * 1024
MAX_PRIVATE_FILE = 65_536


class ServiceError(Exception):
    """A stable error safe to show to callers."""

    def __init__(self, code: str, *, field: str | None = None):
        super().__init__(code)
        self.field = field

    def as_result(self) -> dict:
        result = {"schema_version": 1, "error": str(self)}
        if self.field is not None:
            # Only fixed schema paths, never provider keys or values.
            result["field"] = self.field
        return result


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def read_private(path: Path) -> str:
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(descriptor, "rb") as source:
            info = os.fstat(source.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or info.st_mode & 0o077):
                raise ServiceError("private_file_permissions")
            content = source.read(MAX_PRIVATE_FILE + 1)
            if len(content) > MAX_PRIVATE_FILE:
                raise ServiceError("private_file_too_large")
            return content.decode("utf-8")
    except (OSError, UnicodeError):
        raise ServiceError("configuration_unavailable") from None


def request_json(opener, request, errors: dict[int, str]) -> dict:
    try:
        with opener.open(request, timeout=8) as response:
            body = response.read(MAX_BODY + 1)
        if len(body) > MAX_BODY:
            raise ServiceError("response_too_large")
        payload = json.loads(body, parse_float=Decimal)
    except HTTPError as error:
        error.close()
        raise ServiceError(errors.get(error.code, "provider_unavailable")) from None
    except (URLError, OSError, http.client.HTTPException):
        raise ServiceError("provider_unavailable") from None
    except (ValueError, RecursionError):
        raise ServiceError("invalid_provider_response") from None
    if not isinstance(payload, dict):
        raise ServiceError("invalid_provider_response")
    return payload
