# Private ChatGPT connector on the deployment host

The BayChronicle MCP backend and OpenAI tunnel run as separate user units under
the deployment account. The user manager must already have lingering
enabled for boot recovery. Both units restart on failure. The tunnel waits for
authenticated backend discovery before it starts polling OpenAI. The MCP backend
listens on `127.0.0.1:8765` and the tunnel health endpoint on `127.0.0.1:8767`.
The tunnel client makes outbound HTTPS connections to OpenAI.

| Setting | Location under the service owner's home |
| --- | --- |
| Tesla API configuration | `~/.config/baychronicle/config.json`, mode 0600 |
| Tesla OAuth grant | Absolute `oauth.token_path` from the private config, mode 0600 |
| Usage ledger and alert baselines | `~/.config/baychronicle/local-state/`, mode 0700 |
| Tunnel control-plane key and final-hop bearer | `~/.config/baychronicle/chatgpt/runtime-key` and `mcp-bearer`, mode 0600 |
| Tunnel ID and authorized caller hashes | `~/.config/baychronicle/chatgpt/tunnel.env` and `callers.json`, mode 0600 |
| Service units | `~/.config/systemd/user/baychronicle-mcp.service` and `baychronicle-chatgpt-tunnel.service` |

1. Install the tested BayChronicle release and the verified OpenAI tunnel client at
   the paths in the units. Install the unit files in `~/.config/systemd/user/`
   and the two executables in `~/.local/libexec/` as `baychronicle-enroll-chatgpt` and
   `baychronicle-mcp-status`.
2. Create a dedicated tunnel associated with the intended ChatGPT workspace.
   Issue a separate runtime credential with Tunnels Read and Use. Enter it
   from an interactive terminal on the deployment host using `~/.local/libexec/baychronicle-enroll-chatgpt TUNNEL_ID`.
   This stores private transport configuration under `~/.config/baychronicle/chatgpt/`.
   The existing Tesla config and OAuth grant stay in `~/.config/baychronicle/`.
3. Run `systemctl --user daemon-reload`, then enable and start `baychronicle-mcp.service`
   and `baychronicle-chatgpt-tunnel.service`. Run `baychronicle-mcp-status` from `~/.local/libexec/`
   with `backend` and `tunnel` before registering the connector. A healthy backend
   rejects anonymous discovery and returns the seven read-only tool descriptions
   to the dedicated caller. Tunnel readiness comes from the client's `/readyz`.
   These probes make no calls to Tesla and do not verify the ChatGPT installation.
4. In ChatGPT create a personal custom MCP server using the dedicated tunnel ID.
   Select **No authentication** for the ChatGPT form because the tunnel client
   injects the dedicated `chatgpt-baychronicle` bearer on its final hop. Keep the plugin
   private and test `fleet_capabilities` from a new chat before using live tools.

To recover after correcting a credential or configuration error, restart the
tunnel unit and rerun both probes. To turn off ChatGPT access, disable and stop
`baychronicle-chatgpt-tunnel.service`, then remove the ChatGPT connection and revoke the
dedicated Platform runtime key. Stop the Tesla HTTP backend when it has no callers.

## Build a release bundle

From a trusted checkout on a build machine with Git, Python 3.12+ and uv:

```sh
python3 deploy/linux/release.py build HEAD --output dist/release
```

The builder exports the selected commit and emits a ZIP and a SHA-256 file.
The manual GitHub Actions workflow builds the same artifact after the test
matrix passes. Keep the SHA-256 from the trusted build output for the deployment host.

## Stage and promote on the deployment host

Transfer the reviewed bundle over SSH. Run the deployment script from a
trusted checkout on the deployment host under the same account that owns the two user
services. The deployment host needs Python 3.12, uv, systemd user services and the installed
health probe. The live configuration and SQLite state stay under
`~/.config/baychronicle` across releases.

```sh
python3 deploy/linux/release.py deploy /path/to/bundle.zip \
  --sha256 EXPECTED_SHA256 --stage-only
python3 deploy/linux/release.py deploy /path/to/bundle.zip \
  --sha256 EXPECTED_SHA256
```

Staging creates an isolated environment in
`~/.local/share/baychronicle/release-<commit>`, installs the bundled wheel and
its locked dependencies, and runs the synthetic test suite. Reuse the same
bundle on retry. Promotion requires the existing CLI and MCP symlinks in
`~/.local/bin` to point to one executable release. The script takes a local
deployment lock, switches both entry points, restarts the two user units and
checks readiness and the backend interpreter path. If a check fails, it
restores the previous links and verifies recovery. Plan for a brief interruption
while the units restart.

For a first installation, stage the bundle, create `~/.local/bin` if needed,
and point `baychronicle` and `baychronicle-mcp` there at the corresponding
executables in the staged release's `.venv/bin`. Set up the private configuration,
unit files, health probe, and tunnel as described above before enabling the
units. An existing live installation uses the promotion command.

To select a previous staged release:

```sh
python3 deploy/linux/release.py rollback FULL_PREVIOUS_COMMIT
```

Retain at least the current and previous release directories. After promotion,
check both readiness probes and run the offline `fleet_capabilities` tool from
ChatGPT. A live Fleet read is a separate acceptance check. See the
[release and publication standard](../../docs/RELEASE_STANDARD.md).
