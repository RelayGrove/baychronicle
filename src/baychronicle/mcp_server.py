"""Stdio and private loopback HTTP tools backed by the CLI service."""
import asyncio
from contextvars import ContextVar
from hashlib import sha256
import json
from pathlib import Path
import re
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from starlette.responses import Response
import uvicorn

from .catalog import capabilities
from .cli import parser
from .project_policy import PROJECT, unique_keys
from .service import load_service
from .transport import ServiceError, read_private

CALLER = ContextVar("caller", default=None)
CALLER_NAME = re.compile(r"[a-zA-Z0-9_-]{1,64}")
TOKEN_DIGEST = re.compile(r"[a-f0-9]{64}")
READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False,
                            idempotentHint=True, openWorldHint=True)
TUNNEL = "chatgpt-baychronicle"
PROJECT_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")


def load_callers(path: Path) -> dict[str, tuple[str, str]]:
    entries = json.loads(read_private(path), object_pairs_hook=unique_keys)
    if not isinstance(entries, dict) or not entries:
        raise ValueError("invalid caller digest mapping")
    callers = {}
    for name, grant in entries.items():
        # The existing private tunnel injects its own fixed identity.
        if name == TUNNEL and isinstance(grant, str):
            grant = {"project": PROJECT, "sha256": grant}
        if not CALLER_NAME.fullmatch(name) or not isinstance(grant, dict) or set(grant) != {"project", "sha256"}:
            raise ValueError("invalid caller grant")
        project, digest = grant["project"], grant["sha256"]
        if (not isinstance(project, str) or not PROJECT_ID.fullmatch(project)
                or not isinstance(digest, str) or not TOKEN_DIGEST.fullmatch(digest)
                or digest in callers):
            raise ValueError("invalid or reused caller credential")
        callers[digest] = (name, project)
    return callers


class PrivateCallers:
    """Authorize each HTTP request before MCP protocol handling."""

    def __init__(self, app, path: Path):
        self.app = app
        self.path = path

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        try:
            callers = await asyncio.to_thread(load_callers, self.path)
        except (ServiceError, ValueError, RecursionError):
            await Response(status_code=503)(scope, receive, send)
            return
        headers = [value for name, value in scope["headers"] if name == b"authorization"]
        grant = None
        if len(headers) == 1:
            scheme, _, token = headers[0].partition(b" ")
            if scheme.lower() == b"bearer" and 32 <= len(token) <= 256:
                grant = callers.get(sha256(token).hexdigest())
        if grant is None:
            await Response(status_code=401, headers={"WWW-Authenticate": "Bearer"})(scope, receive, send)
            return
        caller, project = grant
        claims = [v for k, v in scope["headers"] if k.lower() == b"x-project-id"]
        # A header can restrict a grant but can never establish membership.
        if project != PROJECT or (claims != [PROJECT.encode()] and not (caller == TUNNEL and not claims)):
            await Response(status_code=403)(scope, receive, send)
            return
        identity = CALLER.set(caller)
        try:
            await self.app(scope, receive, send)
        finally:
            CALLER.reset(identity)


def create_server(demo: bool, config: Path, port: int = 8765) -> FastMCP:
    server = FastMCP("BayChronicle", host="127.0.0.1", port=port, stateless_http=True,
                     json_response=True, log_level="WARNING", max_request_body_size=16_384)

    def read(operation: str, *values: str | bool) -> dict:
        caller = CALLER.get()
        try:
            service = load_service(demo, config, f"http:{caller}" if caller else "stdio")
            result = getattr(service, operation)(*values)
        except ServiceError as error:
            result = error.as_result()
        if caller is not None:
            result["caller"] = caller
            result["project"] = PROJECT
        return result

    @server.tool(structured_output=True, annotations=READ_ONLY)
    async def service_status() -> dict[str, Any]:
        """Read service status. Appointment semantics can be unknown."""
        return await asyncio.to_thread(read, "status")

    @server.tool(structured_output=True, annotations=READ_ONLY)
    async def service_history() -> dict[str, Any]:
        """List completed visits visible to the configured account."""
        return await asyncio.to_thread(read, "history")

    @server.tool(structured_output=True, annotations=READ_ONLY)
    async def service_visit(service_visit_id: str) -> dict[str, Any]:
        """Read work performed and a final invoice, if available."""
        return await asyncio.to_thread(read, "visit", service_visit_id)

    @server.tool(structured_output=True, annotations=READ_ONLY)
    async def service_vehicle() -> dict[str, Any]:
        """Read cached battery, climate, and software data without waking the car."""
        return await asyncio.to_thread(read, "vehicle")

    @server.tool(structured_output=True, annotations=READ_ONLY)
    async def service_release_notes() -> dict[str, Any]:
        """Read firmware versions and a bounded set of Tesla release notes."""
        return await asyncio.to_thread(read, "release_notes")

    @server.tool(structured_output=True, annotations=READ_ONLY)
    async def service_recent_alerts(compare: bool = False) -> dict[str, Any]:
        """Read recent alerts. Compare optionally updates a private local baseline. Alerts may no longer be active."""
        return await asyncio.to_thread(read, "recent_alerts", compare)

    @server.tool(structured_output=True, annotations=ToolAnnotations(
        readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False,
    ))
    def fleet_capabilities(include_routes: bool = False) -> dict[str, Any]:
        """List supported commands and the optional offline Fleet API endpoint inventory."""
        result = capabilities(include_routes)
        caller = CALLER.get()
        if caller is not None:
            result["caller"] = caller
            result["project"] = PROJECT
        return result

    return server


def main():
    arguments = parser("baychronicle-mcp")
    arguments.add_argument("--http", action="store_true", help="Serve authenticated MCP on loopback")
    arguments.add_argument("--port", type=int, default=8765)
    arguments.add_argument("--callers", type=Path, help="Private JSON mapping caller names to token hashes")
    args = arguments.parse_args()
    if args.http != bool(args.callers) or not 1 <= args.port <= 65535:
        arguments.error("--http requires --callers and a valid port")
    server = create_server(args.demo, args.config, args.port)
    if args.http:
        try:
            load_callers(args.callers)
        except (ServiceError, ValueError, RecursionError):
            arguments.error("caller allowlist is unavailable or malformed")
        uvicorn.run(PrivateCallers(server.streamable_http_app(), args.callers), host="127.0.0.1",
                    port=args.port, access_log=False, log_level="warning", proxy_headers=False)
    else:
        server.run(transport="stdio")
