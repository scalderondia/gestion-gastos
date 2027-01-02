import { activateFocusTrap, releaseFocusTrap } from "./navigation.js";
import { state } from "./state.js";
import { api, fmtCurrency, getCurrencyInputConfig, isAbortError, toast } from "./utils.js";

export const SUPPORTED_CURRENCIES = [
  { code: "CLP", name: "Peso Chileno", symbol: "$", example: "$125.000" },
  { code: "USD", name: "Dólar Estadounidense", symbol: "US$", example: "US$1,250.00" },
  { code: "EUR", name: "Euro", symbol: "€", example: "€1.250,00" },
  { code: "PEN", name: "Sol Peruano", symbol: "S/", example: "S/1,250.00" },
  { code: "COP", name: "Peso Colombiano", symbol: "COP$", example: "COP$125.000" },
  { code: "MXN", name: "Peso Mexicano", symbol: "MX$", example: "MX$1,250.00" },
  { code: "ARS", name: "Peso Argentino", symbol: "AR$", example: "AR$125.000,00" },
];

const VALID_WORKSPACE_TYPES = new Set(["personal", "household", "business"]);
const VALID_CURRENCIES = new Set(SUPPORTED_CURRENCIES.map((c) => c.code));
const VALID_ACCOUNT_TYPES = new Set(["credit_card", "debit_checking", "mercado_pago", "cash"]);

export function shouldShowOnboarding(workspace) {
  return Boolean(workspace && workspace.needs_onboarding === true);
}

export function formatWorkspaceSubtitle(workspace) {
  const name = (workspace?.workspace_name || "").trim() || "Mi Espacio";
  const currency = (workspace?.default_currency || "").trim().toUpperCase() || "CLP";
  return `${name} · ${currency}`;
}

export function validateOnboardingStep(step, draft = {}) {
  const errors = [];
  if (step === 1) {
    const wsName = String(draft.workspace_name || "").trim();
    if (!wsName) {
      errors.push("Ingresa un nombre para tu espacio de trabajo.");
    } else if (wsName.length > 80) {
      errors.push("El nombre del espacio no puede superar 80 caracteres.");
    }
    if (draft.workspace_type && !VALID_WORKSPACE_TYPES.has(draft.workspace_type)) {
      errors.push("Selecciona un tipo de espacio válido.");
    }
  } else if (step === 2) {
    const curr = String(draft.default_currency || "").toUpperCase();
    if (!VALID_CURRENCIES.has(curr)) {
      errors.push("Selecciona una moneda válida.");
    }
  } else if (step === 3) {
    const acctType = draft.account_type || "credit_card";
    if (!VALID_ACCOUNT_TYPES.has(acctType)) {
      errors.push("Selecciona un tipo de cuenta inicial válido.");
    } else if (acctType === "credit_card") {
      const cardName = String(draft.account_name ?? draft.name ?? "").trim();
      if (!cardName) {
        errors.push("Ingresa un nombre para la tarjeta de crédito.");
      }
      const last4 = String(draft.last4 ?? "").trim();
      if (last4 && !/^\d{4}$/.test(last4)) {
        errors.push("Los últimos 4 dígitos deben ser exactamente 4 números.");
      }
      const limitNum = Number(draft.credit_limit ?? 0);
      if (!Number.isFinite(limitNum) || limitNum < 0) {
        errors.push("El cupo de la tarjeta debe ser 0 o mayor.");
      }
      for (const [label, rawDay] of [
        ["día de facturación", draft.billing_day],
        ["día de vencimiento", draft.due_day],
      ]) {
        if (rawDay !== undefined && rawDay !== null && String(rawDay).trim() !== "") {
          const d = Number(rawDay);
          if (!Number.isInteger(d) || d < 1 || d > 31) {
            errors.push(`El ${label} debe estar entre 1 y 31.`);
          }
        }
      }
    } else {
      const bal = Number(draft.initial_balance ?? 0);
      if (!Number.isFinite(bal)) {
        errors.push("Ingresa un saldo inicial numérico válido.");
      }
    }
  }
  return { valid: errors.length === 0, errors };
}

