import { MONTH_NAMES, MONTH_SHORT, state } from "./state.js";

export const CURRENCY_CONFIGS = {
  CLP: { symbol: "$", locale: "es-CL", decimals: 0 },
  USD: { symbol: "US$", locale: "en-US", decimals: 2 },
  EUR: { symbol: "€", locale: "de-DE", decimals: 2 },
  PEN: { symbol: "S/", locale: "es-PE", decimals: 2 },
  COP: { symbol: "COP$", locale: "es-CO", decimals: 0 },
  MXN: { symbol: "MX$", locale: "es-MX", decimals: 2 },
  ARS: { symbol: "AR$", locale: "es-AR", decimals: 2 },
};

export function getCurrencyConfig(currencyCode) {
  const code = String(currencyCode || state.workspace?.default_currency || "CLP").toUpperCase();
  const cfg = CURRENCY_CONFIGS[code] || CURRENCY_CONFIGS.CLP;
  return { code: CURRENCY_CONFIGS[code] ? code : "CLP", ...cfg };
}

export function getCurrencyInputConfig(currencyCode) {
  const cfg = getCurrencyConfig(currencyCode);
  const isZeroDecimal = cfg.decimals === 0;
  return {
    code: cfg.code,
    symbol: cfg.symbol,
    decimals: cfg.decimals,
    budgetStep: isZeroDecimal ? 5000 : 1,
    limitStep: isZeroDecimal ? 10000 : 1,
    chartFloor: isZeroDecimal ? 100000 : 100,
  };
}

export function fmtCurrency(val, currencyCode) {
  const code = String(currencyCode || state.workspace?.default_currency || "CLP").toUpperCase();
  const cfg = CURRENCY_CONFIGS[code] || CURRENCY_CONFIGS.CLP;
  const raw = Number(val);
  const safe = Number.isFinite(raw) ? raw : 0;
  if (cfg.decimals === 0) {
    const n = Math.round(safe);
    const sign = n < 0 ? "-" : "";
    return `${sign}${cfg.symbol}${Math.abs(n).toLocaleString(cfg.locale)}`;
  }
  const sign = safe < 0 ? "-" : "";
  const formatted = Math.abs(safe).toLocaleString(cfg.locale, {
    minimumFractionDigits: cfg.decimals,
    maximumFractionDigits: cfg.decimals,
  });
  return `${sign}${cfg.symbol}${formatted}`;
}

export function fmtCLP(val) {
  const activeCurrency = (state.workspace?.default_currency || "CLP").toUpperCase();
  if (activeCurrency !== "CLP") {
    return fmtCurrency(val, activeCurrency);
  }
  const n = Math.round(Number(val) || 0);
  const sign = n < 0 ? "-" : "";
  return `${sign}$${Math.abs(n).toLocaleString("es-CL")}`;
}

export function fmtMonth(ym) {
  if (!ym || !ym.includes("-")) return ym || "";
  const [y, m] = ym.split("-");
  const idx = parseInt(m, 10) - 1;
  return `${MONTH_NAMES[idx] || m} ${y}`;
}

export function shiftMonth(ym, delta) {
  if (!ym || !ym.includes("-")) return ym || "";
  const [y, m] = ym.split("-").map(Number);
  const d = new Date(Date.UTC(y, m - 1 + delta, 1));
  return `${d.getUTCFullYear()}-${String(d.getUTCMonth() + 1).padStart(2, "0")}`;
}

