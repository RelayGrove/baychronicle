from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from io import BytesIO, StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs

from baychronicle.cli import main
from baychronicle.oauth import FileToken, RefreshToken, TOKEN_URL
from baychronicle.service import BASE_URL, Fleet, ServiceError, load_service
from baychronicle.transport import MAX_BODY, NoRedirect

VIN = "5YJ3E1EA0JF000000"


def private_json(path, data):
    path.touch(mode=0o600)
    path.write_text(json.dumps(data))


def provider_error(status):
    return HTTPError("https://example.test", status, "private-provider-message", {}, None)


def json_body(data):
    return BytesIO(json.dumps(data).encode())


class AuthTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.config = self.root / "config.json"
        self.state = self.root / "state.json"
        private_json(self.state, {"access_token": "old-token", "refresh_token": "old-refresh",
                                  "expires_at": int(time.time()) - 1})
        private_json(self.config, {"vin": VIN, "vehicle_alias": "fixture",
                                   "oauth": {"client_id": "fixture-id", "token_path": str(self.state)}})

    def test_authenticated_cli_refreshes_and_reuses_grant(self):
        oauth = Mock()
        oauth.open.return_value = json_body({"access_token": "fresh-token",
                                             "refresh_token": "new-refresh", "expires_in": 3600})
        fleet = Mock()
        fleet.open.side_effect = [json_body({"response": {}}), json_body({"response": {}})]
        for _ in range(2):
            output = StringIO()
            with (patch("sys.argv", ["baychronicle", "--config", str(self.config), "status"]),
                  patch("baychronicle.oauth.build_opener", return_value=oauth),
                  patch("baychronicle.service.build_opener", return_value=fleet),
                  redirect_stdout(output)):
                self.assertEqual(main(), 0)
            receipt = json.loads(output.getvalue())
            self.assertEqual(receipt["source"], "tesla_fleet_api")
            self.assertEqual(receipt["result"]["appointment_state"], "unknown")
            self.assertNotIn("fresh-token", output.getvalue())
            self.assertNotIn(VIN, output.getvalue())
        request = oauth.open.call_args.args[0]
        self.assertEqual(request.full_url, TOKEN_URL)
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(parse_qs(request.data.decode()), {
            "grant_type": ["refresh_token"], "client_id": ["fixture-id"], "refresh_token": ["old-refresh"],
        })
        self.assertEqual(oauth.open.call_count, 1)
        self.assertEqual(json.loads(self.state.read_text())["refresh_token"], "new-refresh")
        self.assertEqual(self.state.stat().st_mode & 0o777, 0o600)
        for call in fleet.open.call_args_list:
            get = call.args[0]
            self.assertEqual(get.get_header("Authorization"), "Bearer fresh-token")
            self.assertEqual(get.full_url, f"{BASE_URL}/api/1/vehicles/{VIN}/service_data")
            self.assertEqual(get.get_method(), "GET")

    def test_concurrent_refresh_is_serialized(self):
        tokens = [RefreshToken(self.state, "fixture-id") for _ in range(4)]
        shared = Mock()

        def refresh(*args, **kwargs):
            time.sleep(0.05)
            return json_body({"access_token": "fresh-token", "refresh_token": "next", "expires_in": 3600})

        shared.open.side_effect = refresh
        for token in tokens:
            token.opener = shared
        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(list(pool.map(RefreshToken.access, tokens)), ["fresh-token"] * 4)
        self.assertEqual(shared.open.call_count, 1)

    def test_rejected_access_token_is_retried_once(self):
        private_json(self.state, {"access_token": "old-token", "refresh_token": "old-refresh",
                                  "expires_at": int(time.time()) + 3600})
        service = load_service(False, self.config)
        service.transport.opener = Mock()
        service.transport.opener.open.side_effect = [provider_error(401), provider_error(401)]
        oauth = Mock()
        oauth.open.return_value = json_body({"access_token": "fresh-token",
                                             "refresh_token": "next", "expires_in": 3600})
        service.transport.tokens.opener = oauth
        with self.assertRaisesRegex(ServiceError, "^authorization_unavailable$"):
            service.status()
        self.assertEqual(service.transport.opener.open.call_count, 2)
        self.assertEqual(oauth.open.call_count, 1)
        usage = service.usage()
        self.assertEqual(usage["request_attempts"], 2)
        self.assertEqual(usage["breakdown"], [
            {"caller": "cli", "operation": "service_data",
             "outcome": "authorization_unavailable", "request_attempts": 2}
        ])

    def test_pages_share_account_quota_with_another_caller(self):
        self.state.write_text("legacy-token")
        private_json(self.config, {
            "vin": VIN, "vehicle_alias": "fixture", "access_token_path": str(self.state),
            "request_limits": {"caller_per_utc_day": 2, "account_per_utc_day": 3},
        })
        cli = load_service(False, self.config)
        chat = load_service(False, self.config, "http:chatgpt-baychronicle")
        cli.transport.opener = Mock()
        cli.transport.opener.open.side_effect = [
            json_body({"response": [], "pagination": {"next": 2}}),
            json_body({"response": [], "pagination": {"next": None}}),
        ]
        chat.transport.opener = Mock()
        chat.transport.opener.open.return_value = json_body({"response": {}})

        self.assertTrue(cli.history()["result"]["complete"])
        with self.assertRaisesRegex(ServiceError, "^caller_request_limit$"):
            cli.status()
        chat.status()
        with self.assertRaisesRegex(ServiceError, "^account_request_limit$"):
            chat.status()
        self.assertEqual(cli.transport.opener.open.call_count, 2)
        self.assertEqual(chat.transport.opener.open.call_count, 1)
        self.assertEqual(cli.usage()["request_attempts"], 3)
        self.assertEqual(chat.usage(), cli.usage())
        data = (self.root / "local-state/state.sqlite3").read_bytes()
        for value in (VIN, "legacy-token", "per_page="):
            self.assertNotIn(value.encode(), data)

    def test_refresh_failure_keeps_state_and_cli_error_is_sanitized(self):
        saved = self.state.read_bytes()
        rejected = Mock()
        rejected.open.side_effect = provider_error(401)
        errors = StringIO()
        stdout = StringIO()
        with (patch("sys.argv", ["baychronicle", "--config", str(self.config), "status"]),
              patch("baychronicle.oauth.build_opener", return_value=rejected),
              redirect_stderr(errors), redirect_stdout(stdout)):
            self.assertEqual(main(), 1)
        self.assertEqual(json.loads(errors.getvalue())["error"], "authorization_unavailable")
        self.assertEqual(stdout.getvalue(), "")
        self.assertEqual(self.state.read_bytes(), saved)

    def test_malformed_refresh_response_keeps_grant(self):
        tokens = RefreshToken(self.state, "fixture-id")
        saved = self.state.read_bytes()
        tokens.opener = Mock()
        tokens.opener.open.return_value = json_body({"access_token": "fresh-token", "expires_in": 3600})
        with self.assertRaises(ServiceError):
            tokens.access()
        self.assertEqual(self.state.read_bytes(), saved)

    def test_rejects_bad_permissions_symlinks_and_invalid_token_bytes(self):
        self.state.chmod(0o644)
        with self.assertRaisesRegex(ServiceError, "private_file_permissions"):
            FileToken(self.state).access()
        self.state.chmod(0o600)
        link = self.root / "linked"
        link.symlink_to(self.state)
        with self.assertRaisesRegex(ServiceError, "configuration_unavailable"):
            FileToken(link).access()
        self.state.write_text("token\nother")
        with self.assertRaisesRegex(ServiceError, "authorization_unavailable"):
            FileToken(self.state).access()

    def test_validates_config_and_keeps_file_token_compatibility(self):
        self.state.write_text("legacy-token\n")
        base = {"vin": VIN, "vehicle_alias": "fixture", "access_token_path": str(self.state)}
        private_json(self.config, base)
        self.assertEqual(load_service(False, self.config).transport.tokens.access(), "legacy-token")
        for invalid in ({"max_pages": True}, {"max_pages": 6}, {"vin": "bad"},
                        {"request_limits": {"caller_per_utc_day": 0}},
                        {"request_limits": {"account_per_utc_day": 5}},
                        {"access_token_path": "relative"}, {"oauth": {}}):
            with self.subTest(invalid=invalid):
                private_json(self.config, {**base, **invalid})
                with self.assertRaisesRegex(ServiceError, "invalid_configuration"):
                    load_service(False, self.config)

    def test_only_allows_service_gets_and_refuses_redirects(self):
        tokens = Mock()
        fleet = Fleet(VIN, tokens)
        fleet.opener = Mock()
        for path in ("wake_up", "service_history/../wake_up", "service_history/%2e",
                     "service_history?per_page=20&page=6", "service_data?url=http://example.test"):
            with self.subTest(path=path), self.assertRaisesRegex(ServiceError, "unsupported_fleet_route"):
                fleet.get(path)
        tokens.access.assert_not_called()
        fleet.opener.open.assert_not_called()
        self.assertIsNone(NoRedirect().redirect_request(None, None, 302, "", {}, "https://example.test"))

    def test_transport_errors_and_response_bounds(self):
        self.state.write_text("fixture-token")
        fleet = Fleet(VIN, FileToken(self.state))
        fleet.opener = Mock()
        for status, code in [(401, "authorization_unavailable"), (403, "access_denied"),
                             (404, "not_found"), (429, "rate_limited"), (503, "provider_unavailable"),
                             (302, "provider_unavailable")]:
            with self.subTest(status=status), self.assertRaisesRegex(ServiceError, f"^{code}$"):
                fleet.opener.open.side_effect = provider_error(status)
                fleet.get("service_data")
        fleet.opener.open.side_effect = URLError("private-host")
        with self.assertRaisesRegex(ServiceError, "^provider_unavailable$"):
            fleet.get("service_data")
        fleet.opener.open.side_effect = None
        for data, code in [(b"0" * (MAX_BODY + 1), "response_too_large"),
                           (b"[]", "invalid_provider_response"), (b"{", "invalid_provider_response")]:
            fleet.opener.open.return_value = BytesIO(data)
            with self.assertRaisesRegex(ServiceError, f"^{code}$"):
                fleet.get("service_data")
