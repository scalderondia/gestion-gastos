import { loadDashboard } from "./dashboard.js";
import { loadHistory } from "./history.js";
import { loadProjections } from "./projections.js";
import { loadRules } from "./rules.js";
import { syncSharedFilterButtons, syncTxSubcategoryFilter } from "./selects.js";
import { loadSettings } from "./settings.js";
import { PREF_KEYS, VALID_TABS, historyNav, readPref, state, writePref } from "./state.js";
import { loadTransactions } from "./transactions.js";
import { abortRequest } from "./utils.js";

const TAB_REQUEST_KEYS = {
  dashboard: ["dashboard", "monthClosing"],
  history: ["history"],
  transactions: ["transactions"],
  projections: ["projections"],
  rules: ["rules"],
  settings: ["settings"],
};

export function buildHistorySnapshot(modal = null) {
  return {
    tab: state.tab,
    cameFromDash: Boolean(state.cameFromDash),
    returnTab: state.returnTab || "dashboard",
    modal: modal || null,
    dash: {
      month: state.dash.month || "latest",
      amountMode: state.dash.amountMode || "valor_cuota",
      titular: state.dash.titular || "all",
      accountType: state.dash.accountType || "all",
      creditCardId: state.dash.creditCardId || "all",
      historyCategory: state.dash.historyCategory || "all",
      matrixView: state.dash.matrixView || "total",
      avgMode: state.dash.avgMode || "total",
    },
    txFilters: {
      month: state.txFilters.month || "all",
      accountType: state.txFilters.accountType || "all",
      creditCardId: state.txFilters.creditCardId || "all",
      txType: state.txFilters.txType || "all",
      titular: state.txFilters.titular || "all",
      categoryId: state.txFilters.categoryId || "",
      subcategoryId: state.txFilters.subcategoryId || "",
      budgetScope: state.txFilters.budgetScope || "all",
      onlyUncat: Boolean(state.txFilters.onlyUncat),
      uploadId: state.txFilters.uploadId || null,
      search: state.txFilters.search || "",
    },
    projScenario: state.projScenario || "plan",
    projCreditCardId: state.projCreditCardId || "all",
  };
}

export function buildHashFromSnapshot(snap) {
  const tab = VALID_TABS.has(snap.tab) ? snap.tab : "dashboard";
  const p = new URLSearchParams();
  if (tab === "dashboard") {
    if (snap.dash.month && snap.dash.month !== "latest") p.set("month", snap.dash.month);
    if (snap.dash.accountType && snap.dash.accountType !== "all") p.set("acct", snap.dash.accountType);
    if (snap.dash.creditCardId && snap.dash.creditCardId !== "all") p.set("cc", snap.dash.creditCardId);
    if (snap.dash.titular && snap.dash.titular !== "all") p.set("titular", snap.dash.titular);
  } else if (tab === "history") {
    if (snap.dash.amountMode && snap.dash.amountMode !== "valor_cuota") p.set("amt", snap.dash.amountMode);
    if (snap.dash.accountType && snap.dash.accountType !== "all") p.set("acct", snap.dash.accountType);
    if (snap.dash.creditCardId && snap.dash.creditCardId !== "all") p.set("cc", snap.dash.creditCardId);
    if (snap.dash.titular && snap.dash.titular !== "all") p.set("titular", snap.dash.titular);
    if (snap.dash.historyCategory && snap.dash.historyCategory !== "all") p.set("hcat", snap.dash.historyCategory);
    if (snap.dash.matrixView && snap.dash.matrixView !== "total") p.set("mview", snap.dash.matrixView);
    if (snap.dash.avgMode && snap.dash.avgMode !== "total") p.set("avg", snap.dash.avgMode);
  } else if (tab === "transactions") {
    const f = snap.txFilters || {};
    if (f.month && f.month !== "all") p.set("month", f.month);
    if (f.accountType && f.accountType !== "all") p.set("acct", f.accountType);
    if (f.creditCardId && f.creditCardId !== "all") p.set("cc", f.creditCardId);
    if (f.txType && f.txType !== "all") p.set("type", f.txType);
    if (f.titular && f.titular !== "all") p.set("titular", f.titular);
    if (f.categoryId) p.set("cat", String(f.categoryId));
    if (f.subcategoryId) p.set("sub", String(f.subcategoryId));
    if (f.budgetScope && f.budgetScope !== "all") p.set("bscope", f.budgetScope);
    if (f.onlyUncat) p.set("uncat", "1");
    if (f.uploadId) p.set("up", String(f.uploadId));
    if (f.search) p.set("q", f.search);
    if (snap.cameFromDash) p.set("from", snap.returnTab === "history" ? "history" : "dashboard");
  } else if (tab === "projections") {
    if (snap.projScenario && snap.projScenario !== "plan") p.set("scenario", snap.projScenario);
    if (snap.projCreditCardId && snap.projCreditCardId !== "all") p.set("cc", snap.projCreditCardId);
  }
  const qs = p.toString();
  return qs ? `#${tab}?${qs}` : `#${tab}`;
}

