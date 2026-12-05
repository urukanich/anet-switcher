const TOKEN_KEY = "anet_switcher_token";
const BASIC_KEY = "anet_switcher_basic";


function esc(s) {
  return String(s ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}


function getAuth() {
  return {
    token: sessionStorage.getItem(TOKEN_KEY) || "",
    basic: sessionStorage.getItem(BASIC_KEY) || "",
  };
}
function setAuth({ token, basic }) {
  if (token) sessionStorage.setItem(TOKEN_KEY, token);
  else sessionStorage.removeItem(TOKEN_KEY);
  if (basic) sessionStorage.setItem(BASIC_KEY, basic);
  else sessionStorage.removeItem(BASIC_KEY);
}
function clearAuth() {
  sessionStorage.removeItem(TOKEN_KEY);
  sessionStorage.removeItem(BASIC_KEY);
}

async function api(path, options = {}) {
  const headers = new Headers(options.headers || {});
  if (!headers.has("Content-Type") && options.body && typeof options.body === "string") {
    headers.set("Content-Type", "application/json");
  }
  const { token, basic } = getAuth();
  if (token) headers.set("Authorization", `Bearer ${token}`);
  else if (basic) headers.set("Authorization", `Basic ${basic}`);
  const res = await fetch(path, { ...options, headers });
  const text = await res.text();
  let data = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = { raw: text };
  }
  if (!res.ok) {
    const err = new Error((data && (data.error || data.message)) || `HTTP ${res.status}`);
    err.status = res.status;
    err.data = data;
    throw err;
  }
  return data;
}

function el(html) {
  const t = document.createElement("template");
  t.innerHTML = html.trim();
  return t.content.firstElementChild;
}

function route() {
  const p = location.pathname.replace(/^\/ui\/?/, "") || "";
  return "/" + p.replace(/^\//, "");
}

function navigate(path) {
  history.pushState({}, "", "/ui" + (path === "/" ? "/" : path));
  render();
}

let flash = null;
function show(msg, kind = "ok") {
  flash = { msg, kind };
  render();
  setTimeout(() => {
    flash = null;
    render();
  }, 4500);
}

async function tryAuth() {
  try {
    await api("/status");
    return true;
  } catch {
    return false;
  }
}

function loginView() {
  const root = el(`<div class="login"><form class="login-card">
    <h1>ANet <span style="color:var(--accent)">Switcher</span></h1>
    <p class="lead">Кабинет. Если api_auth выключен — войдите с пустыми полями.</p>
    <div class="field"><label>Bearer / API key</label><input name="token" autocomplete="off"/></div>
    <div class="field"><label>Basic user</label><input name="user" autocomplete="username"/></div>
    <div class="field"><label>Basic password</label><input name="password" type="password" autocomplete="current-password"/></div>
    <div class="err"></div>
    <button class="primary" type="submit">Войти</button>
  </form></div>`);
  root.querySelector("form").onsubmit = async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    const token = String(fd.get("token") || "").trim();
    const user = String(fd.get("user") || "").trim();
    const password = String(fd.get("password") || "");
    const errBox = root.querySelector(".err");
    errBox.innerHTML = "";
    try {
      if (token) setAuth({ token, basic: "" });
      else if (user) setAuth({ token: "", basic: btoa(`${user}:${password}`) });
      else clearAuth();
      await api("/status");
      state.authed = true;
      render();
    } catch (ex) {
      clearAuth();
      errBox.innerHTML = `<div class="flash err">${esc(ex.message)}</div>`;
    }
  };
  return root;
}

function shell(content) {
  const links = [
    ["/", "Dashboard"],
    ["/servers", "Servers"],
    ["/updates", "Updates"],
    ["/bootstrap", "Bootstrap"],
    ["/configure", "Configure"],
    ["/migrate", "Migrate Docker"],
  ];
  const r = route();
  const nav = links
    .map(
      ([href, label]) =>
        `<a href="/ui${href === "/" ? "/" : href}" class="${r === href ? "active" : ""}" data-nav="${href}">${label}</a>`
    )
    .join("");
  const wrap = el(`<div class="shell">
    <aside class="nav">
      <p class="brand">ANet <span>Switcher</span></p>
      <p class="brand-sub">операторский кабинет</p>
      <nav class="nav-links">${nav}</nav>
      <div class="row" style="margin-top:1.5rem"><button type="button" data-logout>Выйти</button></div>
    </aside>
    <main class="main">
      ${flash ? `<div class="flash ${flash.kind === "err" ? "err" : "ok"}">${esc(flash.msg)}</div>` : ""}
      <div data-page></div>
    </main>
  </div>`);
  wrap.querySelector("[data-page]").appendChild(content);
  wrap.querySelectorAll("[data-nav]").forEach((a) => {
    a.addEventListener("click", (e) => {
      e.preventDefault();
      navigate(a.getAttribute("data-nav"));
    });
  });
  wrap.querySelector("[data-logout]").onclick = () => {
    clearAuth();
    state.authed = false;
    render();
  };
  return wrap;
}

