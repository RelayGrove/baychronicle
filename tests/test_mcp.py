import asyncio
from hashlib import sha256
import json
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client


SERVER = Path(sys.executable).with_name("baychronicle-mcp")
CLI = Path(sys.executable).with_name("baychronicle")
TOOLS = {
    "service_status", "service_history", "service_visit", "service_vehicle",
    "service_release_notes", "service_recent_alerts", "fleet_capabilities",
}


class MCPTests(unittest.IsolatedAsyncioTestCase):
    async def test_history_error_matches_cli_without_private_values(self):
        from io import StringIO
        from unittest.mock import patch
        from baychronicle import cli, mcp_server
        from baychronicle.service import Service

        class InvalidFleet:
            def get(self, route):
                return {"response": [{"service_visit_id": "../secret"}], "pagination": {"next": None}}

        service = Service(InvalidFleet(), "private", 1)
        with (patch.object(cli, "load_service", return_value=service),
              patch.object(sys, "argv", ["cli", "history"]),
              patch.object(sys, "stderr", new_callable=StringIO) as stderr):
            self.assertEqual(cli.main(), 1)
            error = json.loads(stderr.getvalue())
        self.assertEqual(error, {"schema_version": 1, "error": "invalid_provider_response",
                                 "field": "service_visit_id"})
        with patch.object(mcp_server, "load_service", return_value=service):
            server = mcp_server.create_server(True, Path("/unused"))
            _, structured = await server.call_tool("service_history", {})
            self.assertEqual(structured, error)

    async def test_stdio_tools_and_cli_share_schema(self):
        async with asyncio.timeout(15), stdio_client(StdioServerParameters(
            command=str(SERVER), args=["--demo"],
        )) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            tools = (await session.list_tools()).tools
            self.assertEqual({tool.name for tool in tools}, TOOLS)
            self.assertTrue(all(tool.annotations.readOnlyHint is True
                                and tool.annotations.destructiveHint is False for tool in tools))
            commands = [
                ("status", []), ("history", []), ("visit", ["demo-visit"]), ("vehicle", []),
                ("release-notes", []), ("recent-alerts", []),
            ]
            for command, args in commands:
                cli = subprocess.check_output([CLI, "--demo", command, *args], text=True)
                parameters = {"service_visit_id": args[0]} if args else {}
                tool = "service_" + command.replace("-", "_")
                result = (await session.call_tool(tool, parameters)).structuredContent
                expected = json.loads(cli)
                for record in (expected, result):
                    self.assertTrue(record.pop("receipt"))
                    self.assertTrue(record.pop("fetched_at"))
                self.assertEqual(result, expected)
            cli = subprocess.check_output([CLI, "capabilities", "--all"], text=True)
            catalog = await session.call_tool("fleet_capabilities", {"include_routes": True})
            self.assertEqual(catalog.structuredContent, json.loads(cli))
            missing = await session.call_tool("service_visit", {"service_visit_id": "foreign"})
            self.assertEqual(missing.structuredContent["error"], "visit_not_in_bounded_history")
            compared = await session.call_tool("service_recent_alerts", {"compare": True})
            cli = subprocess.check_output([CLI, "--demo", "recent-alerts", "--compare"], text=True)
            self.assertEqual(compared.structuredContent["result"], json.loads(cli)["result"])

    async def test_http_checks_caller_on_every_request_and_supports_revocation(self):
        token = "a" * 48
        next_token = "b" * 48
        with TemporaryDirectory() as folder:
            callers = Path(folder) / "callers.json"
            callers.touch(mode=0o600)
            callers.write_text(json.dumps({
                "integration": {"project": "baychronicle", "sha256": sha256(token.encode()).hexdigest()},
                "chatgpt-baychronicle": sha256(b"d" * 48).hexdigest(),
                "unrelated": {"project": "elsewhere", "sha256": sha256(b"c" * 48).hexdigest()},
            }))
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            endpoint = f"http://127.0.0.1:{port}/mcp"
            process = await asyncio.create_subprocess_exec(
                str(SERVER), "--demo", "--http", "--port", str(port), "--callers", str(callers),
                stdout=asyncio.subprocess.DEVNULL,
            )
            try:
                async with asyncio.timeout(15), httpx.AsyncClient(trust_env=False) as client:
                    while True:
                        if process.returncode is not None:
                            self.fail(f"HTTP server exited with {process.returncode}")
                        try:
                            denied = await client.post(endpoint, json={})
                            break
                        except httpx.ConnectError:
                            await asyncio.sleep(0.05)
                    self.assertEqual(denied.status_code, 401)
                    self.assertEqual((await client.post(endpoint, json={}, headers={
                        "Authorization": f"Bearer {next_token}",
                    })).status_code, 401)
                    tunnel = {"Authorization": "Bearer " + "d" * 48,
                              "Accept": "application/json, text/event-stream"}
                    listing = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
                    ok = await client.post(endpoint, json=listing, headers=tunnel)
                    self.assertEqual(ok.status_code, 200)
                    tunnel["X-Project-ID"] = "elsewhere"
                    self.assertEqual((await client.post(endpoint, json=listing, headers=tunnel)).status_code, 403)
                    client.headers["Authorization"] = f"Bearer {token}"
                    for headers in [[], [("X-Project-ID", "elsewhere")],
                                    [("X-Project-ID", "baychronicle")] * 2]:
                        self.assertEqual((await client.post(endpoint, json={}, headers=headers)).status_code, 403)
                    client.headers["X-Project-ID"] = "baychronicle"
                    forged = await client.post(endpoint, json={}, headers={"Authorization": "Bearer " + "c" * 48})
                    self.assertEqual(forged.status_code, 403)
                    async with streamable_http_client(endpoint, http_client=client) as (read, write, _):
                        async with ClientSession(read, write) as session:
                            await session.initialize()
                            self.assertEqual({tool.name for tool in (await session.list_tools()).tools}, TOOLS)
                            reply = await session.call_tool("service_history")
                            self.assertEqual(reply.structuredContent["caller"], "integration")
                            self.assertEqual(reply.structuredContent["source"], "demo")
                            self.assertEqual(reply.structuredContent["project"], "baychronicle")
                            self.assertTrue(reply.structuredContent["receipt"])
                    profile = callers.resolve().with_name("client")
                    secret = profile.with_name("client.token")
                    secret.touch(mode=0o600)
                    secret.write_text(token)
                    profile.touch(mode=0o600)
                    profile.write_text(json.dumps({"project": "baychronicle",
                                                   "root": str(Path.cwd()), "port": port}))
                    bridge = StdioServerParameters(command=sys.executable, args=[
                        "-I", "-m", "baychronicle.project_bridge", str(profile)])
                    async with stdio_client(bridge) as (read, write), ClientSession(read, write) as session:
                        await session.initialize()
                        reply = await session.call_tool("service_visit", {"service_visit_id": "demo-visit"})
                        self.assertEqual(reply.structuredContent["project"], "baychronicle")
                        self.assertEqual(reply.structuredContent["caller"], "integration")
                        self.assertNotIn(token, reply.model_dump_json())
                    blocked = await asyncio.create_subprocess_exec(
                        sys.executable, *bridge.args, cwd=folder, stdin=asyncio.subprocess.DEVNULL,
                        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
                    stdout, stderr = await blocked.communicate()
                    self.assertEqual(blocked.returncode, 1)
                    self.assertEqual(stdout, b"")
                    self.assertIn(b"Project access denied", stderr)
                    self.assertNotIn(token.encode(), stderr)
                callers.write_text(json.dumps({
                    "replacement": {"project": "baychronicle", "sha256": sha256(next_token.encode()).hexdigest()}
                }))
                async with httpx.AsyncClient(trust_env=False) as client:
                    denied = await client.post(endpoint, json={}, headers={"Authorization": f"Bearer {token}"})
                    self.assertEqual(denied.status_code, 401)
                    callers.write_text("malformed")
                    unavailable = await client.post(endpoint, json={})
                    self.assertEqual(unavailable.status_code, 503)
            finally:
                if process.returncode is None:
                    process.terminate()
                await asyncio.wait_for(process.wait(), 5)