export function parseHashToSnapshot(hashStr) {
  const raw = (hashStr || "").replace(/^#/, "");
  if (!raw) return null;
  const qIdx = raw.indexOf("?");
  const tabRaw = qIdx >= 0 ? raw.slice(0, qIdx) : raw;
  const queryStr = qIdx >= 0 ? raw.slice(qIdx + 1) : "";
  const tab = VALID_TABS.has(tabRaw) ? tabRaw : "dashboard";
  const p = new URLSearchParams(queryStr);

  const snap = buildHistorySnapshot(null);
  snap.tab = tab;
  snap.cameFromDash = false;
  snap.returnTab = "dashboard";

  if (tab === "dashboard") {
    snap.dash.month = p.get("month") || readPref(PREF_KEYS.month, null) || state.dash.month || "latest";
    snap.dash.accountType = p.get("acct") || "all";
    snap.dash.creditCardId = p.get("cc") || readPref(PREF_KEYS.activeCard, null) || "all";
    snap.dash.titular = p.get("titular") || readPref(PREF_KEYS.titular, null) || "all";
  } else if (tab === "history") {
    snap.dash.amountMode = p.get("amt") || readPref(PREF_KEYS.displayMode, null) || "valor_cuota";
    snap.dash.accountType = p.get("acct") || "all";
    snap.dash.creditCardId = p.get("cc") || readPref(PREF_KEYS.activeCard, null) || "all";
    snap.dash.titular = p.get("titular") || readPref(PREF_KEYS.titular, null) || "all";
    snap.dash.historyCategory = p.get("hcat") || "all";
    snap.dash.matrixView = p.get("mview") || "total";
    snap.dash.avgMode = p.get("avg") || "total";
  } else if (tab === "transactions") {
    snap.txFilters = {
      month: p.get("month") || readPref(PREF_KEYS.month, null) || "all",
      accountType: p.get("acct") || "all",
      creditCardId: p.get("cc") || readPref(PREF_KEYS.activeCard, null) || "all",
      txType: p.get("type") || "all",
      titular: p.get("titular") || readPref(PREF_KEYS.titular, null) || "all",
      categoryId: p.get("cat") || "",
      subcategoryId: p.get("sub") || "",
      budgetScope: p.get("bscope") || "all",
      onlyUncat: p.get("uncat") === "1",
      uploadId: p.get("up") ? Number(p.get("up")) : null,
      search: p.get("q") || "",
    };
    const from = p.get("from");
    if (from === "dashboard" || from === "history") {
      snap.cameFromDash = true;
      snap.returnTab = from;
    }
  } else if (tab === "projections") {
    snap.projScenario = p.get("scenario") || "plan";
    snap.projCreditCardId = p.get("cc") || "all";
  }
  return snap;
}

export function pushHistoryState(modal = null) {
  const snap = buildHistorySnapshot(modal);
  const nextIdx = (typeof history.state?.idx === "number" ? history.state.idx : historyNav.index) + 1;
  historyNav.index = nextIdx;
  const url = buildHashFromSnapshot(snap);
  history.pushState({ ...snap, idx: nextIdx }, "", url);
}

export function persistCurrentPreferences() {
  if (state.dash.month && state.dash.month !== "all") {
    writePref(PREF_KEYS.month, state.dash.month);
  }
  if (state.dash.amountMode) {
    writePref(PREF_KEYS.displayMode, state.dash.amountMode);
  }
  if (state.dash.creditCardId) {
    writePref(PREF_KEYS.activeCard, state.dash.creditCardId);
  }
  if (state.dash.titular) {
    writePref(PREF_KEYS.titular, state.dash.titular);
  }
}

export function replaceHistoryState(modal = undefined) {
  if (historyNav.suppressPopstate > 0) return;
  persistCurrentPreferences();
  const activeModal = modal !== undefined ? modal : state.openModal;
  const snap = buildHistorySnapshot(activeModal);
  const curIdx = typeof history.state?.idx === "number" ? history.state.idx : historyNav.index;
  historyNav.index = curIdx;
  const url = buildHashFromSnapshot(snap);
  history.replaceState({ ...snap, idx: curIdx }, "", url);
}

export function applySnapshotToState(snap) {
  if (!snap) return;
  if (snap.dash) {
    if (snap.dash.month) state.dash.month = snap.dash.month;
    if (snap.dash.amountMode) state.dash.amountMode = snap.dash.amountMode;
    if (snap.dash.titular) state.dash.titular = snap.dash.titular;
    if (snap.dash.accountType) state.dash.accountType = snap.dash.accountType;
    if (snap.dash.creditCardId) state.dash.creditCardId = snap.dash.creditCardId;
    if (snap.dash.historyCategory) state.dash.historyCategory = snap.dash.historyCategory;
    if (snap.dash.matrixView) state.dash.matrixView = snap.dash.matrixView;
    if (snap.dash.avgMode) state.dash.avgMode = snap.dash.avgMode;
  }
  if (snap.txFilters) {
    state.txFilters = {
      month: snap.txFilters.month ?? "all",
      accountType: snap.txFilters.accountType ?? "all",
      creditCardId: snap.txFilters.creditCardId ?? "all",
      txType: snap.txFilters.txType ?? "all",
      titular: snap.txFilters.titular ?? "all",
      categoryId: snap.txFilters.categoryId ?? "",
      subcategoryId: snap.txFilters.subcategoryId ?? "",
      budgetScope: snap.txFilters.budgetScope ?? "all",
      onlyUncat: Boolean(snap.txFilters.onlyUncat),
      search: snap.txFilters.search ?? "",
    };
  }
  if (snap.projScenario) state.projScenario = snap.projScenario;
  if (snap.projCreditCardId) state.projCreditCardId = snap.projCreditCardId;
  state.cameFromDash = Boolean(snap.cameFromDash);
  state.returnTab = snap.returnTab || "dashboard";
}

export function syncFilterControlsFromState() {
  syncSharedFilterButtons();

  const dashMonthSel = document.getElementById("dashMonthSelect");
  if (dashMonthSel && [...dashMonthSel.options].some((o) => o.value === state.dash.month)) {
    dashMonthSel.value = state.dash.month;
  }

  document.getElementById("matrixViewToggle")?.querySelectorAll(".seg-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.val === state.dash.matrixView);
  });
  document.getElementById("categoryAvgModeToggle")?.querySelectorAll(".seg-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.val === state.dash.avgMode);
  });
  document.getElementById("projScenarioToggle")?.querySelectorAll(".seg-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.val === state.projScenario);
  });

  const histCatSel = document.getElementById("historyCategorySelect");
  if (histCatSel && [...histCatSel.options].some((o) => o.value === state.dash.historyCategory)) {
    histCatSel.value = state.dash.historyCategory;
  }

  const txMonthSel = document.getElementById("txMonthSelect");
  if (txMonthSel && [...txMonthSel.options].some((o) => o.value === state.txFilters.month)) {
    txMonthSel.value = state.txFilters.month;
  }
  const setVal = (id, val) => {
    const el = document.getElementById(id);
    if (el) el.value = val;
  };
  setVal("dashCreditCardSelect", state.dash.creditCardId || "all");
  setVal("histCreditCardSelect", state.dash.creditCardId || "all");
  setVal("projCreditCardSelect", state.projCreditCardId || "all");
  setVal("txAccountSelect", state.txFilters.accountType || "all");
  setVal("txCreditCardSelect", state.txFilters.creditCardId || "all");
  setVal("txTypeSelect", state.txFilters.txType || "all");
  setVal("txTitularSelect", state.txFilters.titular || "all");
  setVal("txCategorySelect", state.txFilters.categoryId || "");
  syncTxSubcategoryFilter(state.txFilters.subcategoryId || "");
  setVal("txBudgetScopeSelect", state.txFilters.budgetScope || "all");
  const uncatEl = document.getElementById("txOnlyUncat");
  if (uncatEl) uncatEl.checked = Boolean(state.txFilters.onlyUncat);
  setVal("txSearchInput", state.txFilters.search || "");
}