async function pageDashboard() {
  const box = el(`<div>
    <h1>Dashboard</h1>
    <p class="lead">Состояние round-robin, failover и события.</p>
    <div class="grid" data-cards></div>
    <div class="row">
      <button class="primary" data-switch type="button">POST /switch</button>
      <button data-reload type="button">Обновить</button>
    </div>
    <div class="panel" style="margin-top:1rem"><h2>Events</h2><div data-events></div></div>
  </div>`);
  async function load() {
    const [s, e] = await Promise.all([api("/status"), api("/events?limit=30")]);
    box.querySelector("[data-cards]").innerHTML = `
      <div class="panel"><h2>Текущий сервер</h2><div class="stat mono">${esc(s.current_server || "—")}</div>
      <p class="muted">egress ${esc(s.egress_ip || "?")} · anet ${s.anet_ok ? "ok" : "fail"}</p></div>
      <div class="panel"><h2>Failover</h2><div class="stat mono">${esc(s.failover_policy || "—")}</div>
      <p class="muted">client ${esc(s.client_runtime || "?")} · server ${esc(s.server_runtime || "?")}</p></div>
      <div class="panel"><h2>Переключения</h2><div class="stat">${esc(s.switches_count ?? "—")}</div>
      <p class="muted">can_switch: ${esc(s.can_switch)}</p></div>`;
    box.querySelector("[data-switch]").disabled = !s.can_switch;
    const rows = (e.events || [])
      .map(
        (ev) => `<tr>
        <td class="mono">${ev.at ? new Date(ev.at * 1000).toLocaleString() : "—"}</td>
        <td>${esc(ev.kind)}</td>
        <td><span class="badge ${ev.ok ? "ok" : "bad"}">${ev.ok ? "ok" : "fail"}</span></td>
        <td class="mono">${esc(JSON.stringify(ev.detail || {}).slice(0, 120))}</td></tr>`
      )
      .join("");
    box.querySelector("[data-events]").innerHTML = `<table><thead><tr><th>время</th><th>kind</th><th>ok</th><th>detail</th></tr></thead><tbody>${rows}</tbody></table>`;
  }
  box.querySelector("[data-reload]").onclick = () => load().catch((ex) => show(ex.message, "err"));
  box.querySelector("[data-switch]").onclick = async () => {
    try {
      const r = await api("/switch", { method: "POST", body: "{}" });
      show(`Переключено на ${r.switched_to}`);
      await load();
    } catch (ex) {
      show(ex.message, "err");
    }
  };
  await load();
  return box;
}

async function pageServers() {
  const box = el(`<div>
    <h1>Servers</h1>
    <p class="lead">Handshake / SSH и runtime.</p>
    <div class="row"><button data-reload type="button">Обновить</button></div>
    <div class="panel"><div data-table></div></div>
  </div>`);
  async function load() {
    const r = await api("/servers/status");
    const rows = (r.servers || [])
      .map((row) => {
        const host = (row.server || "").split(":")[0];
        return `<tr>
          <td class="mono">${esc(row.server)}</td>
          <td><span class="badge ${row.anet?.ok ? "ok" : "bad"}">${row.anet?.ok ? "ok" : "fail"} ${row.anet?.ms ?? ""}ms</span></td>
          <td><span class="badge ${row.ssh?.ok ? "ok" : "bad"}">${row.ssh?.ok ? "ok" : "fail"}</span></td>
          <td><span class="badge">${esc(row.runtime || "?")}</span></td>
          <td><button type="button" data-host="${esc(host)}">restart</button></td></tr>`;
      })
      .join("");
    const tbl = el(
      `<table><thead><tr><th>server</th><th>anet</th><th>ssh</th><th>runtime</th><th></th></tr></thead><tbody>${rows}</tbody></table>`
    );
    tbl.querySelectorAll("[data-host]").forEach((b) => {
      b.onclick = async () => {
        try {
          await api(`/servers/${encodeURIComponent(b.dataset.host)}/restart`, {
            method: "POST",
            body: "{}",
          });
          show(`restart ${b.dataset.host}`);
          await load();
        } catch (ex) {
          show(ex.message, "err");
        }
      };
    });
    box.querySelector("[data-table]").replaceChildren(tbl);
  }
  box.querySelector("[data-reload]").onclick = () => load().catch((ex) => show(ex.message, "err"));
  await load();
  return box;
}

