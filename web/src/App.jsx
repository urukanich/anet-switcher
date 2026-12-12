import React, { useCallback, useEffect, useState } from "react";
import { NavLink, Route, Routes, useNavigate } from "react-router-dom";
import { api, clearAuth, getAuth, setAuth } from "./api.js";

function useFlash() {
  const [flash, setFlash] = useState(null);
  const show = useCallback((msg, kind = "ok") => {
    setFlash({ msg, kind });
    window.setTimeout(() => setFlash(null), 5000);
  }, []);
  return { flash, show };
}

function Flash({ flash }) {
  if (!flash) return null;
  return <div className={`flash ${flash.kind === "err" ? "err" : "ok"}`}>{flash.msg}</div>;
}

function Login({ onOk }) {
  const [token, setToken] = useState("");
  const [user, setUser] = useState("");
  const [password, setPassword] = useState("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(e) {
    e.preventDefault();
    setBusy(true);
    setErr("");
    try {
      if (token.trim()) setAuth({ token: token.trim(), basic: "" });
      else if (user.trim()) {
        setAuth({ token: "", basic: btoa(`${user}:${password}`) });
      } else {
        clearAuth();
      }
      await api("/health");
      await api("/status");
      onOk();
    } catch (ex) {
      clearAuth();
      setErr(ex.message || "Ошибка входа");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="login">
      <form className="login-card" onSubmit={submit}>
        <h1>
          ANet <span style={{ color: "var(--accent)" }}>Switcher</span>
        </h1>
        <p className="lead">Кабинет управления. Если api_auth выключен — войдите без полей.</p>
        <div className="field">
          <label>Bearer / API key</label>
          <input value={token} onChange={(e) => setToken(e.target.value)} autoComplete="off" />
        </div>
        <div className="field">
          <label>Basic user</label>
          <input value={user} onChange={(e) => setUser(e.target.value)} autoComplete="username" />
        </div>
        <div className="field">
          <label>Basic password</label>
          <input
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            autoComplete="current-password"
          />
        </div>
        {err ? <div className="flash err">{err}</div> : null}
        <button className="primary" type="submit" disabled={busy}>
          {busy ? "…" : "Войти"}
        </button>
      </form>
    </div>
  );
}

function Shell({ children, onLogout }) {
  const [doubleVpn, setDoubleVpn] = useState(false);
  useEffect(() => {
    api("/status")
      .then((s) => setDoubleVpn(!!s.double_vpn_enabled))
      .catch(() => setDoubleVpn(false));
  }, []);
  return (
    <div className="shell">
      <aside className="nav">
        <p className="brand">
          ANet <span>Switcher</span>
        </p>
        <p className="brand-sub">операторский кабинет</p>
        <nav className="nav-links">
          <NavLink to="/" end>
            Dashboard
          </NavLink>
          <NavLink to="/servers">Servers</NavLink>
          <NavLink to="/updates">Updates</NavLink>
          <NavLink to="/bootstrap">Bootstrap</NavLink>
          <NavLink to="/configure">Configure</NavLink>
          <NavLink to="/migrate">Migrate Docker</NavLink>
          {doubleVpn ? <NavLink to="/double-vpn">Double VPN</NavLink> : null}
        </nav>
        <div className="row" style={{ marginTop: "1.5rem" }}>
          <button type="button" onClick={onLogout}>
            Выйти
          </button>
        </div>
      </aside>
      <main className="main">{children}</main>
    </div>
  );
}

function Dashboard({ show }) {
  const [status, setStatus] = useState(null);
  const [events, setEvents] = useState([]);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    const [s, e] = await Promise.all([api("/status"), api("/events?limit=30")]);
    setStatus(s);
    setEvents(e.events || []);
  }, []);

  useEffect(() => {
    load().catch((ex) => show(ex.message, "err"));
    const t = setInterval(() => load().catch(() => {}), 15000);
    return () => clearInterval(t);
  }, [load, show]);

  async function doSwitch() {
    setBusy(true);
    try {
      const r = await api("/switch", { method: "POST", body: "{}" });
      show(`Переключено на ${r.switched_to}`);
      await load();
    } catch (ex) {
      show(ex.message, "err");
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <h1>Dashboard</h1>
      <p className="lead">Состояние round-robin, политика failover и лента событий.</p>
      <div className="grid">
        <div className="panel">
          <h2>Текущий сервер</h2>
          <div className="stat mono">{status?.current_server || "—"}</div>
          <p className="muted">
            egress {status?.egress_ip || "?"} · anet {status?.anet_ok ? "ok" : "fail"}
          </p>
        </div>
        <div className="panel">
          <h2>Failover</h2>
          <div className="stat mono">{status?.failover_policy || "—"}</div>
          <p className="muted">
            client_runtime {status?.client_runtime || "?"} · server_runtime {status?.server_runtime || "?"}
          </p>
        </div>
        <div className="panel">
          <h2>Переключения</h2>
          <div className="stat">{status?.switches_count ?? "—"}</div>
          <p className="muted">can_switch: {String(status?.can_switch)}</p>
          {status?.flap ? (
            <p className="muted" style={{ color: "var(--danger, #b33)" }}>
              flap: {status.flap_count}
              {status.last_flap_at
                ? ` (last ${new Date(status.last_flap_at * 1000).toLocaleString()})`
                : ""}
            </p>
          ) : null}
        </div>
      </div>
      <div className="row">
        <button className="primary" type="button" disabled={busy || !status?.can_switch} onClick={doSwitch}>
          POST /switch
        </button>
        <button type="button" onClick={() => load().catch((ex) => show(ex.message, "err"))}>
          Обновить
        </button>
      </div>
      {status?.last_error ? <div className="flash err">{status.last_error}</div> : null}
      <div className="panel" style={{ marginTop: "1rem" }}>
        <h2>Events</h2>
        <table>
          <thead>
            <tr>
              <th>время</th>
              <th>kind</th>
              <th>ok</th>
              <th>detail</th>
            </tr>
          </thead>
          <tbody>
            {events.map((ev, i) => (
              <tr key={i}>
                <td className="mono">{ev.at ? new Date(ev.at * 1000).toLocaleString() : "—"}</td>
                <td>{ev.kind}</td>
                <td>
                  <span className={`badge ${ev.ok ? "ok" : "bad"}`}>{ev.ok ? "ok" : "fail"}</span>
                </td>
                <td className="mono">{JSON.stringify(ev.detail || {}).slice(0, 120)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}

function Servers({ show }) {
  const [rows, setRows] = useState([]);
  const [busy, setBusy] = useState(null);

  const load = useCallback(async () => {
    const r = await api("/servers/status");
    setRows(r.servers || []);
  }, []);

  useEffect(() => {
    load().catch((ex) => show(ex.message, "err"));
  }, [load, show]);

  async function restart(host) {
    setBusy(host);
    try {
      await api(`/servers/${encodeURIComponent(host)}/restart`, { method: "POST", body: "{}" });
      show(`restart ${host}`);
      await load();
    } catch (ex) {
      show(ex.message, "err");
    } finally {
      setBusy(null);
    }
  }

  return (
    <>
      <h1>Servers</h1>
      <p className="lead">Handshake / SSH и runtime (systemd | docker) по нодам.</p>
      <div className="row">
        <button type="button" onClick={() => load().catch((ex) => show(ex.message, "err"))}>
          Обновить
        </button>
      </div>
      <div className="panel">
        <table>
          <thead>
            <tr>
              <th>server</th>
              <th>anet</th>
              <th>ssh</th>
              <th>runtime</th>
              <th></th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => {
              const host = (r.server || "").split(":")[0];
              return (
                <tr key={r.server}>
                  <td className="mono">{r.server}</td>
                  <td>
                    <span className={`badge ${r.anet?.ok ? "ok" : "bad"}`}>
                      {r.anet?.ok ? "ok" : "fail"} {r.anet?.ms != null ? `${r.anet.ms}ms` : ""}
                    </span>
                  </td>
                  <td>
                    <span className={`badge ${r.ssh?.ok ? "ok" : "bad"}`}>
                      {r.ssh?.ok ? "ok" : "fail"}
                    </span>
                  </td>
                  <td>
                    <span className="badge">{r.runtime || "?"}</span>
                  </td>
                  <td>
                    <button type="button" disabled={busy === host} onClick={() => restart(host)}>
                      restart
                    </button>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </>
  );
}

function Updates({ show }) {
  const [check, setCheck] = useState(null);
  const [applyStatus, setApplyStatus] = useState(null);
  const [target, setTarget] = useState("both");
  const [version, setVersion] = useState("latest");
  const [busy, setBusy] = useState(false);

  const refresh = useCallback(async () => {
    const [c, a] = await Promise.all([api("/updates/check"), api("/updates/apply/status")]);
    setCheck(c);
    setApplyStatus(a);
  }, []);

  useEffect(() => {
    refresh().catch((ex) => show(ex.message, "err"));
  }, [refresh, show]);

  async function apply() {
    setBusy(true);
    try {
      const r = await api("/updates/apply", {
        method: "POST",
        body: JSON.stringify({ target, version, background: true }),
      });
      show(r.ok === false ? r.error || "apply" : "apply started (background)");
      await refresh();
    } catch (ex) {
      show(ex.message, "err");
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <h1>Updates</h1>
      <p className="lead">Сверка тегов с GitHub и POST /updates/apply.</p>
      <div className="row">
        <button type="button" onClick={() => refresh().catch((ex) => show(ex.message, "err"))}>
          Check
        </button>
      </div>
      <div className="panel">
        <h2>check</h2>
        <div className="pre">{JSON.stringify(check, null, 2)}</div>
      </div>
      <div className="panel" style={{ marginTop: "1rem" }}>
        <h2>apply</h2>
        <div className="field">
          <label>target</label>
          <select value={target} onChange={(e) => setTarget(e.target.value)}>
            <option value="client">client</option>
            <option value="servers">servers</option>
            <option value="both">both</option>
          </select>
        </div>
        <div className="field">
          <label>version</label>
          <input value={version} onChange={(e) => setVersion(e.target.value)} />
        </div>
        <button className="primary" type="button" disabled={busy} onClick={apply}>
          Apply (background)
        </button>
        <div className="pre" style={{ marginTop: "0.75rem" }}>
          {JSON.stringify(applyStatus, null, 2)}
        </div>
      </div>
    </>
  );
}

function Bootstrap({ show }) {
  const [host, setHost] = useState("");
  const [version, setVersion] = useState("latest");
  const [dry, setDry] = useState(true);
  const [out, setOut] = useState(null);
  const [busy, setBusy] = useState(false);

  async function run() {
    setBusy(true);
    try {
      const r = await api("/servers/bootstrap", {
        method: "POST",
        body: JSON.stringify({ host, version, dry_run: dry, if_present: "fail" }),
      });
      setOut(r);
      show(dry ? "dry-run ok" : r.ok ? "bootstrap ok" : "bootstrap fail", r.ok ? "ok" : "err");
    } catch (ex) {
      setOut(ex.data || { error: ex.message });
      show(ex.message, "err");
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <h1>Bootstrap</h1>
      <p className="lead">Первичная установка anet-server (systemd или docker по server_runtime).</p>
      <div className="panel">
        <div className="field">
          <label>host</label>
          <input value={host} onChange={(e) => setHost(e.target.value)} placeholder="10.0.0.5" />
        </div>
        <div className="field">
          <label>version</label>
          <input value={version} onChange={(e) => setVersion(e.target.value)} />
        </div>
        <label>
          <input type="checkbox" checked={dry} onChange={(e) => setDry(e.target.checked)} /> dry_run
        </label>
        <div className="row">
          <button className="primary" type="button" disabled={busy || !host} onClick={run}>
            Bootstrap
          </button>
        </div>
      </div>
      {out ? (
        <div className="panel" style={{ marginTop: "1rem" }}>
          <h2>ответ</h2>
          <div className="pre">{JSON.stringify(out, null, 2)}</div>
        </div>
      ) : null}
    </>
  );
}

function Configure({ show }) {
  const [status, setStatus] = useState(null);
  const [templates, setTemplates] = useState([]);
  const [audit, setAudit] = useState([]);
  const [applyName, setApplyName] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      const [st, tpl, au] = await Promise.all([
        api("/servers/config/status"),
        api("/servers/config/templates"),
        api("/servers/config/audit?limit=20"),
      ]);
      setStatus(st);
      setTemplates(Array.isArray(tpl) ? tpl : tpl.templates || []);
      setAudit(au.entries || []);
    } catch (ex) {
      show(ex.message, "err");
    }
  }, [show]);

  useEffect(() => {
    load();
  }, [load]);

  async function configureAll() {
    setBusy(true);
    try {
      const r = await api("/servers/configure", {
        method: "POST",
        body: JSON.stringify({ hosts: null, dry_run: false, restart: true }),
      });
      show(r.ok ? "configure ok" : r.error || "configure fail", r.ok ? "ok" : "err");
      await load();
    } catch (ex) {
      show(ex.message, "err");
    } finally {
      setBusy(false);
    }
  }

  async function applyClient() {
    if (!applyName.trim()) return;
    setBusy(true);
    try {
      const r = await api("/servers/config/apply-client", {
        method: "POST",
        body: JSON.stringify({ template_name: applyName.trim(), restart: true }),
      });
      show(r.ok ? "apply-client ok" : r.error || "fail", r.ok ? "ok" : "err");
    } catch (ex) {
      show(ex.message, "err");
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <h1>Configure</h1>
      <p className="lead">Шаблоны SQLite, apply-client и audit.</p>
      <div className="panel">
        <h2>status</h2>
        <div className="pre">{JSON.stringify(status, null, 2)}</div>
      </div>
      <div className="row">
        <button className="primary" type="button" disabled={busy} onClick={configureAll}>
          Configure all bindings
        </button>
      </div>
      <div className="panel" style={{ marginTop: "1rem" }}>
        <h2>server templates</h2>
        <ul>
          {templates.map((t) => (
            <li key={t.name || t.id} className="mono">
              {t.name} <span className="muted">({t.body_len} B)</span>
            </li>
          ))}
        </ul>
      </div>
      <div className="panel" style={{ marginTop: "1rem" }}>
        <h2>apply-client</h2>
        <div className="field">
          <label>template_name</label>
          <input value={applyName} onChange={(e) => setApplyName(e.target.value)} />
        </div>
        <button type="button" disabled={busy} onClick={applyClient}>
          Apply client template
        </button>
      </div>
      <div className="panel" style={{ marginTop: "1rem" }}>
        <h2>audit</h2>
        <table>
          <thead>
            <tr>
              <th>at</th>
              <th>kind</th>
              <th>ok</th>
            </tr>
          </thead>
          <tbody>
            {audit.map((a) => (
              <tr key={a.id}>
                <td className="mono">{new Date(a.at * 1000).toLocaleString()}</td>
                <td>{a.kind}</td>
                <td>
                  <span className={`badge ${a.ok ? "ok" : "bad"}`}>{a.ok ? "ok" : "fail"}</span>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}

function Migrate({ show }) {
  const [hosts, setHosts] = useState("");
  const [dry, setDry] = useState(true);
  const [installDocker, setInstallDocker] = useState(false);
  const [out, setOut] = useState(null);
  const [busy, setBusy] = useState(false);

  async function run() {
    setBusy(true);
    try {
      const list = hosts
        .split(/[\s,]+/)
        .map((s) => s.trim())
        .filter(Boolean);
      const r = await api("/servers/migrate-to-docker", {
        method: "POST",
        body: JSON.stringify({
          hosts: list.length ? list : null,
          dry_run: dry,
          install_docker: installDocker,
        }),
      });
      setOut(r);
      show(r.ok ? (dry ? "dry-run ok" : "migrate ok") : r.error || "migrate fail", r.ok ? "ok" : "err");
    } catch (ex) {
      setOut(ex.data || { error: ex.message });
      show(ex.message, "err");
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <h1>Migrate to Docker</h1>
      <p className="lead">
        systemd → Docker Compose на удалённых нодах (бэкап и откат при сбое). Проверяются docker и{" "}
        <span className="mono">docker compose</span>.
      </p>
      <div className="panel">
        <div className="field">
          <label>hosts (пусто = все из servers)</label>
          <input value={hosts} onChange={(e) => setHosts(e.target.value)} placeholder="10.0.0.1 10.0.0.2" />
        </div>
        <label>
          <input type="checkbox" checked={dry} onChange={(e) => setDry(e.target.checked)} /> dry_run
        </label>
        <label>
          <input
            type="checkbox"
            checked={installDocker}
            onChange={(e) => setInstallDocker(e.target.checked)}
          />{" "}
          install_docker (Ubuntu/Debian: поставить docker/compose если нет)
        </label>
        <div className="row">
          <button className="primary" type="button" disabled={busy} onClick={run}>
            Migrate
          </button>
        </div>
      </div>
      {out ? (
        <div className="panel" style={{ marginTop: "1rem" }}>
          <h2>результат</h2>
          <div className="pre">{JSON.stringify(out, null, 2)}</div>
        </div>
      ) : null}
    </>
  );
}

function DoubleVpn({ show }) {
  const [st, setSt] = useState(null);
  const [disabled, setDisabled] = useState(false);
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [qrUrl, setQrUrl] = useState(null);
  const [qrMeta, setQrMeta] = useState(null);
  const [endpointProfile, setEndpointProfile] = useState("lan");

  const load = useCallback(async () => {
    try {
      const s = await api("/double-vpn/status");
      setSt(s);
      setDisabled(false);
    } catch (ex) {
      if (ex.status === 403) {
        setDisabled(true);
        setSt(ex.data || { error: ex.message });
      } else throw ex;
    }
  }, []);

  useEffect(() => {
    load().catch((e) => show(e.message, "err"));
  }, [load, show]);

  useEffect(() => {
    if (endpointProfile === "public" && st && !st.endpoint_public) {
      setEndpointProfile("lan");
    }
  }, [st, endpointProfile]);

  async function startStop(action) {
    setBusy(true);
    try {
      await api(`/double-vpn/${action}`, { method: "POST", body: "{}" });
      show(action === "start" ? "WireGuard запущен" : "WireGuard остановлен");
      await load();
    } catch (ex) {
      show(ex.message, "err");
    } finally {
      setBusy(false);
    }
  }

  async function addPeer(e) {
    e.preventDefault();
    setBusy(true);
    try {
      const out = await api("/double-vpn/peers", {
        method: "POST",
        body: JSON.stringify({ name: name.trim() }),
      });
      show(`Peer ${out.peer?.name || name} создан`);
      setName("");
      await load();
    } catch (ex) {
      show(ex.message, "err");
    } finally {
      setBusy(false);
    }
  }

  async function revoke(id) {
    if (!window.confirm(`Удалить peer #${id}?`)) return;
    setBusy(true);
    try {
      await api(`/double-vpn/peers/${id}`, { method: "DELETE" });
      show("Peer удалён");
      setQrUrl(null);
      setQrMeta(null);
      await load();
    } catch (ex) {
      show(ex.message, "err");
    } finally {
      setBusy(false);
    }
  }

  function authHeaders() {
    const a = getAuth();
    const headers = {};
    if (a.token) headers.Authorization = `Bearer ${a.token}`;
    else if (a.basic) headers.Authorization = `Basic ${a.basic}`;
    return headers;
  }

  async function parseFetchError(r) {
    const text = await r.text();
    try {
      const j = JSON.parse(text);
      return j.error || j.message || text || `HTTP ${r.status}`;
    } catch {
      return text || `HTTP ${r.status}`;
    }
  }

  function downloadConfig(id) {
    const q = `?endpoint=${encodeURIComponent(endpointProfile)}`;
    fetch(`/double-vpn/peers/${id}/config${q}`, { headers: authHeaders() })
      .then(async (r) => {
        if (!r.ok) throw new Error(await parseFetchError(r));
        const blob = await r.blob();
        const prof = r.headers.get("X-Endpoint-Profile") || endpointProfile;
        return { blob, prof };
      })
      .then(({ blob, prof }) => {
        const url = URL.createObjectURL(blob);
        const link = document.createElement("a");
        link.href = url;
        link.download = `peer-${id}-${prof}.conf`;
        link.click();
        URL.revokeObjectURL(url);
        show(`Скачан .conf (${prof})`);
      })
      .catch((ex) => show(ex.message || "config error", "err"));
  }

  function showQr(id) {
    const q = `?endpoint=${encodeURIComponent(endpointProfile)}`;
    fetch(`/double-vpn/peers/${id}/qr${q}`, { headers: authHeaders() })
      .then(async (r) => {
        if (!r.ok) throw new Error(await parseFetchError(r));
        const blob = await r.blob();
        return {
          blob,
          prof: r.headers.get("X-Endpoint-Profile") || endpointProfile,
          endpoint: r.headers.get("X-Endpoint") || "",
        };
      })
      .then(({ blob, prof, endpoint }) => {
        if (qrUrl) URL.revokeObjectURL(qrUrl);
        setQrUrl(URL.createObjectURL(blob));
        setQrMeta({ prof, endpoint });
      })
      .catch((ex) => show(ex.message || "QR error", "err"));
  }

  if (disabled) {
    return (
      <div>
        <h1>Double VPN</h1>
        <p className="lead muted">
          Выключено (<code>double_vpn_enabled</code> / <code>ANET_DOUBLE_VPN</code>). Outer WireGuard → выход через
          ANet.
        </p>
      </div>
    );
  }

  const peers = st?.peers || [];
  const hasPublic = !!st?.endpoint_public;

  return (
    <div>
      <h1>Double VPN</h1>
      <p className="lead">Клиенты входят по WireGuard; наружу — через ANet на этом хосте.</p>
      <div className="card">
        <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: "0.75rem" }}>
          <div>
            <div>
              <strong>{st?.iface || "wg0"}</strong>{" "}
              <span className="muted">{st?.up ? "UP" : "DOWN"}</span>
            </div>
            <div className="muted" style={{ fontSize: "0.85rem" }}>
              port {st?.listen_port} · {st?.address} · anet {st?.anet_iface}
            </div>
            <div className="muted" style={{ fontSize: "0.85rem" }}>
              LAN endpoint: <code>{st?.endpoint || "—"}</code>
              {hasPublic ? (
                <>
                  {" · "}
                  Public: <code>{st.endpoint_public}</code>
                </>
              ) : (
                <> · Public: не задан (<code>double_vpn_endpoint_public</code>)</>
              )}
            </div>
          </div>
          <div className="row">
            <button type="button" className="primary" disabled={busy} onClick={() => startStop("start")}>
              Start
            </button>
            <button type="button" disabled={busy} onClick={() => startStop("stop")}>
              Stop
            </button>
            <button type="button" disabled={busy} onClick={() => load().catch((e) => show(e.message, "err"))}>
              Refresh
            </button>
          </div>
        </div>
      </div>

      <h2 style={{ marginTop: "1.5rem" }}>Peers</h2>
      <div className="row" style={{ gap: "0.75rem", marginBottom: "0.75rem", flexWrap: "wrap", alignItems: "center" }}>
        <span className="muted" style={{ fontSize: "0.9rem" }}>
          Endpoint в .conf / QR:
        </span>
        <label className="row" style={{ gap: "0.35rem", alignItems: "center" }}>
          <input
            type="radio"
            name="dvpn-endpoint"
            checked={endpointProfile === "lan"}
            onChange={() => setEndpointProfile("lan")}
          />
          LAN
        </label>
        <label className="row" style={{ gap: "0.35rem", alignItems: "center" }}>
          <input
            type="radio"
            name="dvpn-endpoint"
            checked={endpointProfile === "public"}
            disabled={!hasPublic}
            onChange={() => setEndpointProfile("public")}
          />
          Public{hasPublic ? "" : " (нет в конфиге)"}
        </label>
      </div>
      <form className="row" onSubmit={addPeer} style={{ gap: "0.5rem", marginBottom: "1rem" }}>
        <input
          placeholder="имя peer"
          value={name}
          onChange={(e) => setName(e.target.value)}
          required
          style={{ minWidth: "12rem" }}
        />
        <button className="primary" type="submit" disabled={busy || !name.trim()}>
          Add peer
        </button>
      </form>

      <table className="table">
        <thead>
          <tr>
            <th>ID</th>
            <th>Name</th>
            <th>Address</th>
            <th>Handshake</th>
            <th />
          </tr>
        </thead>
        <tbody>
          {peers.map((p) => (
            <tr key={p.id}>
              <td>{p.id}</td>
              <td>{p.name}</td>
              <td>
                <code>{p.address}</code>
              </td>
              <td className="muted">{p.latest_handshake || "—"}</td>
              <td className="row">
                {p.has_private_key !== false ? (
                  <>
                    <button type="button" onClick={() => downloadConfig(p.id)}>
                      .conf
                    </button>
                    <button type="button" onClick={() => showQr(p.id)}>
                      QR
                    </button>
                  </>
                ) : (
                  <span className="muted" style={{ fontSize: "0.85rem" }}>
                    импорт (есть клиентский .conf)
                  </span>
                )}
                <button type="button" onClick={() => revoke(p.id)}>
                  Revoke
                </button>
              </td>
            </tr>
          ))}
          {!peers.length ? (
            <tr>
              <td colSpan={5} className="muted">
                Нет peers
              </td>
            </tr>
          ) : null}
        </tbody>
      </table>
      {qrUrl ? (
        <div className="card" style={{ marginTop: "1rem", maxWidth: "16rem" }}>
          {qrMeta ? (
            <p className="muted" style={{ fontSize: "0.8rem", marginTop: 0 }}>
              QR ({qrMeta.prof}): <code>{qrMeta.endpoint || "—"}</code>
            </p>
          ) : null}
          <img src={qrUrl} alt="WireGuard QR" style={{ width: "100%", height: "auto" }} />
        </div>
      ) : null}
    </div>
  );
}

export default function App() {
  const [authed, setAuthed] = useState(false);
  const [checking, setChecking] = useState(true);
  const { flash, show } = useFlash();
  const navigate = useNavigate();

  useEffect(() => {
    (async () => {
      try {
        await api("/status");
        setAuthed(true);
      } catch {
        const a = getAuth();
        if (!a.token && !a.basic) setAuthed(false);
        else setAuthed(false);
      } finally {
        setChecking(false);
      }
    })();
  }, []);

  if (checking) return <div className="login muted">Загрузка…</div>;
  if (!authed) return <Login onOk={() => setAuthed(true)} />;

  return (
    <Shell
      onLogout={() => {
        clearAuth();
        setAuthed(false);
        navigate("/");
      }}
    >
      <Flash flash={flash} />
      <Routes>
        <Route path="/" element={<Dashboard show={show} />} />
        <Route path="/servers" element={<Servers show={show} />} />
        <Route path="/updates" element={<Updates show={show} />} />
        <Route path="/bootstrap" element={<Bootstrap show={show} />} />
        <Route path="/configure" element={<Configure show={show} />} />
        <Route path="/migrate" element={<Migrate show={show} />} />
        <Route path="/double-vpn" element={<DoubleVpn show={show} />} />
      </Routes>
    </Shell>
  );
}
