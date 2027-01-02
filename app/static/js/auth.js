import { activateFocusTrap, releaseFocusTrap } from "./navigation.js";
import { clearUserPrefs, state } from "./state.js";
import { getCookie, registerAuthHandlers, toast } from "./utils.js";

let refreshPromise = null;
let onAuthenticatedCallback = null;
let onSessionClearedCallback = null;

export async function attemptTokenRefresh() {
  if (refreshPromise) return refreshPromise;
  refreshPromise = (async () => {
    try {
      const csrf = getCookie("gg_csrf_token");
      const headers = csrf ? { "X-CSRF-Token": csrf } : {};
      const res = await fetch("/api/auth/refresh", {
        method: "POST",
        credentials: "same-origin",
        headers,
      });
      if (!res.ok) {
        state.auth.user = null;
        renderAuthUser();
        return false;
      }
      const data = await res.json();
      state.auth.user = data.user || null;
      renderAuthUser();
      return true;
    } catch (_) {
      return false;
    } finally {
      refreshPromise = null;
    }
  })();
  return refreshPromise;
}

export function showAuthOverlay(reason = "") {
  const overlay = document.getElementById("authOverlay");
  const errEl = document.getElementById("authErrorBanner");
  if (!overlay) return;
  const opener = document.activeElement;
  overlay.classList.remove("hidden");
  if (errEl) {
    errEl.textContent = reason || "";
    errEl.classList.toggle("hidden", !reason);
  }
  activateFocusTrap(overlay, opener);
}

export function hideAuthOverlay() {
  const overlay = document.getElementById("authOverlay");
  const errEl = document.getElementById("authErrorBanner");
  if (overlay) {
    overlay.classList.add("hidden");
    releaseFocusTrap(overlay);
  }
  if (errEl) {
    errEl.textContent = "";
    errEl.classList.add("hidden");
  }
}

function renderAuthUser() {
  const badge = document.getElementById("authUserBadge");
  const logoutBtn = document.getElementById("logoutBtn");
  const user = state.auth?.user;
  const visible = Boolean(user);
  if (badge) {
    badge.textContent = user ? (user.display_name || user.email) : "";
    badge.classList.toggle("hidden", !visible);
  }
  if (logoutBtn) {
    logoutBtn.classList.toggle("hidden", !visible);
  }
}

function switchAuthMode(mode) {
  const loginForm = document.getElementById("loginForm");
  const regForm = document.getElementById("registerForm");
  const tabLogin = document.getElementById("authTabLogin");
  const tabReg = document.getElementById("authTabRegister");
  const errEl = document.getElementById("authErrorBanner");
  if (errEl) {
    errEl.textContent = "";
    errEl.classList.add("hidden");
  }
  const isReg = mode === "register";
  if (loginForm) loginForm.classList.toggle("hidden", isReg);
  if (regForm) regForm.classList.toggle("hidden", !isReg);
  if (tabLogin) {
    tabLogin.classList.toggle("active", !isReg);
    tabLogin.setAttribute("aria-selected", !isReg ? "true" : "false");
  }
  if (tabReg) {
    tabReg.classList.toggle("active", isReg);
    tabReg.setAttribute("aria-selected", isReg ? "true" : "false");
  }
}

async function handleAuthSubmit(url, payload) {
  const errEl = document.getElementById("authErrorBanner");
  if (errEl) {
    errEl.textContent = "";
    errEl.classList.add("hidden");
  }
  const res = await fetch(url, {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  let data = {};
  try {
    data = await res.json();
  } catch (_) {}
  if (!res.ok) {
    const msg = data.detail || `Error ${res.status}`;
    if (errEl) {
      errEl.textContent = msg;
      errEl.classList.remove("hidden");
    }
    return false;
  }
  const prevUserId = state.auth?.user?.id || null;
  state.auth.user = data.user || null;
  if (prevUserId && prevUserId !== state.auth.user?.id) {
    clearUserPrefs(prevUserId);
    if (typeof onSessionClearedCallback === "function") {
      onSessionClearedCallback();
    }
  }
  const loginPw = document.getElementById("loginPassword");
  const regPw = document.getElementById("registerPassword");
  if (loginPw) loginPw.value = "";
  if (regPw) regPw.value = "";
  renderAuthUser();
  hideAuthOverlay();
  if (typeof onAuthenticatedCallback === "function") {
    await onAuthenticatedCallback();
  }
  return true;
}

export async function initAuth(onAuthenticated, { onSessionCleared } = {}) {
  onAuthenticatedCallback = onAuthenticated;
  onSessionClearedCallback = typeof onSessionCleared === "function" ? onSessionCleared : null;
  registerAuthHandlers({
    onRefresh: attemptTokenRefresh,
    onUnauthorized: (msg) => {
      const prevUserId = state.auth?.user?.id || null;
      state.auth.user = null;
      renderAuthUser();
      clearUserPrefs(prevUserId);
      if (typeof onSessionClearedCallback === "function") {
        onSessionClearedCallback();
      }
      showAuthOverlay(msg);
    },
  });

  document.getElementById("authTabLogin")?.addEventListener("click", () => switchAuthMode("login"));
  document.getElementById("authTabRegister")?.addEventListener("click", () => switchAuthMode("register"));

  document.getElementById("loginForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const email = document.getElementById("loginEmail")?.value?.trim() || "";
    const password = document.getElementById("loginPassword")?.value || "";
    await handleAuthSubmit("/api/auth/login", { email, password });
  });

  document.getElementById("registerForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const displayName = document.getElementById("registerName")?.value?.trim() || null;
    const email = document.getElementById("registerEmail")?.value?.trim() || "";
    const password = document.getElementById("registerPassword")?.value || "";
    await handleAuthSubmit("/api/auth/register", {
      display_name: displayName,
      email,
      password,
    });
  });

  document.getElementById("logoutBtn")?.addEventListener("click", async () => {
    const csrf = getCookie("gg_csrf_token");
    await fetch("/api/auth/logout", {
      method: "POST",
      credentials: "same-origin",
      headers: csrf ? { "X-CSRF-Token": csrf } : {},
    });
    const prevUserId = state.auth?.user?.id || null;
    state.auth.user = null;
    renderAuthUser();
    clearUserPrefs(prevUserId);
    if (typeof onSessionClearedCallback === "function") {
      onSessionClearedCallback();
    }
    toast("Sesión cerrada");
    if (state.auth.enabled) {
      showAuthOverlay();
    }
  });

  try {
    const res = await fetch("/api/auth/status", { credentials: "same-origin" });
    if (res.ok) {
      const data = await res.json();
      state.auth = {
        enabled: Boolean(data.auth_enabled),
        registrationOpen: data.registration_open !== false,
        user: data.user || null,
      };
      const tabReg = document.getElementById("authTabRegister");
      if (tabReg) tabReg.classList.toggle("hidden", !state.auth.registrationOpen);
      renderAuthUser();
      if (state.auth.enabled && !data.authenticated) {
        showAuthOverlay();
        return false;
      }
    }
  } catch (_) {}

  hideAuthOverlay();
  return true;
}