export function openModal(modalId) {
  const el = document.getElementById(modalId);
  if (!el) return;
  el.classList.remove("hidden");
  if (state.openModal !== modalId) {
    state.openModal = modalId;
    pushHistoryState(modalId);
  }
}

export function closeModal(modalId, { fromHistory = false } = {}) {
  const el = document.getElementById(modalId);
  if (el) el.classList.add("hidden");
  if (state.openModal === modalId) {
    state.openModal = null;
    if (!fromHistory && history.state && history.state.modal === modalId) {
      historyNav.suppressPopstate += 1;
      history.back();
    }
  }
}

export const MODAL_IDS = [
  "ruleModal",
  "editRuleModal",
  "manualModal",
  "splitTxModal",
  "creditCardModal",
  "purgeAccountModal",
  "uploadDetailModal",
  "reconcileModal",
];

export function closeAllModals({ fromHistory = false } = {}) {
  const modalIds = new Set(MODAL_IDS);
  if (state.openModal) {
    modalIds.add(state.openModal);
  }
  modalIds.forEach((id) => {
    const el = document.getElementById(id);
    if (el && !el.classList.contains("hidden")) {
      closeModal(id, { fromHistory });
    } else if (state.openModal === id) {
      state.openModal = null;
    }
  });
}

export function handlePopState(event) {
  if (historyNav.suppressPopstate > 0) {
    historyNav.suppressPopstate -= 1;
    if (typeof event.state?.idx === "number") {
      historyNav.index = event.state.idx;
    }
    return;
  }

  let nextSnap = event.state && VALID_TABS.has(event.state.tab) ? event.state : null;
  const hadState = Boolean(nextSnap);
  if (!nextSnap) {
    nextSnap = parseHashToSnapshot(window.location.hash) || buildHistorySnapshot(null);
  }
  if (typeof event.state?.idx === "number") {
    historyNav.index = event.state.idx;
  }

  const prevHash = buildHashFromSnapshot(buildHistorySnapshot(null));
  const nextHash = buildHashFromSnapshot(nextSnap);

  // Si solo se cerró un modal con el botón Atrás y seguimos en la misma vista, cerrarlo sin recargar
  if (state.openModal && !nextSnap.modal && state.tab === nextSnap.tab && prevHash === nextHash) {
    closeAllModals({ fromHistory: true });
    return;
  }

  closeAllModals({ fromHistory: true });
  applySnapshotToState(nextSnap);
  syncFilterControlsFromState();
  switchTab(nextSnap.tab, {
    fromDash: nextSnap.cameFromDash,
    fromHistory: true,
    historyMode: hadState ? "none" : "replace",
  });
}