export function buildOnboardingPayload(draft = {}) {
  const acctType = VALID_ACCOUNT_TYPES.has(draft.account_type) ? draft.account_type : "credit_card";
  const wsName = String(draft.workspace_name || "").trim() || "Mi Espacio";
  const wsType = VALID_WORKSPACE_TYPES.has(draft.workspace_type) ? draft.workspace_type : "personal";
  const currency = VALID_CURRENCIES.has(String(draft.default_currency || "").toUpperCase())
    ? String(draft.default_currency).toUpperCase()
    : "CLP";

  let initial_account;
  if (acctType === "credit_card") {
    const last4Raw = String(draft.last4 ?? "").trim();
    const billingRaw = String(draft.billing_day ?? "").trim();
    const dueRaw = String(draft.due_day ?? "").trim();
    initial_account = {
      account_type: "credit_card",
      name: String(draft.account_name ?? draft.name ?? "").trim(),
      bank: String(draft.bank || "").trim() || "Falabella",
      last4: last4Raw || null,
      credit_limit: Math.max(0, Math.round(Number(draft.credit_limit) || 0)),
      billing_day: billingRaw ? parseInt(billingRaw, 10) : null,
      due_day: dueRaw ? parseInt(dueRaw, 10) : null,
      color: /^#[0-9a-fA-F]{6}$/.test(String(draft.color || "")) ? draft.color : "#ef4444",
    };
  } else if (acctType === "debit_checking") {
    initial_account = {
      account_type: "debit_checking",
      bank: String(draft.bank || "").trim(),
      initial_balance: Math.round(Number(draft.initial_balance) || 0),
    };
  } else {
    initial_account = {
      account_type: acctType,
      initial_balance: Math.round(Number(draft.initial_balance) || 0),
    };
  }

  return {
    workspace_name: wsName,
    workspace_type: wsType,
    default_currency: currency,
    initial_account,
  };
}

let currentStep = 1;
let draftState = {
  workspace_name: "Mi Espacio",
  workspace_type: "personal",
  default_currency: "CLP",
  account_type: "credit_card",
  account_name: "CMR Falabella",
  bank: "Falabella",
  last4: "",
  credit_limit: "",
  billing_day: "",
  due_day: "",
  color: "#ef4444",
  initial_balance: "0",
};
let _onCompletedCallback = null;

export function syncCurrencyUI(currencyCode) {
  const cfg = getCurrencyInputConfig(currencyCode);
  const isZeroDec = cfg.decimals === 0;
  const labelText = `${cfg.symbol} ${cfg.code}`;

  document.querySelectorAll("[data-currency-label]").forEach((el) => {
    el.textContent = labelText;
  });

  const cmrLimit = document.getElementById("cmrLimitInput");
  if (cmrLimit) {
    cmrLimit.step = String(cfg.limitStep);
    cmrLimit.placeholder = isZeroDec ? "Ej. 6000000" : "Ej. 5000";
  }
  const initFintual = document.getElementById("initFintualInput");
  if (initFintual) {
    initFintual.step = String(cfg.limitStep);
  }
  const ccLimit = document.getElementById("ccLimit");
  if (ccLimit) {
    ccLimit.step = String(cfg.limitStep);
    ccLimit.placeholder = isZeroDec ? "Ej. 3000000" : "Ej. 1500";
  }
  const newCatBudget = document.getElementById("newCatBudget");
  if (newCatBudget) {
    newCatBudget.step = String(cfg.budgetStep);
    newCatBudget.placeholder = `Presupuesto ${cfg.symbol}`;
  }
  document.querySelectorAll(".cat-budget-input").forEach((el) => {
    el.step = String(cfg.budgetStep);
  });
}

export function syncWorkspaceBranding() {
  const subtitleEl = document.getElementById("brandSubtitle");
  if (subtitleEl) {
    subtitleEl.textContent = formatWorkspaceSubtitle(state.workspace);
  }
  const wsNameInp = document.getElementById("wsNameInput");
  if (wsNameInp) wsNameInp.value = state.workspace?.workspace_name || "Mi Espacio";
  const wsTypeSel = document.getElementById("wsTypeSelect");
  if (wsTypeSel) wsTypeSel.value = state.workspace?.workspace_type || "personal";
  const wsCurrSel = document.getElementById("wsCurrencySelect");
  if (wsCurrSel) wsCurrSel.value = state.workspace?.default_currency || "CLP";
  syncCurrencyUI(state.workspace?.default_currency);
}

export async function loadWorkspace({ signal } = {}) {
  try {
    const ws = await api("/api/workspace", signal ? { signal } : {});
    state.workspace = ws;
    syncWorkspaceBranding();
    return ws;
  } catch (err) {
    if (isAbortError(err)) throw err;
    return state.workspace;
  }
}

function showWizardError(msg) {
  const banner = document.getElementById("onboardingErrorBanner");
  if (!banner) return;
  if (!msg) {
    banner.textContent = "";
    banner.classList.add("hidden");
  } else {
    banner.textContent = msg;
    banner.classList.remove("hidden");
  }
}

