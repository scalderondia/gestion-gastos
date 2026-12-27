import { attemptTokenRefresh, showAuthOverlay } from "./auth.js";
import { closeAllModals, closeModal, openModal } from "./navigation.js";
import { clearUserPrefs, resetSessionState, state } from "./state.js";
import { buildRequestHeaders, toast } from "./utils.js";

export function isPurgeConfirmationValid(confirmText, password, requirePassword) {
  const phraseOk = String(confirmText ?? "").trim() === "ELIMINAR";
  if (!phraseOk) return false;
  if (!requirePassword) return true;
  return String(password ?? "").trim().length > 0;
}

function parseFilenameFromDisposition(headerVal) {
  if (!headerVal) return "gestion-gastos-export.zip";
  const match = headerVal.match(/filename="?([^";]+)"?/i);
  return match && match[1] ? match[1] : "gestion-gastos-export.zip";
}

function updatePurgeSubmitState() {
  const confirmEl = document.getElementById("purgeConfirmInput");
  const passwordEl = document.getElementById("purgePasswordInput");
  const submitBtn = document.getElementById("confirmPurgeBtn");
  if (!submitBtn) return;
  const requirePassword = Boolean(state.auth?.user);
  const valid = isPurgeConfirmationValid(confirmEl?.value, passwordEl?.value, requirePassword);
  submitBtn.disabled = !valid;
}

function setPurgeError(msg = "") {
  const errEl = document.getElementById("purgeErrorBanner");
  if (!errEl) return;
  errEl.textContent = msg;
  errEl.classList.toggle("hidden", !msg);
}

export async function downloadPrivacyExport() {
  const btn = document.getElementById("exportPrivacyZipBtn");
  const prevLabel = btn?.textContent || "Descargar copia completa (.zip)";
  if (btn) {
    btn.disabled = true;
    btn.textContent = "Generando ZIP...";
  }
  try {
    let res = await fetch("/api/privacy/export", { credentials: "same-origin" });
    if (res.status === 401) {
      const refreshed = await attemptTokenRefresh();
      if (refreshed) {
        res = await fetch("/api/privacy/export", { credentials: "same-origin" });
      } else if (state.auth?.enabled) {
        showAuthOverlay("Sesión expirada. Inicia sesión nuevamente.");
        return;
      }
    }
    if (!res.ok) {
      let detail = `Error ${res.status}`;
      try {
        const data = await res.json();
        detail = data.detail || detail;
      } catch (_) {}
      throw new Error(detail);
    }

    const blob = await res.blob();
    const filename = parseFilenameFromDisposition(res.headers.get("Content-Disposition"));
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
    toast("Copia de datos descargada correctamente.");
  } catch (err) {
    toast(err.message || "Error al exportar tus datos.", true);
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = prevLabel;
    }
  }
}

export function openPurgeAccountModal() {
  const confirmEl = document.getElementById("purgeConfirmInput");
  const passwordEl = document.getElementById("purgePasswordInput");
  const passwordWrap = document.getElementById("purgePasswordWrap");
  const hasUser = Boolean(state.auth?.user);

  if (confirmEl) confirmEl.value = "";
  if (passwordEl) {
    passwordEl.value = "";
    passwordEl.required = hasUser;
  }
  if (passwordWrap) {
    passwordWrap.classList.toggle("hidden", !hasUser);
  }
  setPurgeError("");
  updatePurgeSubmitState();
  openModal("purgeAccountModal");
}

export function wirePrivacyControls() {
  document.getElementById("exportPrivacyZipBtn")?.addEventListener("click", () => {
    downloadPrivacyExport();
  });

  document.getElementById("openPurgeAccountModalBtn")?.addEventListener("click", () => {
    openPurgeAccountModal();
  });

  document.getElementById("purgeExportFirstBtn")?.addEventListener("click", () => {
    downloadPrivacyExport();
  });

  document.getElementById("closePurgeAccountModal")?.addEventListener("click", () => {
    closeModal("purgeAccountModal");
  });
  document.getElementById("cancelPurgeAccountModal")?.addEventListener("click", () => {
    closeModal("purgeAccountModal");
  });
  document.getElementById("purgeAccountModal")?.addEventListener("click", (e) => {
    if (e.target.id === "purgeAccountModal") closeModal("purgeAccountModal");
  });

  document.getElementById("purgeConfirmInput")?.addEventListener("input", () => {
    setPurgeError("");
    updatePurgeSubmitState();
  });
  document.getElementById("purgePasswordInput")?.addEventListener("input", () => {
    setPurgeError("");
    updatePurgeSubmitState();
  });

  document.getElementById("purgeAccountForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const confirmEl = document.getElementById("purgeConfirmInput");
    const passwordEl = document.getElementById("purgePasswordInput");
    const submitBtn = document.getElementById("confirmPurgeBtn");
    const hasUser = Boolean(state.auth?.user);
    const confirmation = confirmEl?.value?.trim() || "";
    const password = passwordEl?.value || "";

    if (!isPurgeConfirmationValid(confirmation, password, hasUser)) {
      setPurgeError("Completa la frase ELIMINAR y tu contraseña actual.");
      return;
    }

    setPurgeError("");
    if (submitBtn) {
      submitBtn.disabled = true;
      submitBtn.textContent = "Eliminando...";
    }

    try {
      const res = await fetch("/api/privacy/purge", {
        method: "POST",
        credentials: "same-origin",
        headers: buildRequestHeaders("POST", { "Content-Type": "application/json" }),
        body: JSON.stringify({
          confirmation,
          password: hasUser ? password : null,
        }),
      });
      let data = {};
      try {
        data = await res.json();
      } catch (_) {}

      if (!res.ok) {
        setPurgeError(data.detail || `Error ${res.status}`);
        return;
      }

      const purgedUserId = state.auth?.user?.id || null;
      closeAllModals({ fromHistory: true });
      clearUserPrefs(purgedUserId);
      resetSessionState();
      if (window.location.hash) {
        window.history.replaceState(null, "", window.location.pathname || "/");
      }
      state.auth.user = null;
      document.getElementById("authUserBadge")?.classList.add("hidden");
      document.getElementById("logoutBtn")?.classList.add("hidden");

      toast("Tu cuenta y todos tus datos fueron eliminados permanentemente.");
      if (state.auth?.enabled) {
        showAuthOverlay("Tu cuenta fue eliminada permanentemente.");
      } else {
        window.location.reload();
      }
    } catch (err) {
      setPurgeError(err.message || "No se pudo completar la eliminación.");
    } finally {
      if (submitBtn) {
        submitBtn.textContent = "Eliminar permanentemente";
        updatePurgeSubmitState();
      }
    }
  });
}