export function switchTab(tabName, opts = {}) {
  const prevTab = state.tab;
  if (prevTab && prevTab !== tabName) {
    for (const key of TAB_REQUEST_KEYS[prevTab] || []) {
      abortRequest(key);
    }
  }
  if (!opts.fromHistory && state.openModal) {
    closeAllModals({ fromHistory: true });
  }
  state.tab = tabName;
  if (tabName !== "transactions" || !opts.fromDash) {
    state.cameFromDash = false;
  }
  const backBtn = document.getElementById("backToDashBtn");
  if (backBtn) {
    backBtn.classList.toggle("hidden", !state.cameFromDash);
    backBtn.textContent = state.returnTab === "history" ? "← Volver a Histórico" : "← Volver a Resumen";
  }
  document.querySelectorAll(".nav-tab").forEach((b) => {
    b.classList.toggle("active", b.dataset.tab === tabName);
  });
  document.querySelectorAll(".tab-panel").forEach((p) => {
    p.classList.toggle("active", p.id === `tab-${tabName}`);
  });

  if (tabName === "transactions") {
    if (!opts.fromHistory && state.txFilters.month === "all" && state.dash.month && state.dash.month !== "latest") {
      state.txFilters.month = state.dash.month;
      const txMonthSel = document.getElementById("txMonthSelect");
      if (txMonthSel) txMonthSel.value = state.dash.month;
    }
  }

  const historyMode = opts.historyMode ?? (prevTab !== tabName || opts.forcePush ? "push" : "replace");
  if (historyMode === "push") {
    pushHistoryState(null);
  } else if (historyMode === "replace") {
    replaceHistoryState(null);
  }

  if (tabName === "dashboard") loadDashboard();
  if (tabName === "history") loadHistory();
  if (tabName === "transactions") loadTransactions();
  if (tabName === "projections") loadProjections();
  if (tabName === "rules") loadRules();
  if (tabName === "settings") loadSettings();
}