function renderWizardStep() {
  for (let s = 1; s <= 3; s++) {
    const panel = document.getElementById(`onboardingStep${s}`);
    if (panel) panel.classList.toggle("hidden", s !== currentStep);

    const pill = document.querySelector(`.stepper-item[data-step="${s}"]`);
    if (pill) {
      pill.classList.toggle("active", s === currentStep);
      pill.classList.toggle("done", s < currentStep);
    }
  }

  const backBtn = document.getElementById("onboardingBackBtn");
  const nextBtn = document.getElementById("onboardingNextBtn");
  const finishBtn = document.getElementById("onboardingFinishBtn");
  if (backBtn) backBtn.classList.toggle("hidden", currentStep === 1);
  if (nextBtn) nextBtn.classList.toggle("hidden", currentStep === 3);
  if (finishBtn) finishBtn.classList.toggle("hidden", currentStep !== 3);

  updateCurrencyPreview();
  toggleAccountFields();
  if (currentStep === 3) {
    renderSummary();
  }
}

function updateCurrencyPreview() {
  const prevEl = document.getElementById("onboardingCurrencyPreview");
  if (!prevEl) return;
  const code = draftState.default_currency || "CLP";
  const sample = code === "CLP" || code === "COP" ? 125000 : 1250.5;
  prevEl.textContent = fmtCurrency(sample, code);
}

function toggleAccountFields() {
  const type = draftState.account_type || "credit_card";
  const ccFields = document.getElementById("onboardingCreditCardFields");
  const balFields = document.getElementById("onboardingBalanceFields");
  const bankWrap = document.getElementById("onboardingDebitBankWrap");
  if (ccFields) ccFields.classList.toggle("hidden", type !== "credit_card");
  if (balFields) balFields.classList.toggle("hidden", type === "credit_card");
  if (bankWrap) bankWrap.classList.toggle("hidden", type !== "debit_checking");
}

function renderSummary() {
  const sumEl = document.getElementById("onboardingSummary");
  if (!sumEl) return;
  const typeLabels = { personal: "Personal", household: "Hogar / Pareja", business: "Empresa" };
  const acctLabels = {
    credit_card: "Tarjeta de Crédito",
    debit_checking: "Cuenta Corriente / Débito",
    mercado_pago: "Mercado Pago",
    cash: "Efectivo",
  };
  const acctDetail = draftState.account_type === "credit_card"
    ? `${draftState.account_name || "Tarjeta"} (${draftState.bank || "Banco"})`
    : acctLabels[draftState.account_type] || draftState.account_type;
  const rows = [
    ["Espacio:", `${draftState.workspace_name} (${typeLabels[draftState.workspace_type] || "Personal"})`],
    ["Moneda:", String(draftState.default_currency || "")],
    ["Cuenta inicial:", acctDetail],
  ];

  sumEl.textContent = "";
  for (const [label, value] of rows) {
    const row = document.createElement("div");
    const strong = document.createElement("strong");
    strong.textContent = label;
    row.appendChild(strong);
    row.appendChild(document.createTextNode(` ${value}`));
    sumEl.appendChild(row);
  }
}

function readDraftFromDom() {
  const wsNameEl = document.getElementById("onboardingWsName");
  if (wsNameEl) draftState.workspace_name = wsNameEl.value;
  const wsTypeChecked = document.querySelector('input[name="onboardingWsType"]:checked');
  if (wsTypeChecked) draftState.workspace_type = wsTypeChecked.value;
  const currChecked = document.querySelector('input[name="onboardingCurrency"]:checked');
  if (currChecked) draftState.default_currency = currChecked.value;
  const acctChecked = document.querySelector('input[name="onboardingAcctType"]:checked');
  if (acctChecked) draftState.account_type = acctChecked.value;

  const cardName = document.getElementById("onboardingCardName");
  if (cardName) draftState.account_name = cardName.value;
  const cardBank = document.getElementById("onboardingCardBank");
  const debitBank = document.getElementById("onboardingDebitBank");
  if (draftState.account_type === "credit_card" && cardBank) {
    draftState.bank = cardBank.value;
  } else if (draftState.account_type === "debit_checking" && debitBank) {
    draftState.bank = debitBank.value;
  }
  const last4El = document.getElementById("onboardingCardLast4");
  if (last4El) draftState.last4 = last4El.value;
  const limitEl = document.getElementById("onboardingCardLimit");
  if (limitEl) draftState.credit_limit = limitEl.value;
  const billEl = document.getElementById("onboardingCardBillingDay");
  if (billEl) draftState.billing_day = billEl.value;
  const dueEl = document.getElementById("onboardingCardDueDay");
  if (dueEl) draftState.due_day = dueEl.value;
  const colorEl = document.getElementById("onboardingCardColor");
  if (colorEl) draftState.color = colorEl.value;
  const balEl = document.getElementById("onboardingInitBalance");
  if (balEl) draftState.initial_balance = balEl.value;
}

