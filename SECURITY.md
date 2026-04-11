# Security

If you believe you have found a security vulnerability in **anet-switcher**, please report it responsibly.

- Prefer **private** communication (direct message to maintainers or a security advisory in the hosting platform), not a public issue, if the flaw is exploitable in a typical deployment.
- Include: affected version or commit, configuration surface (e.g. `api_auth`, `remote_management`), and steps to reproduce or impact analysis.

We do not guarantee SLA for triage; critical fixes will be addressed as capacity allows.

**Operational reminders**

- Do not expose the HTTP API to untrusted networks without **`api_auth_enabled`** and/or a reverse proxy with TLS and access control.
- **`POST /updates/apply`**, **`POST /servers/bootstrap`**, **`POST /servers/configure`** and similar endpoints are high-impact; restrict by network and authentication.
- The SQLite config database and `switcher.toml` / `client.toml` contain sensitive material — exclude them from backups that are publicly readable.
