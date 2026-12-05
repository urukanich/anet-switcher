const TOKEN_KEY = "anet_switcher_token";
const BASIC_KEY = "anet_switcher_basic";

export function getAuth() {
  return {
    token: sessionStorage.getItem(TOKEN_KEY) || "",
    basic: sessionStorage.getItem(BASIC_KEY) || "",
  };
}

export function setAuth({ token, basic }) {
  if (token) sessionStorage.setItem(TOKEN_KEY, token);
  else sessionStorage.removeItem(TOKEN_KEY);
  if (basic) sessionStorage.setItem(BASIC_KEY, basic);
  else sessionStorage.removeItem(BASIC_KEY);
}

export function clearAuth() {
  sessionStorage.removeItem(TOKEN_KEY);
  sessionStorage.removeItem(BASIC_KEY);
}

export async function api(path, options = {}) {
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
