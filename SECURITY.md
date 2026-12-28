# Reporting a security issue

Use GitHub private vulnerability reporting when enabled. If unavailable,
ask the maintainer for a private channel without posting incident details.
Use synthetic examples. Never attach OAuth grants, caller credentials,
vehicle identifiers, location data, invoices or raw API responses.

## Deployment boundary

Keep all secrets and local state outside the repository. Run the broker on
loopback and isolate its operating system account from untrusted clients.
Use one project grant per client, rotate credentials on suspected exposure
and remove a client from the allowlist to revoke access. Review the
[project scope and limitations](README.md#project-scoped-grants) before
enabling access. The local CLI and direct stdio mode assume a trusted host.