async function pageUpdates() {
  const box = el(`<div>
    <h1>Updates</h1>
    <p class="lead">GitHub check / apply.</p>
    <div class="panel"><h2>check</h2><div class="pre" data-check></div></div>
    <div class="panel" style="margin-top:1rem">
      <h2>apply</h2>
      <div class="field"><label>target</label>
        <select data-target><option>both</option><option>client</option><option>servers</option></select></div>
      <div class="field"><label>version</label><input data-ver value="latest"/></div>
      <button class="primary" data-apply type="button">Apply (background)</button>
      <div class="pre" style="margin-top:.75rem" data-ast></div>
    </div>
  </div>`);
  async function load() {
    const [c, a] = await Promise.all([api("/updates/check"), api("/updates/apply/status")]);
    box.querySelector("[data-check]").textContent = JSON.stringify(c, null, 2);
    box.querySelector("[data-ast]").textContent = JSON.stringify(a, null, 2);
  }
  box.querySelector("[data-apply]").onclick = async () => {
    try {
      await api("/updates/apply", {
        method: "POST",
        body: JSON.stringify({
          target: box.querySelector("[data-target]").value,
          version: box.querySelector("[data-ver]").value,
          background: true,
        }),
      });
      show("apply started");
      await load();
    } catch (ex) {
      show(ex.message, "err");
    }
  };
  await load();
  return box;
}

async function pageBootstrap() {
  const box = el(`<div>
    <h1>Bootstrap</h1>
    <p class="lead">Установка anet-server (runtime из server_runtime).</p>
    <div class="panel">
      <div class="field"><label>host</label><input data-host/></div>
      <div class="field"><label>version</label><input data-ver value="latest"/></div>
      <label><input type="checkbox" data-dry checked/> dry_run</label>
      <div class="row"><button class="primary" data-go type="button">Bootstrap</button></div>
    </div>
    <div class="panel" style="margin-top:1rem"><h2>ответ</h2><div class="pre" data-out>—</div></div>
  </div>`);
  box.querySelector("[data-go]").onclick = async () => {
    try {
      const r = await api("/servers/bootstrap", {
        method: "POST",
        body: JSON.stringify({
          host: box.querySelector("[data-host]").value.trim(),
          version: box.querySelector("[data-ver]").value.trim() || "latest",
          dry_run: box.querySelector("[data-dry]").checked,
          if_present: "fail",
        }),
      });
      box.querySelector("[data-out]").textContent = JSON.stringify(r, null, 2);
      show(r.ok ? "ok" : "fail", r.ok ? "ok" : "err");
    } catch (ex) {
      box.querySelector("[data-out]").textContent = JSON.stringify(ex.data || { error: ex.message }, null, 2);
      show(ex.message, "err");
    }
  };
  return box;
}