export function openOnboardingWizard({ force = false } = {}) {
  const overlay = document.getElementById("onboardingOverlay");
  if (!overlay) return;
  if (!force && !shouldShowOnboarding(state.workspace)) return;

  currentStep = 1;
  const defaultName =
    state.workspace?.workspace_name && state.workspace.workspace_name !== "Mi Espacio"
      ? state.workspace.workspace_name
      : (state.auth?.user?.display_name ? `Espacio de ${state.auth.user.display_name}` : "Mi Espacio");

  draftState = {
    workspace_name: defaultName,
    workspace_type: state.workspace?.workspace_type || "personal",
    default_currency: state.workspace?.default_currency || "CLP",
    account_type: "credit_card",
    account_name: "CMR Falabella",
    bank: "Falabella",
    last4: "",
    credit_limit: "",
    billing_day: "",
    due_day: "",
    color: "#ef4444",
    initial_balance: "0",
  };

  const wsNameEl = document.getElementById("onboardingWsName");
  if (wsNameEl) wsNameEl.value = draftState.workspace_name;
  const wsTypeRadio = document.querySelector(`input[name="onboardingWsType"][value="${draftState.workspace_type}"]`);
  if (wsTypeRadio) wsTypeRadio.checked = true;
  const currRadio = document.querySelector(`input[name="onboardingCurrency"][value="${draftState.default_currency}"]`);
  if (currRadio) currRadio.checked = true;
  const acctRadio = document.querySelector('input[name="onboardingAcctType"][value="credit_card"]');
  if (acctRadio) acctRadio.checked = true;

  showWizardError("");
  renderWizardStep();
  const opener = document.activeElement;
  overlay.classList.remove("hidden");
  activateFocusTrap(overlay, opener, wsNameEl || null);
}

export function closeOnboardingWizard() {
  const overlay = document.getElementById("onboardingOverlay");
  if (overlay) {
    overlay.classList.add("hidden");
    releaseFocusTrap(overlay);
  }
}

export function initOnboarding({ onCompleted } = {}) {
  _onCompletedCallback = onCompleted || null;

  document.querySelectorAll('input[name="onboardingCurrency"]').forEach((el) => {
    el.addEventListener("change", () => {
      draftState.default_currency = el.value;
      updateCurrencyPreview();
    });
  });

  document.querySelectorAll('input[name="onboardingAcctType"]').forEach((el) => {
    el.addEventListener("change", () => {
      draftState.account_type = el.value;
      toggleAccountFields();
      if (currentStep === 3) renderSummary();
    });
  });

  document.querySelectorAll(".onboarding-swatch").forEach((btn) => {
    btn.addEventListener("click", () => {
      const color = btn.dataset.color;
      const inp = document.getElementById("onboardingCardColor");
      if (inp && color) inp.value = color;
      draftState.color = color;
      document.querySelectorAll(".onboarding-swatch").forEach((b) => b.classList.toggle("active", b === btn));
    });
  });

  document.getElementById("onboardingBackBtn")?.addEventListener("click", () => {
    showWizardError("");
    if (currentStep > 1) {
      currentStep -= 1;
      renderWizardStep();
    }
  });

  document.getElementById("onboardingNextBtn")?.addEventListener("click", () => {
    readDraftFromDom();
    const check = validateOnboardingStep(currentStep, draftState);
    if (!check.valid) {
      showWizardError(check.errors[0]);
      return;
    }
    showWizardError("");
    currentStep = Math.min(3, currentStep + 1);
    renderWizardStep();
  });

  document.getElementById("onboardingSkipBtn")?.addEventListener("click", async () => {
    try {
      const ws = await api("/api/onboarding/skip", { method: "POST" });
      state.workspace = ws;
      syncWorkspaceBranding();
      closeOnboardingWizard();
      toast("Configuración inicial omitida. Puedes ajustarla en Configuración.");
    } catch (err) {
      showWizardError(err.message || "No se pudo omitir la configuración.");
    }
  });

  document.getElementById("onboardingForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    readDraftFromDom();
    const check = validateOnboardingStep(3, draftState);
    if (!check.valid) {
      showWizardError(check.errors[0]);
      return;
    }
    showWizardError("");
    const finishBtn = document.getElementById("onboardingFinishBtn");
    if (finishBtn) finishBtn.disabled = true;
    try {
      const payload = buildOnboardingPayload(draftState);
      const res = await api("/api/onboarding/complete", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      state.workspace = res.workspace;
      syncWorkspaceBranding();
      closeOnboardingWizard();
      toast(`¡Bienvenido a ${res.workspace.workspace_name}!`);
      if (_onCompletedCallback) {
        await _onCompletedCallback(res);
      }
    } catch (err) {
      showWizardError(err.message || "Error al guardar la configuración inicial.");
    } finally {
      if (finishBtn) finishBtn.disabled = false;
    }
  });
}
