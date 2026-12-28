"""Refresh an owner-provisioned Tesla Fleet grant on a single host."""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import stat
from tempfile import NamedTemporaryFile
import time
from urllib.parse import urlencode
from urllib.request import Request, build_opener

from .transport import NoRedirect, ServiceError, read_private, request_json

TOKEN_URL = "https://fleet-auth.prd.vn.cloud.tesla.com/oauth2/v3/token"
BEARER = re.compile(r"[A-Za-z0-9._~+/=-]{1,16384}")


def bearer(value: object) -> str:
    if not isinstance(value, str) or not BEARER.fullmatch(value):
        raise ServiceError("authorization_unavailable")
    return value


class FileToken:
    def __init__(self, path: Path):
        self.path = path

    def access(self) -> str:
        return bearer(read_private(self.path).strip())


class RefreshToken:
    def __init__(self, path: Path, client_id: str):
        self.path = path
        self.client_id = client_id
        self.opener = build_opener(NoRedirect())

    @contextmanager
    def locked(self):
        try:
            parent = self.path.parent.stat()
            if parent.st_uid != os.geteuid() or parent.st_mode & 0o077:
                raise ServiceError("private_file_permissions")
            lock_path = self.path.with_name(self.path.name + ".lock")
            descriptor = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
            with os.fdopen(descriptor, "rb") as lock:
                info = os.fstat(lock.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
                    raise ServiceError("private_file_permissions")
                fcntl.flock(lock, fcntl.LOCK_EX)
                yield
        except OSError:
            raise ServiceError("authorization_store_unavailable") from None

    def access(self, rejected: str | None = None) -> str:
        with self.locked():
            try:
                state = json.loads(read_private(self.path))
            except (ValueError, RecursionError):
                raise ServiceError("authorization_unavailable") from None
            if not isinstance(state, dict):
                raise ServiceError("authorization_unavailable")
            current = state.get("access_token")
            expires = state.get("expires_at", 0)
            if type(expires) is not int:
                raise ServiceError("authorization_unavailable")
            if current is not None and current != rejected and expires > time.time() + 60:
                return bearer(current)

            form = urlencode({"grant_type": "refresh_token", "client_id": self.client_id,
                              "refresh_token": bearer(state.get("refresh_token"))})
            request = Request(TOKEN_URL, data=form.encode("ascii"), method="POST",
                              headers={"Content-Type": "application/x-www-form-urlencoded",
                                       "Accept": "application/json"})
            issued_at = int(time.time())
            response = request_json(self.opener, request, {
                400: "authorization_unavailable", 401: "authorization_unavailable",
                403: "access_denied", 429: "rate_limited",
            })
            access = bearer(response.get("access_token"))
            refresh = bearer(response.get("refresh_token"))
            lifetime = response.get("expires_in")
            if type(lifetime) is not int or lifetime <= 0:
                raise ServiceError("invalid_provider_response")
            self.save({"access_token": access, "refresh_token": refresh,
                       "expires_at": issued_at + lifetime})
            return access

    def save(self, state: dict):
        temporary = None
        try:
            with NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.path.parent,
                                    prefix=".oauth-", delete=False) as handle:
                temporary = Path(handle.name)
                json.dump(state, handle)
                handle.flush()
                os.fsync(handle.fileno())
            temporary.replace(self.path)
            directory = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
