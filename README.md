# BayChronicle

Look up completed Tesla service visits, see what work was performed, and
compare recent alerts from a terminal or an AI assistant. BayChronicle is a
read-only Python CLI and [Model Context Protocol (MCP)](https://modelcontextprotocol.io/)
server. Both return the same versioned JSON.

[Download v0.2.0](https://github.com/RelayGrove/baychronicle/releases/tag/v0.2.0) ·
[Install](#install) · [MCP setup](#mcp-setup) ·
[Connect a vehicle](#configure-tesla-authentication) · [Security](SECURITY.md)

## Try a service lookup

With [uv](https://docs.astral.sh/uv/getting-started/installation/) on macOS or
Linux, run this from any directory. It downloads the GitHub release and its
dependencies into an isolated environment. The demo uses synthetic records
and makes no Tesla API calls.

```sh
uvx --python 3.12 --from https://github.com/RelayGrove/baychronicle/releases/download/v0.2.0/baychronicle-0.2.0-py3-none-any.whl baychronicle --demo history
```

The first entry in `result.visits` looks like this.

```json
{
  "service_visit_id": "demo-visit",
  "status": "delivered",
  "visit_type": "mobile",
  "completed_at": "2026-01-02T15:05:00Z"
}
```

## Install

Install both commands from the pinned GitHub wheel. No Git checkout is required.
BayChronicle requires Python 3.12 or newer.

```sh
uv tool install --python 3.12 https://github.com/RelayGrove/baychronicle/releases/download/v0.2.0/baychronicle-0.2.0-py3-none-any.whl
baychronicle --demo visit demo-visit
```

Look for **Example tire rotation** in `result.work_items`. If your shell
cannot find either command, run `uv tool update-shell` and reopen the terminal.
The [release assets](https://github.com/RelayGrove/baychronicle/releases/tag/v0.2.0)
include the source distribution and SHA-256 checksums.

| What to check | CLI example | MCP tool |
| --- | --- | --- |
| Completed visits | `baychronicle --demo history` | `service_history` |
| Work items and available invoice details | `baychronicle --demo visit demo-visit` | `service_visit` |
| Service status | `baychronicle --demo status` | `service_status` |
| Cached vehicle readings | `baychronicle --demo vehicle` | `service_vehicle` |
| Firmware release notes | `baychronicle --demo release-notes` | `service_release_notes` |
| Recent vehicle alerts | `baychronicle --demo recent-alerts` | `service_recent_alerts` |
| Supported operations and endpoint inventory | `baychronicle capabilities --all` | `fleet_capabilities` |

## MCP setup

Install the wheel above, then choose one local stdio configuration. Use
`command -v baychronicle-mcp` to find the executable. If your client cannot
find it on its PATH, replace the command name with that absolute path.

### Codex

Add this block to [Codex configuration](https://developers.openai.com/codex/mcp/)
in `~/.codex/config.toml`.

```toml
[mcp_servers.baychronicle]
command = "baychronicle-mcp"
args = ["--demo"]
```

### Claude Desktop

On macOS, merge this entry into `claude_desktop_config.json` using
**Settings → Developer → Edit Config**. Preserve any existing servers.
See the [local server guide](https://modelcontextprotocol.io/docs/develop/build-server).

```json
{
  "mcpServers": {
    "baychronicle": {
      "command": "baychronicle-mcp",
      "args": ["--demo"]
    }
  }
}
```

### Verify the connection

Restart the client and try this prompt.

> Use BayChronicle to list completed visits. Open the most recent visit
> and tell me what work was performed.

The client should call `service_history`, then `service_visit` with
`{"service_visit_id":"demo-visit"}` and report a tire rotation.

For live use on a trusted machine, [configure Tesla access](#configure-tesla-authentication)
first. Replace `["--demo"]` with `["--config", "/absolute/private/path/config.json"]`.
Keep tokens out of client settings. A connected assistant can receive vehicle
records. For shared hosts or hosted chats, review [HTTP access](#mcp) and
[project-scoped grants](#project-scoped-grants) before connecting.

## Before using live data

BayChronicle is independent and is not affiliated with or endorsed by Tesla.
It cannot send vehicle commands or book or cancel appointments. Live Fleet API
reads may incur charges. Appointment state stays `unknown` pending validation
of Tesla's status payload. Final invoice data can be absent.

## Configure Tesla authentication

The CLI targets Tesla's North American Fleet API. Register an approved Fleet
application and complete Tesla's [third-party authorization code flow][oauth]
for the vehicle account. The documented data scope is `vehicle_device_data`.
Include `openid` and `offline_access` for a refresh token. Use the Fleet
application's registered callback and verify OAuth state before exchanging the
code. The CLI consumes the resulting grant and refreshes it as needed.

1. Create a private directory such as `~/.config/baychronicle` with mode 0700
   on the host that will make Fleet calls.
2. Save the grant's `refresh_token` to a JSON object in that directory, with
   mode 0600. To use an already-issued access token before refreshing, also
   record `access_token` and `expires_at` as an integer Unix timestamp in
   seconds. The absolute grant path belongs in `oauth.token_path`.
3. Copy [config.example.json](config.example.json) to the private directory as
   `config.json`, set mode 0600, and fill in the VIN, alias, and OAuth client ID.
   Provide either the `oauth` object or a legacy `access_token_path` pointing
   to a mode-0600 file with an access token.
4. Run `baychronicle --config /absolute/path/config.json status`. Then check
   one bounded history and one known visit against the Tesla app. Fleet reads
   may incur [Tesla API charges][billing].

OAuth refresh and grant replacement are serialized on the credential host.
Use one canonical grant file with the CLI and MCP, including across concurrent
processes. A Fleet 401 can trigger one refresh and replay of the read. If the
grant was revoked or expired, reauthorize with Tesla and replace the grant
atomically while its consumers are stopped. Keep all credentials and private
vehicle records outside source, logs, and agent configuration.

## Vehicle data and API discovery

`baychronicle vehicle` reads Tesla's cached battery, charge state, cabin
temperature, odometer, and firmware when available. Tesla serves the last
reported data without contacting the car. Ages can differ between blocks, so
use each block's `timestamp_ms` (Unix milliseconds) to judge freshness.
`fetched_at` records when the CLI retrieved the cache. If Tesla has no cache or
the vehicle does not support it, the CLI returns a typed error.

`baychronicle release-notes` returns Tesla's reported deployed, staged, and
release-note versions plus available note titles and text. `baychronicle recent-alerts`
returns alert names, times, audiences, and display text when Tesla supplies them.
Both preserve Tesla's order, cap output at 50 records and bound free-text
fields. A recent alert may be historical or informational.

Use `baychronicle recent-alerts --compare` or call `service_recent_alerts`
with `compare: true` to compare with and update the last saved baseline for
this vehicle. The first comparison creates a baseline and reports no change
assessment. Later comparisons return newly observed name-and-timestamp pairs
within the bounded feed, in Tesla's order. Missing identifiers and truncation
are reported. An event missing from one bounded snapshot can reappear as newly
observed. Comparison cannot establish when an alert cleared or whether it is
still active. Ordinary alert reads do not update the baseline.

## Local request accounting

Live CLI and MCP calls using the same config directory share its private
`local-state/state.sqlite3`. Each outbound Fleet API read, including a history
page or authorization replay, reserves one request before it leaves the host.
The default limits are 30 requests per caller and 100 across the account per UTC
day. Override them with `request_limits` in the private config. The CLI and
stdio each have a caller identity. HTTP uses each authenticated caller's name.
OAuth token requests, discovery, and demo runs are outside the Fleet ledger.

Run `baychronicle usage` on the deployment host to see today's request counts, outcomes, and
reset time without contacting Tesla. A reserved request whose process exits
before recording its outcome stays counted. The ledger retains about 90 days
of request timestamps, caller labels, endpoint names, and outcomes. It stores
no VINs, tokens, alert text, invoice details, or request URLs. The comparison
baseline stores only event names and timestamps under a hashed vehicle key.
These counts measure attempts from this installation and are independent of
Tesla's billing statement. Keep the state directory outside the checkout.

`baychronicle capabilities` lists the supported CLI and MCP operations and
upstream endpoint groups. Add `--all` for every method and path listed in Tesla's
Fleet endpoint reference at the review date. Discovery works without
credentials or network access. A documented route may require a different
scope, product, region, billing category, or account type. The live CLI accepts
only its named operations for the configured vehicle.

History and visit details return `service_visit_id` as a string, including
when Fleet supplies an integer. Pass the returned string unchanged to the
visit command or MCP tool. If history validation fails, the CLI and MCP
return `invalid_provider_response` with a `field` naming the failed check
when available. No provider values appear in the diagnostic. A failed
history request leaves the visit count unknown.

For troubleshooting an empty history, match the vehicle in the Tesla phone
app and open **Service → Resources → History**. Fleet history lists finished
visits only, beginning at the current owner's start date in Tesla's records.
A complete empty result means Tesla supplied no rows and no next page. If the
phone app lists a matching completed visit, preserve its completion date and
report the mismatch to Tesla Fleet support.

## MCP

See [the command and tool table](#install) for all seven tools.
The offline `fleet_capabilities` tool takes an optional
`include_routes` flag. A visit ID must have appeared in the vehicle's bounded history. A successful
response includes a receipt, source and fetch time. HTTP additionally identifies
the authenticated caller. Allowlist files and grants belong on the server.

- **Stdio**. Register the absolute path to `baychronicle-mcp` in the
  MCP client and pass `--demo`, or pass `--config` with the credential host's
  private config for an approved live install.
- **Streamable HTTP**. The optional endpoint binds to `127.0.0.1` and checks a
  separate bearer token for every caller and every HTTP request. Generate a
  unique random token of at least 32 bytes for each caller and distribute it
  through your secret store. Use [project-scoped grants](#project-scoped-grants)
  in a mode-0600 file. Replace it atomically to rotate or revoke access.

```sh
baychronicle-mcp --demo --http --callers /absolute/private/path/callers.json
```

This serves `http://127.0.0.1:8765/mcp`. A request without a valid token
receives 401, and an unreadable allowlist fails closed. A remote MCP client
can reach it through a private authenticated transport. Hosted ChatGPT
requires a supported remote connection such as [Secure MCP Tunnel][chatgpt].
The standalone HTTP server expects a caller bearer credential. Verify that
the chosen tunnel or gateway can supply an approved identity and enforce
workspace access before attaching it to a hosted chat.

### Project-scoped grants

Use one token per harness and project. Each entry in the private HTTP caller
file has the following structure. Replace the placeholder with the lowercase
SHA-256 digest of the raw token, excluding any trailing newline.

```json
{"codex-pilot": {"project": "baychronicle", "sha256": "<64 hex digits>"}}
```

The server requires both a matching grant and exactly one `X-Project-ID`
header set to `baychronicle`. A header cannot expand a grant. Only the
reserved `chatgpt-baychronicle` tunnel identity accepts a missing header and the
old digest format. Keep that credential on the tunnel host. It represents
the private connector and cannot identify individual ChatGPT conversations.
Migrate other digest-only entries before upgrading. Invalid policy returns
503, missing or revoked credentials return 401 and scope violations return 403.

For harnesses, configure a trusted supervisor to launch the following command
from the actual project root. Leave the working directory inherited. Never
force an approved directory for an unrelated session.

```sh
/absolute/venv/bin/python -I -m baychronicle.project_bridge /private/path/client.json
```

The profile contains `{"project":"baychronicle","root":"/canonical/project/path","port":8765}`.
Place the raw URL-safe token in `client.json.token` beside it. Both files must
be private (0600) in a private directory (0700) outside the checkout. The
bridge checks the physical root before reading the token and rechecks the
profile on each request. Use a trusted loopback listener or private forward.
Restart the bridge on workspace changes. Do not share it across sessions.

This prevents workspace mix-ups. Processes with the same unrestricted OS
account can read each other's files or change directory. For untrusted projects,
isolate the bridge and credentials under a separate account or sandbox and
expose only its stdio pipes to the approved session. Never expose the direct
CLI, local Fleet configuration or unguarded stdio server to those projects.

## Develop and test

Requires Python 3.12 or newer on macOS or Linux and [uv](https://docs.astral.sh/uv/).
From a source checkout, run the following commands with synthetic data.

```sh
./install.sh
uv run --locked baychronicle --demo status
uv run --locked baychronicle --demo history
uv run --locked baychronicle --demo visit demo-visit
uv run --locked baychronicle --demo vehicle
uv run --locked baychronicle --demo release-notes
uv run --locked baychronicle --demo recent-alerts
uv run --locked baychronicle capabilities --all
uv run --locked python -m unittest discover -s tests -v
uv build
```

CI runs the suite and builds the source and wheel distributions on Python
3.12–3.14. The suite covers credential rotation, request bounds, invoice
projection, CLI output, and both MCP transports.

## Deploy and release on the deployment host

Build a private release bundle from a committed revision with
`python3 deploy/linux/release.py build HEAD`. The manual CI workflow builds the
same type of bundle after the Python test matrix passes. The
[Linux deployment guide](deploy/linux/README.md) covers unit setup, credentials, staging,
health checks, promotion, and rollback. Review the
[release and publication standard](docs/RELEASE_STANDARD.md) before sharing
the source or package.

## Licensing

The original project code and documentation are distributed under the
[MIT License](LICENSE).

The project calls the documented [Fleet vehicle endpoints][vehicle] over HTTPS
and uses the [MCP Python SDK][mcp]. It ships original client code, synthetic
fixtures, and an endpoint inventory derived from the public reference. The
project license covers the original project material. Live API access
requires the operator's own authorized application and grant under the
[Fleet API Agreement][legal]. See the
[Tesla-specific publication review](docs/RELEASE_STANDARD.md#tesla-fleet-api)
for naming and data-handling requirements.

[oauth]: https://developer.tesla.com/docs/fleet-api/authentication/third-party-tokens
[billing]: https://developer.tesla.com/docs/fleet-api/billing-and-limits
[vehicle]: https://developer.tesla.com/docs/fleet-api/endpoints/vehicle-endpoints
[mcp]: https://github.com/modelcontextprotocol/python-sdk
[chatgpt]: https://help.openai.com/en/articles/12584461-connecting-custom-mcp-servers-in-chatgpt
[legal]: https://digitalassets.tesla.com/tesla-contents/image/upload/Fleet-API-Agreement-EN.pdf
