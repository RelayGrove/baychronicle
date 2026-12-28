"""Regression tests for project scopes and private launcher policy."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from baychronicle.mcp_server import load_callers
from baychronicle.project_bridge import authorize
from baychronicle.transport import ServiceError, read_private


class ProjectTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.profile = self.base / "client"
        self.token = self.base / "client.token"
        self.policy = {"project": "baychronicle", "root": str(Path.cwd()), "port": 8765}
        for path in [self.profile, self.token]:
            path.touch(mode=0o600)
        self.profile.write_text(json.dumps(self.policy))
        self.token.write_text("a" * 48)

    def test_only_exact_workspace_can_read_a_credential(self):
        self.assertEqual(authorize(self.profile), (8765, "a" * 48))
        for change in ({"root": str(Path.cwd().parent)}, {"root": str(Path.cwd() / "nested")},
                       {"project": "other"}, {"port": True}, {"url": "https://example.invalid"}):
            self.profile.write_text(json.dumps({**self.policy, **change}))
            with self.subTest(change=change), patch("baychronicle.project_bridge.read_private",
                                                    wraps=read_private) as reader:
                with self.assertRaises(ValueError):
                    authorize(self.profile)
                reader.assert_called_once_with(self.profile)

    def test_private_files_and_directory_required(self):
        self.token.chmod(0o644)
        with self.assertRaises(ServiceError):
            authorize(self.profile)
        self.token.unlink()
        self.token.symlink_to(self.profile)
        with self.assertRaises(ServiceError):
            authorize(self.profile)
        self.base.chmod(0o755)
        with self.assertRaises(ValueError):
            authorize(self.profile)

    def test_ambiguous_or_unscoped_grants_fail_closed(self):
        digest = "a" * 64
        grant = {"project": "baychronicle", "sha256": digest}
        for raw in (json.dumps({"client": digest}), json.dumps({"client": {"sha256": digest}}),
                    json.dumps({"client": grant, "other": dict(grant, project="other")}),
                    '{"client":{}, "client":' + json.dumps(grant) + '}'):
            self.profile.write_text(raw)
            with self.assertRaises(ValueError):
                load_callers(self.profile)
