# Security

If you believe you have found a security vulnerability in **anet-switcher**, please report it responsibly.

- Prefer **private** communication (direct message to maintainers or a security advisory in the hosting platform), not a public issue, if the flaw is exploitable in a typical deployment.
- Include: affected version or commit, configuration surface (e.g. `api_auth`, `remote_management`), and steps to reproduce or impact analysis.

We do not guarantee SLA for triage; critical fixes will be addressed as capacity allows.

**Operational reminders**

- Do not expose the HTTP API to untrusted networks without **`api_auth_enabled`** and/or a reverse proxy with TLS and access control.
- Docker Compose по умолчанию слушает **`0.0.0.0`** (доступ из LAN). Для доверенной домашней/офисной сети это ок; иначе задайте **`ANET_API_AUTH=1`** и **`ANET_API_BEARER_TOKEN`**.
- Behind a reverse proxy, set **`api_trust_x_forwarded_for = true`** only if the proxy strips/forges `X-Forwarded-For` correctly (default: ignore the header — protects rate-limit spoofing).
- **`POST /updates/apply`**, **`POST /servers/bootstrap`**, **`POST /servers/configure`**, **`POST /servers/migrate-to-docker`** are high-impact; restrict by network and authentication. **`install_docker=true`** on migrate runs remote **`apt`** (Ubuntu/Debian) as the SSH user — treat as root-equivalent.
- **Double VPN** (`double_vpn_enabled`): exposes a WireGuard UDP listen port on the switcher host and manages peer keys via API — require **`api_auth`**, firewall the WG port deliberately (LAN-only vs public forward), and protect `double_vpn_data_dir` / SQLite on disk. Publishing **`double_vpn_endpoint_public`** does not open the port by itself — you must NAT/firewall intentionally. Optional **`double_vpn_alt_ports`** (e.g. UDP 443→listen) also needs an explicit WAN forward on the router.
- The SQLite config database and `switcher.toml` / `client.toml` contain sensitive material — exclude them from backups that are publicly readable.
