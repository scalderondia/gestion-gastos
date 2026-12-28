import { activateFocusTrap, releaseFocusTrap } from "./navigation.js";

let _activeCleanup = null;

function openAppDialog({
  mode,
  title,
  message,
  confirmText,
  cancelText,
  danger = false,
  defaultValue = "",
  placeholder = "",
  inputType = "text",
  allowEmpty = false,
}) {
  const modal = document.getElementById("appDialogModal");
  const titleEl = document.getElementById("appDialogTitle");
  const msgEl = document.getElementById("appDialogMessage");
  const formEl = document.getElementById("appDialogForm");
  const inputWrap = document.getElementById("appDialogInputWrap");
  const inputEl = document.getElementById("appDialogInput");
  const errEl = document.getElementById("appDialogError");
  const cancelBtn = document.getElementById("appDialogCancelBtn");
  const closeBtn = document.getElementById("closeAppDialogModal");
  const confirmBtn = document.getElementById("appDialogConfirmBtn");

  if (!modal || !formEl || !confirmBtn || !cancelBtn) {
    return Promise.resolve(mode === "confirm" ? false : null);
  }

  if (typeof _activeCleanup === "function") {
    _activeCleanup(mode === "confirm" ? false : null);
  }

  const opener = document.activeElement;
  if (titleEl) titleEl.textContent = title || (mode === "confirm" ? "Confirmar" : "Ingresar valor");
  if (msgEl) msgEl.textContent = message || "";
  if (errEl) {
    errEl.textContent = "";
    errEl.classList.add("hidden");
  }

  const isPrompt = mode === "prompt";
  if (inputWrap) inputWrap.classList.toggle("hidden", !isPrompt);
  if (inputEl) {
    inputEl.type = inputType || "text";
    inputEl.value = isPrompt ? String(defaultValue ?? "") : "";
    inputEl.placeholder = placeholder || "";
  }

  cancelBtn.textContent = cancelText || "Cancelar";
  confirmBtn.textContent = confirmText || (isPrompt ? "Guardar" : "Confirmar");
  confirmBtn.classList.toggle("btn-danger", Boolean(danger));
  confirmBtn.classList.toggle("btn-primary", !danger);

  modal.classList.remove("hidden");

  return new Promise((resolve) => {
    let settled = false;

    const finish = (result) => {
      if (settled) return;
      settled = true;
      _activeCleanup = null;
      formEl.removeEventListener("submit", onSubmit);
      cancelBtn.removeEventListener("click", onCancel);
      closeBtn?.removeEventListener("click", onCancel);
      modal.removeEventListener("click", onBackdrop);
      document.removeEventListener("keydown", onKeyDown, true);
      modal.classList.add("hidden");
      releaseFocusTrap(modal);
      resolve(result);
    };

    const onCancel = () => finish(isPrompt ? null : false);

    const onBackdrop = (e) => {
      if (e.target === modal) onCancel();
    };

    const onKeyDown = (e) => {
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        onCancel();
      }
    };

    const onSubmit = (e) => {
      e.preventDefault();
      if (!isPrompt) {
        finish(true);
        return;
      }
      const val = inputEl ? inputEl.value : "";
      if (!allowEmpty && val.trim() === "") {
        if (errEl) {
          errEl.textContent = "Este campo no puede estar vacío.";
          errEl.classList.remove("hidden");
        }
        inputEl?.focus();
        return;
      }
      finish(val);
    };

    _activeCleanup = finish;
    formEl.addEventListener("submit", onSubmit);
    cancelBtn.addEventListener("click", onCancel);
    closeBtn?.addEventListener("click", onCancel);
    modal.addEventListener("click", onBackdrop);
    document.addEventListener("keydown", onKeyDown, true);

    activateFocusTrap(modal, opener, isPrompt ? inputEl : confirmBtn);
    if (isPrompt && inputEl && typeof inputEl.select === "function") {
      inputEl.select();
    }
  });
}

export function confirmDialog({
  title = "Confirmar acción",
  message = "",
  confirmText = "Confirmar",
  cancelText = "Cancelar",
  danger = false,
} = {}) {
  return openAppDialog({
    mode: "confirm",
    title,
    message,
    confirmText,
    cancelText,
    danger,
  });
}

export function promptDialog({
  title = "Ingresar valor",
  message = "",
  defaultValue = "",
  placeholder = "",
  inputType = "text",
  allowEmpty = false,
  confirmText = "Guardar",
  cancelText = "Cancelar",
} = {}) {
  return openAppDialog({
    mode: "prompt",
    title,
    message,
    defaultValue,
    placeholder,
    inputType,
    allowEmpty,
    confirmText,
    cancelText,
  });
}