export function esc(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

const SAFE_HEX_COLOR_RE = /^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$/;

export function safeColor(color, fallback = "#64748b") {
  const val = String(color ?? "").trim();
  return SAFE_HEX_COLOR_RE.test(val) ? val : fallback;
}

export function toast(msg, isError = false) {
  const c = document.getElementById("toastContainer");
  const el = document.createElement("div");
  el.className = `toast${isError ? " error" : ""}`;
  if (isError) {
    el.setAttribute("role", "alert");
  }
  el.textContent = msg;
  c.appendChild(el);
  setTimeout(() => el.remove(), 3800);
}

let _refreshHandler = null;
let _unauthorizedHandler = null;
const _activeRequests = new Map();

export function isAbortError(err) {
  return Boolean(err && err.name === "AbortError");
}

function createAbortError() {
  if (typeof DOMException !== "undefined") {
    return new DOMException("The operation was aborted.", "AbortError");
  }
  const err = new Error("The operation was aborted.");
  err.name = "AbortError";
  return err;
}

export function beginRequest(key) {
  abortRequest(key);
  const controller = new AbortController();
  _activeRequests.set(key, controller);
  const release = () => {
    if (_activeRequests.get(key) === controller) {
      _activeRequests.delete(key);
    }
  };
  return {
    signal: controller.signal,
    isCurrent: () => _activeRequests.get(key) === controller && !controller.signal.aborted,
    release,
  };
}

export function abortRequest(key) {
  const prev = _activeRequests.get(key);
  if (prev) {
    _activeRequests.delete(key);
    prev.abort();
  }
}

export function abortAllRequests() {
  for (const controller of _activeRequests.values()) {
    controller.abort();
  }
  _activeRequests.clear();
}

export function registerAuthHandlers({ onRefresh, onUnauthorized } = {}) {
  _refreshHandler = onRefresh || null;
  _unauthorizedHandler = onUnauthorized || null;
}

export function getCookie(name) {
  const raw = typeof document !== "undefined" ? document.cookie : "";
  if (!raw) return null;
  const prefix = `${encodeURIComponent(name)}=`;
  for (const part of raw.split(";")) {
    const trimmed = part.trim();
    if (trimmed.startsWith(prefix)) {
      return decodeURIComponent(trimmed.slice(prefix.length));
    }
  }
  return null;
}

export function buildRequestHeaders(method = "GET", headers = {}) {
  const out = { ...(headers || {}) };
  const upper = String(method || "GET").toUpperCase();
  if (["POST", "PUT", "PATCH", "DELETE"].includes(upper)) {
    const csrf = getCookie("gg_csrf_token");
    if (csrf && !out["X-CSRF-Token"]) {
      out["X-CSRF-Token"] = csrf;
    }
  }
  return out;
}

export async function api(url, options = {}) {
  const method = options.method || "GET";
  const fetchOpts = {
    credentials: "same-origin",
    ...options,
    headers: buildRequestHeaders(method, options.headers),
  };
  const res = await fetch(url, fetchOpts);
  if (res.status === 401 && !url.startsWith("/api/auth/") && !options._retried && _refreshHandler) {
    const refreshed = await _refreshHandler();
    if (options.signal?.aborted) {
      throw createAbortError();
    }
    if (refreshed) {
      return api(url, { ...options, _retried: true });
    }
    if (_unauthorizedHandler) {
      _unauthorizedHandler("Sesión expirada. Inicia sesión nuevamente.");
    }
    throw new Error("Sesión expirada");
  }
  if (!res.ok) {
    let detail = `Error ${res.status}`;
    try {
      const data = await res.json();
      detail = data.detail || detail;
    } catch (_) {}
    const err = new Error(detail);
    err.status = res.status;
    throw err;
  }
  if (options._blob) return res;
  return res.json();
}

/* ---------------- Navigation & Browser History ---------------- */


export function showTooltip(evt, html) {
  const tooltipEl = document.getElementById("chartTooltip");
  tooltipEl.innerHTML = html;
  tooltipEl.classList.remove("hidden");
  const pad = 12;
  const rect = tooltipEl.getBoundingClientRect();
  let left = evt.clientX + 12;
  let top = evt.clientY - 12;
  if (left + rect.width + pad > window.innerWidth) {
    left = Math.max(pad, window.innerWidth - rect.width - pad);
  }
  if (top + rect.height + pad > window.innerHeight) {
    top = Math.max(pad, evt.clientY - rect.height - 12);
  }
  if (top < pad) top = pad;
  tooltipEl.style.left = `${left}px`;
  tooltipEl.style.top = `${top}px`;
}

export function hideTooltip() {
  const tooltipEl = document.getElementById("chartTooltip");
  tooltipEl.classList.add("hidden");
}

/* ---------------- Categories & Dropdown Helpers ---------------- */

export function fmtShortCLP(val, currencyCode) {
  const cfg = getCurrencyConfig(currencyCode);
  const n = Math.round(Number(val) || 0);
  const abs = Math.abs(n);
  const sign = n < 0 ? "-" : "";
  if (abs >= 1000000) return `${sign}${cfg.symbol}${(abs / 1000000).toFixed(1)}M`;
  if (abs >= 1000) return `${sign}${cfg.symbol}${Math.round(abs / 1000)}k`;
  return `${sign}${cfg.symbol}${abs}`;
}

export function suggestPattern(descClean) {
  let s = descClean.replace(/\*+$/g, "").trim();
  for (const prefix of ["MERPAGO*", "TUU*", "DL*", "PAYU *", "CUOTAS SIN INTERES ", "REDGLOBA*"]) {
    if (s.toUpperCase().startsWith(prefix)) {
      s = s.slice(prefix.length).trim();
    }
  }
  return s;
}

export function formatActiveMonths(am) {
  if (!am) return "Todos";
  return am
    .split(",")
    .map((m) => MONTH_SHORT[Number(m.trim())] || m.trim())
    .join(", ");
}

export const GENERIC_THIRD_PARTY_NAMES = new Set(["", "avance por cobrar", "por cobrar"]);

export function isGenericThirdPartyName(name) {
  return GENERIC_THIRD_PARTY_NAMES.has((name || "").trim().toLowerCase());
}

export function appliesToMonth(item, ym) {
  if (!item || !item.is_active) return false;
  const am = (item.active_months || "").trim();
  if (!am) return true;
  const calMonth = String(Number(ym.split("-")[1]));
  return am
    .split(",")
    .map((p) => p.trim())
    .includes(calMonth);
}
