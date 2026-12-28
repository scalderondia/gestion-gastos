import { PREF_KEYS } from "./state.js";

const VALID_THEMES = new Set(["light", "dark"]);

function readStoredTheme() {
  try {
    const val = localStorage.getItem(PREF_KEYS.theme);
    return VALID_THEMES.has(val) ? val : null;
  } catch (_) {
    return null;
  }
}

function writeStoredTheme(theme) {
  try {
    if (VALID_THEMES.has(theme)) {
      localStorage.setItem(PREF_KEYS.theme, theme);
    }
  } catch (_) {}
}

export function resolveInitialTheme() {
  const saved = readStoredTheme();
  if (saved) return saved;
  try {
    if (window.matchMedia?.("(prefers-color-scheme: dark)")?.matches) {
      return "dark";
    }
  } catch (_) {}
  return "light";
}

function syncThemeToggleButton(theme) {
  const btn = document.getElementById("themeToggleBtn");
  if (!btn) return;
  const isDark = theme === "dark";
  btn.setAttribute?.("aria-pressed", isDark ? "true" : "false");
  btn.setAttribute?.("aria-label", isDark ? "Cambiar a modo claro" : "Cambiar a modo oscuro");
  btn.title = isDark ? "Cambiar a modo claro" : "Cambiar a modo oscuro";
  const iconEl = btn.querySelector?.(".theme-toggle-icon");
  const labelEl = btn.querySelector?.(".theme-toggle-label");
  if (iconEl) iconEl.textContent = isDark ? "☀" : "🌙";
  if (labelEl) labelEl.textContent = isDark ? "Claro" : "Oscuro";
}

export function applyTheme(theme, { persist = true } = {}) {
  const normalized = theme === "dark" ? "dark" : "light";
  if (document.documentElement?.dataset) {
    document.documentElement.dataset.theme = normalized;
  }
  if (persist) {
    writeStoredTheme(normalized);
  }
  syncThemeToggleButton(normalized);
  return normalized;
}

export function toggleTheme() {
  const current = document.documentElement?.dataset?.theme === "dark" ? "dark" : "light";
  const next = current === "dark" ? "light" : "dark";
  return applyTheme(next, { persist: true });
}

export function initTheme() {
  const initial = resolveInitialTheme();
  applyTheme(initial, { persist: false });

  const btn = document.getElementById("themeToggleBtn");
  btn?.addEventListener("click", () => toggleTheme());

  try {
    const mql = window.matchMedia?.("(prefers-color-scheme: dark)");
    mql?.addEventListener?.("change", (e) => {
      if (!readStoredTheme()) {
        applyTheme(e.matches ? "dark" : "light", { persist: false });
      }
    });
  } catch (_) {}
}
