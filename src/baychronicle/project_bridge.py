"""Project-bound stdio relay for the private loopback MCP endpoint."""
import json
import os
from pathlib import Path
import re
import sys
from urllib.request import build_opener, ProxyHandler, Request

from .project_policy import PROJECT, unique_keys
from .transport import NoRedirect, ServiceError, read_private


def authorize(profile: Path) -> tuple[int, str]:
    directory = profile.parent.stat()
    if (directory.st_uid != os.getuid() or directory.st_mode & 0o077
            or profile.resolve(strict=True) != profile or profile.is_relative_to(Path.cwd())):
        raise ValueError
    policy = json.loads(read_private(profile), object_pairs_hook=unique_keys)
    if not isinstance(policy, dict) or set(policy) != {"project", "root", "port"}:
        raise ValueError
    root, port = policy["root"], policy["port"]
    if (policy["project"] != PROJECT or type(port) is not int or not 1 <= port <= 65535
            or root != str(Path.cwd()) or root == "/"):
        raise ValueError
    token = read_private(profile.with_name(profile.name + ".token")).strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,256}", token):
        raise ValueError
    return port, token


def main():
    try:
        if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
            raise ValueError
        profile = Path(sys.argv[1])
        opener = build_opener(ProxyHandler({}), NoRedirect())
        port, token = authorize(profile)
        while line := sys.stdin.buffer.readline(16385):
            if len(line) > 16384 or authorize(profile) != (port, token):
                raise ValueError
            request = Request(f"http://127.0.0.1:{port}/mcp", data=line, headers={
                "Authorization": "Bearer " + token, "X-Project-ID": PROJECT,
                "Content-Type": "application/json", "Accept": "application/json, text/event-stream",
            })
            with opener.open(request, timeout=60) as response:
                if response.status == 202:
                    continue
                body = response.read(2**21 + 1)
                if response.status != 200 or len(body) > 2**21:
                    raise ValueError
                print(json.dumps(json.loads(body)), flush=True)
    except (OSError, ValueError, ServiceError, RecursionError):
        print("Project access denied or service unavailable", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