async function pageConfigure() {
  const box = el(`<div>
    <h1>Configure</h1>
    <p class="lead">Шаблоны, configure, apply-client, audit.</p>
    <div class="panel"><h2>status</h2><div class="pre" data-st>—</div></div>
    <div class="row"><button class="primary" data-cfg type="button">Configure all</button></div>
    <div class="panel" style="margin-top:1rem"><h2>templates</h2><ul data-tpl></ul></div>
    <div class="panel" style="margin-top:1rem">
      <h2>apply-client</h2>
      <div class="field"><label>template_name</label><input data-cname/></div>
      <button data-ac type="button">Apply client</button>
    </div>
    <div class="panel" style="margin-top:1rem"><h2>audit</h2><div data-au></div></div>
  </div>`);
  async function load() {
    const [st, tpl, au] = await Promise.all([
      api("/servers/config/status"),
      api("/servers/config/templates"),
      api("/servers/config/audit?limit=20"),
    ]);
    box.querySelector("[data-st]").textContent = JSON.stringify(st, null, 2);
    const list = Array.isArray(tpl) ? tpl : tpl.templates || [];
    box.querySelector("[data-tpl]").innerHTML = list
      .map((t) => `<li class="mono">${t.name} <span class="muted">(${t.body_len} B)</span></li>`)
      .join("");
    const rows = (au.entries || [])
      .map(
        (a) =>
          `<tr><td class="mono">${new Date(a.at * 1000).toLocaleString()}</td><td>${a.kind}</td>
          <td><span class="badge ${a.ok ? "ok" : "bad"}">${a.ok ? "ok" : "fail"}</span></td></tr>`
      )
      .join("");
    box.querySelector("[data-au]").innerHTML =
      `<table><thead><tr><th>at</th><th>kind</th><th>ok</th></tr></thead><tbody>${rows}</tbody></table>`;
  }
  box.querySelector("[data-cfg]").onclick = async () => {
    try {
      const r = await api("/servers/configure", {
        method: "POST",
        body: JSON.stringify({ hosts: null, dry_run: false, restart: true }),
      });
      show(r.ok ? "configure ok" : r.error || "fail", r.ok ? "ok" : "err");
      await load();
    } catch (ex) {
      show(ex.message, "err");
    }
  };
  box.querySelector("[data-ac]").onclick = async () => {
    try {
      const r = await api("/servers/config/apply-client", {
        method: "POST",
        body: JSON.stringify({
          template_name: box.querySelector("[data-cname]").value.trim(),
          restart: true,
        }),
      });
      show(r.ok ? "apply-client ok" : r.error || "fail", r.ok ? "ok" : "err");
    } catch (ex) {
      show(ex.message, "err");
    }
  };
  try {
    await load();
  } catch (ex) {
    show(ex.message, "err");
  }
  return box;
}

async function pageMigrate() {
  const box = el(`<div>
    <h1>Migrate to Docker</h1>
    <p class="lead">systemd → Docker Compose на нодах.</p>
    <div class="panel">
      <div class="field"><label>hosts (пусто = все)</label><input data-hosts placeholder="10.0.0.1"/></div>
      <label><input type="checkbox" data-dry checked/> dry_run</label>
      <div class="row"><button class="primary" data-go type="button">Migrate</button></div>
    </div>
    <div class="panel" style="margin-top:1rem"><h2>результат</h2><div class="pre" data-out>—</div></div>
  </div>`);
  box.querySelector("[data-go]").onclick = async () => {
    const list = box
      .querySelector("[data-hosts]")
      .value.split(/[\s,]+/)
      .map((s) => s.trim())
      .filter(Boolean);
    try {
      const r = await api("/servers/migrate-to-docker", {
        method: "POST",
        body: JSON.stringify({ hosts: list.length ? list : null, dry_run: box.querySelector("[data-dry]").checked }),
      });
      box.querySelector("[data-out]").textContent = JSON.stringify(r, null, 2);
      show(r.ok ? "ok" : r.error || "fail", r.ok ? "ok" : "err");
    } catch (ex) {
      box.querySelector("[data-out]").textContent = JSON.stringify(ex.data || { error: ex.message }, null, 2);
      show(ex.message, "err");
    }
  };
  return box;
}

const state = { authed: false, ready: false };

async function render() {
  const root = document.getElementById("root");
  if (!state.ready) {
    root.innerHTML = `<div class="login muted">Загрузка…</div>`;
    state.authed = await tryAuth();
    state.ready = true;
  }
  if (!state.authed) {
    root.replaceChildren(loginView());
    return;
  }
  const r = route();
  let page;
  try {
    if (r === "/servers") page = await pageServers();
    else if (r === "/updates") page = await pageUpdates();
    else if (r === "/bootstrap") page = await pageBootstrap();
    else if (r === "/configure") page = await pageConfigure();
    else if (r === "/migrate") page = await pageMigrate();
    else page = await pageDashboard();
  } catch (ex) {
    if (ex.status === 401) {
      state.authed = false;
      clearAuth();
      root.replaceChildren(loginView());
      return;
    }
    page = el(`<div class="flash err">${esc(ex.message)}</div>`);
  }
  root.replaceChildren(shell(page));
}

window.addEventListener("popstate", () => render());
render();