export function drillDownToTransactions({ month = null, txType = "gasto", categoryId = "", subcategoryId = "", budgetScope = "all", onlyUncat = false, uploadId = null } = {}) {
  state.returnTab = state.tab === "history" ? "history" : "dashboard";
  state.txFilters.month = uploadId ? "all" : (month || state.dash.month || "all");
  state.txFilters.accountType = uploadId ? "all" : (state.dash.accountType || "all");
  state.txFilters.creditCardId = uploadId ? "all" : (state.dash.creditCardId || "all");
  state.txFilters.titular = uploadId ? "all" : (state.dash.titular || "all");
  state.txFilters.txType = txType;
  state.txFilters.categoryId = categoryId;
  state.txFilters.subcategoryId = subcategoryId;
  state.txFilters.budgetScope = budgetScope || "all";
  state.txFilters.onlyUncat = Boolean(onlyUncat);
  state.txFilters.uploadId = uploadId || null;
  state.txFilters.search = "";

  document.getElementById("txMonthSelect").value = state.txFilters.month;
  document.getElementById("txAccountSelect").value = state.txFilters.accountType;
  const txCcEl = document.getElementById("txCreditCardSelect");
  if (txCcEl) txCcEl.value = state.txFilters.creditCardId;
  document.getElementById("txTitularSelect").value = state.txFilters.titular;
  document.getElementById("txTypeSelect").value = state.txFilters.txType;
  document.getElementById("txCategorySelect").value = state.txFilters.categoryId;
  syncTxSubcategoryFilter(state.txFilters.subcategoryId);
  const bScopeEl = document.getElementById("txBudgetScopeSelect");
  if (bScopeEl) bScopeEl.value = state.txFilters.budgetScope;
  document.getElementById("txOnlyUncat").checked = state.txFilters.onlyUncat;
  document.getElementById("txSearchInput").value = "";

  state.cameFromDash = true;
  switchTab("transactions", { fromDash: true, forcePush: true });
  window.scrollTo({ top: 0, behavior: "smooth" });
}

/* ---------------- Tooltip ---------------- */
