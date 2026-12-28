# Release and publication standard

## Build and promotion

- Use an explicit Git commit. Update the package version and checked-in lock
  when cutting a new public version. An internal build from a later commit
  may have the same version. Use the full commit and wheel hash to distinguish
  artifacts.
- Run the locked synthetic test suite on Python 3.12–3.14. Use the manual CI
  workflow to build a release bundle after the matrix succeeds. Before a GitHub
  remote exists, build from the approved commit locally and record what ran.
- Transfer the bundle through an authenticated channel. Verify its SHA-256
  against a value obtained from the trusted build or release record. The
  manifest identifies the commit and exact wheel by SHA-256. A checksum
  verifies integrity against a trusted value. Signed artifact attestations
  can establish build provenance when the publishing workflow supports them.
- On the deployment host, stage the exact wheel and run the bundled synthetic tests against
  the installed package and locked dependencies. Promote one release at a
  time. Check authenticated discovery, anonymous refusal, the tunnel's
  readiness, and the backend process's selected release before reporting
  success. The command restores the prior entry points if promotion fails.
- Record the commit, wheel digest, test result, deployment time and time zone,
  readiness result, and rollback commit in the private release record.
  Verify backend and tunnel readiness. Use the offline
  `fleet_capabilities` tool for the hosted smoke test. Run a live Tesla read
  separately when authorized, and verify its caller and request accounting.
- Keep Tesla, tunnel, and caller credentials on the deployment host. CI builds the artifact
  without credentials or a connection to the deployment host. The operator performs
  promotion over SSH. See the [Linux deployment guide](../deploy/linux/README.md).

## Licensing decision

The [MIT license](../LICENSE) covers the original project code and documentation.
Preserve the copyright and permission notices in distributions. Verify that
the wheel and source distribution include the license file and declare the
SPDX expression `MIT`.

### Third-party materials

| Component | License or terms | Distribution |
| --- | --- | --- |
| MCP Python SDK | MIT | Installed separately from the lockfile |
| Starlette and Uvicorn | BSD-3-Clause | Installed separately from the lockfile |
| OpenAI tunnel client | Apache-2.0 | Obtained separately from the upstream project |
| Tesla Fleet API | Tesla Fleet API Agreement | Each deployment uses its own authorized application and grant |

These are the direct runtime components. Before distributing dependencies or
images, inventory what the artifact actually includes and preserve the
required notices. Document the origin and license of any imported source or
assets. The project license applies to the original project material.
Review the [tunnel-client license](https://github.com/openai/tunnel-client/blob/master/LICENSE)
if distributing that binary.

### Tesla Fleet API

The client calls Fleet API over HTTPS. The reviewed distribution includes
no Tesla SDK, telemetry implementation, logos, or live API responses. Its
endpoint inventory lists HTTP methods, path templates, and links to the
public reference. Review that inventory separately before public release.
Keep samples synthetic and link to Tesla's reference for its documentation.
The project license does not grant access to the API or rights to Tesla
content, vehicle data, or trademarks.

BayChronicle uses its own project, package, and CLI names. Section 7 of the agreement bars Tesla marks and
product names in application names. Section 14.4 allows limited plain-text
compatibility statements subject to its conditions, including clear source
identification and no implied endorsement.

For deployments that send vehicle data to a hosted chat or serve other users,
review the operator's agreement and the data flow before offering that setup.
The agreement limits disclosure and sublicensing and requires privacy
disclosures when applicable. Operators supply their own authorized
credentials and grant. See the [Fleet API Agreement](https://digitalassets.tesla.com/tesla-contents/image/upload/Fleet-API-Agreement-EN.pdf),
especially sections 4, 5, 7, 9, and 14.

## First GitHub publication

- Confirm the MIT notice and obtain separate approval to publish. Confirm repository owner, name, and visibility.
- Review the complete Git history and the artifacts intended for release.
  Check for credentials, VINs, account and workspace identifiers, private host
  details, and real vehicle responses. Resolve any findings before approving
  a public push. Review earlier commit metadata as part of that pass.
- Confirm the outgoing wheel and source distribution contain only intended
  files, including approved license notices. Use synthetic fixtures in the
  repository and sample output. Keep the live grant, request database, alert
  baseline, and transport credentials outside Git and the build artifacts.
- Run GitHub CI on the approved repository and verify the artifact-download
  path. Package releases can then be published from the approved commit.
  Live deployment remains separate from public repository and package releases.
