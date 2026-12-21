// --- LocalStorage Preference Persistence Helpers ---
const PREF_KEYS = {
  month: "gestion_gastos_filter_month",
  displayMode: "gestion_gastos_display_mode",
  activeCard: "gestion_gastos_active_card",
  titular: "gestion_gastos_filter_titular",
  projHorizon: "gestion_gastos_proj_horizon",
};

function readPref(key, fallback) {
  try {
    const val = localStorage.getItem(key);
    return val !== null ? val : fallback;
  } catch (e) {
    return fallback;
  }
}

function writePref(key, value) {
  try {
    if (value === null || value === undefined) {
      localStorage.removeItem(key);
    } else {
      localStorage.setItem(key, String(value));
    }
  } catch (e) {}
}

const state = {
  tab: "dashboard",
  categories: [],
  creditCards: [],
  dash: {
    month: "latest",
    monthMode: "billing_cycle",
    amountMode: "valor_cuota",
    titular: "all",
    accountType: "all",
    creditCardId: "all",
    data: null,
    matrix: null,
    expandedCat: null,
    expandedTotalCat: null,
    budgetMode: "single",
    forecastExpanded: false,
    pendingExpanded: false,
    avgMode: "total",
    expandedAvgCat: null,
    historyCategory: "all",
    historySubcategory: "all",
    matrixView: "total",
    matrixSubcatCategory: "all",
    activeMatrixCats: null,
    activeMatrixSubs: null,
    expandedMatrixCats: new Set(),
  },
  txFilters: {
    month: "all",
    accountType: "all",
    creditCardId: "all",
    txType: "all",
    titular: "all",
    categoryId: "",
    subcategoryId: "",
    budgetScope: "all",
    onlyUncat: false,
    search: "",
  },
  cameFromDash: false,
  returnTab: "dashboard",
  transactions: [],
  projections: null,
  projScenario: "plan",
  projCreditCardId: "all",
  projVarCatsExpanded: false,
  netWorth: null,
  selectedProjMonth: null,
  activePlansFilter: "all",
  activePlansPerson: null,
  rules: [],
  openModal: null,
};

const VALID_TABS = new Set(["dashboard", "history", "transactions", "projections", "rules", "settings"]);
const historyNav = {
  index: 0,
  suppressPopstate: 0,
};

const MONTH_NAMES = [
  "Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio",
  "Julio", "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre",
];

function fmtCLP(val) {
  const n = Math.round(Number(val) || 0);
  const sign = n < 0 ? "-" : "";
  return `${sign}$${Math.abs(n).toLocaleString("es-CL")}`;
}

function fmtMonth(ym) {
  if (!ym || !ym.includes("-")) return ym || "";
  const [y, m] = ym.split("-");
  const idx = parseInt(m, 10) - 1;
  return `${MONTH_NAMES[idx] || m} ${y}`;
}

function esc(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function toast(msg, isError = false) {
  const c = document.getElementById("toastContainer");
  const el = document.createElement("div");
  el.className = `toast${isError ? " error" : ""}`;
  el.textContent = msg;
  c.appendChild(el);
  setTimeout(() => el.remove(), 3800);
}

async function api(url, options = {}) {
  const res = await fetch(url, options);
  if (!res.ok) {
    let detail = `Error ${res.status}`;
    try {
      const data = await res.json();
      detail = data.detail || detail;
    } catch (_) {}
    throw new Error(detail);
  }
  return res.json();
}

/* ---------------- Navigation & Browser History ---------------- */

function buildHistorySnapshot(modal = null) {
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
      search: state.txFilters.search || "",
    },
    projScenario: state.projScenario || "plan",
    projCreditCardId: state.projCreditCardId || "all",
  };
}

function buildHashFromSnapshot(snap) {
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
    if (f.search) p.set("q", f.search);
    if (snap.cameFromDash) p.set("from", snap.returnTab === "history" ? "history" : "dashboard");
  } else if (tab === "projections") {
    if (snap.projScenario && snap.projScenario !== "plan") p.set("scenario", snap.projScenario);
    if (snap.projCreditCardId && snap.projCreditCardId !== "all") p.set("cc", snap.projCreditCardId);
  }
  const qs = p.toString();
  return qs ? `#${tab}?${qs}` : `#${tab}`;
}

function parseHashToSnapshot(hashStr) {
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

function pushHistoryState(modal = null) {
  const snap = buildHistorySnapshot(modal);
  const nextIdx = (typeof history.state?.idx === "number" ? history.state.idx : historyNav.index) + 1;
  historyNav.index = nextIdx;
  const url = buildHashFromSnapshot(snap);
  history.pushState({ ...snap, idx: nextIdx }, "", url);
}


function persistCurrentPreferences() {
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

function replaceHistoryState(modal = undefined) {
  if (historyNav.suppressPopstate > 0) return;
  persistCurrentPreferences();
  const activeModal = modal !== undefined ? modal : state.openModal;
  const snap = buildHistorySnapshot(activeModal);
  const curIdx = typeof history.state?.idx === "number" ? history.state.idx : historyNav.index;
  historyNav.index = curIdx;
  const url = buildHashFromSnapshot(snap);
  history.replaceState({ ...snap, idx: curIdx }, "", url);
}

function applySnapshotToState(snap) {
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

function syncFilterControlsFromState() {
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

function openModal(modalId) {
  const el = document.getElementById(modalId);
  if (!el) return;
  el.classList.remove("hidden");
  if (state.openModal !== modalId) {
    state.openModal = modalId;
    pushHistoryState(modalId);
  }
}

function closeModal(modalId, { fromHistory = false } = {}) {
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

function closeAllModals({ fromHistory = false } = {}) {
  ["ruleModal", "editRuleModal", "manualModal"].forEach((id) => {
    const el = document.getElementById(id);
    if (el && !el.classList.contains("hidden")) {
      closeModal(id, { fromHistory });
    }
  });
}

function handlePopState(event) {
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

function switchTab(tabName, opts = {}) {
  const prevTab = state.tab;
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

function drillDownToTransactions({ month = null, txType = "gasto", categoryId = "", subcategoryId = "", budgetScope = "all", onlyUncat = false } = {}) {
  state.returnTab = state.tab === "history" ? "history" : "dashboard";
  state.txFilters.month = month || state.dash.month || "all";
  state.txFilters.accountType = state.dash.accountType || "all";
  state.txFilters.creditCardId = state.dash.creditCardId || "all";
  state.txFilters.titular = state.dash.titular || "all";
  state.txFilters.txType = txType;
  state.txFilters.categoryId = categoryId;
  state.txFilters.subcategoryId = subcategoryId;
  state.txFilters.budgetScope = budgetScope || "all";
  state.txFilters.onlyUncat = Boolean(onlyUncat);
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

const tooltipEl = document.getElementById("chartTooltip");
function showTooltip(evt, html) {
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
function hideTooltip() {
  tooltipEl.classList.add("hidden");
}

/* ---------------- Categories & Dropdown Helpers ---------------- */

async function loadCategories() {
  state.categories = await api("/api/categories");
  populateCategorySelects();
}

async function loadCreditCards() {
  try {
    state.creditCards = await api("/api/credit-cards");
  } catch (err) {
    state.creditCards = [];
  }
  populateCreditCardSelects();
}

function formatCreditCardLabel(card) {
  return card.last4 ? `${card.name} (#${card.last4})` : card.name;
}

function populateCreditCardSelects() {
  const cards = state.creditCards || [];
  const activeCards = cards.filter((c) => Number(c.is_active) === 1);

  const filterOpts = `<option value="all">Todas las tarjetas</option>` +
    cards.map((c) => `<option value="${c.id}">${esc(formatCreditCardLabel(c))}${Number(c.is_active) ? "" : " (Archivada)"}</option>`).join("");

  const dashCc = document.getElementById("dashCreditCardSelect");
  if (dashCc) {
    dashCc.innerHTML = filterOpts;
    dashCc.value = [...dashCc.options].some((o) => o.value === String(state.dash.creditCardId))
      ? String(state.dash.creditCardId)
      : "all";
  }

  const histCc = document.getElementById("histCreditCardSelect");
  if (histCc) {
    histCc.innerHTML = filterOpts;
    histCc.value = [...histCc.options].some((o) => o.value === String(state.dash.creditCardId))
      ? String(state.dash.creditCardId)
      : "all";
  }

  const projCc = document.getElementById("projCreditCardSelect");
  if (projCc) {
    projCc.innerHTML = filterOpts;
    projCc.value = [...projCc.options].some((o) => o.value === String(state.projCreditCardId))
      ? String(state.projCreditCardId)
      : "all";
  }

  const txCc = document.getElementById("txCreditCardSelect");
  if (txCc) {
    txCc.innerHTML = `<option value="all">Todas</option>` +
      cards.map((c) => `<option value="${c.id}">${esc(formatCreditCardLabel(c))}${Number(c.is_active) ? "" : " (Archivada)"}</option>`).join("");
    txCc.value = [...txCc.options].some((o) => o.value === String(state.txFilters.creditCardId))
      ? String(state.txFilters.creditCardId)
      : "all";
  }

  const uploadCc = document.getElementById("uploadCreditCardSelect");
  if (uploadCc) {
    const prev = uploadCc.value;
    uploadCc.innerHTML = `<option value="">Detección automática (por últimos 4 dígitos)</option>` +
      activeCards.map((c) => `<option value="${c.id}">${esc(formatCreditCardLabel(c))} · ${esc(c.bank)}</option>`).join("");
    if (prev && [...uploadCc.options].some((o) => o.value === prev)) {
      uploadCc.value = prev;
    } else if (activeCards.length > 0) {
      uploadCc.value = String(activeCards[0].id);
    }
  }

  const manCc = document.getElementById("manCreditCard");
  if (manCc) {
    const prev = manCc.value;
    manCc.innerHTML = activeCards.length > 0
      ? activeCards.map((c) => `<option value="${c.id}">${esc(formatCreditCardLabel(c))}</option>`).join("")
      : `<option value="">Sin tarjetas activas</option>`;
    if (prev && [...manCc.options].some((o) => o.value === prev)) {
      manCc.value = prev;
    }
  }
}

function populateCategorySelects() {
  const txCat = document.getElementById("txCategorySelect");
  const curTxCat = txCat.value;
  txCat.innerHTML = `<option value="">Todas las categorías</option><option value="none">Sin categoría</option>` +
    state.categories.map((c) => `<option value="${c.id}">${esc(c.name)}</option>`).join("");
  txCat.value = curTxCat;
  syncTxSubcategoryFilter(state.txFilters.subcategoryId);

  const opts = `<option value="">-- Elegir categoría --</option>` +
    state.categories.map((c) => `<option value="${c.id}">${esc(c.name)}</option>`).join("");
  ["ruleCat", "modalCategory", "editRuleCategory", "manCat"].forEach((id) => {
    const el = document.getElementById(id);
    if (el) el.innerHTML = opts;
  });
  syncSubcategorySelect("ruleCat", "ruleSub");
  syncSubcategorySelect("modalCategory", "modalSubcategory");
  syncSubcategorySelect("editRuleCategory", "editRuleSubcategory");
  syncSubcategorySelect("manCat", "manSub");
}

function syncTxSubcategoryFilter(selectedSubId = "") {
  const subEl = document.getElementById("txSubcategorySelect");
  if (!subEl) return;
  const catId = document.getElementById("txCategorySelect")?.value || "";
  if (!catId || catId === "none") {
    subEl.innerHTML = `<option value="">Todas</option>`;
    subEl.value = "";
    subEl.disabled = true;
    state.txFilters.subcategoryId = "";
    return;
  }
  const subs = getSubcategories(catId);
  subEl.innerHTML = `<option value="">Todas</option><option value="none">Sin subcategoría</option>` +
    subs.map((s) => `<option value="${s.id}">${esc(s.name)}</option>`).join("");
  subEl.disabled = false;
  subEl.value = selectedSubId || "";
  state.txFilters.subcategoryId = subEl.value;
}

function getSubcategories(categoryId) {
  const cat = state.categories.find((c) => String(c.id) === String(categoryId));
  return cat ? cat.subcategories || [] : [];
}

function syncSubcategorySelect(catSelectId, subSelectId, selectedSubId = "") {
  const catId = document.getElementById(catSelectId).value;
  const subEl = document.getElementById(subSelectId);
  const subs = getSubcategories(catId);
  subEl.innerHTML = `<option value="">(Opcional)</option>` +
    subs.map((s) => `<option value="${s.id}">${esc(s.name)}</option>`).join("");
  if (selectedSubId) subEl.value = String(selectedSubId);
}

/* ---------------- Dashboard ---------------- */

function syncSharedFilterButtons() {
  const pairs = [
    ["histAmountMode", "amountMode"],
    ["dashAccountType", "accountType"],
    ["histAccountType", "accountType"],
    ["dashTitularFilter", "titular"],
    ["histTitularFilter", "titular"],
  ];
  pairs.forEach(([id, key]) => {
    const el = document.getElementById(id);
    if (!el) return;
    el.querySelectorAll(".seg-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.val === state.dash[key]);
    });
  });
  const ccVal = String(state.dash.creditCardId || "all");
  ["dashCreditCardSelect", "histCreditCardSelect"].forEach((id) => {
    const el = document.getElementById(id);
    if (el && [...el.options].some((o) => o.value === ccVal)) {
      el.value = ccVal;
    }
  });
}

function syncMonthSelects(months, selectedMonth, { preserveTxMonth = false } = {}) {
  const dashMonthSel = document.getElementById("dashMonthSelect");
  if (dashMonthSel) {
    if (!months || months.length === 0) {
      dashMonthSel.innerHTML = `<option value="latest">Sin datos</option>`;
    } else {
      dashMonthSel.innerHTML = months
        .map((m) => `<option value="${m}" ${m === selectedMonth ? "selected" : ""}>${fmtMonth(m)}</option>`)
        .join("");
    }
  }
  if (selectedMonth) {
    state.dash.month = selectedMonth;
  }

  // Sincronizar también selector de meses en Movimientos
  const txMonthSel = document.getElementById("txMonthSelect");
  if (txMonthSel) {
    const prevTxMonth = preserveTxMonth ? state.txFilters.month : (txMonthSel.value || state.txFilters.month);
    txMonthSel.innerHTML = `<option value="all">Todos los meses</option>` +
      (months || []).map((m) => `<option value="${m}">${fmtMonth(m)}</option>`).join("");
    if (prevTxMonth && prevTxMonth !== "all" && [...txMonthSel.options].some((o) => o.value === prevTxMonth)) {
      txMonthSel.value = prevTxMonth;
      state.txFilters.month = prevTxMonth;
    } else if (preserveTxMonth && prevTxMonth === "all") {
      txMonthSel.value = "all";
      state.txFilters.month = "all";
    } else if (state.dash.month && [...txMonthSel.options].some((o) => o.value === state.dash.month)) {
      txMonthSel.value = state.dash.month;
      state.txFilters.month = state.dash.month;
    }
  }
}

async function loadDashboard() {
  syncSharedFilterButtons();
  const { month, monthMode, titular, accountType, creditCardId } = state.dash;
  const qs = new URLSearchParams({
    month: month || "latest",
    month_mode: monthMode,
    amount_mode: "valor_cuota",
    titular,
    account_type: accountType || "all",
  });
  if (creditCardId && creditCardId !== "all") qs.set("credit_card_id", creditCardId);
  const nwQs = new URLSearchParams();
  if (creditCardId && creditCardId !== "all") nwQs.set("credit_card_id", creditCardId);
  const nwUrl = nwQs.toString() ? `/api/analytics/net-worth?${nwQs}` : "/api/analytics/net-worth";
  let data, nw;
  try {
    [data, nw] = await Promise.all([
      api(`/api/analytics/summary?${qs}`),
      api(nwUrl).catch(() => null),
    ]);
  } catch (err) {
    toast(err.message || "Error al cargar resumen", true);
    return;
  }
  state.dash.data = data;
  if (nw) state.netWorth = nw;

  const months = data.available_months || [];
  if (months.length === 0) {
    syncMonthSelects([], null);
    document.getElementById("dashEmptyState").classList.remove("hidden");
    document.getElementById("dashContent").classList.add("hidden");
    updateUncategorizedBadge(0);
    return;
  }

  document.getElementById("dashEmptyState").classList.add("hidden");
  document.getElementById("dashContent").classList.remove("hidden");

  syncMonthSelects(months, data.selected_month, { preserveTxMonth: state.tab === "transactions" });
  if (state.tab === "dashboard" && !state.openModal) {
    replaceHistoryState(null);
  }

  updateUncategorizedBadge(data.kpis.total_uncategorized_count ?? data.kpis.uncategorized_count);
  loadMonthClosing(data.selected_month, data.kpis, data.month_forecast);
  renderKPIs(data.kpis);
  renderCreditCardsBreakdown(data.credit_cards_breakdown || [], creditCardId, accountType);
  renderBudgetBars(data.by_category);
  renderTotalSpentByCategory(data.by_category, data.kpis.own_spent);
  renderTopExpenses(data.top_expenses);
  renderIncomeSection(data.income_by_category, data.income_items, data.kpis.income_total);

  const dashContent = document.getElementById("dashContent");
  dashContent.style.display = "flex";
  dashContent.style.flexDirection = "column";
  dashContent.style.gap = "18px";
  const detGrid = document.getElementById("detailSectionGrid");
  if (detGrid) detGrid.style.order = state.dash.accountType === "debit_checking" ? "-1" : "5";
  document.getElementById("monthClosingCard").style.order = "-2";
  document.getElementById("kpiGrid").style.order = "-1";
  const ccCard = document.getElementById("dashCreditCardsCard");
  if (ccCard) ccCard.style.order = "-1";
  const healthCard = document.getElementById("monthHealthCard");
  if (healthCard) healthCard.style.order = "0";
}

function renderCreditCardsBreakdown(cards, selectedCardId, accountType) {
  const cardEl = document.getElementById("dashCreditCardsCard");
  const gridEl = document.getElementById("dashCreditCardsGrid");
  if (!cardEl || !gridEl) return;

  const show = Array.isArray(cards) && cards.length > 1 && (accountType === "all" || accountType === "credit_cmr");
  if (!show) {
    cardEl.classList.add("hidden");
    gridEl.innerHTML = "";
    return;
  }

  cardEl.classList.remove("hidden");
  gridEl.innerHTML = cards
    .map((c) => {
      const hasId = c.credit_card_id != null;
      const isActive = hasId && String(c.credit_card_id) === String(selectedCardId);
      const color = c.color || "#4f46e5";
      const pct = Number(c.utilization_pct || 0);
      const barColor = pct > 90 ? "#e11d48" : pct >= 70 ? "#f59e0b" : color;
      const limit = Number(c.credit_limit || 0);
      const used = Number(c.used_limit || 0);
      const avail = c.available_limit != null ? Number(c.available_limit) : null;
      const titleLabel = c.last4 ? `${c.name} (#${c.last4})` : c.name;
      return `
        <div class="cc-breakdown-card${isActive ? " active" : ""}" style="--cc-color:${esc(color)}" ${hasId ? `data-cc-id="${c.credit_card_id}"` : ""}>
          <div class="cc-breakdown-head">
            <div class="cc-breakdown-title">
              <span class="cc-dot" style="background:${esc(color)}"></span>
              <div>
                <div class="cc-name">${esc(titleLabel)}</div>
                ${c.bank ? `<div class="cc-bank">${esc(c.bank)}</div>` : ""}
              </div>
            </div>
            ${limit > 0 ? `<span class="pill ${pct > 90 ? "pill-over" : pct >= 70 ? "pill-warn" : "pill-info"}">${pct.toFixed(1)}%</span>` : ""}
          </div>
          ${limit > 0 ? `<div class="progress-track" style="margin:6px 0 8px;"><div class="progress-fill" style="width:${Math.min(pct, 100)}%;background:${barColor}"></div></div>` : ""}
          <div class="cc-breakdown-metrics">
            <div><span>Gasto mes</span><strong>${fmtCLP(c.period_spent || 0)}</strong></div>
            <div><span>Usado</span><strong>${fmtCLP(used)}${limit > 0 ? ` / ${fmtCLP(limit)}` : ""}</strong></div>
            <div><span>Disponible</span><strong>${avail != null ? fmtCLP(avail) : "—"}</strong></div>
            <div><span>Cuotas</span><strong>${fmtCLP(c.installments_remaining || 0)}</strong></div>
          </div>
        </div>
      `;
    })
    .join("");

  gridEl.querySelectorAll(".cc-breakdown-card[data-cc-id]").forEach((el) => {
    el.addEventListener("click", () => {
      const id = el.dataset.ccId;
      state.dash.creditCardId = String(state.dash.creditCardId) === String(id) ? "all" : String(id);
      syncSharedFilterButtons();
      replaceHistoryState();
      loadDashboard();
    });
  });
}

async function loadHistory() {
  syncSharedFilterButtons();
  const { month, monthMode, amountMode, titular, accountType, creditCardId } = state.dash;
  const qs = new URLSearchParams({
    month: month || "latest",
    month_mode: monthMode,
    amount_mode: amountMode,
    titular,
    account_type: accountType || "all",
  });
  const mqs = new URLSearchParams({
    month_mode: monthMode,
    amount_mode: amountMode,
    titular,
    account_type: accountType || "all",
  });
  if (creditCardId && creditCardId !== "all") {
    qs.set("credit_card_id", creditCardId);
    mqs.set("credit_card_id", creditCardId);
  }
  let data, matrix;
  try {
    [data, matrix] = await Promise.all([
      api(`/api/analytics/summary?${qs}`),
      api(`/api/analytics/category-matrix?${mqs}`),
    ]);
  } catch (err) {
    toast(err.message || "Error al cargar histórico", true);
    return;
  }
  state.dash.data = data;
  state.dash.matrix = matrix;
  syncMonthSelects(data.available_months || [], data.selected_month, { preserveTxMonth: true });
  updateUncategorizedBadge(data.kpis?.total_uncategorized_count ?? data.kpis?.uncategorized_count ?? 0);
  renderCategoryAverages(matrix);
  populateHistoryCategorySelect(matrix);
  populateMatrixSubcatSelect(matrix);
  renderCategoryMatrix(matrix, data.selected_month);
}

function renderMonthForecastBand(month, closingBalance, forecast) {
  const el = document.getElementById("monthForecastBand");
  if (!el) return;
  if (!forecast || !forecast.is_current_month || !(forecast.estimated_total > 0)) {
    el.classList.add("hidden");
    el.innerHTML = "";
    return;
  }
  el.classList.remove("hidden");

  const estTot = forecast.estimated_total || 0;
  const spentTot = forecast.spent_total || 0;
  const remTot = forecast.remaining_total || 0;
  const overTot = forecast.overspent_total || 0;
  const uncat1c = forecast.uncategorized_1c || 0;
  const daysRem = Math.max(1, forecast.days_remaining || 1);
  const spentPct = estTot > 0 ? Math.round((spentTot / estTot) * 100) : 0;
  const projectedClosing = closingBalance - remTot;
  const dailyTarget = Math.round(remTot / daysRem);
  const dailyMaxZero = closingBalance > 0 ? Math.round(closingBalance / daysRem) : 0;

  const projColor = projectedClosing >= 100000 ? "#047857" : projectedClosing >= 0 ? "#b45309" : "#be123c";
  const projBg = projectedClosing >= 100000 ? "#ecfdf5" : projectedClosing >= 0 ? "#fffbeb" : "#fff1f2";
  const projBorder = projectedClosing >= 100000 ? "#6ee7b7" : projectedClosing >= 0 ? "#fcd34d" : "#fda4af";
  const cats = forecast.categories || [];
  const expanded = Boolean(state.dash.forecastExpanded);

  const breakdownHtml = expanded
    ? `
      <div class="forecast-breakdown">
        <div class="forecast-list-head">
          <span>Categoría variable</span>
          <span class="num">Estimado</span>
          <span class="num">Gastado (1 pago)</span>
          <span class="num">Restante</span>
          <span class="num">Avance</span>
        </div>
        <div class="forecast-list">
          ${cats.map((c) => {
            const catKey = c.category_id == null ? "" : String(c.category_id);
            const pctRounded = Math.round(c.pct || 0);
            const pillCls = c.overspent > 0 ? "pill-over" : pctRounded >= 85 ? "pill-warn" : "pill-ok";
            const remHtml = c.overspent > 0
              ? `<span style="color:#be123c;font-weight:700;">+${fmtCLP(c.overspent)} exc.</span>`
              : `<strong style="color:#0f172a;">${fmtCLP(c.remaining)}</strong>`;
            const instTxt = c.installments > 0 ? ` · +${fmtCLP(c.installments)} cuotas` : "";
            return `
              <div class="forecast-item" data-forecast-cat="${catKey}">
                <div class="forecast-col-name">
                  <div class="forecast-name-line">
                    <span class="dot" style="background:${c.color};flex-shrink:0;"></span>
                    <strong class="forecast-name-txt">${esc(c.name)}</strong>
                    ${c.installments > 0 ? `<span class="forecast-inst-desktop">(+${fmtCLP(c.installments)} cuotas)</span>` : ""}
                  </div>
                  <div class="forecast-mobile-meta">Gastado ${fmtCLP(c.spent)} / Est. ${fmtCLP(c.estimated)}${instTxt}</div>
                </div>
                <div class="forecast-col-est num">${fmtCLP(c.estimated)}</div>
                <div class="forecast-col-spent num">${fmtCLP(c.spent)}</div>
                <div class="forecast-col-rem num">${remHtml}</div>
                <div class="forecast-col-pct num"><span class="pill ${pillCls}">${pctRounded}%</span></div>
              </div>
            `;
          }).join("")}
        </div>
      </div>
    `
    : "";

  const uncatNoteHtml = uncat1c > 0
    ? `<div style="margin-top:8px;font-size:11.5px;color:#92400e;">⚠ Hay <strong>${fmtCLP(uncat1c)}</strong> en gastos sin categorizar este mes (ya descontados del Neto, pero aún no rebajados de sus variables). <button type="button" id="forecastGoUncatBtn" class="btn btn-secondary btn-sm btn-quick-inline" style="margin-left:4px;">Categorizar →</button></div>`
    : "";

  el.innerHTML = `
    <div class="forecast-band-head">
      <div class="forecast-band-title">📈 Cómo va ${fmtMonth(month)} — Proyección de cierre (Día ${forecast.day_of_month} de ${forecast.days_in_month})</div>
      <button type="button" id="toggleForecastBreakdownBtn" class="btn btn-secondary btn-sm btn-quick-inline">
        ${expanded ? "Ocultar desglose ▴" : `Ver desglose variables (${cats.length}) ▾`}
      </button>
    </div>
    <div class="forecast-grid">
      <div class="forecast-cell">
        <div class="forecast-cell-label">− Variables proyectados restantes</div>
        <div class="forecast-cell-val" style="color:#4338ca;">−${fmtCLP(remTot)}</div>
        <div class="forecast-cell-sub">Gastado ${fmtCLP(spentTot)} de ${fmtCLP(estTot)} (${spentPct}%)${overTot > 0 ? ` · ${fmtCLP(overTot)} sobre meta` : ""}</div>
      </div>
      <div class="forecast-cell" style="background:${projBg};border-color:${projBorder};">
        <div class="forecast-cell-label" style="color:${projColor};font-weight:700;">= Cierre Proyectado de ${fmtMonth(month)}</div>
        <div class="forecast-cell-val" style="color:${projColor};">${projectedClosing >= 0 ? "+" : "−"}${fmtCLP(Math.abs(projectedClosing))}</div>
        <div class="forecast-cell-sub">Neto hoy (${closingBalance >= 0 ? "+" : "−"}${fmtCLP(Math.abs(closingBalance))}) − Variables restantes</div>
      </div>
      <div class="forecast-cell">
        <div class="forecast-cell-label">Cupo Diario (${daysRem} día${daysRem === 1 ? "" : "s"} restantes)</div>
        <div class="forecast-cell-val" style="color:#0f766e;">${fmtCLP(dailyTarget)} <span style="font-size:12px;font-weight:600;color:#64748b;">/ día</span></div>
        <div class="forecast-cell-sub">Para cumplir variables · Tope en $0: <strong>${fmtCLP(dailyMaxZero)}/día</strong></div>
      </div>
    </div>
    ${uncatNoteHtml}
    ${breakdownHtml}
  `;

  document.getElementById("toggleForecastBreakdownBtn")?.addEventListener("click", () => {
    state.dash.forecastExpanded = !state.dash.forecastExpanded;
    renderMonthForecastBand(month, closingBalance, forecast);
  });

  document.getElementById("forecastGoUncatBtn")?.addEventListener("click", () => {
    drillDownToTransactions({ txType: "gasto", categoryId: "none", onlyUncat: true });
  });

  el.querySelectorAll(".forecast-item[data-forecast-cat]").forEach((row) => {
    const cid = row.dataset.forecastCat;
    if (!cid) return;
    row.addEventListener("click", () => {
      drillDownToTransactions({ txType: "gasto", categoryId: cid, subcategoryId: "", onlyUncat: false });
    });
  });
}

function renderMonthHealthCard(month, kpis, forecast) {
  const card = document.getElementById("monthHealthCard");
  const grid = document.getElementById("monthHealthGrid");
  const badge = document.getElementById("monthHealthBadge");
  const titleEl = document.getElementById("monthHealthTitle");
  const subEl = document.getElementById("monthHealthSub");
  if (!card || !grid) return;

  if (state.dash.accountType !== "all" || state.dash.titular !== "all") {
    card.classList.add("hidden");
    return;
  }
  card.classList.remove("hidden");

  const nw = state.netWorth || null;
  const byCat = state.dash.data?.by_category || [];
  const income = kpis.income_total || 0;

  if (titleEl) titleEl.textContent = `Salud Estructural — ${fmtMonth(month)}`;
  if (subEl) subEl.textContent = "Carga fija, cuotas propias y respaldo de emergencia";

  const tiles = [];

  // 1. Carga de Gastos Fijos / Ingresos
  const fixedBase = nw?.active_fixed_total || 0;
  const fixedPct = income > 0 && fixedBase > 0 ? Math.round((fixedBase / income) * 1000) / 10 : null;
  const fixedStatus = fixedPct == null ? "warn" : fixedPct <= 50 ? "ok" : fixedPct <= 60 ? "warn" : "bad";
  tiles.push({
    label: "Gastos Fijos / Ingresos",
    value: fixedPct != null ? `${fixedPct}%` : "—",
    sub: fixedBase > 0 ? `Fijos base: ${fmtCLP(fixedBase)}/mes` : "Configura tus gastos fijos",
    meta: "Meta: ≤ 50% de ingresos",
    status: fixedStatus,
  });

  // 2. Cuotas Propias CMR / Ingresos
  const ownInstMonth = byCat.reduce((acc, c) => acc + (c.spent_installments || 0), 0);
  const instPct = income > 0 ? Math.round((ownInstMonth / income) * 1000) / 10 : null;
  const instStatus = instPct == null ? "warn" : instPct <= 15 ? "ok" : instPct <= 25 ? "warn" : "bad";
  tiles.push({
    label: "Cuotas Propias / Ingresos",
    value: instPct != null ? `${instPct}%` : fmtCLP(ownInstMonth),
    sub: `${fmtCLP(ownInstMonth)} en cuotas propias CMR este mes`,
    meta: "Meta: ≤ 15% de ingresos",
    status: instStatus,
  });

  // 3. Fondo de Emergencia
  const emMonths = nw?.emergency_months ?? null;
  const emTarget = nw?.emergency_target_months ?? 6;
  const fintualBal = nw?.assets?.fintual_balance ?? 0;
  const liqCash = nw?.assets?.liquid_cash ?? 0;
  const emStatus = emMonths == null ? "warn" : emMonths >= 3 ? "ok" : emMonths >= 1.5 ? "warn" : "bad";
  tiles.push({
    label: "Fondo de Emergencia",
    value: emMonths != null ? `${emMonths.toFixed(2).replace(".", ",")} meses` : "—",
    sub: nw
      ? `Liquidez ${fmtCLP(liqCash)}${fintualBal === 0 ? " · Fintual en $0 (Config.)" : ""}`
      : "Sin datos de liquidez",
    meta: `Meta: 3–${emTarget} meses`,
    status: emStatus,
    goSettings: fintualBal === 0,
  });

  const statusMeta = {
    ok: { icon: "🟢", color: "#047857", label: "Sano" },
    warn: { icon: "🟡", color: "#b45309", label: "Vigilar" },
    bad: { icon: "🔴", color: "#be123c", label: "Alerta" },
  };

  const okCnt = tiles.filter((t) => t.status === "ok").length;
  const warnCnt = tiles.filter((t) => t.status === "warn").length;
  const badCnt = tiles.filter((t) => t.status === "bad").length;

  if (badge) {
    badge.className = `pill ${badCnt > 0 ? "pill-over" : warnCnt > 1 ? "pill-warn" : "pill-ok"}`;
    badge.textContent = `${okCnt} ok · ${warnCnt} vigilar${badCnt > 0 ? ` · ${badCnt} alerta` : ""}`;
  }

  grid.innerHTML = tiles
    .map((t) => {
      const sm = statusMeta[t.status] || statusMeta.warn;
      return `
        <div class="health-tile status-${t.status}${t.goSettings ? " clickable" : ""}" ${t.goSettings ? 'data-health-action="settings" title="Ir a Configuración para cargar tu saldo de Fintual"' : ""}>
          <div class="health-tile-top">
            <span class="health-tile-label">${esc(t.label)}</span>
            <span style="font-size:12px;" title="${sm.label}">${sm.icon}</span>
          </div>
          <div class="health-tile-val" style="color:${sm.color};">${t.value}</div>
          <div class="health-tile-sub">${esc(t.sub)}</div>
          <div class="health-tile-meta">${esc(t.meta)}</div>
        </div>
      `;
    })
    .join("");

  grid.querySelectorAll('[data-health-action="settings"]').forEach((el) => {
    el.addEventListener("click", () => switchTab("settings"));
  });
}

async function loadMonthClosing(month, kpis, forecast = null) {
  const activeForecast = forecast ?? state.dash.data?.month_forecast ?? null;
  const titleEl = document.getElementById("monthClosingTitle");
  if (titleEl) titleEl.textContent = `Cierre de ${fmtMonth(month)} — Pendientes`;
  const data = await api(`/api/pending-items?month=${encodeURIComponent(month)}`);
  const items = data.items || [];
  const payables = items.filter((i) => i.direction === "payable");
  const receivables = items.filter((i) => i.direction === "receivable");
  const payableTotal = data.payable_total || 0;
  const receivableTotal = data.receivable_total || 0;

  const debitBal = kpis.debit_balance ?? 0;
  const mpBal = kpis.mercado_pago_balance ?? 0;
  const cashBal = kpis.cash_balance ?? 0;
  const availCash = debitBal + mpBal + cashBal;
  const earlyPay = kpis.early_payments_total ?? 0;
  const ignoredCmr = kpis.ignored_credit_total ?? 0;
  const realCmrBilling = (kpis.credit_spent ?? 0) + (kpis.third_party_total ?? 0) + ignoredCmr - earlyPay;
  const useProjectedCmr = realCmrBilling === 0 && (kpis.projected_cmr_total ?? 0) > 0;
  const cmrBilling = useProjectedCmr ? (kpis.projected_cmr_total ?? 0) : realCmrBilling;
  const closingBalance = availCash + receivableTotal - payableTotal - cmrBilling;

  const activePayCount = payables.filter((i) => (i.is_open_in_view ?? !i.is_done)).length;
  const activeRecCount = receivables.filter((i) => (i.is_open_in_view ?? !i.is_done)).length;
  const carryPay = data.carryover_payable_total || 0;
  const carryRec = data.carryover_receivable_total || 0;

  const futureInc = kpis.debit_future_income || 0;
  const futureExp = kpis.debit_future_expense || 0;
  const adjParts = [];
  if (futureInc > 0) adjParts.push(`− Sueldo/abonos próx. mes ${fmtCLP(futureInc)}`);
  if (futureExp > 0) adjParts.push(`+ cargos próx. mes ${fmtCLP(futureExp)}`);
  const debitSub = adjParts.length > 0
    ? `Débito ${fmtCLP(debitBal)} (Banco ${fmtCLP(kpis.debit_raw_balance)} ${adjParts.join(" ")}) · MP ${fmtCLP(mpBal)} · Efec. ${fmtCLP(cashBal)}`
    : `Débito ${fmtCLP(debitBal)} · MP ${fmtCLP(mpBal)} · Efec. ${fmtCLP(cashBal)}`;

  document.getElementById("pendingPayableTotal").textContent = `-${fmtCLP(payableTotal)}`;
  document.getElementById("pendingReceivableTotal").textContent = `+${fmtCLP(receivableTotal)}`;
  document.getElementById("monthClosingSummary").innerHTML = `
    <div class="closing-box" style="background:#f8fafc;border:1px solid #e2e8f0;">
      <div class="closing-box-label" style="color:#475569;">Disponible Hoy</div>
      <div class="closing-box-val" style="color:${availCash >= 0 ? "#0f766e" : "#be123c"};">${fmtCLP(availCash)}</div>
      <div class="closing-box-sub" style="color:#64748b;">${debitSub}</div>
    </div>
    <div class="closing-box" style="background:#f0fdf4;border:1px solid #bbf7d0;">
      <div class="closing-box-label" style="color:#166534;">+ Por Cobrar</div>
      <div class="closing-box-val" style="color:#059669;">+${fmtCLP(receivableTotal)}</div>
      <div class="closing-box-sub" style="color:#15803d;">${activeRecCount} pendiente${activeRecCount === 1 ? "" : "s"}${carryRec > 0 ? ` · incl. +${fmtCLP(carryRec)} mes ant.` : ""}</div>
    </div>
    <div class="closing-box" style="background:#fff1f2;border:1px solid #fecdd3;">
      <div class="closing-box-label" style="color:#9f1239;">− Por Pagar</div>
      <div class="closing-box-val" style="color:#be123c;">−${fmtCLP(payableTotal)}</div>
      <div class="closing-box-sub" style="color:#be123c;">${activePayCount} pendiente${activePayCount === 1 ? "" : "s"}${carryPay > 0 ? ` · incl. ${fmtCLP(carryPay)} mes ant.` : ""}</div>
    </div>
    <div class="closing-box" style="background:#fffbeb;border:1px solid #fde68a;">
      <div class="closing-box-label" style="color:#92400e;">${useProjectedCmr ? "− Facturación CMR (proyectada)" : "− Facturación CMR"}</div>
      <div class="closing-box-val" style="color:#b45309;">−${fmtCLP(cmrBilling)}</div>
      <div class="closing-box-sub" style="color:#92400e;">${useProjectedCmr
        ? `Cuotas proyectadas: Propio ${fmtCLP(kpis.projected_cmr_own ?? 0)} · Terc. ${fmtCLP(kpis.projected_cmr_third_party ?? 0)}`
        : `Propio ${fmtCLP(kpis.credit_spent ?? 0)} · Terc. ${fmtCLP(kpis.third_party_total ?? 0)}${ignoredCmr > 0 ? ` · Ignor. ${fmtCLP(ignoredCmr)}` : ""}${earlyPay > 0 ? ` · Antic. −${fmtCLP(earlyPay)}` : ""}`}</div>
    </div>
    <div class="closing-box closing-box-net" style="background:${closingBalance >= 0 ? "#ecfdf5" : "#fff1f2"};border:2px solid ${closingBalance >= 0 ? "#10b981" : "#f43f5e"};">
      <div class="closing-box-label" style="font-weight:700;color:${closingBalance >= 0 ? "#065f46" : "#9f1239"};">= Saldo Total Neto</div>
      <div class="closing-box-val" style="font-size:22px;color:${closingBalance >= 0 ? "#047857" : "#be123c"};">${closingBalance >= 0 ? "" : "−"}${fmtCLP(Math.abs(closingBalance))}</div>
      <div class="closing-box-sub" style="color:#64748b;">Cierre estimado de ${fmtMonth(month)}</div>
    </div>
  `;

  renderMonthForecastBand(month, closingBalance, activeForecast);

  const pendBtn = document.getElementById("togglePendingListsBtn");
  const pendWrap = document.getElementById("pendingListsWrap");
  if (pendBtn && pendWrap) {
    const isExp = Boolean(state.dash.pendingExpanded);
    pendWrap.classList.toggle("hidden", !isExp);
    pendBtn.textContent = `📋 Gestionar pendientes (${activePayCount} pagar · ${activeRecCount} cobrar) ${isExp ? "▴" : "▾"}`;
  }

  const savProjEl = document.getElementById("savProjectedLine");
  const savValEl = document.getElementById("savCardValue");
  const savPillEl = document.getElementById("savRatePill");
  if (activeForecast?.is_current_month && (kpis.income_total || 0) > 0) {
    const projOwnSpent = (kpis.own_spent || 0) + payableTotal + (activeForecast.remaining_total || 0);
    const projSav = (kpis.income_total || 0) - projOwnSpent;
    const projSavPct = Math.round((projSav / kpis.income_total) * 1000) / 10;
    const cProj = projSav >= 0 ? "#059669" : "#e11d48";
    if (savValEl) {
      savValEl.style.color = cProj;
      savValEl.textContent = `${projSav >= 0 ? "+" : "−"}${fmtCLP(Math.abs(projSav))}`;
    }
    if (savPillEl) {
      savPillEl.className = `pill ${projSavPct >= 15 ? "pill-ok" : projSavPct >= 5 ? "pill-warn" : "pill-over"}`;
      savPillEl.textContent = `${projSavPct}%`;
    }
    if (savProjEl) {
      savProjEl.innerHTML = `Meta ≥ 15% · Parcial hoy: <strong>${fmtCLP((kpis.income_total || 0) - (kpis.own_spent || 0))}</strong>`;
    }
  }

  renderMonthHealthCard(month, kpis, activeForecast);

  const renderPendList = (list, elId, emptyMsg) => {
    const el = document.getElementById(elId);
    if (list.length === 0) {
      el.innerHTML = `<p class="card-sub" style="margin:6px 0;">${emptyMsg}</p>`;
      return;
    }
    el.innerHTML = list
      .map(
        (it) => {
          const openInView = it.is_open_in_view ?? !it.is_done;
          const closedInView = !openInView;
          const settledLater = Boolean(it.is_done && it.settled_month && it.settled_month > month);
          const carryTag = it.is_carryover
            ? ` <span class="pill pill-warn" style="font-size:10px;padding:1px 6px;" title="Pendiente arrastrado desde ${fmtMonth(it.origin_month)}">${esc(fmtMonth(it.origin_month).slice(0, 3))} ${String(it.origin_month || "").slice(2, 4)}</span>`
            : "";
          const settledTag = settledLater
            ? ` <span class="pill" style="font-size:10px;padding:1px 6px;background:#ecfdf5;color:#047857;border:1px solid #a7f3d0;" title="Contabilizado al cierre de ${fmtMonth(month)}; ${it.direction === "receivable" ? "cobrado" : "pagado"} en ${fmtMonth(it.settled_month)}">${it.direction === "receivable" ? "Cobrado" : "Pagado"} en ${esc(fmtMonth(it.settled_month).slice(0, 3))} ${String(it.settled_month).slice(2, 4)}</span>`
            : "";
          const rowHighlight = it.is_carryover && openInView ? "background:#fffbeb;border-color:#fde68a;" : "";
          return `
        <div class="top-item pend-row" data-pend-id="${it.id}" data-carryover="${it.is_carryover ? "1" : "0"}" data-origin="${esc(it.origin_month || "")}" style="padding:6px 8px;${rowHighlight}">
          <label class="checkbox-label" style="flex:1;min-width:0;">
            <input type="checkbox" class="pend-done" ${closedInView ? "checked" : ""} />
            <span class="item-label-text" style="font-weight:600;${closedInView ? "text-decoration:line-through;color:#94a3b8;" : ""}">${esc(it.name)}${carryTag}${settledTag}</span>
          </label>
          <div class="item-controls">
            <input type="number" class="inline-input pend-amt" value="${it.amount}" min="0" step="1" style="width:88px;text-align:right;${closedInView ? "opacity:0.5;" : ""}" />
            <button type="button" class="btn-danger-ghost pend-del" title="Eliminar">✕</button>
          </div>
        </div>
      `;
        }
      )
      .join("");

    el.querySelectorAll("[data-pend-id]").forEach((row) => {
      const id = Number(row.dataset.pendId);
      const isCarry = row.dataset.carryover === "1";
      const originM = row.dataset.origin;
      row.querySelector(".pend-done").addEventListener("change", async (e) => {
        await api(`/api/pending-items/${id}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            is_done: e.target.checked,
            settled_month: e.target.checked ? month : null,
          }),
        });
        if (isCarry && e.target.checked) {
          toast(`Cerrado en ${fmtMonth(month)} (el neto de ${fmtMonth(originM)} se mantiene congelado)`);
        }
        loadMonthClosing(month, kpis);
      });
      row.querySelector(".pend-amt").addEventListener("change", async (e) => {
        await api(`/api/pending-items/${id}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ amount: Number(e.target.value || 0) }),
        });
        toast("Monto actualizado");
        loadMonthClosing(month, kpis);
      });
      row.querySelector(".pend-del").addEventListener("click", async () => {
        await api(`/api/pending-items/${id}`, { method: "DELETE" });
        loadMonthClosing(month, kpis);
      });
    });
  };

  renderPendList(payables, "pendingPayableList", "Nada pendiente por pagar.");
  renderPendList(receivables, "pendingReceivableList", "Nada pendiente por cobrar.");
}

function updateUncategorizedBadge(count) {
  const b = document.getElementById("uncategorizedBadge");
  if (count > 0) {
    b.textContent = count;
    b.classList.remove("hidden");
  } else {
    b.classList.add("hidden");
  }
}

function renderKPIs(k) {
  if (state.dash.accountType === "debit_checking") {
    const totalOut = k.debit_spent + k.transfers_total + k.payments_total;
    const netFlow = k.income_total - totalOut;
    const ccId = state.dash.creditCardId;
  const allCards = state.creditCards || [];
  const activeCards = allCards.filter((c) => Number(c.is_active) === 1);
  const selectedCard = (ccId && ccId !== "all")
    ? allCards.find((c) => String(c.id) === String(ccId))
    : null;
  const singleTargetCard = !selectedCard && activeCards.length === 1 ? activeCards[0] : null;
  const targetCard = selectedCard || singleTargetCard;
  const isMultiCardAll = !selectedCard && activeCards.length > 1;
  const limitBtnLabel = isMultiCardAll
    ? "Gestionar"
    : (limit > 0 ? "Editar cupo" : "Configurar");

  document.getElementById("kpiGrid").innerHTML = `
      <div class="kpi-card">
        <div class="kpi-label">
          <span>Saldo Disponible</span>
          <span class="pill pill-teal">Cuenta Corriente</span>
        </div>
        <div class="kpi-value" style="color:#0f766e">${k.debit_balance != null ? fmtCLP(k.debit_balance) : "—"}</div>
        <div class="kpi-meta">${(k.debit_future_income || 0) > 0 ? `Banco ${fmtCLP(k.debit_raw_balance)} · Reserva sueldo ${fmtCLP(k.debit_future_income)}` : "Saldo registrado en última cartola débito"}</div>
      </div>

      <div class="kpi-card">
        <div class="kpi-label">
          <span>Ingresos del Período</span>
          <span class="pill pill-ok">Abonos</span>
        </div>
        <div class="kpi-value" style="color:#059669">${fmtCLP(k.income_total)}</div>
        <div class="kpi-meta">Sueldo, reembolsos Isapre y transferencias recibidas</div>
      </div>

      <div class="kpi-card">
        <div class="kpi-label">
          <span>Egresos Débito</span>
          <span class="pill pill-info">${k.tx_count} gastos</span>
        </div>
        <div class="kpi-value">${fmtCLP(totalOut)}</div>
        <div class="kpi-meta">Gastos: <strong>${fmtCLP(k.debit_spent)}</strong> · Transf: <strong>${fmtCLP(k.transfers_total)}</strong> · Pago CMR: <strong>${fmtCLP(k.payments_total)}</strong></div>
      </div>

      <div class="kpi-card clickable" id="kpiUncatCard">
        <div class="kpi-label">
          <span>Flujo Neto del Mes</span>
          <span class="pill ${k.uncategorized_count > 0 ? "pill-warn" : "pill-ok"}">${k.uncategorized_count > 0 ? `${k.uncategorized_count} sin cat.` : "Al día"}</span>
        </div>
        <div class="kpi-value" style="color:${netFlow >= 0 ? "#059669" : "#e11d48"}">${netFlow >= 0 ? "+" : ""}${fmtCLP(netFlow)}</div>
        <div class="kpi-meta">Ingresos menos egresos totales de débito</div>
      </div>
    `;
    document.getElementById("kpiUncatCard").addEventListener("click", () => {
      state.returnTab = "dashboard";
      state.cameFromDash = true;
      state.txFilters.month = state.dash.month || "all";
      state.txFilters.accountType = "debit_checking";
      state.txFilters.onlyUncat = state.dash.data?.kpis.uncategorized_count > 0;
      document.getElementById("txMonthSelect").value = state.txFilters.month;
      document.getElementById("txAccountSelect").value = "debit_checking";
      document.getElementById("txOnlyUncat").checked = state.txFilters.onlyUncat;
      switchTab("transactions", { fromDash: true, forcePush: true });
    });
    return;
  }

  const byCat = state.dash.data?.by_category || [];
  const budgetedSpent = byCat
    .filter((c) => (c.budget || 0) > 0)
    .reduce((acc, c) => acc + (c.spent_budget ?? c.spent_1c ?? 0), 0);
  const otherOwnSpent = Math.max(0, (k.own_spent || 0) - budgetedSpent);
  const pct = k.total_budget > 0 ? Math.round((budgetedSpent / k.total_budget) * 100) : 0;
  const diff = k.total_budget - budgetedSpent;
  const fillColor = pct > 100 ? "#e11d48" : pct >= 85 ? "#f59e0b" : "#10b981";
  let deltaBadgeHtml = "";
  if (k.prev_month && k.prev_own_spent > 0) {
    const dAmt = k.own_spent - k.prev_own_spent;
    const dPct = Math.round((dAmt / k.prev_own_spent) * 100);
    const prevShort = MONTH_SHORT[Number(k.prev_month.split("-")[1])] || k.prev_month;
    const dCls = dPct > 2 ? "delta-up" : dPct < -2 ? "delta-down" : "delta-flat";
    const arrow = dPct > 0 ? "↑" : dPct < 0 ? "↓" : "→";
    deltaBadgeHtml = `<span class="delta-badge ${dCls}" title="Total acumulado vs ${fmtCLP(k.prev_own_spent)} en ${fmtMonth(k.prev_month)}">${arrow} ${dPct > 0 ? "+" : ""}${dPct}% vs ${prevShort}</span>`;
  }
  const nw = state.netWorth || null;
  const limit = Number(k.cmr_credit_limit || 0);
  const used = Number(k.cmr_credit_used || 0);
  const ownCmrUsed = nw
    ? (nw.liabilities?.own_installments_debt || 0) + (nw.liabilities?.cmr_current_1c || 0)
    : used;
  const thirdDebt = nw?.liabilities?.third_party_installments_debt || 0;
  const availCmr = limit > 0 ? limit - used : null;
  const pctCmr = limit > 0 ? Math.round((used / limit) * 100) : 0;
  const pctOwnCmr = limit > 0 ? Math.round((ownCmrUsed / limit) * 1000) / 10 : 0;
  const barColorCmr = pctCmr >= 90 ? "#e11d48" : pctCmr >= 70 ? "#f59e0b" : "#4f46e5";

  const mf = state.dash.data?.month_forecast || null;
  const isCurMonth = Boolean(mf?.is_current_month);
  const savRate = k.savings_rate_pct;
  const netMonthCash = (k.income_total || 0) - (k.own_spent || 0);
  const netSavFlow = k.net_savings_flow || 0;
  const savCardHtml = `
    <div class="kpi-card">
      <div class="kpi-label">
        <span>${isCurMonth ? "Ahorro Proyectado del Mes" : "Tasa de Ahorro Real"}</span>
        <span class="pill ${savRate == null ? "pill-info" : savRate >= 15 ? "pill-ok" : savRate >= 5 ? "pill-warn" : "pill-over"}" id="savRatePill">${savRate != null ? `${savRate}%` : "Sin ingresos"}</span>
      </div>
      <div class="kpi-value" id="savCardValue" style="color:${netMonthCash >= 0 ? "#059669" : "#e11d48"}">${k.income_total > 0 ? `${netMonthCash >= 0 ? "+" : ""}${fmtCLP(netMonthCash)}` : "—"}</div>
      <div class="kpi-meta">
        Ingresos: <strong>${fmtCLP(k.income_total || 0)}</strong>
        ${netSavFlow !== 0 ? ` · Apartado: <strong style="color:#0284c7">+${fmtCLP(netSavFlow)}</strong>` : ""}
        <div id="savProjectedLine" style="margin-top:3px;">${isCurMonth ? `<span style="color:#64748b;">Calculando proyección al cierre...</span>` : ""}</div>
        ${(k.self_transfers_total || 0) > 0 ? `<div>Traspasos propios excluidos: ${fmtCLP(k.self_transfers_total)}</div>` : ""}
      </div>
    </div>
  `;

  const ccId = state.dash.creditCardId;
  const allCards = state.creditCards || [];
  const activeCards = allCards.filter((c) => Number(c.is_active) === 1);
  const selectedCard = (ccId && ccId !== "all")
    ? allCards.find((c) => String(c.id) === String(ccId))
    : null;
  const singleTargetCard = !selectedCard && activeCards.length === 1 ? activeCards[0] : null;
  const targetCard = selectedCard || singleTargetCard;
  const isMultiCardAll = !selectedCard && activeCards.length > 1;
  const limitBtnLabel = isMultiCardAll
    ? "Gestionar"
    : (limit > 0 ? "Editar cupo" : "Configurar");

  document.getElementById("kpiGrid").innerHTML = `
    <div class="kpi-card">
      <div class="kpi-label">
        <span>Gasto Propio del Período</span>
        <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;justify-content:flex-end;">
          ${deltaBadgeHtml}
          ${k.total_budget > 0 ? `<span class="pill ${pct > 100 ? "pill-over" : pct >= 85 ? "pill-warn" : "pill-ok"}" title="Variables del mes (${fmtCLP(budgetedSpent)}) vs presupuesto (${fmtCLP(k.total_budget)})">${pct}% pres.</span>` : ""}
        </div>
      </div>
      <div class="kpi-value">${fmtCLP(k.own_spent)}</div>
      <div class="progress-track">
        <div class="progress-fill" style="width:${Math.min(pct, 100)}%; background:${fillColor}"></div>
      </div>
      <div class="kpi-meta">
        ${k.total_budget > 0
          ? `Variables: <strong>${fmtCLP(budgetedSpent)}</strong> / ${fmtCLP(k.total_budget)} · ${diff >= 0 ? `Quedan <strong>${fmtCLP(diff)}</strong>` : `Excedido <strong style="color:#e11d48">${fmtCLP(Math.abs(diff))}</strong>`}`
          : `Sin presupuesto variable configurado`}
        <br>Cuotas/Fijos/Otros: <strong>${fmtCLP(otherOwnSpent)}</strong> · CMR: <strong>${fmtCLP(k.credit_spent)}</strong>${k.debit_spent > 0 ? ` · Déb.: <strong>${fmtCLP(k.debit_spent)}</strong>` : ""}
      </div>
    </div>

    ${savCardHtml}

    <div class="kpi-card">
      <div class="kpi-label">
        <span>${(() => {
          if (selectedCard) return `Cupo ${esc(selectedCard.name)}`;
          return (state.dash.data?.credit_cards_breakdown || []).length > 1 || activeCards.length > 1
            ? "Cupo Tarjetas de Crédito"
            : "Cupo Tarjeta CMR";
        })()}</span>
        <button type="button" class="btn btn-secondary btn-sm btn-quick-inline" id="editCmrLimitInlineBtn">${limitBtnLabel}</button>
      </div>
      <div class="kpi-value" style="color:${availCmr !== null && availCmr < 0 ? "#e11d48" : "#4f46e5"}">${limit > 0 ? fmtCLP(availCmr) : fmtCLP(used)}</div>
      ${limit > 0 ? `<div class="progress-track"><div class="progress-fill" style="width:${Math.min(pctCmr, 100)}%;background:${barColorCmr}"></div></div>` : ""}
      <div class="kpi-meta">
        ${limit > 0
          ? `Propio: <strong>${fmtCLP(ownCmrUsed)}</strong> (${pctOwnCmr}%)${thirdDebt > 0 ? ` · Terc.: <strong>${fmtCLP(thirdDebt)}</strong>` : ""}<br>Total usado: <strong>${fmtCLP(used)}</strong> / ${fmtCLP(limit)} (${pctCmr}%)`
          : `Usado: <strong>${fmtCLP(used)}</strong> · Configura tu cupo total`}
      </div>
    </div>
  `;

  document.getElementById("editCmrLimitInlineBtn").addEventListener("click", async () => {
    if (isMultiCardAll) {
      switchTab("settings");
      toast("Selecciona una tarjeta en el filtro o edita su cupo en Tarjetas de Crédito");
      return;
    }
    const cardLabel = targetCard ? targetCard.name : "Tarjeta CMR";
    const valStr = prompt(
      `Ingresa el cupo total de ${cardLabel} (en pesos CLP, sin puntos):`,
      limit > 0 ? String(limit) : ""
    );
    if (valStr === null) return;
    const digits = valStr.replace(/[^\d]/g, "");
    if (!digits) {
      toast("Monto inválido", true);
      return;
    }
    const cleaned = Number(digits);
    if (!Number.isFinite(cleaned) || cleaned < 0) {
      toast("Monto inválido", true);
      return;
    }
    try {
      if (targetCard) {
        await api(`/api/credit-cards/${targetCard.id}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ credit_limit: cleaned }),
        });
        if (activeCards.length <= 1) {
          await api("/api/settings", {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ cmr_credit_limit: cleaned }),
          });
        }
        await loadCreditCards();
        toast(`Cupo de ${targetCard.name} actualizado`);
      } else {
        await api("/api/settings", {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ cmr_credit_limit: cleaned }),
        });
        toast("Cupo CMR actualizado");
      }
      loadDashboard();
    } catch (err) {
      toast(err.message || "Error al actualizar cupo", true);
    }
  });
}

function renderBudgetBars(byCat) {
  const container = document.getElementById("budgetBarsContainer");
  const subEl = document.getElementById("budgetCardSub");
  const isSingle = (state.dash.budgetMode || "single") === "single";

  const budgeted = (byCat || []).filter((c) => (c.budget || 0) > 0);
  const getSpent = (c) => (isSingle ? (c.spent_budget ?? c.spent_1c ?? c.spent) : c.spent);
  const getCount = (c) => (isSingle ? (c.count_budget ?? c.count_1c ?? c.count) : c.count);

  const list = (state.dash.accountType === "debit_checking"
    ? budgeted.filter((c) => getSpent(c) > 0)
    : [...budgeted]
  ).sort((a, b) => {
    const pctA = a.budget > 0 ? getSpent(a) / a.budget : 0;
    const pctB = b.budget > 0 ? getSpent(b) / b.budget : 0;
    if (pctB !== pctA) return pctB - pctA;
    return getSpent(b) - getSpent(a);
  });

  const totSpent = list.reduce((acc, c) => acc + getSpent(c), 0);
  const totBudget = list.reduce((acc, c) => acc + (c.budget || 0), 0);
  const totPct = totBudget > 0 ? Math.round((totSpent / totBudget) * 100) : 0;
  if (subEl) {
    subEl.textContent = totBudget > 0
      ? `Gastado ${fmtCLP(totSpent)} / Meta ${fmtCLP(totBudget)} (${totPct}%) · ${isSingle ? "solo compras del mes sin cuotas anteriores" : "incluye cuotas anteriores"}`
      : "Configura topes mensuales en Categorías para seguir tus presupuestos";
  }

  if (!list || list.length === 0) {
    container.innerHTML = `<p class="card-sub">No hay categorías con presupuesto configurado para este filtro.</p>`;
    return;
  }

  const pacing = state.dash.data?.pacing || null;

  container.innerHTML = list
    .map((c) => {
      const usedSpent = getSpent(c);
      const usedCount = getCount(c);
      const pct = c.budget > 0 ? Math.round((usedSpent / c.budget) * 100) : 0;
      const barPct = Math.min(pct, 100);
      const pillClass = pct > 100 ? "pill-over" : pct >= 85 ? "pill-warn" : "pill-ok";
      const barColor = pct > 100 ? "#e11d48" : pct >= 85 ? "#f59e0b" : c.color;
      const catKey = c.category_id == null ? "none" : String(c.category_id);
      const isExpanded = state.dash.expandedCat === catKey;

      const pacingMarkerHtml = pacing && c.budget > 0
        ? `<div class="pacing-marker" style="left:${Math.min(pacing.elapsed_pct, 100)}%" title="Día ${pacing.day_of_month} de ${pacing.days_in_month} (${pacing.elapsed_pct}% del mes)"></div>`
        : "";
      const projEnd = isSingle ? c.projected_month_end_1c : c.projected_month_end;
      const pacingAlertHtml = pacing?.can_project && c.budget > 0 && projEnd && pct <= 100 && projEnd > c.budget * 1.15
        ? `<span style="font-size:11px;font-weight:600;color:#d97706;" title="Proyección de cierre al ritmo diario actual">Ritmo: ~${fmtCLP(projEnd)}</span>`
        : "";

      const extraNotes = [];
      if (isSingle && (c.spent_installments || 0) > 0) {
        extraNotes.push(`+${fmtCLP(c.spent_installments)} en cuotas anteriores`);
      }
      if (isSingle && (c.spent_fixed_excluded || 0) > 0) {
        extraNotes.push(`excl. ${fmtCLP(c.spent_fixed_excluded)} Psicólogo fijo`);
      }
      const extraNoteHtml = extraNotes.length > 0
        ? `<div style="font-size:11px;color:#64748b;margin-top:3px;">${extraNotes.join(" · ")}</div>`
        : "";
      const isapreHtml = (c.isapre_reimbursement || 0) > 0
        ? `<div style="font-size:11px;color:#059669;margin-top:3px;">Reembolso Isapre: −${fmtCLP(c.isapre_reimbursement)}</div>`
        : "";

      let subsHtml = "";
      if (isExpanded) {
        if (isSingle) {
          const inBudgetSubs = (c.subcategories || [])
            .map((s) => ({
              ...s,
              dispSpent: s.spent_budget ?? s.spent_1c ?? 0,
              dispCount: s.count_budget ?? s.count_1c ?? 0,
            }))
            .filter((s) => s.dispSpent !== 0 || s.dispCount > 0)
            .sort((a, b) => b.dispSpent - a.dispSpent);

          const excludedSubs = [];
          (c.subcategories || []).forEach((s) => {
            if ((s.spent_fixed_excluded || 0) > 0 || (s.count_fixed_excluded || 0) > 0) {
              excludedSubs.push({
                ...s,
                dispSpent: s.spent_fixed_excluded || 0,
                dispCount: s.count_fixed_excluded || 0,
                tagLabel: "Gasto fijo",
                tagClass: "tag-fixed",
              });
            }
            if ((s.spent_installments || 0) > 0 || (s.count_installments || 0) > 0) {
              excludedSubs.push({
                ...s,
                dispSpent: s.spent_installments || 0,
                dispCount: s.count_installments || 0,
                tagLabel: "Cuota",
                tagClass: "tag-cuota",
              });
            }
          });
          excludedSubs.sort((a, b) => b.dispSpent - a.dispSpent);

          const inLabelHtml = excludedSubs.length > 0 && inBudgetSubs.length > 0
            ? `<div class="subcat-group-label">En presupuesto</div>`
            : "";
          const inChipsHtml = inBudgetSubs.length > 0
            ? `${inLabelHtml}<div class="subcat-chips">${inBudgetSubs
                .map((s) => {
                  const subKey = s.subcategory_id == null ? "none" : String(s.subcategory_id);
                  const cntTxt = s.dispCount != null ? ` <span style="color:#64748b">(${s.dispCount})</span>` : "";
                  return `<button type="button" class="subcat-chip" data-cat-key="${catKey}" data-sub-key="${subKey}" data-budget-scope="in_budget" title="Ver movimientos de ${esc(s.name)} en presupuesto"><strong>${esc(s.name)}</strong>${cntTxt}: ${fmtCLP(s.dispSpent)} <span class="subcat-chip-arrow">→</span></button>`;
                })
                .join("")}</div>`
            : "";

          const exclChipsHtml = excludedSubs.length > 0
            ? `<div class="subcat-group-label">Fuera de presupuesto</div><div class="subcat-chips">${excludedSubs
                .map((s) => {
                  const subKey = s.subcategory_id == null ? "none" : String(s.subcategory_id);
                  const cntTxt = s.dispCount != null ? ` <span style="color:#94a3b8">(${s.dispCount})</span>` : "";
                  return `<button type="button" class="subcat-chip subcat-chip-excluded" data-cat-key="${catKey}" data-sub-key="${subKey}" data-budget-scope="out_budget" title="No suma al tope mensual (${esc(s.tagLabel)})"><strong>${esc(s.name)}</strong>${cntTxt}: ${fmtCLP(s.dispSpent)}<span class="subcat-chip-tag ${s.tagClass}">${esc(s.tagLabel)}</span> <span class="subcat-chip-arrow">→</span></button>`;
                })
                .join("")}</div>`
            : "";

          let actionHtml = `<p class="card-sub" style="margin:0;">Sin movimientos en este período.</p>`;
          if (c.count > 0) {
            if (usedCount > 0 && usedCount < c.count) {
              actionHtml = `<div class="budget-row-actions">
                <button type="button" class="btn btn-secondary btn-sm budget-drill-btn" data-cat-key="${catKey}" data-budget-scope="in_budget">Ver ${usedCount === 1 ? "el del presupuesto" : `los ${usedCount} del presupuesto`} →</button>
                <button type="button" class="btn btn-secondary btn-sm budget-drill-btn" data-cat-key="${catKey}" data-budget-scope="all" style="opacity:0.8;">Ver todos (${c.count})</button>
              </div>`;
            } else {
              const scope = usedCount > 0 ? "in_budget" : "all";
              actionHtml = `<div class="budget-row-actions"><button type="button" class="btn btn-secondary btn-sm budget-drill-btn" data-cat-key="${catKey}" data-budget-scope="${scope}">Ver ${c.count === 1 ? "el movimiento" : `los ${c.count} movimientos`} →</button></div>`;
            }
          }
          subsHtml = `<div class="subcat-breakdown">${inChipsHtml}${exclChipsHtml}${actionHtml}</div>`;
        } else {
          const subItems = (c.subcategories || [])
            .map((s) => ({
              ...s,
              dispSpent: s.spent,
              dispCount: s.count,
            }))
            .filter((s) => s.dispSpent !== 0 || s.dispCount > 0)
            .sort((a, b) => b.dispSpent - a.dispSpent);

          const chipsHtml = subItems.length > 0
            ? `<div class="subcat-chips">${subItems
                .map((s) => {
                  const subKey = s.subcategory_id == null ? "none" : String(s.subcategory_id);
                  const cntTxt = s.dispCount != null ? ` <span style="color:#64748b">(${s.dispCount})</span>` : "";
                  return `<button type="button" class="subcat-chip" data-cat-key="${catKey}" data-sub-key="${subKey}" data-budget-scope="all" title="Ver movimientos de ${esc(s.name)}"><strong>${esc(s.name)}</strong>${cntTxt}: ${fmtCLP(s.dispSpent)} <span class="subcat-chip-arrow">→</span></button>`;
                })
                .join("")}</div>`
            : "";
          const actionHtml = c.count > 0
            ? `<div class="budget-row-actions"><button type="button" class="btn btn-secondary btn-sm budget-drill-btn" data-cat-key="${catKey}" data-budget-scope="all">Ver ${c.count === 1 ? "el movimiento" : `los ${c.count} movimientos`} →</button></div>`
            : `<p class="card-sub" style="margin:0;">Sin movimientos en este período.</p>`;
          subsHtml = `<div class="subcat-breakdown">${chipsHtml}${actionHtml}</div>`;
        }
      }

      const selectedMonth = state.dash.data?.selected_month || "";
      const overrideBadgeHtml = c.has_monthly_override
        ? `<span class="pill" style="font-size:10px;padding:1px 6px;background:#eef2ff;color:#4338ca;border:1px solid #c7d2fe;" title="Tope ajustado solo para ${fmtMonth(selectedMonth)} (base: ${fmtCLP(c.base_budget)})">Solo ${esc(fmtMonth(selectedMonth).slice(0, 3))}</span>`
        : "";
      const editMonthBtnHtml = selectedMonth && c.category_id != null
        ? `<button type="button" class="btn-icon btn-icon-inline budget-edit-month-btn" data-cat-id="${c.category_id}" data-cat-name="${esc(c.name)}" data-cur-budget="${c.budget}" data-base-budget="${c.base_budget ?? c.budget}" title="Ajustar tope solo para ${fmtMonth(selectedMonth)} (base: ${fmtCLP(c.base_budget ?? c.budget)})">✎</button>`
        : "";

      return `
        <div class="budget-row" data-cat-key="${catKey}">
          <div class="budget-row-top">
            <div class="cat-name-wrap">
              <span class="dot" style="background:${c.color}"></span>
              <span>${esc(c.name)}</span>
              <span style="color:#94a3b8;font-weight:500;font-size:12px">(${usedCount})</span>
              ${overrideBadgeHtml}
              ${pacingAlertHtml}
            </div>
            <div class="budget-numbers">
              <strong>${fmtCLP(usedSpent)}</strong>
              <span style="color:#64748b">/ ${fmtCLP(c.budget)}</span>
              <span class="pill ${pillClass}">${pct}%</span>
              ${editMonthBtnHtml}
            </div>
          </div>
          <div class="progress-track">
            <div class="progress-fill" style="width:${barPct}%; background:${barColor}"></div>
            ${pacingMarkerHtml}
          </div>
          ${extraNoteHtml}
          ${isapreHtml}
          ${subsHtml}
        </div>
      `;
    })
    .join("");

  container.querySelectorAll(".budget-edit-month-btn").forEach((btn) => {
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      const selectedMonth = state.dash.data?.selected_month;
      if (!selectedMonth) return;
      const cid = Number(btn.dataset.catId);
      const name = btn.dataset.catName;
      const curBud = Number(btn.dataset.curBudget || 0);
      const baseBud = Number(btn.dataset.baseBudget || curBud);
      const valStr = prompt(
        `Tope de "${name}" solo para ${fmtMonth(selectedMonth)} (base: ${fmtCLP(baseBud)}).\nDeja vacío para volver al tope base:`,
        String(curBud)
      );
      if (valStr === null) return;
      if (valStr.trim() === "") {
        await api(`/api/budgets/${encodeURIComponent(selectedMonth)}/${cid}`, { method: "DELETE" });
        toast(`Tope de ${name} restaurado a base (${fmtCLP(baseBud)})`);
        loadDashboard();
        return;
      }
      const cleaned = Number(valStr.replace(/[^\d]/g, ""));
      if (!Number.isFinite(cleaned) || cleaned < 0) {
        toast("Monto inválido", true);
        return;
      }
      await api(`/api/budgets/${encodeURIComponent(selectedMonth)}/${cid}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ budget: cleaned }),
      });
      toast(`Tope de ${name} para ${fmtMonth(selectedMonth)}: ${fmtCLP(cleaned)}`);
      loadDashboard();
    });
  });

  container.querySelectorAll(".budget-row").forEach((el) => {
    el.addEventListener("click", () => {
      const key = el.dataset.catKey;
      state.dash.expandedCat = state.dash.expandedCat === key ? null : key;
      renderBudgetBars(byCat);
    });
  });

  container.querySelectorAll(".subcat-chip").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const catKey = btn.dataset.catKey;
      const subKey = btn.dataset.subKey;
      const budgetScope = btn.dataset.budgetScope || "all";
      drillDownToTransactions({
        txType: "gasto",
        categoryId: catKey,
        subcategoryId: catKey === "none" ? "" : subKey,
        budgetScope,
        onlyUncat: catKey === "none",
      });
    });
  });

  container.querySelectorAll(".budget-drill-btn").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const catKey = btn.dataset.catKey;
      const budgetScope = btn.dataset.budgetScope || "all";
      drillDownToTransactions({
        txType: "gasto",
        categoryId: catKey,
        subcategoryId: "",
        budgetScope,
        onlyUncat: catKey === "none",
      });
    });
  });
}

function renderTotalSpentByCategory(byCat, totalOwnSpent = 0) {
  const container = document.getElementById("totalSpentByCategoryContainer");
  const subEl = document.getElementById("totalSpentCardSub");
  if (!container) return;

  const list = (byCat || [])
    .filter((c) => (c.spent || 0) > 0)
    .sort((a, b) => b.spent - a.spent);

  const sumAll = list.reduce((acc, c) => acc + (c.spent || 0), 0);
  const denom = sumAll > 0 ? sumAll : (totalOwnSpent || 1);
  if (subEl) {
    subEl.textContent = `Total real: ${fmtCLP(sumAll)} en ${list.length} categoría${list.length === 1 ? "" : "s"} (incluye fijos, cuotas, viajes y sin categorizar)`;
  }

  if (list.length === 0) {
    container.innerHTML = `<p class="card-sub">No hay gastos propios registrados en este período.</p>`;
    return;
  }

  const maxSpent = Math.max(...list.map((c) => c.spent), 1);

  container.innerHTML = list
    .map((c) => {
      const sharePct = Math.round((c.spent / denom) * 100);
      const barPct = Math.max(3, Math.round((c.spent / maxSpent) * 100));
      const catKey = c.category_id == null ? "none" : String(c.category_id);
      const isExpanded = state.dash.expandedTotalCat === catKey;

      const splitNote = (c.spent_installments || 0) > 0 && (c.spent_1c || 0) > 0
        ? `<div style="font-size:11px;color:#64748b;margin-top:2px;">Mes: ${fmtCLP(c.spent_1c)} · Cuotas: ${fmtCLP(c.spent_installments)}</div>`
        : (c.spent_installments || 0) > 0
          ? `<div style="font-size:11px;color:#64748b;margin-top:2px;">100% cuotas anteriores</div>`
          : "";

      let subsHtml = "";
      if (isExpanded) {
        const chipsHtml = (c.subcategories || []).length > 0
          ? `<div class="subcat-chips">${c.subcategories
              .map((s) => {
                const subKey = s.subcategory_id == null ? "none" : String(s.subcategory_id);
                const cntTxt = s.count != null ? ` <span style="color:#64748b">(${s.count})</span>` : "";
                return `<button type="button" class="subcat-chip" data-cat-key="${catKey}" data-sub-key="${subKey}" title="Ver movimientos de ${esc(s.name)}"><strong>${esc(s.name)}</strong>${cntTxt}: ${fmtCLP(s.spent)} <span class="subcat-chip-arrow">→</span></button>`;
              })
              .join("")}</div>`
          : "";
        const actionHtml = `<div class="budget-row-actions"><button type="button" class="btn btn-secondary btn-sm total-drill-btn" data-cat-key="${catKey}">Ver ${c.count === 1 ? "el movimiento" : `los ${c.count} movimientos`} →</button></div>`;
        subsHtml = `<div class="subcat-breakdown">${chipsHtml}${actionHtml}</div>`;
      }

      return `
        <div class="budget-row total-cat-row" data-cat-key="${catKey}">
          <div class="budget-row-top">
            <div class="cat-name-wrap">
              <span class="dot" style="background:${c.color}"></span>
              <span>${esc(c.name)}</span>
              <span style="color:#94a3b8;font-weight:500;font-size:12px">(${c.count})</span>
            </div>
            <div class="budget-numbers">
              <strong>${fmtCLP(c.spent)}</strong>
              <span class="pill pill-info">${sharePct}%</span>
            </div>
          </div>
          <div class="progress-track">
            <div class="progress-fill" style="width:${barPct}%; background:${c.color}"></div>
          </div>
          ${splitNote}
          ${subsHtml}
        </div>
      `;
    })
    .join("");

  container.querySelectorAll(".total-cat-row").forEach((el) => {
    el.addEventListener("click", () => {
      const key = el.dataset.catKey;
      state.dash.expandedTotalCat = state.dash.expandedTotalCat === key ? null : key;
      renderTotalSpentByCategory(byCat, totalOwnSpent);
    });
  });

  container.querySelectorAll(".subcat-chip").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const catKey = btn.dataset.catKey;
      const subKey = btn.dataset.subKey;
      drillDownToTransactions({
        txType: "gasto",
        categoryId: catKey,
        subcategoryId: catKey === "none" ? "" : subKey,
        onlyUncat: catKey === "none",
      });
    });
  });

  container.querySelectorAll(".total-drill-btn").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const catKey = btn.dataset.catKey;
      drillDownToTransactions({
        txType: "gasto",
        categoryId: catKey,
        subcategoryId: "",
        onlyUncat: catKey === "none",
      });
    });
  });
}

function populateHistoryCategorySelect(matrix) {
  const sel = document.getElementById("historyCategorySelect");
  if (!sel) return;
  const rows = matrix?.rows || [];
  const prev = state.dash.historyCategory || "all";
  sel.innerHTML = `<option value="all">Todas las categorías</option>` +
    rows
      .map((r) => {
        const key = r.category_id == null ? "none" : String(r.category_id);
        return `<option value="${key}">${esc(r.name)}</option>`;
      })
      .join("");
  if ([...sel.options].some((o) => o.value === prev)) {
    sel.value = prev;
  } else {
    sel.value = "all";
    state.dash.historyCategory = "all";
  }
}

function populateHistorySubcategorySelect(matrix) {
  const sel = document.getElementById("historySubcategorySelect");
  if (!sel) return;
  const catKey = state.dash.historyCategory || "all";
  if (catKey === "all" || catKey === "none" || !matrix) {
    sel.classList.add("hidden");
    sel.innerHTML = `<option value="all">Todas las subcategorías</option>`;
    state.dash.historySubcategory = "all";
    return;
  }
  const row = (matrix.rows || []).find(
    (r) => (r.category_id == null ? "none" : String(r.category_id)) === catKey
  );
  const subs = row?.subcategories || [];
  if (subs.length === 0) {
    sel.classList.add("hidden");
    sel.innerHTML = `<option value="all">Todas las subcategorías</option>`;
    state.dash.historySubcategory = "all";
    return;
  }
  const prev = state.dash.historySubcategory || "all";
  sel.innerHTML = `<option value="all">Todas las subcategorías</option>` +
    subs
      .map((s) => {
        const sk = s.subcategory_id == null ? "none" : String(s.subcategory_id);
        return `<option value="${sk}">${esc(s.name)}</option>`;
      })
      .join("");
  if ([...sel.options].some((o) => o.value === prev)) {
    sel.value = prev;
  } else {
    sel.value = "all";
    state.dash.historySubcategory = "all";
  }
  sel.classList.remove("hidden");
}

function populateMatrixSubcatSelect(matrix) {
  const sel = document.getElementById("matrixSubcatCategory");
  if (!sel) return;
  const rows = (matrix?.rows || []).filter((r) => r.category_id != null && (r.subcategories || []).length > 0);
  const prev = state.dash.matrixSubcatCategory || "all";
  sel.innerHTML = `<option value="all">Ver: Categorías</option>` +
    rows
      .map((r) => `<option value="${String(r.category_id)}">Subcat.: ${esc(r.name)}</option>`)
      .join("");
  if ([...sel.options].some((o) => o.value === prev)) {
    sel.value = prev;
  } else {
    sel.value = "all";
    state.dash.matrixSubcatCategory = "all";
    state.dash.activeMatrixSubs = null;
  }
}

function renderHistoryChartFiltered() {
  const data = state.dash.data;
  const matrix = state.dash.matrix;
  if (!data) return;
  const selKey = state.dash.historyCategory || "all";
  const subEl = document.getElementById("categoryMatrixSub");
  populateHistorySubcategorySelect(matrix);
  const selSubKey = state.dash.historySubcategory || "all";

  const partialMonths = new Set(matrix?.partial_months || []);
  const closedMonths = matrix?.closed_months || [];
  const closedCount = closedMonths.length;
  const partialNote = partialMonths.size > 0
    ? ` · excluye ${Array.from(partialMonths).map(fmtMonth).join(", ")} en curso`
    : "";

  if (selKey === "all" || !matrix) {
    const validHist = (data.monthly_history || []).filter((d) => d.own_spent > 0);
    const closedHist = validHist.filter((d) => !partialMonths.has(d.month));
    const avgBase = closedHist.length > 0 ? closedHist : validHist;
    const avgRef = matrix?.avg_total || (avgBase.length ? Math.round(avgBase.reduce((s, d) => s + d.own_spent, 0) / avgBase.length) : 0);
    if (subEl) {
      subEl.textContent = avgRef > 0
        ? `Gasto propio mensual · Promedio ${fmtCLP(avgRef)} / mes (${closedCount || avgBase.length} meses cerrados${partialNote})`
        : "Gasto propio mensual";
    }
    renderHistoryChart(validHist, avgRef, {
      categoryKey: "all",
      refLabel: "Prom.",
      partialMonths,
    });
    return;
  }

  const row = (matrix.rows || []).find(
    (r) => (r.category_id == null ? "none" : String(r.category_id)) === selKey
  );
  if (!row) {
    renderHistoryChart(data.monthly_history, matrix?.avg_total || 0, {
      categoryKey: "all",
      refLabel: "Prom.",
      partialMonths,
    });
    return;
  }

  if (selSubKey !== "all") {
    const subRow = (row.subcategories || []).find(
      (s) => (s.subcategory_id == null ? "none" : String(s.subcategory_id)) === selSubKey
    );
    if (subRow) {
      if (subEl) {
        subEl.textContent = `${row.name} › ${subRow.name} · Promedio ${fmtCLP(subRow.avg)} / mes (${closedCount} meses cerrados${partialNote}) · Mín ${fmtCLP(subRow.min_month ?? 0)} · Máx ${fmtCLP(subRow.max_month ?? 0)}`;
      }
      const subHist = (matrix.months || []).map((m) => ({
        month: m,
        own_spent: subRow.by_month[m] || 0,
        credit_spent: subRow.by_month_credit?.[m] ?? subRow.by_month[m] ?? 0,
        debit_spent: subRow.by_month_debit?.[m] || 0,
        income_total: 0,
        third_party_total: 0,
      }));
      renderHistoryChart(subHist, subRow.avg, {
        categoryKey: selKey,
        subcategoryKey: selSubKey,
        categoryName: `${row.name} › ${subRow.name}`,
        barBaseColor: row.color,
        refLabel: "Prom.",
        partialMonths,
      });
      return;
    }
  }

  if (subEl) {
    subEl.textContent = `${row.name} · Promedio ${fmtCLP(row.avg)} / mes (${closedCount} meses cerrados${partialNote}) · Mín ${fmtCLP(row.min_month)} · Máx ${fmtCLP(row.max_month)}`;
  }
  const catHist = (matrix.months || []).map((m) => ({
    month: m,
    own_spent: row.by_month[m] || 0,
    credit_spent: row.by_month_credit?.[m] || 0,
    debit_spent: row.by_month_debit?.[m] || 0,
    income_total: 0,
    third_party_total: 0,
  }));
  renderHistoryChart(catHist, row.avg, {
    categoryKey: selKey,
    subcategoryKey: "all",
    categoryName: row.name,
    barBaseColor: row.color,
    refLabel: "Prom.",
    partialMonths,
  });
}

function renderHistoryChart(history, refVal, opts = {}) {
  const container = document.getElementById("categoryMatrixContainer");
  if (!container) return;
  container.className = "chart-wrap";
  if (!history || history.length === 0) {
    container.innerHTML = `<p class="card-sub">Sube PDFs de distintos meses para ver el histórico.</p>`;
    return;
  }

  const partialMonths = opts.partialMonths instanceof Set ? opts.partialMonths : new Set();
  const hasPartial = history.some((d) => partialMonths.has(d.month));
  const hasDebit = history.some((d) => Number(d.debit_spent || 0) > 0);
  const hasCredit = history.some((d) => Number(d.credit_spent ?? d.own_spent ?? 0) > 0);

  const w = 760;
  const h = 260;
  const padL = 62;
  const padR = 20;
  const padT = 26;
  const padB = 34;
  const chartW = w - padL - padR;
  const chartH = h - padT - padB;

  const maxVal = Math.max(
    refVal || 0,
    ...history.map((d) => Math.max(Number(d.own_spent || 0), 0)),
    1
  ) * 1.18;

  const step = chartW / history.length;
  const barW = Math.min(44, Math.max(16, step * 0.54));
  const showBarVals = history.length <= 14;
  const fmtShortM = (ym) => {
    if (!ym || !ym.includes("-")) return ym || "";
    const [y, m] = ym.split("-");
    return `${MONTH_SHORT[Number(m)] || m} ${y.slice(2)}`;
  };

  const gridLines = [0, 0.25, 0.5, 0.75, 1].map((t) => {
    const y = padT + chartH * (1 - t);
    const val = Math.round(maxVal * t);
    return `
      <line x1="${padL}" y1="${y}" x2="${w - padR}" y2="${y}" stroke="#eef2f7" stroke-width="1" />
      <text x="${padL - 8}" y="${y + 4}" text-anchor="end" font-size="10.5" fill="#64748b">${val >= 1000000 ? (val / 1000000).toFixed(1) + "M" : Math.round(val / 1000) + "k"}</text>
    `;
  }).join("");

  let refLine = "";
  if (refVal > 0) {
    const ry = padT + chartH * (1 - refVal / maxVal);
    const label = opts.refLabel || "Prom.";
    refLine = `
      <line x1="${padL}" y1="${ry}" x2="${w - padR}" y2="${ry}" stroke="#64748b" stroke-dasharray="5 4" stroke-width="1.5" />
      <rect x="${w - padR - 118}" y="${ry - 18}" width="118" height="16" rx="4" fill="#ffffff" fill-opacity="0.88" />
      <text x="${w - padR - 3}" y="${ry - 6}" text-anchor="end" font-size="10" fill="#475569" font-weight="700">${label} ${fmtCLP(refVal)}</text>
    `;
  }

  const baseColor = opts.barBaseColor || "#4f46e5";
  const isSingleCat = opts.categoryKey && opts.categoryKey !== "all";

  const bars = history.map((d, i) => {
    const x = padL + i * step + (step - barW) / 2;
    const isPartial = partialMonths.has(d.month);
    const own = Math.max(Number(d.own_spent || 0), 0);
    const credRaw = Number(d.credit_spent ?? d.own_spent ?? 0);
    const debRaw = Number(d.debit_spent ?? 0);

    let credDraw = 0;
    let debDraw = 0;
    if (credRaw > 0 && debRaw > 0) {
      credDraw = credRaw;
      debDraw = debRaw;
    } else if (debRaw > 0) {
      debDraw = own;
    } else if (credRaw > 0) {
      credDraw = own;
    }

    const credH = (credDraw / maxVal) * chartH;
    const debH = (debDraw / maxVal) * chartH;
    const yCred = padT + chartH - credH;
    const yDeb = yCred - debH;
    const yTop = debDraw > 0 ? yDeb : yCred;
    const totalBarH = credH + debH;
    const barOpacity = isPartial ? ' fill-opacity="0.45"' : "";
    const partialStroke = isPartial ? ' stroke="#64748b" stroke-width="1.2" stroke-dasharray="3 2"' : "";
    const monthLbl = `${fmtShortM(d.month)}${isPartial ? "*" : ""}`;

    return `
      <g class="hist-bar" data-ym="${d.month}" data-month="${fmtMonth(d.month)}" data-partial="${isPartial ? "1" : "0"}" data-own="${d.own_spent}" data-cred="${credRaw}" data-deb="${debRaw}" data-inc="${d.income_total || 0}" data-third="${d.third_party_total}" style="cursor:pointer">
        ${credDraw > 0 ? `<rect x="${x}" y="${yCred}" width="${barW}" height="${Math.max(credH, 2)}" rx="4" fill="${baseColor}"${barOpacity}${debDraw <= 0 ? partialStroke : ""} />` : ""}
        ${debDraw > 0 ? `<rect x="${x}" y="${yDeb}" width="${barW}" height="${Math.max(debH, 2)}" rx="4" fill="#10b981"${barOpacity}${credDraw <= 0 ? partialStroke : ""} />` : ""}
        ${isPartial && credDraw > 0 && debDraw > 0 ? `<rect x="${x}" y="${yTop}" width="${barW}" height="${Math.max(totalBarH, 2)}" rx="4" fill="none" stroke="#64748b" stroke-width="1.2" stroke-dasharray="3 2" />` : ""}
        ${showBarVals && own > 0 ? `<text x="${x + barW / 2}" y="${Math.max(padT - 4, yTop - 5)}" text-anchor="middle" font-size="9.5" font-weight="600" fill="${isPartial ? "#64748b" : "#334155"}">${fmtShortCLP(own)}</text>` : ""}
        <text x="${x + barW / 2}" y="${h - 12}" text-anchor="middle" font-size="10.5" fill="${isPartial ? "#64748b" : "#475569"}" font-style="${isPartial ? "italic" : "normal"}">${monthLbl}</text>
      </g>
    `;
  }).join("");

  const legendItems = [];
  if (hasCredit) {
    legendItems.push(`<span class="legend-item"><i class="dot" style="background:${baseColor}"></i>CMR Crédito</span>`);
  }
  if (hasDebit) {
    legendItems.push(`<span class="legend-item"><i class="dot" style="background:#10b981"></i>Débito / Otros</span>`);
  }
  if (refVal > 0) {
    legendItems.push(`<span class="legend-item"><span style="display:inline-block;width:14px;border-top:2px dashed #64748b;vertical-align:middle;margin-right:4px;"></span>Promedio cerrados</span>`);
  }
  if (hasPartial) {
    legendItems.push(`<span class="legend-item" style="color:#64748b;">* Mes en curso (fuera del promedio)</span>`);
  }

  container.innerHTML = `
    <div style="width:100%;">
      <div class="proj-legend" style="margin-bottom:8px;justify-content:flex-start;font-size:12px;">
        ${legendItems.join("")}
      </div>
      <svg class="chart-svg chart-svg-wide" viewBox="0 0 ${w} ${h}" style="width:100%; height:auto; max-height:300px; display:block;">
        ${gridLines}
        ${bars}
        ${refLine}
      </svg>
    </div>
  `;

  container.querySelectorAll(".hist-bar").forEach((b) => {
    b.addEventListener("mousemove", (e) => {
      const partialTag = b.dataset.partial === "1"
        ? `<br><span style="color:#fbbf24">Mes en curso (excluido del promedio)</span>`
        : "";
      const extra = isSingleCat
        ? `<br>CMR Crédito: ${fmtCLP(b.dataset.cred)} · Débito: ${fmtCLP(b.dataset.deb)}${partialTag}<br><span style="color:#94a3b8">Clic para ver movimientos</span>`
        : `<br>CMR Crédito: ${fmtCLP(b.dataset.cred)} · Débito: ${fmtCLP(b.dataset.deb)}<br>Ingresos Débito: ${fmtCLP(b.dataset.inc)}<br>Terceros: ${fmtCLP(b.dataset.third)}${partialTag}`;
      showTooltip(
        e,
        `<strong>${b.dataset.month}${opts.categoryName ? ` · ${esc(opts.categoryName)}` : ""}</strong><br>Total Gasto: ${fmtCLP(b.dataset.own)}${extra}`
      );
    });
    b.addEventListener("mouseleave", hideTooltip);
    b.addEventListener("click", () => {
      hideTooltip();
      if (isSingleCat) {
        const subIdParam =
          opts.subcategoryKey && opts.subcategoryKey !== "all" && opts.subcategoryKey !== "none"
            ? opts.subcategoryKey
            : "";
        drillDownToTransactions({
          month: b.dataset.ym,
          txType: "gasto",
          categoryId: opts.categoryKey,
          subcategoryId: subIdParam,
          onlyUncat: opts.categoryKey === "none",
        });
      } else if (b.dataset.ym) {
        state.dash.month = b.dataset.ym;
        switchTab("dashboard");
      }
    });
  });
}

function fmtShortCLP(val) {
  const n = Math.round(Number(val) || 0);
  const abs = Math.abs(n);
  const sign = n < 0 ? "-" : "";
  if (abs >= 1000000) return `${sign}$${(abs / 1000000).toFixed(1)}M`;
  if (abs >= 1000) return `${sign}$${Math.round(abs / 1000)}k`;
  return `${sign}$${abs}`;
}

const SUBCAT_CHART_PALETTE = [
  "#4f46e5", "#059669", "#e11d48", "#d97706", "#0284c7",
  "#7c3aed", "#0d9488", "#ea580c", "#db2777", "#65a30d",
  "#6366f1", "#64748b",
];

function getMatrixSeriesContext(matrix) {
  const rows = matrix?.rows || [];
  const subCatKey = state.dash.matrixSubcatCategory || "all";
  if (subCatKey !== "all") {
    const parentRow = rows.find((r) => r.category_id != null && String(r.category_id) === subCatKey);
    const subs = parentRow?.subcategories || [];
    if (parentRow && subs.length > 0) {
      const items = subs.map((s, idx) => ({
        key: s.subcategory_id == null ? "sub:none" : `sub:${s.subcategory_id}`,
        catKey: String(parentRow.category_id),
        subId: s.subcategory_id == null ? "" : String(s.subcategory_id),
        name: s.name,
        fullName: `${parentRow.name} › ${s.name}`,
        color: SUBCAT_CHART_PALETTE[idx % SUBCAT_CHART_PALETTE.length],
        by_month: s.by_month || {},
        avg: s.avg || 0,
        total: s.total || 0,
        isUncat: false,
      }));
      return { isSubMode: true, parentRow, items };
    }
  }
  const items = rows.map((r) => ({
    key: r.category_id == null ? "none" : String(r.category_id),
    catKey: r.category_id == null ? "none" : String(r.category_id),
    subId: "",
    name: r.name,
    fullName: r.name,
    color: r.color,
    by_month: r.by_month || {},
    avg: r.avg || 0,
    total: r.total || 0,
    isUncat: r.category_id == null,
  }));
  return { isSubMode: false, parentRow: null, items };
}

function getDefaultActiveMatrixKeys(items) {
  const real = items.filter((it) => !it.isUncat && it.total > 0);
  const pick = (real.length > 0 ? real : items).slice(0, 5);
  return new Set(pick.map((it) => it.key));
}

function ensureActiveMatrixSeries(ctx) {
  const prop = ctx.isSubMode ? "activeMatrixSubs" : "activeMatrixCats";
  const validKeys = new Set(ctx.items.map((it) => it.key));
  if (!state.dash[prop]) {
    state.dash[prop] = getDefaultActiveMatrixKeys(ctx.items);
    return state.dash[prop];
  }
  for (const k of [...state.dash[prop]]) {
    if (!validKeys.has(k)) state.dash[prop].delete(k);
  }
  if (state.dash[prop].size === 0 && ctx.items.length > 0) {
    state.dash[prop] = getDefaultActiveMatrixKeys(ctx.items);
  }
  return state.dash[prop];
}

function renderMatrixLegendChips(matrix, selectedMonth) {
  const chipsEl = document.getElementById("matrixLegendChips");
  if (!chipsEl) return;
  const ctx = getMatrixSeriesContext(matrix);
  if (state.dash.matrixView === "table" || ctx.items.length === 0) {
    chipsEl.classList.add("hidden");
    chipsEl.innerHTML = "";
    return;
  }
  chipsEl.classList.remove("hidden");
  const activeSet = ensureActiveMatrixSeries(ctx);

  const chipsHtml = ctx.items
    .map((it) => {
      const isOn = activeSet.has(it.key);
      return `
        <button type="button" class="cat-chip-toggle ${isOn ? "active" : "inactive"}" data-series-key="${esc(it.key)}" style="--chip-color:${it.color}" title="Clic para mostrar/ocultar ${esc(it.name)}">
          <span class="dot" style="background:${it.color}"></span>
          <span>${esc(it.name)}</span>
          <span class="cat-chip-avg">${fmtShortCLP(it.avg)}</span>
        </button>
      `;
    })
    .join("");

  chipsEl.innerHTML = `${chipsHtml}
    <button type="button" class="chip-quick-btn" id="matrixTop5Btn">Top 5</button>
    <button type="button" class="chip-quick-btn" id="matrixAllBtn">Todas</button>
  `;

  const prop = ctx.isSubMode ? "activeMatrixSubs" : "activeMatrixCats";
  chipsEl.querySelectorAll(".cat-chip-toggle").forEach((btn) => {
    btn.addEventListener("click", () => {
      const key = btn.dataset.seriesKey;
      const set = state.dash[prop];
      if (set.has(key)) {
        if (set.size > 1) set.delete(key);
      } else {
        set.add(key);
      }
      renderCategoryMatrix(matrix, selectedMonth);
    });
  });

  document.getElementById("matrixTop5Btn")?.addEventListener("click", () => {
    state.dash[prop] = getDefaultActiveMatrixKeys(ctx.items);
    renderCategoryMatrix(matrix, selectedMonth);
  });
  document.getElementById("matrixAllBtn")?.addEventListener("click", () => {
    const nonUncat = ctx.items.filter((it) => !it.isUncat);
    state.dash[prop] = new Set((nonUncat.length > 0 ? nonUncat : ctx.items).map((it) => it.key));
    renderCategoryMatrix(matrix, selectedMonth);
  });
}

function renderMatrixLineChart(matrix, selectedMonth) {
  const wrap = document.getElementById("categoryMatrixContainer");
  const subEl = document.getElementById("categoryMatrixSub");
  const months = matrix?.months || [];
  const ctx = getMatrixSeriesContext(matrix);
  const activeSet = ensureActiveMatrixSeries(ctx);
  const activeRows = ctx.items.filter((it) => activeSet.has(it.key));

  if (subEl) {
    if (ctx.isSubMode) {
      subEl.textContent = activeRows.length === 1
        ? `${activeRows[0].fullName} · Promedio ${fmtCLP(activeRows[0].avg)} / mes · Toca un punto para ver movimientos`
        : `Subcategorías de ${ctx.parentRow.name} (${activeRows.length} activas) · Activa/desactiva chips o toca un punto para ver movimientos`;
    } else {
      subEl.textContent = activeRows.length === 1
        ? `${activeRows[0].name} · Promedio ${fmtCLP(activeRows[0].avg)} / mes · Toca un punto para ver movimientos`
        : `Tendencia mensual (${activeRows.length} categorías activas) · Activa/desactiva chips o toca un punto para ver movimientos`;
    }
  }

  const w = 760;
  const h = 275;
  const padL = 62;
  const padR = 26;
  const padT = 22;
  const padB = 34;
  const chartW = w - padL - padR;
  const chartH = h - padT - padB;

  const singleAvg = activeRows.length === 1 && activeRows[0].avg > 0 ? activeRows[0].avg : 0;
  const allVals = activeRows.flatMap((r) => months.map((m) => r.by_month[m] || 0));
  const maxVal = Math.max(singleAvg, ...allVals, 1) * 1.14;

  const xFor = (i) => (months.length === 1 ? padL + chartW / 2 : padL + (i / (months.length - 1)) * chartW);
  const yFor = (val) => padT + chartH * (1 - Math.max(val, 0) / maxVal);
  const fmtShortM = (ym) => {
    const [y, m] = ym.split("-");
    return `${MONTH_SHORT[Number(m)] || m} ${y.slice(2)}`;
  };

  const gridLines = [0, 0.25, 0.5, 0.75, 1].map((t) => {
    const y = padT + chartH * (1 - t);
    const val = Math.round(maxVal * t);
    return `
      <line x1="${padL}" y1="${y}" x2="${w - padR}" y2="${y}" stroke="#eef2f7" stroke-width="1" />
      <text x="${padL - 8}" y="${y + 4}" text-anchor="end" font-size="10.5" fill="#64748b">${val >= 1000000 ? (val / 1000000).toFixed(1) + "M" : Math.round(val / 1000) + "k"}</text>
    `;
  }).join("");

  const xLabels = months.map((m, i) => {
    const x = xFor(i);
    const isSel = m === selectedMonth;
    const band = isSel
      ? `<rect x="${x - 24}" y="${padT}" width="48" height="${chartH}" rx="6" fill="#f0fdfa" />`
      : "";
    return `${band}<text x="${x}" y="${h - 10}" text-anchor="middle" font-size="10.5" font-weight="${isSel ? "700" : "500"}" fill="${isSel ? "#0f766e" : "#475569"}">${fmtShortM(m)}</text>`;
  }).join("");

  let avgLine = "";
  if (singleAvg > 0) {
    const ay = yFor(singleAvg);
    avgLine = `
      <line x1="${padL}" y1="${ay}" x2="${w - padR}" y2="${ay}" stroke="#64748b" stroke-dasharray="5 4" stroke-width="1.5" />
      <text x="${w - padR}" y="${ay - 5}" text-anchor="end" font-size="10" fill="#475569" font-weight="700">Prom. ${fmtCLP(singleAvg)}</text>
    `;
  }

  const seriesSvg = activeRows.map((r) => {
    const pts = months.map((m, i) => `${xFor(i).toFixed(1)},${yFor(r.by_month[m] || 0).toFixed(1)}`).join(" ");
    const line = months.length > 1
      ? `<polyline fill="none" stroke="${r.color}" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round" points="${pts}" />`
      : "";
    const dots = months.map((m, i) => {
      const val = r.by_month[m] || 0;
      const cx = xFor(i).toFixed(1);
      const cy = yFor(val).toFixed(1);
      return `
        <g class="matrix-pt" data-ym="${m}" data-month="${fmtMonth(m)}" data-cat-key="${esc(r.catKey)}" data-sub-id="${esc(r.subId)}" data-cat-name="${esc(r.fullName)}" data-val="${val}" data-avg="${r.avg}" style="cursor:pointer">
          <circle cx="${cx}" cy="${cy}" r="10" fill="transparent" />
          <circle cx="${cx}" cy="${cy}" r="${val > 0 ? 4.8 : 3.2}" fill="${r.color}" stroke="#ffffff" stroke-width="2" />
        </g>
      `;
    }).join("");
    return `${line}${dots}`;
  }).join("");

  wrap.className = "chart-wrap";
  wrap.innerHTML = `
    <svg class="chart-svg chart-svg-wide" viewBox="0 0 ${w} ${h}" style="width:100%;height:auto;max-height:310px;">
      ${xLabels}
      ${gridLines}
      ${avgLine}
      ${seriesSvg}
    </svg>
  `;

  wrap.querySelectorAll(".matrix-pt").forEach((pt) => {
    pt.addEventListener("mousemove", (e) => {
      showTooltip(
        e,
        `<strong>${pt.dataset.catName} · ${pt.dataset.month}</strong><br>Gasto: <strong>${fmtCLP(pt.dataset.val)}</strong><br>Prom. histórico: ${fmtCLP(pt.dataset.avg)}<br><span style="color:#94a3b8">Clic para ver movimientos</span>`
      );
    });
    pt.addEventListener("mouseleave", hideTooltip);
    pt.addEventListener("click", () => {
      hideTooltip();
      const catKey = pt.dataset.catKey;
      drillDownToTransactions({
        month: pt.dataset.ym,
        txType: "gasto",
        categoryId: catKey,
        subcategoryId: pt.dataset.subId || "",
        onlyUncat: catKey === "none",
      });
    });
  });
}

function renderMatrixStackedChart(matrix, selectedMonth) {
  const wrap = document.getElementById("categoryMatrixContainer");
  const subEl = document.getElementById("categoryMatrixSub");
  const months = matrix?.months || [];
  const ctx = getMatrixSeriesContext(matrix);
  const activeSet = ensureActiveMatrixSeries(ctx);
  const activeRows = ctx.items.filter((it) => activeSet.has(it.key));

  if (subEl) {
    subEl.textContent = ctx.isSubMode
      ? `Composición apilada de ${ctx.parentRow.name} (${activeRows.length} subcategorías activas) · Toca cualquier bloque para ver sus movimientos`
      : `Composición mensual apilada (${activeRows.length} categorías activas) · Toca cualquier bloque para ver sus movimientos`;
  }

  const w = 760;
  const h = 280;
  const padL = 62;
  const padR = 20;
  const padT = 26;
  const padB = 34;
  const chartW = w - padL - padR;
  const chartH = h - padT - padB;

  const stackTotals = months.map((m) =>
    activeRows.reduce((acc, r) => acc + Math.max(r.by_month[m] || 0, 0), 0)
  );
  const maxVal = Math.max(...stackTotals, 1) * 1.15;
  const step = chartW / months.length;
  const barW = Math.min(54, step * 0.56);
  const fmtShortM = (ym) => {
    const [y, m] = ym.split("-");
    return `${MONTH_SHORT[Number(m)] || m} ${y.slice(2)}`;
  };

  const gridLines = [0, 0.25, 0.5, 0.75, 1].map((t) => {
    const y = padT + chartH * (1 - t);
    const val = Math.round(maxVal * t);
    return `
      <line x1="${padL}" y1="${y}" x2="${w - padR}" y2="${y}" stroke="#eef2f7" stroke-width="1" />
      <text x="${padL - 8}" y="${y + 4}" text-anchor="end" font-size="10.5" fill="#64748b">${val >= 1000000 ? (val / 1000000).toFixed(1) + "M" : Math.round(val / 1000) + "k"}</text>
    `;
  }).join("");

  const barsSvg = months.map((m, idx) => {
    const x = padL + idx * step + (step - barW) / 2;
    const mTotal = stackTotals[idx];
    const isSel = m === selectedMonth;
    let curY = padT + chartH;

    const segs = [...activeRows].reverse().map((r) => {
      const val = Math.max(r.by_month[m] || 0, 0);
      if (val <= 0) return "";
      const segH = (val / maxVal) * chartH;
      curY -= segH;
      const pct = mTotal > 0 ? Math.round((val / mTotal) * 100) : 0;
      return `<rect class="matrix-seg" x="${x.toFixed(1)}" y="${curY.toFixed(1)}" width="${barW.toFixed(1)}" height="${Math.max(segH, 1.5).toFixed(1)}" rx="2" fill="${r.color}" stroke="#ffffff" stroke-width="1" data-ym="${m}" data-month="${fmtMonth(m)}" data-cat-key="${esc(r.catKey)}" data-sub-id="${esc(r.subId)}" data-cat-name="${esc(r.fullName)}" data-val="${val}" data-pct="${pct}" style="cursor:pointer" />`;
    }).join("");

    const topLbl = mTotal > 0
      ? `<text x="${(x + barW / 2).toFixed(1)}" y="${(curY - 6).toFixed(1)}" text-anchor="middle" font-size="10" font-weight="700" fill="#334155">${fmtShortCLP(mTotal)}</text>`
      : "";
    const mLbl = `<text x="${(x + barW / 2).toFixed(1)}" y="${h - 10}" text-anchor="middle" font-size="10.5" font-weight="${isSel ? "700" : "500"}" fill="${isSel ? "#0f766e" : "#475569"}">${fmtShortM(m)}</text>`;
    return `${segs}${topLbl}${mLbl}`;
  }).join("");

  wrap.className = "chart-wrap";
  wrap.innerHTML = `
    <svg class="chart-svg chart-svg-wide" viewBox="0 0 ${w} ${h}" style="width:100%;height:auto;max-height:310px;">
      ${gridLines}
      ${barsSvg}
    </svg>
  `;

  wrap.querySelectorAll(".matrix-seg").forEach((seg) => {
    seg.addEventListener("mousemove", (e) => {
      showTooltip(
        e,
        `<strong>${seg.dataset.catName} · ${seg.dataset.month}</strong><br>Monto: <strong>${fmtCLP(seg.dataset.val)}</strong> (${seg.dataset.pct}% del total mostrado)<br><span style="color:#94a3b8">Clic para ver movimientos</span>`
      );
    });
    seg.addEventListener("mouseleave", hideTooltip);
    seg.addEventListener("click", () => {
      hideTooltip();
      const catKey = seg.dataset.catKey;
      drillDownToTransactions({
        month: seg.dataset.ym,
        txType: "gasto",
        categoryId: catKey,
        subcategoryId: seg.dataset.subId || "",
        onlyUncat: catKey === "none",
      });
    });
  });
}

function renderCategoryAverages(matrix) {
  const container = document.getElementById("categoryAvgContainer");
  const summaryEl = document.getElementById("categoryAvgSummary");
  const subEl = document.getElementById("categoryAvgSub");
  if (!container) return;

  const closedMonths = matrix?.closed_months || matrix?.months || [];
  const allRows = matrix?.rows || [];
  if (closedMonths.length === 0 || allRows.length === 0) {
    if (summaryEl) summaryEl.innerHTML = "";
    container.innerHTML = `<p class="card-sub">No hay meses cerrados suficientes para calcular promedios.</p>`;
    return;
  }

  const noInst = state.dash.avgMode === "no_inst";
  const fmtShortM = (ym) => {
    const [y, m] = ym.split("-");
    return `${MONTH_SHORT[Number(m)] || m} ${y.slice(2)}`;
  };
  const rangeStr = closedMonths.length === 1
    ? fmtShortM(closedMonths[0])
    : `${fmtShortM(closedMonths[0])} – ${fmtShortM(closedMonths[closedMonths.length - 1])}`;

  if (subEl) {
    const modeTxt = noInst ? "Solo compras en 1 cuota / débito" : "Incluye compras en cuotas";
    subEl.textContent = `${closedMonths.length} meses cerrados (${rangeStr}) · ${modeTxt} · Haz clic en una categoría para ver el promedio por subcategoría`;
  }

  const avgTotal = noInst ? (matrix.avg_total_no_installments ?? matrix.avg_total ?? 0) : (matrix.avg_total ?? 0);

  const sortedRows = [...allRows]
    .map((r) => {
      const avgVal = noInst ? (r.avg_no_installments ?? r.avg ?? 0) : (r.avg ?? 0);
      const minVal = noInst ? (r.min_month_no_installments ?? r.min_month ?? 0) : (r.min_month ?? 0);
      const maxVal = noInst ? (r.max_month_no_installments ?? r.max_month ?? 0) : (r.max_month ?? 0);
      const sharePct = avgTotal > 0 ? (avgVal / avgTotal) * 100 : 0;
      return { ...r, _avg: avgVal, _min: minVal, _max: maxVal, _share: sharePct };
    })
    .filter((r) => r._avg !== 0)
    .sort((a, b) => b._avg - a._avg);

  const closedAccumTotal = avgTotal * closedMonths.length;
  const topCat = sortedRows[0] || null;

  if (summaryEl) {
    summaryEl.innerHTML = `
      <div class="closing-box" style="background:#f8fafc;border:1px solid #e2e8f0;">
        <div class="closing-box-label" style="color:#475569;">Promedio Mensual Total</div>
        <div class="closing-box-val" style="color:#0f172a;">${fmtCLP(avgTotal)}</div>
        <div class="closing-box-sub" style="color:#64748b;">${closedMonths.length} meses (${rangeStr})</div>
      </div>
      <div class="closing-box" style="background:#f8fafc;border:1px solid #e2e8f0;">
        <div class="closing-box-label" style="color:#475569;">Total Período Cerrado</div>
        <div class="closing-box-val" style="color:#334155;">${fmtCLP(closedAccumTotal)}</div>
        <div class="closing-box-sub" style="color:#64748b;">${sortedRows.length} categorías con movimiento</div>
      </div>
      <div class="closing-box closing-box-net" style="background:#f8fafc;border:1px solid #e2e8f0;">
        <div class="closing-box-label" style="color:#475569;">Categoría Principal</div>
        <div class="closing-box-val" style="color:#0f172a;">${topCat ? esc(topCat.name) : "—"}</div>
        <div class="closing-box-sub" style="color:#64748b;">${topCat ? `${fmtCLP(topCat._avg)}/mes · ${topCat._share.toFixed(1)}% del gasto` : "Sin datos"}</div>
      </div>
    `;
  }

  const maxAvg = Math.max(...sortedRows.map((r) => r._avg), 1);

  container.innerHTML = sortedRows
    .map((r) => {
      const catKey = r.category_id == null ? "none" : String(r.category_id);
      const isExpanded = state.dash.expandedAvgCat === catKey;
      const barPct = Math.min(Math.round((r._avg / maxAvg) * 100), 100);
      const shareTxt = `${r._share.toFixed(1)}%`;

      let subsHtml = "";
      if (isExpanded) {
        const subs = (r.subcategories || [])
          .map((s) => ({ ...s, _sAvg: noInst ? (s.avg_no_installments ?? s.avg ?? 0) : (s.avg ?? 0) }))
          .filter((s) => s._sAvg !== 0)
          .sort((a, b) => b._sAvg - a._sAvg);

        const chipsHtml = subs.length > 0
          ? `<div class="subcat-chips">${subs
              .map((s) => {
                const subKey = s.subcategory_id == null ? "none" : String(s.subcategory_id);
                return `<button type="button" class="subcat-chip avg-subcat-chip" data-cat-key="${catKey}" data-sub-key="${subKey}" title="Ver todos los movimientos de ${esc(s.name)}"><strong>${esc(s.name)}</strong>: ${fmtCLP(s._sAvg)}/mes <span class="subcat-chip-arrow">→</span></button>`;
              })
              .join("")}</div>`
          : `<p class="card-sub" style="margin:0;">Sin desglose de subcategorías.</p>`;
        subsHtml = `<div class="subcat-breakdown">${chipsHtml}</div>`;
      }

      return `
        <div class="budget-row avg-cat-row" data-cat-key="${catKey}">
          <div class="budget-row-top">
            <div class="cat-name-wrap" style="flex-wrap:wrap;gap:6px;">
              <span class="dot" style="background:${r.color}"></span>
              <span>${esc(r.name)}</span>
              <span style="color:#94a3b8;font-weight:500;font-size:11.5px">Mín ${fmtCLP(r._min)} · Máx ${fmtCLP(r._max)}</span>
            </div>
            <div class="budget-numbers">
              <strong>${fmtCLP(r._avg)}</strong><span style="color:#94a3b8;font-size:11.5px">/mes</span>
              <span class="pill pill-info">${shareTxt}</span>
            </div>
          </div>
          <div class="progress-track">
            <div class="progress-fill" style="width:${barPct}%; background:${r.color}"></div>
          </div>
          ${subsHtml}
        </div>
      `;
    })
    .join("");

  container.querySelectorAll(".avg-cat-row").forEach((el) => {
    el.addEventListener("click", () => {
      const key = el.dataset.catKey;
      state.dash.expandedAvgCat = state.dash.expandedAvgCat === key ? null : key;
      renderCategoryAverages(matrix);
    });
  });

  container.querySelectorAll(".avg-subcat-chip").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const catKey = btn.dataset.catKey;
      const subKey = btn.dataset.subKey;
      drillDownToTransactions({
        month: "all",
        txType: "gasto",
        categoryId: catKey,
        subcategoryId: catKey === "none" ? "" : subKey,
        onlyUncat: catKey === "none",
      });
    });
  });
}

function renderCategoryMatrix(matrix, selectedMonth) {
  const wrap = document.getElementById("categoryMatrixContainer");
  const subEl = document.getElementById("categoryMatrixSub");
  if (!wrap) return;

  const isTotalView = (state.dash.matrixView || "total") === "total";
  document.getElementById("historyCategorySelect")?.classList.toggle("hidden", !isTotalView);
  if (!isTotalView) {
    document.getElementById("historySubcategorySelect")?.classList.add("hidden");
  }
  document.getElementById("matrixSubcatCategory")?.classList.toggle("hidden", isTotalView);

  if (isTotalView) {
    document.getElementById("matrixLegendChips")?.classList.add("hidden");
    renderHistoryChartFiltered();
    return;
  }

  const months = matrix?.months || [];
  const rows = matrix?.rows || [];
  if (months.length === 0 || rows.length === 0) {
    document.getElementById("matrixLegendChips")?.classList.add("hidden");
    wrap.className = "";
    wrap.innerHTML = `<p class="card-sub">No hay gastos registrados para comparar.</p>`;
    return;
  }

  renderMatrixLegendChips(matrix, selectedMonth);

  if (state.dash.matrixView === "lines") {
    renderMatrixLineChart(matrix, selectedMonth);
    return;
  }
  if (state.dash.matrixView === "stacked") {
    renderMatrixStackedChart(matrix, selectedMonth);
    return;
  }

  wrap.className = "table-scroll";
  const subCatKey = state.dash.matrixSubcatCategory || "all";
  const tableRows = subCatKey !== "all"
    ? rows.filter((r) => r.category_id != null && String(r.category_id) === subCatKey)
    : rows;
  if (subCatKey !== "all" && tableRows.length > 0) {
    state.dash.expandedMatrixCats.add(subCatKey);
  }
  const finalTableRows = tableRows.length > 0 ? tableRows : rows;
  if (subEl) {
    subEl.textContent = subCatKey !== "all" && tableRows.length > 0
      ? `Subcategorías de ${tableRows[0].name} (${months.length} meses) · Toca un monto para ver sus movimientos`
      : `${months.length} ${months.length === 1 ? "mes" : "meses"} comparados · Toca una categoría para desplegar subcategorías o un monto para ver sus movimientos`;
  }

  const fmtShortM = (ym) => {
    const [y, m] = ym.split("-");
    return `${MONTH_SHORT[Number(m)] || m} ${y.slice(2)}`;
  };

  const monthHeaders = months
    .map((m) => `<th class="num ${m === selectedMonth ? "col-active-month" : ""}">${fmtShortM(m)}</th>`)
    .join("");

  const totalAvgForShare = matrix.avg_total || 1;
  const bodyHtml = finalTableRows
    .map((r) => {
      const catKey = r.category_id == null ? "none" : String(r.category_id);
      const hasSubs = (r.subcategories || []).length > 0;
      const isExpanded = state.dash.expandedMatrixCats.has(catKey);
      const chevron = hasSubs ? (isExpanded ? "▾" : "▸") : "·";
      const sharePct = totalAvgForShare > 0 ? ((r.avg || 0) / totalAvgForShare) * 100 : 0;

      const monthCells = months
        .map((m) => {
          const val = r.by_month[m] || 0;
          const activeCls = m === selectedMonth ? "col-active-month" : "";
          if (val === 0) {
            return `<td class="num matrix-cell-zero ${activeCls}">—</td>`;
          }
          return `<td class="num ${activeCls}"><button type="button" class="matrix-cell-btn" data-month="${m}" data-cat-key="${catKey}" data-sub-key="">${fmtCLP(val)}</button></td>`;
        })
        .join("");

      let subRowsHtml = "";
      if (isExpanded && hasSubs) {
        subRowsHtml = r.subcategories
          .map((s) => {
            const subKey = s.subcategory_id == null ? "none" : String(s.subcategory_id);
            const sShare = totalAvgForShare > 0 ? ((s.avg || 0) / totalAvgForShare) * 100 : 0;
            const sCells = months
              .map((m) => {
                const sval = s.by_month[m] || 0;
                const activeCls = m === selectedMonth ? "col-active-month" : "";
                if (sval === 0) {
                  return `<td class="num matrix-cell-zero ${activeCls}">—</td>`;
                }
                return `<td class="num ${activeCls}"><button type="button" class="matrix-cell-btn" data-month="${m}" data-cat-key="${catKey}" data-sub-key="${subKey}">${fmtCLP(sval)}</button></td>`;
              })
              .join("");
            return `
              <tr class="matrix-sub-row">
                <td>${esc(s.name)}</td>
                ${sCells}
                <td class="num">${fmtCLP(s.avg)}</td>
                <td class="num matrix-cell-zero">${sShare.toFixed(1)}%</td>
              </tr>
            `;
          })
          .join("");
      }

      return `
        <tr class="matrix-cat-row" data-cat-key="${catKey}">
          <td>
            <div class="cat-name-wrap">
              <span class="matrix-chevron">${chevron}</span>
              <span class="dot" style="background:${r.color}"></span>
              <span>${esc(r.name)}</span>
            </div>
          </td>
          ${monthCells}
          <td class="num"><strong>${fmtCLP(r.avg)}</strong></td>
          <td class="num"><span class="pill pill-info">${sharePct.toFixed(1)}%</span></td>
        </tr>
        ${subRowsHtml}
      `;
    })
    .join("");

  const totalCells = months
    .map((m) => `<td class="num ${m === selectedMonth ? "col-active-month" : ""}">${fmtCLP(matrix.month_totals[m] || 0)}</td>`)
    .join("");

  wrap.innerHTML = `
    <table class="matrix-table">
      <thead>
        <tr>
          <th>Categoría</th>
          ${monthHeaders}
          <th class="num">Prom.</th>
          <th class="num">% Total</th>
        </tr>
      </thead>
      <tbody>
        ${bodyHtml}
        <tr class="matrix-total-row">
          <td>Total Gasto Propio</td>
          ${totalCells}
          <td class="num">${fmtCLP(matrix.avg_total)}</td>
          <td class="num"><span class="pill pill-info">100%</span></td>
        </tr>
      </tbody>
    </table>
  `;

  wrap.querySelectorAll(".matrix-cat-row").forEach((tr) => {
    tr.addEventListener("click", () => {
      const key = tr.dataset.catKey;
      if (state.dash.expandedMatrixCats.has(key)) {
        state.dash.expandedMatrixCats.delete(key);
      } else {
        state.dash.expandedMatrixCats.add(key);
      }
      renderCategoryMatrix(matrix, selectedMonth);
    });
  });

  wrap.querySelectorAll(".matrix-cell-btn").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const catKey = btn.dataset.catKey;
      const subKey = btn.dataset.subKey;
      drillDownToTransactions({
        month: btn.dataset.month,
        txType: "gasto",
        categoryId: catKey,
        subcategoryId: catKey === "none" ? "" : subKey,
        onlyUncat: catKey === "none",
      });
    });
  });
}

function renderTopExpenses(items) {
  const container = document.getElementById("topExpensesContainer");
  if (!items || items.length === 0) {
    container.innerHTML = `<p class="card-sub">No hay gastos en este período.</p>`;
    return;
  }
  container.innerHTML = items
    .map(
      (it) => `
      <div class="top-item">
        <div>
          <div class="top-item-title">${esc(it.description)}${it.notes ? ` <span class="tx-note-pill">🏷 ${esc(it.notes)}</span>` : ""}</div>
          <div class="top-item-meta">
            <span>${it.purchase_date}</span>
            <span>·</span>
            <span style="color:${it.category_color};font-weight:600">${esc(it.category_name)}${it.subcategory_name ? " / " + esc(it.subcategory_name) : ""}</span>
            <span>·</span>
            <span>${esc(it.titular_adicional)}</span>
            ${it.cuotas_pendientes > 0 ? `<span class="pill pill-info">${it.cuotas_pendientes} cuotas rest.</span>` : ""}
          </div>
        </div>
        <div class="top-item-amount">${fmtCLP(it.amount)}</div>
      </div>
    `
    )
    .join("");
}

function renderIncomeSection(groups, items, totalIncome) {
  const sec = document.getElementById("incomeSection");
  if (!groups || groups.length === 0 || !totalIncome) {
    sec.classList.add("hidden");
    return;
  }
  sec.classList.remove("hidden");
  document.getElementById("incomeSectionSub").textContent =
    `Total ingresos del período: ${fmtCLP(totalIncome)} (${items.length} abonos)`;

  const incCatWrap = document.getElementById("incomeByCategoryContainer");
  incCatWrap.innerHTML = groups
    .map((g) => {
      const pct = Math.round((g.amount / totalIncome) * 100);
      const catKey = g.category_id == null ? "none" : String(g.category_id);
      const subKey = g.subcategory_id == null ? "none" : String(g.subcategory_id);
      return `
        <div class="budget-row income-drill-row" data-cat-key="${catKey}" data-sub-key="${subKey}" title="Ver abonos de ${esc(g.label)}">
          <div class="budget-row-top">
            <div class="cat-name-wrap">
              <span class="dot" style="background:${g.color}"></span>
              <span>${esc(g.label)}</span>
              <span style="color:#94a3b8;font-weight:500;font-size:12px">(${g.count})</span>
            </div>
            <div class="budget-numbers">
              <strong style="color:#059669">${fmtCLP(g.amount)}</strong>
              <span class="pill pill-ok">${pct}%</span>
              <span class="subcat-chip-arrow">→</span>
            </div>
          </div>
          <div class="progress-track">
            <div class="progress-fill" style="width:${pct}%; background:#059669"></div>
          </div>
        </div>
      `;
    })
    .join("");

  incCatWrap.querySelectorAll(".income-drill-row").forEach((el) => {
    el.addEventListener("click", () => {
      const catKey = el.dataset.catKey;
      const subKey = el.dataset.subKey;
      drillDownToTransactions({
        txType: "ingreso",
        categoryId: catKey,
        subcategoryId: catKey === "none" ? "" : subKey,
        onlyUncat: false,
      });
    });
  });

  document.getElementById("incomeItemsContainer").innerHTML = items
    .map(
      (it) => `
      <div class="top-item">
        <div>
          <div class="top-item-title">${esc(it.description)}${it.notes ? ` <span class="tx-note-pill">🏷 ${esc(it.notes)}</span>` : ""}</div>
          <div class="top-item-meta">
            <span>${it.purchase_date}</span>
            <span>·</span>
            <span style="color:#059669;font-weight:600">${esc(it.category_name)} / ${esc(it.subcategory_name)}</span>
          </div>
        </div>
        <div class="top-item-amount" style="color:#059669">+${fmtCLP(it.amount)}</div>
      </div>
    `
    )
    .join("");
}

/* ---------------- Transactions ---------------- */

async function loadTransactions() {
  const f = state.txFilters;
  const qs = new URLSearchParams({
    month: f.month || "all",
    month_mode: state.dash.monthMode,
    account_type: f.accountType || "all",
    tx_type: f.txType || "all",
    titular: f.titular || "all",
    budget_scope: f.budgetScope || "all",
    only_uncategorized: f.onlyUncat ? "true" : "false",
  });
  if (f.categoryId) qs.set("category_id", f.categoryId);
  if (f.subcategoryId) qs.set("subcategory_id", f.subcategoryId);
  if (f.creditCardId && f.creditCardId !== "all") qs.set("credit_card_id", f.creditCardId);
  if (f.search) qs.set("search", f.search);

  const scrollBox = document.querySelector("#tab-transactions .table-scroll");
  const prevScrollTop = scrollBox ? scrollBox.scrollTop : 0;

  let rows;
  try {
    rows = await api(`/api/transactions?${qs}`);
  } catch (err) {
    toast(err.message || "Error al cargar movimientos", true);
    return;
  }
  state.transactions = rows;
  renderTransactionsTable(rows);
  if (scrollBox) scrollBox.scrollTop = prevScrollTop;
}

function updateTxSummaryLine() {
  const rows = state.transactions || [];
  const totalOwn = rows
    .filter((r) => r.tx_type === "gasto" && !r.exclude_from_summary)
    .reduce((acc, r) => acc + Number(r.valor_cuota || 0), 0);
  const totalInBudget = rows
    .filter((r) => r.in_budget === true)
    .reduce((acc, r) => acc + Number(r.valor_cuota || 0), 0);
  const ignoredCnt = rows.filter((r) => r.exclude_from_summary).length;
  const budgetNote = totalInBudget !== totalOwn && totalOwn > 0
    ? ` · En presupuesto: ${fmtCLP(totalInBudget)}`
    : "";
  document.getElementById("txSummaryLine").textContent =
    `${rows.length} movimientos · Total gastos propios mostrados (Valor Cuota): ${fmtCLP(totalOwn)}${budgetNote}${ignoredCnt > 0 ? ` · ${ignoredCnt} ignorado${ignoredCnt === 1 ? "" : "s"}` : ""}`;
}

function adjustUncategorizedBadge(delta) {
  if (!delta) return;
  const b = document.getElementById("uncategorizedBadge");
  const cur = b.classList.contains("hidden") ? 0 : Number(b.textContent || 0);
  updateUncategorizedBadge(Math.max(0, cur + delta));
}

function renderSubOptionsHtml(categoryId, selectedSubId) {
  const subs = getSubcategories(categoryId);
  return `<option value="">--</option>` +
    subs
      .map((s) => `<option value="${s.id}" ${s.id === selectedSubId ? "selected" : ""}>${esc(s.name)}</option>`)
      .join("");
}

function wireSubOrThirdListeners(tr, tx) {
  const subEl = tr.querySelector(".tx-sub");
  if (subEl) {
    subEl.addEventListener("change", async (e) => {
      const val = e.target.value ? Number(e.target.value) : null;
      const updated = await patchTx(tx.id, val ? { subcategory_id: val } : { clear_subcategory: true });
      if (updated) {
        Object.assign(tx, updated);
        const tagWrap = tr.querySelector(".tx-budget-tag-slot");
        if (tagWrap) tagWrap.innerHTML = renderTxBudgetTagHtml(tx);
        updateTxSummaryLine();
      }
    });
  }

  const thirdEl = tr.querySelector(".tx-third");
  if (thirdEl) {
    thirdEl.addEventListener("change", async (e) => {
      const payload = {
        third_party_name: e.target.value.trim(),
        propagate_plan: Number(tx.cuotas_pendientes || 0) >= 1,
      };
      const updated = await patchTx(tx.id, payload);
      if (updated) Object.assign(tx, updated);
    });
  }
}

function renderTxBudgetTagHtml(tx) {
  if (tx.in_budget === true) {
    return `<span class="tx-budget-tag tag-in-budget" title="Suma al presupuesto mensual de su categoría">En presupuesto</span>`;
  }
  const r = tx.budget_exclusion_reason;
  if (r === "gasto_fijo") {
    return `<span class="tx-budget-tag tag-out-fixed" title="Excluido del presupuesto variable porque está configurado como gasto fijo">Fuera ppto · Gasto fijo</span>`;
  }
  if (r === "cuota") {
    return `<span class="tx-budget-tag tag-out-cuota" title="Compra en cuotas: no consume el tope mensual 1 cuota">Fuera ppto · Cuota</span>`;
  }
  if (r === "ignorado") {
    return `<span class="tx-budget-tag tag-out-ignored" title="Excluido del resumen y del presupuesto">Ignorado</span>`;
  }
  if (r === "sin_presupuesto" && tx.tx_type === "gasto") {
    return `<span class="tx-budget-tag tag-out-nobudget" title="Categoría sin tope mensual asignado">Sin tope</span>`;
  }
  return "";
}

function updateTxRowInPlace(tr, tx, updated) {
  const wasUncat = tx.categorized_by === "uncategorized" && !tx.exclude_from_summary;
  Object.assign(tx, updated);
  const isIgnored = Boolean(tx.exclude_from_summary);
  const isUncat = tx.categorized_by === "uncategorized" && !isIgnored;
  if (wasUncat !== isUncat) {
    adjustUncategorizedBadge(isUncat ? 1 : -1);
  }
  tr.classList.toggle("row-uncat", isUncat);
  tr.classList.toggle("row-ignored", isIgnored);

  const tagWrap = tr.querySelector(".tx-budget-tag-slot");
  if (tagWrap) {
    tagWrap.innerHTML = renderTxBudgetTagHtml(tx);
  }

  const ignBtn = tr.querySelector(".btn-toggle-ignore");
  if (ignBtn) {
    ignBtn.textContent = isIgnored ? "Ignorado" : "Ignorar";
    ignBtn.title = isIgnored ? "Incluir nuevamente en el resumen por categoría" : "Ignorar en el resumen por categoría";
    ignBtn.classList.toggle("btn-ignored-active", isIgnored);
    ignBtn.classList.toggle("btn-secondary", !isIgnored);
  }

  const canCategorize = tx.tx_type === "gasto" || tx.tx_type === "transferencia" || tx.tx_type === "ingreso";
  const catEl = tr.querySelector(".tx-cat");
  if (catEl) {
    catEl.disabled = !canCategorize;
    catEl.value = tx.category_id ? String(tx.category_id) : "";
  }

  const subCell = tr.querySelector(".col-sub");
  if (subCell) {
    if (tx.tx_type === "terceros") {
      const existingThird = subCell.querySelector(".tx-third");
      if (existingThird) {
        existingThird.value = tx.third_party_name || "";
      } else {
        subCell.innerHTML = `<input type="text" class="inline-input tx-third" placeholder="Ej. Familiar, Amigo" value="${esc(tx.third_party_name || "")}" />`;
        wireSubOrThirdListeners(tr, tx);
      }
    } else {
      let subEl = subCell.querySelector(".tx-sub");
      const subOptions = renderSubOptionsHtml(tx.category_id, tx.subcategory_id);
      if (subEl) {
        subEl.innerHTML = subOptions;
        subEl.disabled = !canCategorize;
        subEl.value = tx.subcategory_id ? String(tx.subcategory_id) : "";
      } else {
        subCell.innerHTML = `<select class="inline-select tx-sub" ${!canCategorize ? "disabled" : ""}>${subOptions}</select>`;
        wireSubOrThirdListeners(tr, tx);
      }
    }
  }

  const isDebit = tx.account_type !== "credit_cmr";
  const isIncome = tx.is_income === 1 || tx.tx_type === "ingreso";
  const isCreditRefund = !isDebit && (Number(tx.valor_cuota) < 0 || tx.tx_type === "pago_anticipado");
  const amtColor = (isIncome || isCreditRefund) ? "#059669" : isDebit ? "#be123c" : "inherit";
  const amtPrefix = isIncome ? "+" : isDebit ? "-" : "";
  const dispMonto = (!isDebit && Number(tx.valor_cuota) < 0 && Number(tx.monto) > 0) ? -Number(tx.monto) : Number(tx.monto);
  const cuotaCell = tr.querySelector(".col-cuota-val");
  if (cuotaCell) {
    cuotaCell.style.color = amtColor;
    cuotaCell.innerHTML = `<strong>${amtPrefix}${fmtCLP(tx.valor_cuota)}</strong>`;
  }
  const totalCell = tr.querySelector(".col-total");
  if (totalCell) {
    totalCell.style.color = (isDebit || isCreditRefund) ? amtColor : "#64748b";
    totalCell.textContent = `${amtPrefix}${fmtCLP(dispMonto)}`;
  }

  updateTxSummaryLine();
}

const TX_BATCH_SIZE = 50;
let txRenderedCount = 0;
let txScrollAttached = false;
let isTxBatchLoading = false;

function appendTxRows(rowsSlice) {
  const tbody = document.getElementById("txTableBody");
  const temp = document.createElement("template");
  temp.innerHTML = rowsSlice.map((tx) => renderTxRowHtml(tx)).join("");
  const fragment = temp.content;
  const trElements = Array.from(fragment.querySelectorAll("tr[data-id]"));
  const txMap = new Map(rowsSlice.map((r) => [r.id, r]));
  trElements.forEach((tr) => {
    const id = Number(tr.dataset.id);
    const tx = txMap.get(id);
    if (tx) wireSingleTxRow(tr, tx);
  });
  tbody.appendChild(fragment);
}

function updateTxSentinel(totalRows) {
  const sentinel = document.getElementById("txMobileSentinel");
  const textEl = document.getElementById("txMobileSentinelText");
  const spinnerEl = sentinel ? sentinel.querySelector(".tx-mobile-sentinel-spinner") : null;
  if (!sentinel) return;

  if (totalRows <= txRenderedCount) {
    if (totalRows > TX_BATCH_SIZE && txRenderedCount >= totalRows) {
      sentinel.classList.remove("hidden");
      if (spinnerEl) spinnerEl.style.display = "none";
      if (textEl) textEl.textContent = `Mostrando todos los movimientos (${totalRows})`;
    } else {
      sentinel.classList.add("hidden");
    }
    return;
  }

  sentinel.classList.remove("hidden");
  if (spinnerEl) spinnerEl.style.display = "";
  if (textEl) textEl.textContent = `Cargando más movimientos... (${txRenderedCount} de ${totalRows})`;
}

function loadNextTxBatch() {
  const rows = state.transactions || [];
  if (isTxBatchLoading || txRenderedCount >= rows.length) return;
  isTxBatchLoading = true;

  const nextSlice = rows.slice(txRenderedCount, txRenderedCount + TX_BATCH_SIZE);
  txRenderedCount += nextSlice.length;
  appendTxRows(nextSlice);
  updateTxSentinel(rows.length);
  isTxBatchLoading = false;
}

function initTxScrollListener() {
  if (txScrollAttached) return;
  txScrollAttached = true;

  const scrollBox = document.querySelector("#tab-transactions .table-scroll");
  if (scrollBox) {
    scrollBox.addEventListener("scroll", () => {
      if (scrollBox.scrollHeight - scrollBox.scrollTop - scrollBox.clientHeight < 350) {
        loadNextTxBatch();
      }
    }, { passive: true });
  }

  window.addEventListener("scroll", () => {
    if (state.tab === "transactions") {
      if (document.documentElement.scrollHeight - window.scrollY - window.innerHeight < 350) {
        loadNextTxBatch();
      }
    }
  }, { passive: true });

  const sentinel = document.getElementById("txMobileSentinel");
  if (sentinel && typeof IntersectionObserver !== "undefined") {
    const obs = new IntersectionObserver((entries) => {
      if (entries.some((e) => e.isIntersecting)) {
        loadNextTxBatch();
      }
    }, { rootMargin: "300px" });
    obs.observe(sentinel);
  }
}

function renderTransactionsTable(rows) {
  const tbody = document.getElementById("txTableBody");
  updateTxSummaryLine();

  if (rows.length === 0) {
    tbody.innerHTML = `<tr class="tx-empty-row"><td colspan="12" style="text-align:center;color:#64748b;padding:24px;">No hay movimientos con los filtros actuales.</td></tr>`;
    updateTxSentinel(0);
    return;
  }

  tbody.innerHTML = "";
  initTxScrollListener();

  const firstBatch = rows.slice(0, TX_BATCH_SIZE);
  txRenderedCount = firstBatch.length;
  appendTxRows(firstBatch);
  updateTxSentinel(rows.length);
}

function renderTxRowHtml(tx) {
  const subs = getSubcategories(tx.category_id);
  const isIgnored = Boolean(tx.exclude_from_summary);
  const isUncat = tx.categorized_by === "uncategorized" && !isIgnored;
  const isDebit = tx.account_type !== "credit_cmr";
  const isIncome = tx.is_income === 1 || tx.tx_type === "ingreso";
  const isCreditRefund = !isDebit && (Number(tx.valor_cuota) < 0 || tx.tx_type === "pago_anticipado");
  const amtColor = (isIncome || isCreditRefund) ? "#059669" : isDebit ? "#be123c" : "inherit";
  const amtPrefix = isIncome ? "+" : isDebit ? "-" : "";
  const dispMonto = (!isDebit && Number(tx.valor_cuota) < 0 && Number(tx.monto) > 0) ? -Number(tx.monto) : Number(tx.monto);
  let acctPill = `<span class="pill pill-info">CMR</span>`;
  if (tx.account_type === "credit_cmr" && tx.credit_card_name) {
    const ccColor = tx.credit_card_color || "#4338ca";
    const ccLabel = tx.credit_card_last4
      ? `${tx.credit_card_name} #${tx.credit_card_last4}`
      : tx.credit_card_name;
    acctPill = `<span class="card-badge" style="--card-color:${esc(ccColor)}"><span class="card-badge-dot"></span>${esc(ccLabel)}</span>`;
  } else if (tx.account_type === "debit_checking") {
    acctPill = `<span class="pill ${isIncome ? "pill-ok" : "pill-over"}">${isIncome ? "Débito · Abono" : "Débito · Cargo"}</span>`;
  } else if (tx.account_type === "mercado_pago") {
    acctPill = `<span class="pill ${isIncome ? "pill-ok" : "pill-info"}" style="${isIncome ? "" : "background:#e0f2fe;color:#0369a1;"}">Mercado Pago</span>`;
  } else if (tx.account_type === "cash") {
    acctPill = `<span class="pill ${isIncome ? "pill-ok" : "pill-warn"}">Efectivo</span>`;
  }
  const catOptions = `<option value="">Sin categoría</option>` +
    state.categories
      .map((c) => `<option value="${c.id}" ${c.id === tx.category_id ? "selected" : ""}>${esc(c.name)}</option>`)
      .join("");
  const subOptions = `<option value="">--</option>` +
    subs
      .map((s) => `<option value="${s.id}" ${s.id === tx.subcategory_id ? "selected" : ""}>${esc(s.name)}</option>`)
      .join("");

  const canCategorize = tx.tx_type === "gasto" || tx.tx_type === "transferencia" || tx.tx_type === "ingreso";
  const thirdInput = tx.tx_type === "terceros"
    ? `<input type="text" class="inline-input tx-third" placeholder="Ej. Familiar, Amigo" value="${esc(tx.third_party_name || "")}" />`
    : `<select class="inline-select tx-sub" ${!canCategorize ? "disabled" : ""}>${subOptions}</select>`;

  return `
    <tr data-id="${tx.id}" class="${isIgnored ? "row-ignored" : isUncat ? "row-uncat" : ""}">
      <td class="col-date" style="white-space:nowrap">
        <div>${tx.purchase_date}</div>
        <input type="month" class="inline-input tx-cycle" value="${tx.billing_cycle || tx.purchase_month}" title="Mes contable" style="font-size:10.5px;padding:1px 3px;margin-top:2px;width:108px;color:#475569;" />
      </td>
      <td class="col-account" style="white-space:nowrap">${acctPill}</td>
      <td class="col-desc">
        <div style="font-weight:600">${esc(tx.description_clean)}</div>
        ${tx.description_raw !== tx.description_clean ? `<div style="font-size:11px;color:#64748b">${esc(tx.description_raw)}</div>` : ""}
        <div class="tx-meta-tags">
          <span class="tx-budget-tag-slot">${renderTxBudgetTagHtml(tx)}</span>
          <span class="tx-note-wrap">${tx.notes
            ? `<button type="button" class="tx-note-chip" title="Clic para editar comentario o etiqueta">🏷 ${esc(tx.notes)}</button>`
            : `<button type="button" class="tx-note-add" title="Agregar comentario o etiqueta para recordar qué es">+ Nota</button>`}</span>
        </div>
      </td>
      <td class="col-titular"><span class="pill ${tx.titular_adicional === "Adicional" ? "pill-warn" : "pill-info"}">${esc(tx.titular_adicional)}</span></td>
      <td class="col-type">
        <select class="inline-select tx-type">
          <option value="gasto" ${tx.tx_type === "gasto" ? "selected" : ""}>Gasto</option>
          <option value="terceros" ${tx.tx_type === "terceros" ? "selected" : ""}>Terceros</option>
          <option value="ingreso" ${tx.tx_type === "ingreso" ? "selected" : ""}>Ingreso</option>
          <option value="ahorro_inversion" ${tx.tx_type === "ahorro_inversion" ? "selected" : ""}>Ahorro/Inv.</option>
          <option value="traspaso_propio" ${tx.tx_type === "traspaso_propio" ? "selected" : ""}>Traspaso</option>
          <option value="transferencia" ${tx.tx_type === "transferencia" ? "selected" : ""}>Transf.</option>
          <option value="pago_tarjeta" ${tx.tx_type === "pago_tarjeta" ? "selected" : ""}>Pago</option>
          <option value="pago_anticipado" ${tx.tx_type === "pago_anticipado" ? "selected" : ""}>Pago antic.</option>
        </select>
      </td>
      <td class="col-cat">
        <select class="inline-select tx-cat" ${!canCategorize ? "disabled" : ""}>${catOptions}</select>
      </td>
      <td class="col-sub">${thirdInput}</td>
      <td class="num col-cuotas">${tx.cuotas_pendientes > 0 ? `<span class="pill pill-info">${tx.cuotas_pendientes}</span>` : "0"}</td>
      <td class="num col-cuota-val" style="color:${amtColor}"><strong>${amtPrefix}${fmtCLP(tx.valor_cuota)}</strong></td>
      <td class="num col-total" style="color:${(isDebit || isCreditRefund) ? amtColor : "#64748b"}">${amtPrefix}${fmtCLP(dispMonto)}</td>
      <td class="num col-saldo${tx.saldo == null ? " is-empty" : ""}" style="color:${tx.saldo != null && tx.saldo < 0 ? "#e11d48" : "#0f766e"}">${tx.saldo != null ? fmtCLP(tx.saldo) : "—"}</td>
      <td class="col-actions" style="white-space:nowrap">
        <button class="btn btn-sm btn-toggle-ignore ${isIgnored ? "btn-ignored-active" : "btn-secondary"}" title="${isIgnored ? "Incluir nuevamente en el resumen por categoría" : "Ignorar en el resumen por categoría"}">${isIgnored ? "Ignorado" : "Ignorar"}</button>
        <button class="btn btn-secondary btn-sm btn-save-rule" title="Guardar regla en diccionario">Regla</button>
        <button class="btn-danger-ghost btn-del-tx" title="Eliminar">✕</button>
      </td>
    </tr>
  `;
}

function wireTxNoteEditor(container, tx, onSaved = null) {
  const wrap = container?.querySelector(".tx-note-wrap");
  if (!wrap) return;
  const renderDisplay = () => {
    wrap.innerHTML = tx.notes
      ? `<button type="button" class="tx-note-chip" title="Clic para editar comentario o etiqueta">🏷 ${esc(tx.notes)}</button>`
      : `<button type="button" class="tx-note-add" title="Agregar comentario o etiqueta para recordar qué es">+ Nota</button>`;
    wrap.querySelector("button")?.addEventListener("click", openEditor);
  };
  const openEditor = (e) => {
    if (e) e.stopPropagation();
    const orig = (tx.notes || "").trim();
    wrap.innerHTML = `<input type="text" class="inline-input tx-note-input" placeholder="Ej. Audífonos, regalo, entrada..." maxlength="120" value="${esc(orig)}" />`;
    const inp = wrap.querySelector(".tx-note-input");
    if (!inp) return;
    inp.focus();
    inp.setSelectionRange(inp.value.length, inp.value.length);
    let done = false;
    const commit = async () => {
      if (done) return;
      done = true;
      const nextVal = inp.value.trim();
      if (nextVal !== orig) {
        const updated = await patchTx(tx.id, { notes: nextVal });
        if (updated) {
          tx.notes = updated.notes || null;
          if (onSaved) onSaved(updated);
        }
      }
      renderDisplay();
    };
    inp.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") {
        ev.preventDefault();
        commit();
      } else if (ev.key === "Escape") {
        done = true;
        renderDisplay();
      }
    });
    inp.addEventListener("blur", commit);
  };
  wrap.querySelector("button")?.addEventListener("click", openEditor);
}

function wireSingleTxRow(tr, tx) {
  const id = Number(tr.dataset.id);

  wireTxNoteEditor(tr, tx);

  tr.querySelector(".tx-cycle").addEventListener("change", async (e) => {
    if (!e.target.value) return;
    const updated = await patchTx(id, { billing_cycle: e.target.value });
    if (updated) Object.assign(tx, updated);
  });

  tr.querySelector(".tx-type").addEventListener("change", async (e) => {
    const updated = await patchTx(id, { tx_type: e.target.value });
    if (updated) updateTxRowInPlace(tr, tx, updated);
  });

  tr.querySelector(".tx-cat").addEventListener("change", async (e) => {
    const val = e.target.value ? Number(e.target.value) : null;
    const updated = await patchTx(id, val ? { category_id: val, clear_subcategory: true } : { clear_category: true });
    if (updated) updateTxRowInPlace(tr, tx, updated);
  });

  wireSubOrThirdListeners(tr, tx);

  tr.querySelector(".btn-toggle-ignore").addEventListener("click", async () => {
    const nextVal = !Boolean(tx.exclude_from_summary);
    const updated = await patchTx(id, { exclude_from_summary: nextVal });
    if (updated) updateTxRowInPlace(tr, tx, updated);
  });

  tr.querySelector(".btn-save-rule").addEventListener("click", () => openRuleModal(tx));
  const delBtn = tr.querySelector(".btn-del-tx");
  delBtn.addEventListener("click", async () => {
    if (delBtn.dataset.confirming !== "1") {
      delBtn.dataset.confirming = "1";
      delBtn.textContent = "¿Borrar?";
      delBtn.style.color = "#be123c";
      delBtn.style.fontWeight = "700";
      setTimeout(() => {
        if (delBtn.isConnected) {
          delBtn.dataset.confirming = "0";
          delBtn.textContent = "✕";
          delBtn.style.color = "";
          delBtn.style.fontWeight = "";
        }
      }, 3000);
      return;
    }
    try {
      await api(`/api/transactions/${id}`, { method: "DELETE" });
      toast("Movimiento eliminado");
      loadTransactions();
      loadDashboard();
    } catch (err) {
      toast(err.message, true);
    }
  });
}


async function patchTx(id, body) {
  try {
    const res = await api(`/api/transactions/${id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    toast("Guardado");
    return res.transaction || null;
  } catch (err) {
    toast(err.message, true);
    return null;
  }
}

/* ---------------- Rule Modal from Transaction ---------------- */

function suggestPattern(descClean) {
  let s = descClean.replace(/\*+$/g, "").trim();
  for (const prefix of ["MERPAGO*", "TUU*", "DL*", "PAYU *", "CUOTAS SIN INTERES ", "REDGLOBA*"]) {
    if (s.toUpperCase().startsWith(prefix)) {
      s = s.slice(prefix.length).trim();
    }
  }
  return s;
}

function openRuleModal(tx) {
  document.getElementById("modalTxId").value = tx.id;
  document.getElementById("modalTxDesc").textContent = tx.description_raw;
  document.getElementById("modalPattern").value = suggestPattern(tx.description_clean);
  document.getElementById("modalTxType").value = tx.tx_type;
  document.getElementById("modalCategory").value = tx.category_id ? String(tx.category_id) : "";
  syncSubcategorySelect("modalCategory", "modalSubcategory", tx.subcategory_id || "");
  document.getElementById("modalThirdParty").value = tx.third_party_name || "";
  toggleModalFields();
  openModal("ruleModal");
}

function toggleModalFields() {
  const t = document.getElementById("modalTxType").value;
  const showCats = t === "gasto" || t === "ingreso" || t === "transferencia";
  document.getElementById("modalCatFields").classList.toggle("hidden", !showCats);
  document.getElementById("modalThirdPartyWrap").classList.toggle("hidden", t !== "terceros");
}

/* ---------------- Projections ---------------- */

async function loadProjections() {
  const monthsAhead = document.getElementById("projHorizonSelect").value;
  const titular = document.getElementById("projTitularSelect").value;
  const scenario = state.projScenario || "plan";
  const creditCardId = state.projCreditCardId || document.getElementById("projCreditCardSelect")?.value || "all";
  const projQs = new URLSearchParams({
    months_ahead: monthsAhead,
    titular,
    scenario,
  });
  const nwQs = new URLSearchParams();
  if (creditCardId && creditCardId !== "all") {
    projQs.set("credit_card_id", creditCardId);
    nwQs.set("credit_card_id", creditCardId);
  }
  const nwUrl = nwQs.toString() ? `/api/analytics/net-worth?${nwQs}` : "/api/analytics/net-worth";
  let data, nw;
  try {
    [data, nw] = await Promise.all([
      api(`/api/projections?${projQs}`),
      api(nwUrl),
    ]);
  } catch (err) {
    toast(err.message || "Error al cargar proyecciones", true);
    return;
  }
  state.projections = data;
  state.netWorth = nw;

  const deltaBadge = document.getElementById("projScenarioDeltaBadge");
  if (deltaBadge && data.comparison) {
    const d = Number(data.comparison.delta_savings || 0);
    if (d !== 0) {
      deltaBadge.classList.remove("hidden");
      deltaBadge.className = `pill ${d > 0 ? "pill-ok" : "pill-warn"}`;
      deltaBadge.textContent = scenario === "plan"
        ? `Plan ahorra ${d > 0 ? "+" : "−"}${fmtCLP(Math.abs(d))} vs. histórico`
        : `Histórico: ${d > 0 ? "−" : "+"}${fmtCLP(Math.abs(d))} vs. tu Plan`;
    } else {
      deltaBadge.classList.add("hidden");
    }
  }

  renderNetWorth(nw);
  renderProjCreditCardsBreakdown(data.by_card || []);
  renderProjectionChart(data.months);
  renderFixedItems(data.fixed_expenses || [], data.active_fixed_total || 0, "fixedExpensesList", "fixedTotalSub");
  renderFixedItems(data.variable_expenses || [], data.active_variable_total || 0, "variableExpensesList", "variableTotalSub");
  renderFixedItems(data.fixed_incomes || [], data.active_fixed_income_total || 0, "fixedIncomesList", "fixedIncomeTotalSub");
  renderThirdPartySummary(data.third_party_summary || [], data.reference_cycle, data.months?.[0]?.month || null);
  populateThirdPartySuggestions(data.active_plans || []);
  renderProjectionMonthCards(data.months);
  renderActivePlans(data.active_plans, data.total_active_interest || 0);
  if (state.selectedProjMonth) {
    selectProjMonth(state.selectedProjMonth);
  }
}

function renderNetWorth(nw) {
  const wrap = document.getElementById("netWorthSummary");
  const subEl = document.getElementById("netWorthSub");
  if (!wrap || !nw) return;
  const a = nw.assets || {};
  const l = nw.liabilities || {};
  const efMonths = Number(nw.emergency_months || 0);
  const efTarget = Number(nw.emergency_target_months || 6);
  const efPct = Math.min(Math.round((efMonths / Math.max(efTarget, 1)) * 100), 100);
  const efColor = efMonths >= efTarget ? "#059669" : efMonths >= 3 ? "#d97706" : "#e11d48";

  if (subEl) {
    subEl.textContent = `Gasto base mensual (Fijos + Variables Plan): ${fmtCLP(nw.monthly_base_burn)} · Meta Fondo Emergencia (${efTarget}m): ${fmtCLP(nw.emergency_target_amount)}`;
  }

  wrap.innerHTML = `
    <div class="closing-box" style="background:#f0fdf4;border:1px solid #bbf7d0;">
      <div class="closing-box-label" style="color:#166534;">Activos Líquidos</div>
      <div class="closing-box-val" style="color:#059669;">${fmtCLP(a.liquid_cash || 0)}</div>
      <div class="closing-box-sub" style="color:#15803d;">Débito ${fmtCLP(a.debit_balance)} · MP ${fmtCLP(a.mercado_pago_balance)} · Fintual ${fmtCLP(a.fintual_balance)}${(a.cash_balance || 0) !== 0 ? ` · Efec. ${fmtCLP(a.cash_balance)}` : ""}</div>
    </div>
    <div class="closing-box" style="background:#fff1f2;border:1px solid #fecdd3;">
      <div class="closing-box-label" style="color:#9f1239;">Pasivos Tarjetas</div>
      <div class="closing-box-val" style="color:#be123c;">−${fmtCLP(l.total_liabilities || 0)}</div>
      <div class="closing-box-sub" style="color:#be123c;">Propias ${fmtCLP(l.own_installments_debt)}${(l.third_party_installments_debt || 0) > 0 ? ` · Terceros ${fmtCLP(l.third_party_installments_debt)}` : ""} · Ciclo 1c ${fmtCLP(l.cmr_current_1c)}</div>
      ${(l.by_card || []).length > 1
        ? `<div class="nw-card-breakdown">${l.by_card.map((c) => `
            <div class="nw-card-row">
              <span><i class="cc-dot" style="background:${esc(c.color || "#64748b")}"></i>${esc(c.last4 ? `${c.name} #${c.last4}` : c.name)}</span>
              <strong>${fmtCLP(c.used_limit || 0)}</strong>
            </div>`).join("")}</div>`
        : ""}
    </div>
    <div class="closing-box" style="background:#eff6ff;border:1px solid #bfdbfe;">
      <div class="closing-box-label" style="color:#1e40af;">Patrimonio Neto</div>
      <div class="closing-box-val" style="color:${nw.net_worth >= 0 ? "#0284c7" : "#be123c"};">${nw.net_worth >= 0 ? "" : "−"}${fmtCLP(Math.abs(nw.net_worth))}</div>
      <div class="closing-box-sub" style="color:#1d4ed8;">Líquido − deuda propia CMR (terceros ${fmtCLP(a.third_party_receivable || 0)} se compensa)</div>
    </div>
    <div class="closing-box closing-box-net" style="background:#f8fafc;border:1px solid #e2e8f0;">
      <div class="closing-box-label" style="color:#334155;">Fondo de Emergencia</div>
      <div class="closing-box-val" style="color:${efColor};">${efMonths.toFixed(1)} <span style="font-size:13px;font-weight:600;color:#64748b;">/ ${efTarget} meses</span></div>
      <div class="progress-track" style="margin-top:6px;">
        <div class="progress-fill" style="width:${efPct}%;background:${efColor}"></div>
      </div>
      <div class="closing-box-sub" style="color:#64748b;">${efPct}% de tu colchón objetivo en activos líquidos</div>
    </div>
  `;
}

function renderProjCreditCardsBreakdown(byCard) {
  const el = document.getElementById("projCreditCardsBreakdown");
  if (!el) return;
  if (!Array.isArray(byCard) || byCard.length === 0) {
    el.classList.add("hidden");
    el.innerHTML = "";
    return;
  }
  el.classList.remove("hidden");
  el.innerHTML = byCard
    .map((c) => {
      const color = c.color || "#4f46e5";
      const pct = Number(c.utilization_pct || 0);
      const barColor = pct > 90 ? "#e11d48" : pct >= 70 ? "#f59e0b" : color;
      const limit = Number(c.credit_limit || 0);
      const used = Number(c.used_limit || 0);
      const titleLabel = c.last4 ? `${c.name} (#${c.last4})` : c.name;
      return `
        <div class="cc-breakdown-card" style="--cc-color:${esc(color)};cursor:default;">
          <div class="cc-breakdown-head">
            <div class="cc-breakdown-title">
              <span class="cc-dot" style="background:${esc(color)}"></span>
              <div>
                <div class="cc-name">${esc(titleLabel)}</div>
                ${c.bank ? `<div class="cc-bank">${esc(c.bank)}</div>` : ""}
              </div>
            </div>
            ${limit > 0 ? `<span class="pill ${pct > 90 ? "pill-over" : pct >= 70 ? "pill-warn" : "pill-info"}">${pct.toFixed(1)}%</span>` : ""}
          </div>
          ${limit > 0 ? `<div class="progress-track" style="margin:6px 0 8px;"><div class="progress-fill" style="width:${Math.min(pct, 100)}%;background:${barColor}"></div></div>` : ""}
          <div class="cc-breakdown-metrics">
            <div><span>Usado / Cupo</span><strong>${fmtCLP(used)}${limit > 0 ? ` / ${fmtCLP(limit)}` : ""}</strong></div>
            <div><span>Cuotas pend.</span><strong>${fmtCLP(c.installments_remaining || 0)}</strong></div>
            <div><span>Próx. ciclo</span><strong>${fmtCLP(c.next_cycle_installments || 0)}</strong></div>
            <div><span>Planes activos</span><strong>${c.active_plans_count || 0}</strong></div>
          </div>
        </div>
      `;
    })
    .join("");
}

const MONTH_SHORT = ["", "Ene", "Feb", "Mar", "Abr", "May", "Jun", "Jul", "Ago", "Sep", "Oct", "Nov", "Dic"];
const SEASON_PRESETS = [
  { value: "", label: "Todos" },
  { value: "7,8,9", label: "Jul-Sep" },
  { value: "6,7,8", label: "Jun-Ago" },
  { value: "9,12", label: "Sep, Dic" },
  { value: "1,2", label: "Ene-Feb" },
  { value: "12", label: "Dic" },
];

function formatActiveMonths(am) {
  if (!am) return "Todos";
  return am
    .split(",")
    .map((m) => MONTH_SHORT[Number(m.trim())] || m.trim())
    .join(", ");
}

function renderFixedItems(list, activeTotal, listElId, subElId) {
  const isVarPlan = listElId === "variableExpensesList" && state.projScenario !== "history";
  const isHistoryPreview = listElId === "variableExpensesList" && state.projScenario === "history";
  const el = document.getElementById(listElId);

  if (isVarPlan) {
    const catBudgets = (list || []).filter((f) => f.source === "category_budget");
    const extras = (list || []).filter((f) => f.source !== "category_budget");
    const baseCatTotal = catBudgets.reduce((s, f) => s + Number(f.amount || 0), 0);
    const activeSeasonalCount = extras.filter((f) => f.is_active && f.active_months).length;
    document.getElementById(subElId).textContent = activeSeasonalCount > 0
      ? `Base categorías: ${fmtCLP(activeTotal)} / mes (+ ${activeSeasonalCount} estacional${activeSeasonalCount === 1 ? "" : "es"})`
      : `Base categorías: ${fmtCLP(activeTotal)} / mes (sincronizado con Categorías)`;

    const expanded = Boolean(state.projVarCatsExpanded);
    const catRowsHtml = expanded
      ? `<div style="display:flex;flex-direction:column;gap:5px;margin-top:8px;padding-top:8px;border-top:1px dashed #cbd5e1;">
          ${catBudgets.map((c) => `
            <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;">
              <div style="display:flex;align-items:center;gap:6px;min-width:0;">
                <span class="dot" style="background:${c.color || "#64748b"};flex-shrink:0;"></span>
                <span style="font-size:12.5px;font-weight:600;color:#1e293b;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(c.name)}</span>
              </div>
              <input type="number" class="inline-input var-cat-budget" data-cat-id="${c.category_id}" value="${c.amount}" min="0" step="1000" style="width:96px;text-align:right;font-size:12.5px;" />
            </div>
          `).join("")}
        </div>`
      : "";

    const baseCardHtml = `
      <div class="top-item" style="flex-direction:column;align-items:stretch;padding:9px 11px;background:#f8fafc;border:1px solid #cbd5e1;">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;">
          <div style="min-width:0;">
            <div style="font-size:12.5px;font-weight:700;color:#0f172a;">Presupuestos base (${catBudgets.length} categorías)</div>
            <div style="font-size:11px;color:#64748b;">Fuente única: editar aquí actualiza también el Resumen</div>
          </div>
          <div style="display:flex;align-items:center;gap:8px;">
            <strong style="color:#0f766e;font-size:13.5px;">${fmtCLP(baseCatTotal)}</strong>
            <button type="button" id="toggleProjVarCatsBtn" class="btn btn-secondary btn-sm btn-quick-inline">${expanded ? "Ocultar ▴" : "Editar ▾"}</button>
          </div>
        </div>
        ${catRowsHtml}
      </div>
    `;

    const extrasHtml = extras.length > 0
      ? extras.map((f) => {
          const am = f.active_months || "";
          const hasPreset = SEASON_PRESETS.some((p) => p.value === am);
          const opts = SEASON_PRESETS.map(
            (p) => `<option value="${p.value}" ${am === p.value ? "selected" : ""}>${p.label}</option>`
          ).join("") + (hasPreset ? "" : `<option value="${esc(am)}" selected>${esc(formatActiveMonths(am))}</option>`);
          return `
            <div class="top-item fx-row" data-fx-id="${f.id}" style="padding:7px 10px;">
              <label class="checkbox-label" style="flex:1;min-width:0;align-items:flex-start;">
                <input type="checkbox" class="fx-toggle" ${f.is_active ? "checked" : ""} style="margin-top:2px;" />
                <div style="display:flex;flex-direction:column;min-width:0;margin-left:4px;">
                  <span class="item-label-text" style="font-weight:600;${f.is_active ? "" : "text-decoration:line-through;color:#94a3b8;"}">${esc(f.name)}</span>
                  ${f.notes ? `<span style="font-size:10.5px;color:#64748b;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(f.notes)}</span>` : ""}
                </div>
              </label>
              <div class="item-controls">
                <select class="inline-input fx-months" title="Meses activos" style="width:76px;font-size:11px;padding:3px 4px;${am ? "background:#fff1f2;color:#be123c;border-color:#fda4af;" : ""}">${opts}</select>
                <input type="number" class="inline-input fx-amount" value="${f.amount}" min="0" step="1" style="width:92px;text-align:right;" />
                <button type="button" class="btn-danger-ghost fx-del" title="Eliminar">✕</button>
              </div>
            </div>
          `;
        }).join("")
      : `<p class="card-sub" style="margin:4px 2px;">Sin extras estacionales agregados.</p>`;

    el.innerHTML = baseCardHtml + extrasHtml;

    document.getElementById("toggleProjVarCatsBtn")?.addEventListener("click", () => {
      state.projVarCatsExpanded = !state.projVarCatsExpanded;
      renderFixedItems(list, activeTotal, listElId, subElId);
    });

    el.querySelectorAll(".var-cat-budget").forEach((inp) => {
      inp.addEventListener("change", async (e) => {
        const cid = Number(inp.dataset.catId);
        const val = Math.max(0, Math.round(Number(e.target.value || 0)));
        await api(`/api/categories/${cid}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ monthly_budget: val }),
        });
        toast("Presupuesto base actualizado (Resumen y Proyección)");
        await Promise.all([loadCategories(), loadCreditCards()]);
        loadProjections();
      });
    });

    el.querySelectorAll("[data-fx-id]").forEach((row) => {
      const id = Number(row.dataset.fxId);
      row.querySelector(".fx-toggle").addEventListener("change", async (e) => {
        await api(`/api/fixed-expenses/${id}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ is_active: e.target.checked }),
        });
        loadProjections();
      });
      row.querySelector(".fx-months").addEventListener("change", async (e) => {
        await api(`/api/fixed-expenses/${id}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ active_months: e.target.value || null }),
        });
        toast("Meses actualizados");
        loadProjections();
      });
      row.querySelector(".fx-amount").addEventListener("change", async (e) => {
        await api(`/api/fixed-expenses/${id}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ amount: Number(e.target.value || 0) }),
        });
        toast("Monto actualizado");
        loadProjections();
      });
      row.querySelector(".fx-del").addEventListener("click", async () => {
        await api(`/api/fixed-expenses/${id}`, { method: "DELETE" });
        toast("Extra eliminado");
        loadProjections();
      });
    });
    return;
  }

  const hasSeasonal = (list || []).some((f) => f.is_active && f.active_months);
  document.getElementById(subElId).textContent = isHistoryPreview
    ? `Vista Histórico Real: ${fmtCLP(activeTotal)} / mes (solo lectura; cambia a Plan Ahorro para editar)`
    : hasSeasonal
      ? `Base: ${fmtCLP(activeTotal)} / mes (+ estacionales)`
      : `Activos: ${fmtCLP(activeTotal)} / mes`;
  if (!list || list.length === 0) {
    el.innerHTML = `<p class="card-sub">No hay ítems configurados.</p>`;
    return;
  }
  el.innerHTML = list
    .map((f) => {
      const am = f.active_months || "";
      if (f.id == null) {
        return `
        <div class="top-item fx-row" style="padding:7px 10px;opacity:0.92;">
          <div style="display:flex;flex-direction:column;min-width:0;">
            <span class="item-label-text" style="font-weight:600;">${esc(f.name)}${am ? ` <span class="pill" style="background:#fff1f2;color:#be123c;font-size:10px;padding:1px 6px;">${esc(formatActiveMonths(am))}</span>` : ""}</span>
            ${f.notes ? `<span style="font-size:10.5px;color:#64748b;">${esc(f.notes)}</span>` : ""}
          </div>
          <strong style="color:#0f172a;white-space:nowrap;">${fmtCLP(f.amount)}</strong>
        </div>
        `;
      }
      const hasPreset = SEASON_PRESETS.some((p) => p.value === am);
      const opts = SEASON_PRESETS.map(
        (p) => `<option value="${p.value}" ${am === p.value ? "selected" : ""}>${p.label}</option>`
      ).join("") + (hasPreset ? "" : `<option value="${esc(am)}" selected>${esc(formatActiveMonths(am))}</option>`);
      return `
      <div class="top-item fx-row" data-fx-id="${f.id}" style="padding:7px 10px;">
        <label class="checkbox-label" style="flex:1;min-width:0;align-items:flex-start;">
          <input type="checkbox" class="fx-toggle" ${f.is_active ? "checked" : ""} style="margin-top:2px;" />
          <div style="display:flex;flex-direction:column;min-width:0;margin-left:4px;">
            <span class="item-label-text" style="font-weight:600;${f.is_active ? "" : "text-decoration:line-through;color:#94a3b8;"}">${esc(f.name)}</span>
            ${f.notes ? `<span style="font-size:10.5px;color:#64748b;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(f.notes)}</span>` : ""}
          </div>
        </label>
        <div class="item-controls">
          <select class="inline-input fx-months" title="Meses activos" style="width:76px;font-size:11px;padding:3px 4px;${am ? "background:#fff1f2;color:#be123c;border-color:#fda4af;" : ""}">${opts}</select>
          <input type="number" class="inline-input fx-amount" value="${f.amount}" min="0" step="1" style="width:92px;text-align:right;" />
          <button type="button" class="btn-danger-ghost fx-del" title="Eliminar">✕</button>
        </div>
      </div>
    `;
    })
    .join("");

  el.querySelectorAll("[data-fx-id]").forEach((row) => {
    const id = Number(row.dataset.fxId);
    row.querySelector(".fx-toggle").addEventListener("change", async (e) => {
      await api(`/api/fixed-expenses/${id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ is_active: e.target.checked }),
      });
      loadProjections();
    });
    row.querySelector(".fx-months").addEventListener("change", async (e) => {
      await api(`/api/fixed-expenses/${id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ active_months: e.target.value || null }),
      });
      toast("Meses actualizados");
      loadProjections();
    });
    row.querySelector(".fx-amount").addEventListener("change", async (e) => {
      await api(`/api/fixed-expenses/${id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ amount: Number(e.target.value || 0) }),
      });
      toast("Monto actualizado");
      loadProjections();
    });
    row.querySelector(".fx-del").addEventListener("click", async () => {
      await api(`/api/fixed-expenses/${id}`, { method: "DELETE" });
      toast("Ítem eliminado");
      loadProjections();
    });
  });
}

function renderProjectionChart(months) {
  const container = document.getElementById("projChartContainer");
  if (!months || months.length === 0) {
    container.innerHTML = `<p class="card-sub">No hay datos para proyectar.</p>`;
    return;
  }

  // 1. Calculate cumulative savings and executive KPIs
  let cumSavings = 0;
  const cumSavingsArr = [];
  let maxDrop = 0;
  let reliefMonth = "—";
  let reliefDropAmt = 0;

  months.forEach((m, i) => {
    const bal = Number(m.projected_balance || 0);
    cumSavings += bal;
    cumSavingsArr.push(cumSavings);
    if (i > 0) {
      const prevCmr = Number(months[i - 1].cmr_total || 0);
      const curCmr = Number(m.cmr_total || 0);
      const drop = prevCmr - curCmr;
      if (drop > maxDrop) {
        maxDrop = drop;
        reliefMonth = m.month;
        reliefDropAmt = drop;
      }
    }
  });

  const avgBal = Math.round(cumSavings / months.length);
  const startCmr = Number(months[0]?.cmr_total || 0);
  const endCmr = Number(months[months.length - 1]?.cmr_total || 0);
  const totalCmrDrop = Math.max(0, startCmr - endCmr);

  // Update executive KPI cards
  const elTotalSavings = document.getElementById("projKpiTotalSavings");
  if (elTotalSavings) {
    elTotalSavings.textContent = (cumSavings >= 0 ? "+" : "") + fmtCLP(cumSavings);
    elTotalSavings.style.color = cumSavings >= 0 ? "#059669" : "#e11d48";
  }
  const elTotalSavingsSub = document.getElementById("projKpiTotalSavingsSub");
  if (elTotalSavingsSub) {
    elTotalSavingsSub.textContent = `Acumulado en ${months.length} meses`;
  }
  const elAvgBal = document.getElementById("projKpiAvgBalance");
  if (elAvgBal) {
    elAvgBal.textContent = (avgBal >= 0 ? "+" : "") + fmtCLP(avgBal);
    elAvgBal.style.color = avgBal >= 0 ? "#0284c7" : "#e11d48";
  }
  const elRelief = document.getElementById("projKpiReliefMonth");
  if (elRelief) {
    elRelief.textContent = reliefMonth !== "—" ? fmtMonth(reliefMonth) : "—";
  }
  const elReliefSub = document.getElementById("projKpiReliefSub");
  if (elReliefSub) {
    elReliefSub.textContent = reliefDropAmt > 0 ? `Cuotas bajan en ${fmtCLP(reliefDropAmt)}` : "Sin bajas pronunciadas";
  }
  const elCuotasEnd = document.getElementById("projKpiCuotasEnd");
  if (elCuotasEnd) {
    elCuotasEnd.textContent = totalCmrDrop > 0 ? `-${fmtCLP(totalCmrDrop)} / mes` : fmtCLP(endCmr);
    elCuotasEnd.style.color = totalCmrDrop > 0 ? "#7c3aed" : "#64748b";
  }
  const elCuotasEndSub = document.getElementById("projKpiCuotasEndSub");
  if (elCuotasEndSub) {
    elCuotasEndSub.textContent = totalCmrDrop > 0 ? `Bajan de ${fmtCLP(startCmr)} a ${fmtCLP(endCmr)}` : `Cuota final: ${fmtCLP(endCmr)}`;
  }

  // 2. Chart geometry and scaling
  const w = 780;
  const h = 280;
  const padL = 68;
  const padR = 68;
  const padT = 32;
  const padB = 40;
  const chartW = w - padL - padR;
  const chartH = h - padT - padB;

  // Left axis (Saldo Libre & Cuotas CMR)
  const maxLeft = Math.max(
    ...months.map((m) => Math.max(Math.abs(Number(m.projected_balance || 0)), Number(m.cmr_total || 0))),
    100000
  ) * 1.25;

  // Right axis (Ahorro Acumulado)
  const maxRight = Math.max(...cumSavingsArr.map((v) => Math.abs(v)), 100000) * 1.15;

  const step = chartW / months.length;
  const bw = Math.min(34, step * 0.52);

  // Left grid lines and tick labels
  const grid = [0, 0.25, 0.5, 0.75, 1].map((t) => {
    const y = padT + chartH * (1 - t);
    const leftVal = Math.round(maxLeft * t);
    const rightVal = Math.round(maxRight * t);
    const leftText = leftVal >= 1000000 ? (leftVal / 1000000).toFixed(1) + "M" : Math.round(leftVal / 1000) + "k";
    const rightText = rightVal >= 1000000 ? (rightVal / 1000000).toFixed(1) + "M" : Math.round(rightVal / 1000) + "k";
    return `
      <line x1="${padL}" y1="${y}" x2="${w - padR}" y2="${y}" stroke="#f1f5f9" stroke-width="1" />
      <text x="${padL - 8}" y="${y + 4}" text-anchor="end" font-size="10.5" fill="#10b981" font-weight="500">${leftText}</text>
      <text x="${w - padR + 8}" y="${y + 4}" text-anchor="start" font-size="10.5" fill="#0284c7" font-weight="500">${rightText}</text>
    `;
  }).join("");

  // Axes headers
  const axisHeaders = `
    <text x="${padL - 4}" y="${padT - 12}" text-anchor="end" font-size="10" fill="#059669" font-weight="600">Saldo / Cuotas</text>
    <text x="${w - padR + 4}" y="${padT - 12}" text-anchor="start" font-size="10" fill="#0284c7" font-weight="600">Ahorro Acum.</text>
  `;

  // Bars and points calculation
  const cmrPoints = [];
  const cumPoints = [];

  const bars = months.map((m, i) => {
    const cx = padL + i * step + step / 2;
    const bal = Number(m.projected_balance || 0);
    const cmr = Number(m.cmr_total || 0);
    const cum = cumSavingsArr[i];

    const barH = Math.max(2, (Math.abs(bal) / maxLeft) * chartH);
    const barY = padT + chartH - barH;
    const barX = cx - bw / 2;
    const isPos = bal >= 0;
    const barColor = isPos ? "#10b981" : "#ef4444";

    const cmrY = padT + chartH - (cmr / maxLeft) * chartH;
    cmrPoints.push({ x: cx, y: cmrY, val: cmr });

    const cumY = padT + chartH - (cum / maxRight) * chartH;
    cumPoints.push({ x: cx, y: cumY, val: cum });

    const valLabel = Math.abs(bal) >= 1000000
      ? (bal / 1000000).toFixed(1) + "M"
      : Math.round(bal / 1000) + "k";

    return `
      <g class="proj-col" data-m="${m.month}" data-bal="${bal}" data-cmr="${cmr}" data-cum="${cum}" data-inc="${m.total_income || 0}" data-fijos="${m.fixed_total || 0}" data-var="${m.variable_total || 0}" style="cursor:pointer">
        <!-- Transparent hover zone -->
        <rect x="${padL + i * step}" y="${padT}" width="${step}" height="${chartH}" fill="transparent" />
        <!-- Bar: Saldo Libre -->
        <rect x="${barX}" y="${barY}" width="${bw}" height="${barH}" rx="3" fill="${barColor}" opacity="0.88" />
        <!-- Label above bar -->
        <text x="${cx}" y="${Math.max(padT + 12, barY - 5)}" text-anchor="middle" font-size="10" fill="${isPos ? "#047857" : "#be123c"}" font-weight="600">${valLabel}</text>
        <!-- X-axis Month Label -->
        <text x="${cx}" y="${h - 14}" text-anchor="middle" font-size="11" fill="#475569" font-weight="${state.selectedProjMonth === m.month ? "700" : "500"}">${fmtMonth(m.month).slice(0, 3)}</text>
        <text x="${cx}" y="${h - 2}" text-anchor="middle" font-size="9" fill="#94a3b8">${m.month.slice(2, 4)}</text>
      </g>
    `;
  }).join("");

  // Build SVG polyline/path for Cuotas CMR
  const cmrPathD = cmrPoints.map((p, i) => `${i === 0 ? "M" : "L"} ${p.x.toFixed(1)} ${p.y.toFixed(1)}`).join(" ");
  const cmrDots = cmrPoints.map((p) => `<circle cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="3.5" fill="#8b5cf6" stroke="#ffffff" stroke-width="1.5" />`).join("");

  // Build SVG polyline/path for Ahorro Acumulado
  const cumPathD = cumPoints.map((p, i) => `${i === 0 ? "M" : "L"} ${p.x.toFixed(1)} ${p.y.toFixed(1)}`).join(" ");
  const cumDots = cumPoints.map((p) => `<circle cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="4" fill="#0284c7" stroke="#ffffff" stroke-width="1.5" />`).join("");

  const linesSvg = `
    <!-- Line: Cuotas CMR -->
    <path d="${cmrPathD}" fill="none" stroke="#8b5cf6" stroke-width="2.5" stroke-dasharray="4 3" opacity="0.9" />
    ${cmrDots}
    <!-- Line: Ahorro Acumulado -->
    <path d="${cumPathD}" fill="none" stroke="#0284c7" stroke-width="3" opacity="0.95" />
    ${cumDots}
  `;

  container.innerHTML = `
    <svg class="chart-svg chart-svg-wide" viewBox="0 0 ${w} ${h}" style="width:100%;height:auto;max-height:300px">
      ${grid}
      ${axisHeaders}
      ${bars}
      ${linesSvg}
    </svg>
  `;

  // Attach interactive tooltip and click handlers
  container.querySelectorAll(".proj-col").forEach((col) => {
    col.addEventListener("mousemove", (e) => {
      const d = col.dataset;
      const bal = Number(d.bal);
      const cmr = Number(d.cmr);
      const cum = Number(d.cum);
      const inc = Number(d.inc);
      const fijos = Number(d.fijos);
      const vars = Number(d.var);
      showTooltip(
        e,
        `<strong>${fmtMonth(d.m)}</strong><br>
        <span style="color:#6ee7b7">● Saldo Libre Mensual: <strong>${bal >= 0 ? "+" : ""}${fmtCLP(bal)}</strong></span><br>
        <span style="color:#7dd3fc">● Ahorro Acumulado: <strong>${fmtCLP(cum)}</strong></span><br>
        <span style="color:#c4b5fd">● Cuotas CMR Activas: <strong>${fmtCLP(cmr)}</strong></span><br>
        <div style="font-size:11px;color:#94a3b8;margin-top:4px;border-top:1px solid #334155;padding-top:4px;">
          Ingresos (+${fmtCLP(inc)}) · Fijos (-${fmtCLP(fijos)}) · Vars (-${fmtCLP(vars)})
        </div>`
      );
    });
    col.addEventListener("mouseleave", hideTooltip);
    col.addEventListener("click", () => selectProjMonth(col.dataset.m));
  });
}

const GENERIC_THIRD_PARTY_NAMES = new Set(["", "avance por cobrar", "por cobrar"]);

function isGenericThirdPartyName(name) {
  return GENERIC_THIRD_PARTY_NAMES.has((name || "").trim().toLowerCase());
}

function populateThirdPartySuggestions(plans) {
  const dl = document.getElementById("thirdPartySuggestions");
  if (!dl) return;
  const seen = new Map();
  (plans || []).forEach((p) => {
    const raw = (p.third_party_name || "").trim();
    if (raw && !isGenericThirdPartyName(raw)) {
      const k = raw.toLowerCase();
      if (!seen.has(k)) seen.set(k, raw);
    }
  });
  dl.innerHTML = Array.from(seen.values())
    .sort((a, b) => a.localeCompare(b, "es"))
    .map((name) => `<option value="${esc(name)}"></option>`)
    .join("");
}

function renderThirdPartySummary(list, refCycle = null, nextCycle = null) {
  const el = document.getElementById("thirdPartySummaryList");
  const subEl = document.getElementById("thirdPartySummarySub");
  if (!el) return;
  if (!list || list.length === 0) {
    if (subEl) subEl.textContent = "Sin cuotas de terceros activas";
    el.innerHTML = `<p class="card-sub">No hay cuotas de terceros marcadas aún. Marca cualquier avance/compra como <strong>Terceros</strong> en Compras Activas en Cuotas o en Movimientos.</p>`;
    return;
  }

  const totalCur = list.reduce((s, tp) => s + Number(tp.current_cycle_amount || 0), 0);
  const totalRem = list.reduce((s, tp) => s + Number(tp.total_remaining || 0), 0);
  const unassignedCount = list
    .filter((tp) => tp.is_unassigned)
    .reduce((s, tp) => s + Number(tp.count || 0), 0);

  if (subEl) {
    const refLbl = refCycle ? fmtMonth(refCycle) : "Ciclo actual";
    const warnTxt = unassignedCount > 0 ? ` · ${unassignedCount} sin asignar nombre` : "";
    subEl.textContent = `${refLbl}: ${fmtCLP(totalCur)} · Total restante: ${fmtCLP(totalRem)}${warnTxt}`;
  }

  el.innerHTML = list
    .map((tp) => {
      const isSelected =
        state.activePlansPerson &&
        state.activePlansPerson.toLowerCase() === (tp.name || "").toLowerCase();
      const refLbl = refCycle ? fmtMonth(refCycle) : "Actual";
      const nextDiff =
        nextCycle && Number(tp.next_cycle_amount || 0) !== Number(tp.current_cycle_amount || 0)
          ? ` · Próx. ${fmtMonth(nextCycle)}: <strong>${fmtCLP(tp.next_cycle_amount || 0)}</strong>`
          : "";
      const endTxt = tp.end_month ? ` · Hasta ${fmtMonth(tp.end_month)}` : "";
      const badge = tp.is_unassigned
        ? ` <span class="pill pill-warn" style="font-size:10px;padding:1px 6px;">Sin asignar</span>`
        : "";
      return `
      <div class="top-item tp-summary-row" data-tp-name="${esc(tp.name)}" style="cursor:pointer;${isSelected ? "background:#f0fdfa;border-color:#5eead4;" : ""}" title="Haz clic para filtrar sus cuotas abajo">
        <div style="min-width:0;">
          <div class="top-item-title">${esc(tp.name)}${badge}</div>
          <div class="top-item-meta">${tp.count} plan${tp.count === 1 ? "" : "es"} · ${refLbl}: <strong>${fmtCLP(tp.current_cycle_amount || 0)}</strong>${nextDiff}${endTxt}</div>
        </div>
        <div style="text-align:right;white-space:nowrap;">
          <div class="top-item-amount" style="color:#0f766e">${fmtCLP(tp.total_remaining)}</div>
          <div style="font-size:11px;color:#64748b;">por cobrar</div>
        </div>
      </div>
    `;
    })
    .join("");

  el.querySelectorAll(".tp-summary-row").forEach((row) => {
    row.addEventListener("click", () => {
      const clickedName = row.dataset.tpName;
      if (state.activePlansPerson && state.activePlansPerson.toLowerCase() === clickedName.toLowerCase()) {
        state.activePlansPerson = null;
      } else {
        state.activePlansPerson = clickedName;
        state.activePlansFilter = "terceros";
        syncActivePlansFilterButtons();
      }
      renderThirdPartySummary(
        state.projections?.third_party_summary || [],
        state.projections?.reference_cycle || null,
        state.projections?.months?.[0]?.month || null
      );
      renderActivePlans(state.projections?.active_plans || [], state.projections?.total_active_interest || 0);
      if (state.activePlansPerson) {
        document.getElementById("activePlansCard")?.scrollIntoView({ behavior: "smooth", block: "nearest" });
      }
    });
  });
}

function renderProjectionMonthCards(months) {
  const grid = document.getElementById("projMonthsCards");
  grid.innerHTML = months
    .map(
      (m) => `
      <div class="proj-month-card ${state.selectedProjMonth === m.month ? "selected" : ""}" data-m="${m.month}">
        <div class="proj-month-title">
          <span>${fmtMonth(m.month)}</span>
          ${m.is_current_cycle ? `<span class="pill pill-info">Actual</span>` : ""}
        </div>
        <div class="proj-line"><span>Cuotas Propias CMR</span><span style="color:#4f46e5;font-weight:600">${fmtCLP(m.own_total || 0)}</span></div>
        ${(m.third_party_total || 0) > 0 ? `<div class="proj-line"><span>Terceros (Pass-through)</span><span style="color:#64748b;font-weight:500">${fmtCLP(m.third_party_total)}</span></div>` : ""}
        <div class="proj-line"><span>Gastos Fijos</span><span style="color:#d97706;font-weight:600">${fmtCLP(m.fixed_total || 0)}</span></div>
        <div class="proj-line"><span>Variables Est.</span><span style="color:#e11d48;font-weight:600">${fmtCLP(m.variable_total || 0)}</span></div>
        <div class="proj-line" style="align-items:center;">
          <span>Ingreso Pareja / Extra</span>
          <input type="number" class="inline-input partner-inc-input" data-m="${m.month}" value="${m.partner_income ?? 300000}" min="0" step="1" style="width:90px;text-align:right;font-size:12px;padding:2px 4px;color:#059669;font-weight:600;" title="Editar ingreso pareja / extra para ${fmtMonth(m.month)}" />
        </div>
        <div class="proj-line"><span>Ingresos Propios</span><span style="color:#059669;font-weight:600">+${fmtCLP(m.total_income ?? 0)}</span></div>
        <div class="proj-line"><span>Saldo sin variables</span><span style="color:${(m.projected_balance_no_vars ?? 0) >= 0 ? "#0f766e" : "#e11d48"};font-weight:600">${(m.projected_balance_no_vars ?? 0) >= 0 ? "+" : ""}${fmtCLP(m.projected_balance_no_vars ?? 0)}</span></div>
        <div class="proj-line"><span>Saldo / día (${m.days_in_month || 30}d)</span><span style="color:${(m.daily_balance_no_vars ?? 0) >= 0 ? "#0284c7" : "#e11d48"};font-weight:600">${(m.daily_balance_no_vars ?? 0) >= 0 ? "+" : ""}${fmtCLP(m.daily_balance_no_vars ?? 0)}</span></div>
        <div class="proj-line total"><span>Saldo Proyectado</span><span style="color:${(m.projected_balance ?? 0) >= 0 ? "#059669" : "#e11d48"}">${(m.projected_balance ?? 0) >= 0 ? "+" : ""}${fmtCLP(m.projected_balance ?? 0)}</span></div>
      </div>
    `
    )
    .join("");

  grid.querySelectorAll(".partner-inc-input").forEach((inp) => {
    inp.addEventListener("click", (e) => e.stopPropagation());
    inp.addEventListener("change", async (e) => {
      e.stopPropagation();
      const ym = inp.dataset.m;
      const val = Number(inp.value || 0);
      await api(`/api/projections/partner-income/${ym}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ amount: val }),
      });
      toast(`Ingreso pareja / extra actualizado (${fmtMonth(ym)})`);
      loadProjections();
    });
  });

  grid.querySelectorAll(".proj-month-card").forEach((c) => {
    c.addEventListener("click", () => selectProjMonth(c.dataset.m));
  });
}

function appliesToMonth(item, ym) {
  if (!item || !item.is_active) return false;
  const am = (item.active_months || "").trim();
  if (!am) return true;
  const calMonth = String(Number(ym.split("-")[1]));
  return am
    .split(",")
    .map((p) => p.trim())
    .includes(calMonth);
}

function renderDetailMiniList(title, color, total, rowsHtml, emptyText) {
  return `
    <div style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:10px;padding:12px;">
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;border-bottom:1px solid #e2e8f0;padding-bottom:6px;">
        <span style="font-weight:700;font-size:13px;color:#0f172a;">${title}</span>
        <span style="font-weight:700;font-size:13px;color:${color};">${fmtCLP(total)}</span>
      </div>
      ${
        rowsHtml
          ? `<div style="display:flex;flex-direction:column;gap:4px;font-size:12.5px;">${rowsHtml}</div>`
          : `<p class="card-sub" style="margin:0;">${emptyText}</p>`
      }
    </div>
  `;
}

function selectProjMonth(ym) {
  state.selectedProjMonth = ym;
  renderProjectionMonthCards(state.projections.months);
  const bucket = state.projections.months.find((m) => m.month === ym);
  const detail = document.getElementById("projMonthDetail");
  if (!bucket) {
    detail.classList.add("hidden");
    return;
  }
  detail.classList.remove("hidden");

  const fixedActive = (state.projections.fixed_expenses || []).filter((f) => appliesToMonth(f, ym));
  const varActive = (state.projections.variable_expenses || []).filter((f) => appliesToMonth(f, ym));
  const incActive = (state.projections.fixed_incomes || []).filter((f) => appliesToMonth(f, ym));
  const bal = bucket.projected_balance ?? 0;

  const renderFxRow = (f, color) => `
    <div style="display:flex;justify-content:space-between;gap:8px;align-items:center;">
      <span style="color:#334155;">${esc(f.name)}${
        f.active_months
          ? ` <span class="pill" style="background:#fff1f2;color:#be123c;font-size:10px;padding:1px 6px;">${esc(formatActiveMonths(f.active_months))}</span>`
          : ""
      }</span>
      <span style="font-weight:600;color:${color};white-space:nowrap;">${fmtCLP(f.amount)}</span>
    </div>
  `;

  const incomeRows = [
    ...incActive.map((f) => renderFxRow(f, "#059669")),
    bucket.partner_income > 0
      ? `<div style="display:flex;justify-content:space-between;gap:8px;align-items:center;">
           <span style="color:#334155;">Ingreso Pareja / Extra (${fmtMonth(ym)})</span>
           <span style="font-weight:600;color:#059669;white-space:nowrap;">${fmtCLP(bucket.partner_income)}</span>
         </div>`
      : "",
  ]
    .filter(Boolean)
    .join("");

  const fixedRows = fixedActive.map((f) => renderFxRow(f, "#d97706")).join("");
  const varRows = varActive.map((f) => renderFxRow(f, "#e11d48")).join("");

  const cmrSection =
    bucket.items && bucket.items.length > 0
      ? `
      <h4 style="margin:14px 0 8px">Cuotas CMR en ${fmtMonth(ym)} (${bucket.items.length})</h4>
      <div class="table-scroll">
        <table class="data-table compact table-proj-detail">
          <thead>
            <tr>
              <th>Compra</th>
              <th>Tipo</th>
              <th>Categoría / Tercero</th>
              <th class="num">Cuota</th>
              <th class="num">Valor</th>
            </tr>
          </thead>
          <tbody>
            ${bucket.items
              .map(
                (it) => `
                <tr>
                  <td data-label="Compra"><strong>${esc(it.description)}</strong> <span style="color:#64748b">(${it.purchase_date})</span>${it.credit_card_name ? ` <span class="cc-badge"><i class="cc-dot" style="background:${esc(it.credit_card_color || "#64748b")}"></i>${esc(it.credit_card_last4 ? `${it.credit_card_name} #${it.credit_card_last4}` : it.credit_card_name)}</span>` : ""}</td>
                  <td data-label="Tipo"><span class="pill ${it.tx_type === "terceros" ? "pill-teal" : "pill-info"}">${it.tx_type === "terceros" ? "Terceros" : "Propio"}</span></td>
                  <td data-label="Categoría / Tercero">${it.tx_type === "terceros" ? esc(it.third_party_name || "Por cobrar") : esc(it.category_name || "Sin categorizar")}</td>
                  <td class="num" data-label="Cuota">${it.cuota_actual_en_mes} / ${it.cuotas_pendientes_base}</td>
                  <td class="num" data-label="Valor"><strong>${fmtCLP(it.valor_cuota)}</strong></td>
                </tr>
              `
              )
              .join("")}
          </tbody>
        </table>
      </div>
    `
      : `<p class="card-sub" style="margin:12px 0 0;">Sin cuotas CMR programadas para ${fmtMonth(ym)}.</p>`;

  detail.innerHTML = `
    <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:12px;">
      <h4 style="margin:0;">Resumen detallado — ${fmtMonth(ym)}</h4>
      <span class="pill" style="background:${bal >= 0 ? "#ecfdf5" : "#fff1f2"};color:${bal >= 0 ? "#047857" : "#be123c"};font-weight:700;">
        Saldo proyectado: ${bal >= 0 ? "+" : ""}${fmtCLP(bal)}
      </span>
    </div>

    <div class="proj-detail-kpis">
      <div style="background:#f0fdf4;border:1px solid #bbf7d0;border-radius:8px;padding:10px;">
        <div style="font-size:11.5px;color:#166534;">Total Ingresos</div>
        <div style="font-size:16px;font-weight:700;color:#059669;">+${fmtCLP(bucket.total_income ?? 0)}</div>
      </div>
      <div style="background:#fff7ed;border:1px solid #fed7aa;border-radius:8px;padding:10px;">
        <div style="font-size:11.5px;color:#9a3412;">Total Gastos Propios</div>
        <div style="font-size:16px;font-weight:700;color:#c2410c;">-${fmtCLP(bucket.projected_total ?? 0)}</div>
      </div>
      <div style="background:#eef2ff;border:1px solid #c7d2fe;border-radius:8px;padding:10px;">
        <div style="font-size:11.5px;color:#3730a3;">Total a Pagar CMR</div>
        <div style="font-size:16px;font-weight:700;color:#4f46e5;">${fmtCLP(bucket.cmr_total ?? 0)}</div>
        <div style="font-size:11px;color:#64748b;">Propio ${fmtCLP(bucket.own_total ?? 0)} · Terc. ${fmtCLP(bucket.third_party_total ?? 0)}</div>
      </div>
      <div style="background:#f0fdfa;border:1px solid #99f6e4;border-radius:8px;padding:10px;">
        <div style="font-size:11.5px;color:#115e59;">Saldo sin variables</div>
        <div style="font-size:16px;font-weight:700;color:#0f766e;">${fmtCLP(bucket.projected_balance_no_vars ?? 0)}</div>
        <div style="font-size:11px;color:#0284c7;font-weight:600;">Por día (${bucket.days_in_month || 30}d): ${fmtCLP(bucket.daily_balance_no_vars ?? 0)}</div>
      </div>
    </div>

    <div class="proj-detail-lists">
      ${renderDetailMiniList("Ingresos del mes", "#059669", bucket.total_income ?? 0, incomeRows, "Sin ingresos registrados.")}
      ${renderDetailMiniList("Gastos Fijos del mes", "#d97706", bucket.fixed_total ?? 0, fixedRows, "Sin gastos fijos activos.")}
      ${renderDetailMiniList("Gastos Variables Est.", "#e11d48", bucket.variable_total ?? 0, varRows, "Sin gastos variables activos.")}
    </div>

    ${cmrSection}
  `;
}

function syncActivePlansFilterButtons() {
  document.getElementById("activePlansFilterToggle")?.querySelectorAll(".seg-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.val === state.activePlansFilter);
  });
}

function renderActivePlans(plans, totalActiveInterest = 0) {
  const tbody = document.getElementById("activePlansBody");
  const subEl = document.getElementById("activePlansSub");
  const chipEl = document.getElementById("activePlansPersonChip");
  const allPlans = plans || [];

  if (subEl) {
    const ownDebt = allPlans.filter((p) => p.tx_type !== "terceros").reduce((s, p) => s + p.valor_cuota * p.cuotas_pendientes, 0);
    const thirdDebt = allPlans.filter((p) => p.tx_type === "terceros").reduce((s, p) => s + p.valor_cuota * p.cuotas_pendientes, 0);
    const intNote = totalActiveInterest > 0
      ? ` · Intereses estimados en cuotas propias: ${fmtCLP(totalActiveInterest)}`
      : " · Sin intereses en cuotas propias";
    subEl.textContent = `Propias: ${fmtCLP(ownDebt)} · Terceros por cobrar: ${fmtCLP(thirdDebt)}${intNote}`;
  }

  if (state.activePlansPerson) {
    const target = state.activePlansPerson.toLowerCase();
    const stillExists = allPlans.some((p) => {
      if (p.tx_type !== "terceros") return false;
      const lbl = ((p.third_party_name || "").trim() || p.description || "").toLowerCase();
      return lbl === target;
    });
    if (!stillExists) {
      state.activePlansPerson = null;
    }
  }

  if (chipEl) {
    if (state.activePlansPerson) {
      chipEl.textContent = `Persona: ${state.activePlansPerson} ✕`;
      chipEl.classList.remove("hidden");
    } else {
      chipEl.classList.add("hidden");
    }
  }

  let filtered = allPlans;
  if (state.activePlansFilter === "terceros") {
    filtered = filtered.filter((p) => p.tx_type === "terceros");
  } else if (state.activePlansFilter === "propio") {
    filtered = filtered.filter((p) => p.tx_type !== "terceros");
  }
  if (state.activePlansPerson) {
    const target = state.activePlansPerson.toLowerCase();
    filtered = filtered.filter((p) => {
      if (p.tx_type !== "terceros") return false;
      const lbl = ((p.third_party_name || "").trim() || p.description || "").toLowerCase();
      return lbl === target;
    });
  }

  if (filtered.length === 0) {
    const emptyMsg = allPlans.length === 0
      ? "No hay cuotas pendientes activas."
      : "No hay cuotas que coincidan con el filtro seleccionado.";
    tbody.innerHTML = `<tr><td colspan="9" style="text-align:center;color:#64748b;padding:20px">${emptyMsg}</td></tr>`;
    return;
  }

  tbody.innerHTML = filtered
    .map((p) => {
      const isThird = p.tx_type === "terceros";
      const isUnassigned = isThird && isGenericThirdPartyName(p.third_party_name);
      const finPill = p.has_interest
        ? `<span class="pill pill-over" title="Interés total estimado del plan: ${fmtCLP(p.interest_total)} en ${p.total_installments} cuotas">~${p.estimated_cae_pct}% CAE (+${fmtCLP(p.interest_total)})</span>`
        : `<span class="pill pill-ok">0% Sin interés</span>`;
      const thirdInputStyle = isUnassigned
        ? "min-width:155px;border-color:#f59e0b;background:#fffbeb;"
        : "min-width:155px;";
      const thirdCell = isThird
        ? `<input type="text" class="inline-input plan-third" list="thirdPartySuggestions" placeholder="¿Quién paga? Ej. Mamá" value="${esc(p.third_party_name || "")}" style="${thirdInputStyle}" title="Escribe quién paga esta cuota y presiona Enter (se propaga a todo el plan)" />`
        : esc(p.category_name || "Sin categorizar");
      return `
      <tr data-plan-id="${p.id}">
        <td data-label="Fecha">${p.purchase_date}</td>
        <td class="col-plan-desc" data-label="Compra">
          <strong>${esc(p.description)}</strong>${p.credit_card_name ? ` <span class="cc-badge"><i class="cc-dot" style="background:${esc(p.credit_card_color || "#64748b")}"></i>${esc(p.credit_card_last4 ? `${p.credit_card_name} #${p.credit_card_last4}` : p.credit_card_name)}</span>` : ""}
          <div class="tx-note-wrap">${p.notes
            ? `<button type="button" class="tx-note-chip" title="Clic para editar nota (se aplica a todas las cuotas)">🏷 ${esc(p.notes)}</button>`
            : `<button type="button" class="tx-note-add" title="Agregar etiqueta para recordar qué compra es">+ Nota</button>`}</div>
        </td>
        <td class="col-plan-inputs" data-label="Tipo">
          <select class="inline-select plan-type" style="width:auto;min-width:96px;">
            <option value="gasto" ${!isThird ? "selected" : ""}>Propio</option>
            <option value="terceros" ${isThird ? "selected" : ""}>Terceros</option>
          </select>
        </td>
        <td class="col-plan-inputs" data-label="Categoría / Quién paga">${thirdCell}</td>
        <td data-label="Financiamiento" style="white-space:nowrap;">${finPill}</td>
        <td class="num" data-label="Cuotas Rest.">${p.cuotas_pendientes}</td>
        <td data-label="Último mes">${fmtMonth(p.end_month)}</td>
        <td class="num" data-label="Valor Cuota"><strong>${fmtCLP(p.valor_cuota)}</strong></td>
        <td class="num" data-label="Saldo Restante">${fmtCLP(p.valor_cuota * p.cuotas_pendientes)}</td>
      </tr>
    `;
    })
    .join("");

  tbody.querySelectorAll("tr[data-plan-id]").forEach((tr) => {
    const planId = Number(tr.dataset.planId);
    const planObj = filtered.find((x) => x.id === planId);
    if (planObj) {
      wireTxNoteEditor(tr, planObj);
    }
    const typeSel = tr.querySelector(".plan-type");
    const thirdInput = tr.querySelector(".plan-third");

    typeSel?.addEventListener("change", async (e) => {
      const nextType = e.target.value;
      try {
        const res = await api(`/api/transactions/${planId}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ tx_type: nextType, propagate_plan: true }),
        });
        const extra = res.propagated_count > 0 ? ` (${res.propagated_count} ciclo(s) sincronizados)` : "";
        toast(`Plan marcado como ${nextType === "terceros" ? "Terceros" : "Propio"}${extra}`);
        await loadProjections();
        if (nextType === "terceros") {
          const newInput = document.querySelector(`#activePlansBody tr[data-plan-id="${planId}"] .plan-third`);
          newInput?.focus();
          newInput?.select();
        }
      } catch (err) {
        toast(err.message, true);
      }
    });

    if (thirdInput) {
      let lastSaved = thirdInput.value.trim();
      const saveThirdParty = async () => {
        const val = thirdInput.value.trim();
        if (val === lastSaved) return;
        lastSaved = val;
        try {
          const res = await api(`/api/transactions/${planId}`, {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ tx_type: "terceros", third_party_name: val, propagate_plan: true }),
          });
          const extra = res.propagated_count > 0 ? ` (+${res.propagated_count} ciclo(s) del plan)` : "";
          toast(`Responsable guardado${extra}`);
          await loadProjections();
        } catch (err) {
          toast(err.message, true);
        }
      };
      thirdInput.addEventListener("change", saveThirdParty);
      thirdInput.addEventListener("keydown", (e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          thirdInput.blur();
        }
      });
    }
  });
}

/* ---------------- Rules Dictionary ---------------- */

async function loadRules() {
  let rules, suggRes;
  try {
    [rules, suggRes] = await Promise.all([
      api("/api/rules"),
      api("/api/rules/suggestions"),
    ]);
  } catch (err) {
    toast(err.message || "Error al cargar diccionario", true);
    return;
  }
  state.rules = rules;
  renderRuleSuggestions(suggRes?.suggestions || []);
  renderRulesTable();
}

function renderRuleSuggestions(list) {
  const card = document.getElementById("ruleSuggestionsCard");
  const wrap = document.getElementById("ruleSuggestionsList");
  const subEl = document.getElementById("ruleSuggestionsSub");
  if (!card || !wrap) return;
  if (!list || list.length === 0) {
    card.classList.add("hidden");
    return;
  }
  card.classList.remove("hidden");
  if (subEl) {
    subEl.textContent = `${list.length} comercio(s) clasificados manualmente >= 2 veces con la misma categoría — agrégalos al diccionario en 1 clic`;
  }
  wrap.innerHTML = list
    .map(
      (s, idx) => `
      <div class="top-item" style="padding:8px 10px;">
        <div style="min-width:0;">
          <div class="top-item-title"><code>${esc(s.pattern)}</code> <span class="pill pill-info" style="font-size:10.5px;">${s.count}x manual</span></div>
          <div class="top-item-meta">
            ${s.category_name ? `<span class="dot" style="background:${s.category_color}"></span> <strong>${esc(s.category_name)}</strong>${s.subcategory_name ? ` / ${esc(s.subcategory_name)}` : ""}` : `Tipo: <strong>${esc(s.tx_type)}</strong>${s.third_party_name ? ` (${esc(s.third_party_name)})` : ""}`}
            · Total ${fmtCLP(s.total_amount)}
          </div>
        </div>
        <button type="button" class="btn btn-primary btn-sm btn-accept-sugg" data-sugg-idx="${idx}" style="white-space:nowrap;">+ Crear regla</button>
      </div>
    `
    )
    .join("");

  wrap.querySelectorAll(".btn-accept-sugg").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const s = list[Number(btn.dataset.suggIdx)];
      if (!s) return;
      btn.disabled = true;
      try {
        await api("/api/rules", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            pattern: s.pattern,
            match_type: "contains",
            tx_type: s.tx_type,
            category_id: s.category_id,
            subcategory_id: s.subcategory_id,
            third_party_name: s.third_party_name,
            priority: 35,
            apply_now: true,
          }),
        });
        toast(`Regla creada para "${s.pattern}"`);
        loadRules();
      } catch (err) {
        toast(err.message || "Error al crear regla", true);
        btn.disabled = false;
      }
    });
  });
}

function renderRulesTable() {
  const q = (document.getElementById("ruleSearchInput").value || "").toLowerCase().trim();
  const list = q
    ? state.rules.filter(
        (r) =>
          r.pattern.toLowerCase().includes(q) ||
          (r.category_name || "").toLowerCase().includes(q) ||
          (r.third_party_name || "").toLowerCase().includes(q)
      )
    : state.rules;

  document.getElementById("rulesCountLine").textContent = `${list.length} regla(s)`;
  const tbody = document.getElementById("rulesTableBody");
  tbody.innerHTML = list
    .map((r) => {
      let rangeTxt = "-";
      if (r.min_amount != null && r.max_amount != null) {
        rangeTxt = `${fmtCLP(r.min_amount)} – ${fmtCLP(r.max_amount)}`;
      } else if (r.min_amount != null) {
        rangeTxt = `≥ ${fmtCLP(r.min_amount)}`;
      } else if (r.max_amount != null) {
        rangeTxt = `≤ ${fmtCLP(r.max_amount)}`;
      }
      return `
      <tr>
        <td data-label="Patrón"><code>${esc(r.pattern)}</code></td>
        <td data-label="Coincidencia">${esc(r.match_type)}</td>
        <td data-label="Tipo"><span class="pill ${r.tx_type === "terceros" || r.tx_type === "pago_anticipado" ? "pill-teal" : r.tx_type === "pago_tarjeta" ? "pill-warn" : "pill-info"}">${esc(r.tx_type)}</span></td>
        <td data-label="Categoría">${r.category_name ? `<span class="dot" style="background:${r.category_color}"></span> ${esc(r.category_name)}` : "-"}</td>
        <td data-label="Subcategoría / Tercero">${esc(r.third_party_name || r.subcategory_name || "-")}</td>
        <td data-label="Rango $" style="white-space:nowrap;font-size:12px;color:#475569">${rangeTxt}</td>
        <td class="num" data-label="Prioridad">${r.priority}</td>
        <td class="col-actions" style="white-space:nowrap">
          <button class="btn btn-secondary btn-sm" data-edit-rule="${r.id}" title="Editar regla">Editar</button>
          <button class="btn-danger-ghost" data-del-rule="${r.id}" title="Eliminar regla">✕</button>
        </td>
      </tr>
    `;
    })
    .join("");

  tbody.querySelectorAll("[data-edit-rule]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const rule = state.rules.find((r) => String(r.id) === String(btn.dataset.editRule));
      if (rule) openEditRuleModal(rule);
    });
  });

  tbody.querySelectorAll("[data-del-rule]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      await api(`/api/rules/${btn.dataset.delRule}`, { method: "DELETE" });
      toast("Regla eliminada");
      loadRules();
    });
  });
}

function toggleEditRuleFields() {
  const t = document.getElementById("editRuleTxType").value;
  const showCats = t === "gasto" || t === "ingreso" || t === "transferencia";
  document.getElementById("editRuleCatFields").classList.toggle("hidden", !showCats);
  document.getElementById("editRuleThirdPartyWrap").classList.toggle("hidden", t !== "terceros");
}

function openEditRuleModal(rule) {
  document.getElementById("editRuleId").value = rule.id;
  document.getElementById("editRulePattern").value = rule.pattern || "";
  document.getElementById("editRuleMatchType").value = rule.match_type || "contains";
  document.getElementById("editRuleTxType").value = rule.tx_type || "gasto";
  document.getElementById("editRuleCategory").value = rule.category_id ? String(rule.category_id) : "";
  syncSubcategorySelect("editRuleCategory", "editRuleSubcategory", rule.subcategory_id || "");
  document.getElementById("editRuleThirdParty").value = rule.third_party_name || "";
  document.getElementById("editRuleMinAmount").value = rule.min_amount != null ? String(rule.min_amount) : "";
  document.getElementById("editRuleMaxAmount").value = rule.max_amount != null ? String(rule.max_amount) : "";
  document.getElementById("editRulePriority").value = rule.priority ?? 30;
  document.getElementById("editRuleTitular").value = rule.titular_filter || "all";
  toggleEditRuleFields();
  openModal("editRuleModal");
}

/* ---------------- Settings, Upload & Categories ---------------- */

async function loadSettings() {
  let uploads, settings;
  try {
    [uploads, settings] = await Promise.all([api("/api/uploads"), api("/api/settings")]);
  } catch (err) {
    toast(err.message || "Error al cargar configuración", true);
    return;
  }
  const limitInp = document.getElementById("cmrLimitInput");
  if (limitInp) limitInp.value = settings.cmr_credit_limit || "";
  const mpInp = document.getElementById("initMpInput");
  if (mpInp) mpInp.value = settings.initial_balance_mercado_pago ?? 0;
  const cashInp = document.getElementById("initCashInput");
  if (cashInp) cashInp.value = settings.initial_balance_cash ?? 0;
  const finInp = document.getElementById("initFintualInput");
  if (finInp) finInp.value = settings.investment_balance_fintual ?? 0;
  const tbody = document.getElementById("uploadsHistoryBody");
  tbody.innerHTML = uploads.length === 0
    ? `<tr><td colspan="6" style="text-align:center;color:#64748b">Aún no subes archivos.</td></tr>`
    : uploads
        .map(
          (u) => `
        <tr>
          <td data-label="Archivo"><strong>${esc(u.filename)}</strong></td>
          <td data-label="Cuenta"><span class="pill ${u.account_type === "debit_checking" ? "pill-ok" : "pill-info"}">${u.account_type === "debit_checking" ? "Débito" : "CMR"}</span></td>
          <td data-label="Ciclo">${fmtMonth(u.billing_cycle)}</td>
          <td class="num" data-label="Leídos">${u.total_rows}</td>
          <td class="num" data-label="Nuevos" style="color:#047857;font-weight:700">+${u.inserted_rows}</td>
          <td class="num" data-label="Omitidos" style="color:#64748b">${u.skipped_rows}</td>
        </tr>
      `
        )
        .join("");

  await loadCreditCards();
  renderCreditCardsManager();
  renderCategoriesManager();
}

function renderCreditCardsManager() {
  const tbody = document.getElementById("creditCardsTableBody");
  if (!tbody) return;
  const cards = state.creditCards || [];
  if (cards.length === 0) {
    tbody.innerHTML = `<tr><td colspan="6" style="text-align:center;color:#64748b;padding:16px;">No hay tarjetas de crédito registradas.</td></tr>`;
    return;
  }

  tbody.innerHTML = cards
    .map((c) => {
      const isActive = Number(c.is_active) === 1;
      const color = c.color || "#ef4444";
      return `
        <tr data-card-id="${c.id}" class="${isActive ? "" : "cc-row-archived"}">
          <td data-label="Tarjeta">
            <span class="card-badge" style="--card-color:${esc(color)}">
              <span class="card-badge-dot"></span>${esc(c.name)}
            </span>
          </td>
          <td data-label="Banco">${esc(c.bank || "Falabella")}</td>
          <td data-label="Últimos 4">${c.last4 ? `•••• ${esc(c.last4)}` : "<span style='color:#94a3b8'>--</span>"}</td>
          <td class="num" data-label="Cupo">${c.credit_limit > 0 ? fmtCLP(c.credit_limit) : "<span style='color:#94a3b8'>--</span>"}</td>
          <td data-label="Estado">
            <span class="pill ${isActive ? "pill-ok" : "pill-warn"}">${isActive ? "Activa" : "Archivada"}</span>
          </td>
          <td class="col-actions" style="text-align:right;white-space:nowrap;">
            <button type="button" class="btn btn-secondary btn-sm btn-edit-cc">Editar</button>
            <button type="button" class="btn btn-secondary btn-sm btn-toggle-cc">${isActive ? "Archivar" : "Activar"}</button>
          </td>
        </tr>
      `;
    })
    .join("");

  tbody.querySelectorAll("tr[data-card-id]").forEach((tr) => {
    const cardId = Number(tr.dataset.cardId);
    const card = cards.find((c) => c.id === cardId);
    if (!card) return;

    tr.querySelector(".btn-edit-cc").addEventListener("click", () => {
      openCreditCardModal(card);
    });

    tr.querySelector(".btn-toggle-cc").addEventListener("click", async () => {
      const nextActive = Number(card.is_active) === 1 ? 0 : 1;
      try {
        await api(`/api/credit-cards/${cardId}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ is_active: nextActive }),
        });
        toast(nextActive ? "Tarjeta activada" : "Tarjeta archivada");
        await loadCreditCards();
        renderCreditCardsManager();
      } catch (err) {
        toast(err.message || "Error al actualizar tarjeta", true);
      }
    });
  });
}

function openCreditCardModal(card = null) {
  const titleEl = document.getElementById("creditCardModalTitle");
  const idEl = document.getElementById("ccId");
  const nameEl = document.getElementById("ccName");
  const bankEl = document.getElementById("ccBank");
  const last4El = document.getElementById("ccLast4");
  const colorEl = document.getElementById("ccColor");
  const limitEl = document.getElementById("ccLimit");
  const billEl = document.getElementById("ccBillingDay");
  const dueEl = document.getElementById("ccDueDay");

  if (card) {
    titleEl.textContent = "Editar Tarjeta de Crédito";
    idEl.value = String(card.id);
    nameEl.value = card.name || "";
    if (![...bankEl.options].some((o) => o.value === card.bank)) {
      const opt = document.createElement("option");
      opt.value = card.bank;
      opt.textContent = card.bank;
      bankEl.appendChild(opt);
    }
    bankEl.value = card.bank || "Falabella";
    last4El.value = card.last4 || "";
    colorEl.value = card.color || "#ef4444";
    limitEl.value = card.credit_limit > 0 ? card.credit_limit : "";
    billEl.value = card.billing_day ?? "";
    dueEl.value = card.due_day ?? "";
  } else {
    titleEl.textContent = "Nueva Tarjeta de Crédito";
    idEl.value = "";
    nameEl.value = "";
    bankEl.value = "Falabella";
    last4El.value = "";
    colorEl.value = "#ef4444";
    limitEl.value = "";
    billEl.value = "";
    dueEl.value = "";
  }
  openModal("creditCardModal");
}

function renderCategoriesManager() {
  const wrap = document.getElementById("categoriesManagerList");
  wrap.innerHTML = state.categories
    .map(
      (c) => `
      <div class="cat-item" data-cat-id="${c.id}">
        <div class="cat-item-head">
          <div class="cat-name-wrap">
            <span class="dot" style="background:${c.color}"></span>
            <strong>${esc(c.name)}</strong>
          </div>
          <div class="cat-item-budget">
            <span style="font-size:12px;color:#64748b">Tope $:</span>
            <input type="number" class="input input-md cat-budget-input" value="${c.monthly_budget}" min="0" step="5000" />
            <button class="btn-danger-ghost btn-del-cat" title="Eliminar categoría">✕</button>
          </div>
        </div>
        <div class="cat-item-subs">
          ${(c.subcategories || [])
            .map((s) => `<span class="sub-pill">${esc(s.name)} <button class="btn-del-sub" data-sub-id="${s.id}" title="Quitar">✕</button></span>`)
            .join("")}
          <input type="text" class="inline-input add-sub-input" placeholder="+ Subcategoría" />
        </div>
      </div>
    `
    )
    .join("");

  wrap.querySelectorAll(".cat-item").forEach((el) => {
    const cid = Number(el.dataset.catId);
    el.querySelector(".cat-budget-input").addEventListener("change", async (e) => {
      await api(`/api/categories/${cid}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ monthly_budget: Number(e.target.value || 0) }),
      });
      toast("Presupuesto actualizado");
      await Promise.all([loadCategories(), loadCreditCards()]);
    });

    el.querySelector(".add-sub-input").addEventListener("keydown", async (e) => {
      if (e.key !== "Enter") return;
      e.preventDefault();
      const name = e.target.value.trim();
      if (!name) return;
      try {
        await api(`/api/categories/${cid}/subcategories`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ name }),
        });
        toast("Subcategoría agregada");
        await Promise.all([loadCategories(), loadCreditCards()]);
        renderCategoriesManager();
      } catch (err) {
        toast(err.message, true);
      }
    });

    el.querySelector(".btn-del-cat").addEventListener("click", async () => {
      if (!confirm("¿Eliminar esta categoría?")) return;
      await api(`/api/categories/${cid}`, { method: "DELETE" });
      toast("Categoría eliminada");
      await Promise.all([loadCategories(), loadCreditCards()]);
      renderCategoriesManager();
    });

    el.querySelectorAll(".btn-del-sub").forEach((b) => {
      b.addEventListener("click", async () => {
        await api(`/api/subcategories/${b.dataset.subId}`, { method: "DELETE" });
        await Promise.all([loadCategories(), loadCreditCards()]);
        renderCategoriesManager();
      });
    });
  });
}

async function handlePdfUpload(file) {
  if (!file) return;
  const formData = new FormData();
  formData.append("file", file);
  const pwd = document.getElementById("pdfPasswordInput")?.value;
  if (pwd) formData.append("password", pwd);
  const cardId = document.getElementById("uploadCreditCardSelect")?.value;
  if (cardId) formData.append("credit_card_id", cardId);

  try {
    toast(`Procesando ${file.name}...`);
    const res = await api("/api/uploads/pdf", { method: "POST", body: formData });
    const box = document.getElementById("uploadResultBox");
    box.classList.remove("hidden");
    box.innerHTML = `
      <strong>¡Carga completada!</strong> (${esc(res.filename)} · ${res.account_type === "debit_checking" ? "Cuenta Corriente (Débito)" : "Tarjeta CMR"} · Ciclo ${fmtMonth(res.billing_cycle)})<br>
      Leídos: <strong>${res.total_rows}</strong> ·
      Nuevos agregados: <strong style="color:#047857">+${res.inserted_rows}</strong> ·
      Ya existentes omitidos: <strong>${res.skipped_rows}</strong> ·
      Actualizados: <strong>${res.updated_rows || 0}</strong><br>
      ${res.uncategorized_new > 0 ? `Quedaron <strong>${res.uncategorized_new}</strong> movimientos nuevos sin categorizar.` : "Todos los movimientos nuevos quedaron clasificados."}
    `;
    toast(`+${res.inserted_rows} nuevos movimientos importados`);
    if (state.tab === "dashboard") {
      state.dash.month = res.billing_cycle;
      await loadDashboard();
    } else {
      await loadSettings();
      await loadDashboard();
    }
  } catch (err) {
    toast(err.message, true);
  }
}

function wireDropzone(zoneId, inputId) {
  const zone = document.getElementById(zoneId);
  const input = document.getElementById(inputId);
  if (!zone || !input) return;
  zone.addEventListener("click", () => input.click());
  input.addEventListener("change", () => {
    if (input.files[0]) handlePdfUpload(input.files[0]);
    input.value = "";
  });
  zone.addEventListener("dragover", (e) => {
    e.preventDefault();
    zone.classList.add("dragover");
  });
  zone.addEventListener("dragleave", () => zone.classList.remove("dragover"));
  zone.addEventListener("drop", (e) => {
    e.preventDefault();
    zone.classList.remove("dragover");
    if (e.dataTransfer.files[0]) handlePdfUpload(e.dataTransfer.files[0]);
  });
}

/* ---------------- Init & Event Wiring ---------------- */

async function init() {
  document.querySelectorAll(".nav-tab").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  document.getElementById("quickUploadBtn").addEventListener("click", () => switchTab("settings"));

  // Dashboard filters
  document.getElementById("dashMonthSelect").addEventListener("change", (e) => {
    state.dash.month = e.target.value;
    replaceHistoryState();
    loadDashboard();
  });
  document.getElementById("historyCategorySelect").addEventListener("change", (e) => {
    state.dash.historyCategory = e.target.value;
    state.dash.historySubcategory = "all";
    replaceHistoryState();
    renderCategoryMatrix(state.dash.matrix, state.dash.month);
  });
  document.getElementById("historySubcategorySelect")?.addEventListener("change", (e) => {
    state.dash.historySubcategory = e.target.value;
    replaceHistoryState();
    renderCategoryMatrix(state.dash.matrix, state.dash.month);
  });
  document.getElementById("matrixSubcatCategory")?.addEventListener("change", (e) => {
    state.dash.matrixSubcatCategory = e.target.value;
    state.dash.activeMatrixSubs = null;
    replaceHistoryState();
    renderCategoryMatrix(state.dash.matrix, state.dash.month);
  });
  document.getElementById("matrixViewToggle")?.querySelectorAll(".seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.getElementById("matrixViewToggle").querySelectorAll(".seg-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.dash.matrixView = btn.dataset.val;
      replaceHistoryState();
      renderCategoryMatrix(state.dash.matrix, state.dash.month);
    });
  });
  document.getElementById("togglePendingListsBtn")?.addEventListener("click", () => {
    state.dash.pendingExpanded = !state.dash.pendingExpanded;
    const wrap = document.getElementById("pendingListsWrap");
    const btn = document.getElementById("togglePendingListsBtn");
    if (wrap) wrap.classList.toggle("hidden", !state.dash.pendingExpanded);
    if (btn) {
      btn.textContent = btn.textContent.replace(/[▾▴]$/, state.dash.pendingExpanded ? "▴" : "▾");
    }
  });
  document.getElementById("toggleDashFiltersBtn")?.addEventListener("click", () => {
    const sec = document.getElementById("dashSecondaryFilters");
    const btn = document.getElementById("toggleDashFiltersBtn");
    if (!sec) return;
    const isOpen = sec.classList.toggle("open");
    if (btn) btn.textContent = `⚙ Filtros ${isOpen ? "▴" : "▾"}`;
  });
  document.getElementById("budgetModeToggle")?.querySelectorAll(".seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.getElementById("budgetModeToggle").querySelectorAll(".seg-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.dash.budgetMode = btn.dataset.val;
      if (state.dash.data?.by_category) {
        renderBudgetBars(state.dash.data.by_category);
      }
    });
  });
  document.getElementById("categoryAvgModeToggle")?.querySelectorAll(".seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.getElementById("categoryAvgModeToggle").querySelectorAll(".seg-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.dash.avgMode = btn.dataset.val;
      replaceHistoryState();
      renderCategoryAverages(state.dash.matrix);
    });
  });

  [
    ["dashAccountType", "accountType"],
    ["dashTitularFilter", "titular"],
  ].forEach(([id, key]) => {
    document.getElementById(id)?.querySelectorAll(".seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.dash[key] = btn.dataset.val;
        syncSharedFilterButtons();
        replaceHistoryState();
        loadDashboard();
      });
    });
  });

  [
    ["histAmountMode", "amountMode"],
    ["histAccountType", "accountType"],
    ["histTitularFilter", "titular"],
  ].forEach(([id, key]) => {
    document.getElementById(id)?.querySelectorAll(".seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.dash[key] = btn.dataset.val;
        syncSharedFilterButtons();
        replaceHistoryState();
        loadHistory();
      });
    });
  });

  document.getElementById("dashCreditCardSelect")?.addEventListener("change", (e) => {
    state.dash.creditCardId = e.target.value || "all";
    syncSharedFilterButtons();
    replaceHistoryState();
    loadDashboard();
  });

  document.getElementById("histCreditCardSelect")?.addEventListener("change", (e) => {
    state.dash.creditCardId = e.target.value || "all";
    syncSharedFilterButtons();
    replaceHistoryState();
    loadHistory();
  });

  // Transactions filters
  document.getElementById("txMonthSelect").addEventListener("change", (e) => {
    state.txFilters.month = e.target.value;
    replaceHistoryState();
    loadTransactions();
  });
  document.getElementById("txAccountSelect").addEventListener("change", (e) => {
    state.txFilters.accountType = e.target.value;
    replaceHistoryState();
    loadTransactions();
  });
  document.getElementById("txCreditCardSelect")?.addEventListener("change", (e) => {
    state.txFilters.creditCardId = e.target.value || "all";
    replaceHistoryState();
    loadTransactions();
  });
  document.getElementById("txTypeSelect").addEventListener("change", (e) => {
    state.txFilters.txType = e.target.value;
    replaceHistoryState();
    loadTransactions();
  });
  document.getElementById("txTitularSelect").addEventListener("change", (e) => {
    state.txFilters.titular = e.target.value;
    replaceHistoryState();
    loadTransactions();
  });
  document.getElementById("txCategorySelect").addEventListener("change", (e) => {
    state.txFilters.categoryId = e.target.value;
    syncTxSubcategoryFilter("");
    replaceHistoryState();
    loadTransactions();
  });
  document.getElementById("txSubcategorySelect").addEventListener("change", (e) => {
    state.txFilters.subcategoryId = e.target.value;
    replaceHistoryState();
    loadTransactions();
  });
  document.getElementById("txBudgetScopeSelect")?.addEventListener("change", (e) => {
    state.txFilters.budgetScope = e.target.value;
    replaceHistoryState();
    loadTransactions();
  });
  document.getElementById("backToDashBtn").addEventListener("click", () => {
    if (state.cameFromDash && (history.state?.idx ?? historyNav.index) > 0) {
      history.back();
    } else {
      switchTab(state.returnTab || "dashboard");
    }
  });
  document.getElementById("txOnlyUncat").addEventListener("change", (e) => {
    state.txFilters.onlyUncat = e.target.checked;
    replaceHistoryState();
    loadTransactions();
  });
  let searchTimer = null;
  document.getElementById("txSearchInput").addEventListener("input", (e) => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
      state.txFilters.search = e.target.value;
      replaceHistoryState();
      loadTransactions();
    }, 220);
  });

  // Projections filters
  document.getElementById("projScenarioToggle")?.querySelectorAll(".seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.getElementById("projScenarioToggle").querySelectorAll(".seg-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.projScenario = btn.dataset.val;
      replaceHistoryState();
      loadProjections();
    });
  });
  document.getElementById("activePlansFilterToggle")?.querySelectorAll(".seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.activePlansFilter = btn.dataset.val;
      if (state.activePlansFilter !== "terceros") {
        state.activePlansPerson = null;
      }
      syncActivePlansFilterButtons();
      renderThirdPartySummary(
        state.projections?.third_party_summary || [],
        state.projections?.reference_cycle || null,
        state.projections?.months?.[0]?.month || null
      );
      renderActivePlans(state.projections?.active_plans || [], state.projections?.total_active_interest || 0);
    });
  });
  document.getElementById("activePlansPersonChip")?.addEventListener("click", () => {
    state.activePlansPerson = null;
    renderThirdPartySummary(
      state.projections?.third_party_summary || [],
      state.projections?.reference_cycle || null,
      state.projections?.months?.[0]?.month || null
    );
    renderActivePlans(state.projections?.active_plans || [], state.projections?.total_active_interest || 0);
  });
  document.getElementById("editFintualInlineBtn")?.addEventListener("click", async () => {
    const cur = state.netWorth?.assets?.fintual_balance ?? 0;
    const valStr = prompt("Ingresa tu saldo actual en Fintual / Inversiones (en pesos CLP, sin puntos):", String(cur));
    if (valStr === null) return;
    const cleaned = Number(valStr.replace(/[^\d]/g, ""));
    if (!Number.isFinite(cleaned) || cleaned < 0) {
      toast("Monto inválido", true);
      return;
    }
    await api("/api/settings", {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ investment_balance_fintual: cleaned }),
    });
    toast("Saldo Fintual actualizado");
    loadProjections();
  });
  document.getElementById("importFixedPayableBtn")?.addEventListener("click", async () => {
    const m = state.dash.month || new Date().toISOString().slice(0, 7);
    const res = await api(`/api/pending-items/import-fixed-expenses?month=${encodeURIComponent(m)}`, { method: "POST" });
    if (res.inserted > 0) {
      const paidMsg = res.already_paid > 0 ? ` (${res.already_paid} ya marcado${res.already_paid === 1 ? "" : "s"} como pagado)` : "";
      toast(`${res.inserted} gasto(s) fijo(s) importado(s)${paidMsg}`);
    } else {
      toast("Todos los gastos fijos de este mes ya estaban cargados");
    }
    loadMonthClosing(m, state.dash.data.kpis);
  });
  document.getElementById("importThirdPartyPendingBtn")?.addEventListener("click", async () => {
    const m = state.dash.month || new Date().toISOString().slice(0, 7);
    const res = await api(`/api/pending-items/import-third-party?month=${encodeURIComponent(m)}`, { method: "POST" });
    toast(res.inserted > 0 ? `${res.inserted} cuota(s) de terceros importadas` : "Todas las cuotas de terceros de este mes ya estaban cargadas");
    loadMonthClosing(m, state.dash.data.kpis);
  });
  document.getElementById("exportCsvBtn")?.addEventListener("click", () => {
    const f = state.txFilters;
    const qs = new URLSearchParams({
      month: f.month || "all",
      month_mode: state.dash.monthMode,
      account_type: f.accountType || "all",
      tx_type: f.txType || "all",
      titular: f.titular || "all",
      only_uncategorized: f.onlyUncat ? "true" : "false",
    });
    if (f.categoryId) qs.set("category_id", f.categoryId);
    if (f.subcategoryId) qs.set("subcategory_id", f.subcategoryId);
    if (f.creditCardId && f.creditCardId !== "all") qs.set("credit_card_id", f.creditCardId);
    if (f.search) qs.set("search", f.search);
    window.location.href = `/api/export/transactions.csv?${qs}`;
  });
  document.getElementById("projHorizonSelect").addEventListener("change", (e) => {
    writePref(PREF_KEYS.projHorizon, e.target.value);
    loadProjections();
  });
  document.getElementById("projTitularSelect").addEventListener("change", loadProjections);
  document.getElementById("projCreditCardSelect")?.addEventListener("change", (e) => {
    state.projCreditCardId = e.target.value || "all";
    replaceHistoryState();
    loadProjections();
  });
  document.getElementById("newFixedForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    await api("/api/fixed-expenses", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        name: document.getElementById("fixedName").value,
        amount: Number(document.getElementById("fixedAmount").value || 0),
        entry_type: "expense",
        is_active: true,
      }),
    });
    e.target.reset();
    toast("Gasto fijo agregado");
    loadProjections();
  });
  document.getElementById("newVariableForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const season = document.getElementById("variableSeason").value;
    await api("/api/fixed-expenses", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        name: document.getElementById("variableName").value,
        amount: Number(document.getElementById("variableAmount").value || 0),
        entry_type: "variable",
        is_active: true,
        active_months: season || null,
      }),
    });
    e.target.reset();
    toast("Gasto variable agregado");
    loadProjections();
  });
  document.getElementById("newFixedIncomeForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    await api("/api/fixed-expenses", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        name: document.getElementById("fixedIncomeName").value,
        amount: Number(document.getElementById("fixedIncomeAmount").value || 0),
        entry_type: "income",
        is_active: true,
      }),
    });
    e.target.reset();
    toast("Ingreso fijo agregado");
    loadProjections();
  });

  // Rule modal
  document.getElementById("modalTxType").addEventListener("change", toggleModalFields);
  document.getElementById("modalCategory").addEventListener("change", () => syncSubcategorySelect("modalCategory", "modalSubcategory"));
  document.getElementById("closeRuleModal").addEventListener("click", () => closeModal("ruleModal"));
  document.getElementById("cancelRuleModal").addEventListener("click", () => closeModal("ruleModal"));
  document.getElementById("ruleModal").addEventListener("click", (e) => {
    if (e.target.id === "ruleModal") closeModal("ruleModal");
  });
  document.getElementById("txRuleForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const txId = Number(document.getElementById("modalTxId").value);
    const txType = document.getElementById("modalTxType").value;
    const catId = document.getElementById("modalCategory").value;
    const subId = document.getElementById("modalSubcategory").value;
    try {
      const res = await api(`/api/transactions/${txId}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          tx_type: txType,
          category_id: (txType === "gasto" || txType === "ingreso" || txType === "transferencia") && catId ? Number(catId) : null,
          clear_category: !(txType === "gasto" || txType === "ingreso" || txType === "transferencia") || !catId,
          subcategory_id: (txType === "gasto" || txType === "ingreso" || txType === "transferencia") && subId ? Number(subId) : null,
          clear_subcategory: !(txType === "gasto" || txType === "ingreso" || txType === "transferencia") || !subId,
          third_party_name: txType === "terceros" ? document.getElementById("modalThirdParty").value.trim() : null,
          save_rule: true,
          rule_pattern: document.getElementById("modalPattern").value.trim(),
          rule_match_type: document.getElementById("modalMatchType").value,
          apply_rule_to_existing: document.getElementById("modalApplyExisting").checked,
        }),
      });
      closeModal("ruleModal");
      toast(`Regla guardada${res.retro_updated > 0 ? ` · ${res.retro_updated} mov(s) clasificados` : ""}`);
      await loadTransactions();
      await loadDashboard();
    } catch (err) {
      toast(err.message, true);
    }
  });

  // Edit rule modal
  document.getElementById("editRuleTxType").addEventListener("change", toggleEditRuleFields);
  document.getElementById("editRuleCategory").addEventListener("change", () => syncSubcategorySelect("editRuleCategory", "editRuleSubcategory"));
  document.getElementById("closeEditRuleModal").addEventListener("click", () => closeModal("editRuleModal"));
  document.getElementById("cancelEditRuleModal").addEventListener("click", () => closeModal("editRuleModal"));
  document.getElementById("editRuleModal").addEventListener("click", (e) => {
    if (e.target.id === "editRuleModal") closeModal("editRuleModal");
  });
  document.getElementById("editRuleForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const ruleId = Number(document.getElementById("editRuleId").value);
    const txType = document.getElementById("editRuleTxType").value;
    const catId = document.getElementById("editRuleCategory").value;
    const subId = document.getElementById("editRuleSubcategory").value;
    const showCats = txType === "gasto" || txType === "ingreso" || txType === "transferencia";
    const minStr = document.getElementById("editRuleMinAmount").value.trim();
    const maxStr = document.getElementById("editRuleMaxAmount").value.trim();
    try {
      await api(`/api/rules/${ruleId}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          pattern: document.getElementById("editRulePattern").value.trim(),
          match_type: document.getElementById("editRuleMatchType").value,
          titular_filter: document.getElementById("editRuleTitular").value,
          tx_type: txType,
          category_id: showCats && catId ? Number(catId) : null,
          clear_category: !showCats || !catId,
          subcategory_id: showCats && subId ? Number(subId) : null,
          clear_subcategory: !showCats || !subId,
          third_party_name: txType === "terceros" ? document.getElementById("editRuleThirdParty").value.trim() : null,
          min_amount: minStr !== "" ? Number(minStr) : null,
          max_amount: maxStr !== "" ? Number(maxStr) : null,
          priority: Number(document.getElementById("editRulePriority").value || 30),
        }),
      });
      closeModal("editRuleModal");
      toast("Regla actualizada");
      loadRules();
    } catch (err) {
      toast(err.message, true);
    }
  });

  // Manual tx modal
  document.getElementById("openManualTxBtn").addEventListener("click", () => {
    document.getElementById("manDate").value = new Date().toISOString().slice(0, 10);
    const activeAcct = state.txFilters.accountType && state.txFilters.accountType !== "all"
      ? state.txFilters.accountType
      : "credit_cmr";
    document.getElementById("manAccount").value = activeAcct;
    document.getElementById("manCuotas").disabled = activeAcct !== "credit_cmr";
    document.getElementById("manTitular").disabled = activeAcct !== "credit_cmr";
    const manCcWrap = document.getElementById("manCreditCardWrap");
    if (manCcWrap) manCcWrap.classList.toggle("hidden", activeAcct !== "credit_cmr");
    openModal("manualModal");
  });
  document.getElementById("manAccount").addEventListener("change", (e) => {
    const isCmr = e.target.value === "credit_cmr";
    document.getElementById("manCuotas").disabled = !isCmr;
    document.getElementById("manTitular").disabled = !isCmr;
    const manCcWrap = document.getElementById("manCreditCardWrap");
    if (manCcWrap) manCcWrap.classList.toggle("hidden", !isCmr);
    if (!isCmr) {
      document.getElementById("manCuotas").value = 0;
      document.getElementById("manTitular").value = "Titular";
    }
  });
  document.getElementById("manCat").addEventListener("change", () => syncSubcategorySelect("manCat", "manSub"));
  document.getElementById("closeManualModal").addEventListener("click", () => closeModal("manualModal"));
  document.getElementById("cancelManualModal").addEventListener("click", () => closeModal("manualModal"));
  document.getElementById("manualModal").addEventListener("click", (e) => {
    if (e.target.id === "manualModal") closeModal("manualModal");
  });
  document.getElementById("manualTxForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const catId = document.getElementById("manCat").value;
    const subId = document.getElementById("manSub").value;
    const acct = document.getElementById("manAccount").value;
    const rawType = document.getElementById("manTxType").value;
    const txType = rawType === "transferencia_in" ? "transferencia" : rawType;
    const isIncome = rawType === "ingreso" || rawType === "transferencia_in";
    const manCcVal = document.getElementById("manCreditCard")?.value;
    try {
      await api("/api/transactions/manual", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          account_type: acct,
          credit_card_id: acct === "credit_cmr" && manCcVal ? Number(manCcVal) : null,
          tx_type: txType,
          is_income: isIncome,
          purchase_date: document.getElementById("manDate").value,
          titular_adicional: acct === "credit_cmr" ? document.getElementById("manTitular").value : "Titular",
          description: document.getElementById("manDesc").value,
          monto: Number(document.getElementById("manMonto").value),
          cuotas_pendientes: acct === "credit_cmr" ? Number(document.getElementById("manCuotas").value || 0) : 0,
          category_id: catId ? Number(catId) : null,
          subcategory_id: subId ? Number(subId) : null,
        }),
      });
      closeModal("manualModal");
      e.target.reset();
      toast("Movimiento manual agregado");
      loadTransactions();
      loadDashboard();
    } catch (err) {
      toast(err.message, true);
    }
  });

  // Rules tab
  document.getElementById("ruleCat").addEventListener("change", () => syncSubcategorySelect("ruleCat", "ruleSub"));
  document.getElementById("ruleTxType").addEventListener("change", (e) => {
    const t = e.target.value;
    const showCats = t === "gasto" || t === "ingreso" || t === "transferencia";
    document.getElementById("ruleCat").classList.toggle("hidden", !showCats);
    document.getElementById("ruleSub").classList.toggle("hidden", !showCats);
    document.getElementById("ruleThirdParty").classList.toggle("hidden", t !== "terceros");
  });
  document.getElementById("newRuleForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const txType = document.getElementById("ruleTxType").value;
    const catId = document.getElementById("ruleCat").value;
    const subId = document.getElementById("ruleSub").value;
    const showCats = txType === "gasto" || txType === "ingreso" || txType === "transferencia";
    const minAmtStr = document.getElementById("ruleMinAmount").value.trim();
    const maxAmtStr = document.getElementById("ruleMaxAmount").value.trim();
    try {
      const res = await api("/api/rules", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          pattern: document.getElementById("rulePattern").value,
          match_type: document.getElementById("ruleMatchType").value,
          tx_type: txType,
          category_id: showCats && catId ? Number(catId) : null,
          subcategory_id: showCats && subId ? Number(subId) : null,
          third_party_name: txType === "terceros" ? document.getElementById("ruleThirdParty").value.trim() : null,
          min_amount: minAmtStr !== "" ? Number(minAmtStr) : null,
          max_amount: maxAmtStr !== "" ? Number(maxAmtStr) : null,
          priority: Number(document.getElementById("rulePriority").value || 30),
        }),
      });
      e.target.reset();
      document.getElementById("rulePriority").value = 30;
      toast(`Regla creada (${res.retro_updated} movs actualizados)`);
      loadRules();
    } catch (err) {
      toast(err.message, true);
    }
  });
  document.getElementById("ruleSearchInput").addEventListener("input", renderRulesTable);
  document.getElementById("applyRulesBtn").addEventListener("click", async () => {
    const res = await api("/api/rules/apply?only_uncategorized=true", { method: "POST" });
    toast(`Diccionario aplicado: ${res.updated} movimientos clasificados`);
    loadDashboard();
  });

  // Categories tab
  document.getElementById("newPayableForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const m = state.dash.month || new Date().toISOString().slice(0, 7);
    await api("/api/pending-items", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        month: m,
        name: document.getElementById("newPayableName").value,
        amount: Number(document.getElementById("newPayableAmount").value || 0),
        direction: "payable",
      }),
    });
    e.target.reset();
    loadMonthClosing(m, state.dash.data.kpis);
  });
  document.getElementById("newReceivableForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const m = state.dash.month || new Date().toISOString().slice(0, 7);
    await api("/api/pending-items", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        month: m,
        name: document.getElementById("newReceivableName").value,
        amount: Number(document.getElementById("newReceivableAmount").value || 0),
        direction: "receivable",
      }),
    });
    e.target.reset();
    loadMonthClosing(m, state.dash.data.kpis);
  });

  document.getElementById("cmrLimitForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const val = Number(document.getElementById("cmrLimitInput").value || 0);
    await api("/api/settings", {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ cmr_credit_limit: val }),
    });
    const activeCards = (state.creditCards || []).filter((c) => Number(c.is_active) === 1);
    if (activeCards.length === 1) {
      await api(`/api/credit-cards/${activeCards[0].id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ credit_limit: val }),
      });
      await loadCreditCards();
      renderCreditCardsManager();
    }
    toast("Cupo CMR guardado");
    loadDashboard();
  });
  document.getElementById("walletBalancesForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const mp = Number(document.getElementById("initMpInput").value || 0);
    const cash = Number(document.getElementById("initCashInput").value || 0);
    const fintual = Number(document.getElementById("initFintualInput")?.value || 0);
    await api("/api/settings", {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        initial_balance_mercado_pago: mp,
        initial_balance_cash: cash,
        investment_balance_fintual: fintual,
      }),
    });
    toast("Saldos guardados");
    loadDashboard();
  });
  document.getElementById("newCategoryForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api("/api/categories", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: document.getElementById("newCatName").value,
          monthly_budget: Number(document.getElementById("newCatBudget").value || 0),
          color: document.getElementById("newCatColor").value,
        }),
      });
      e.target.reset();
      toast("Categoría creada");
      await Promise.all([loadCategories(), loadCreditCards()]);
      renderCategoriesManager();
    } catch (err) {
      toast(err.message, true);
    }
  });

  wireDropzone("dashDropzone", "dashFileInput");
  wireDropzone("settingsDropzone", "settingsFileInput");

  // Credit Cards management modal
  document.getElementById("openCreditCardModalBtn")?.addEventListener("click", () => openCreditCardModal(null));
  document.getElementById("closeCreditCardModal")?.addEventListener("click", () => closeModal("creditCardModal"));
  document.getElementById("cancelCreditCardModal")?.addEventListener("click", () => closeModal("creditCardModal"));
  document.getElementById("creditCardModal")?.addEventListener("click", (e) => {
    if (e.target.id === "creditCardModal") closeModal("creditCardModal");
  });
  document.getElementById("ccColorPresets")?.querySelectorAll(".cc-color-swatch").forEach((btn) => {
    btn.addEventListener("click", () => {
      const colorInp = document.getElementById("ccColor");
      if (colorInp) colorInp.value = btn.dataset.color;
    });
  });
  document.getElementById("creditCardForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const cardId = document.getElementById("ccId").value;
    const last4 = document.getElementById("ccLast4").value.trim();
    const limitVal = document.getElementById("ccLimit").value.trim();
    const billVal = document.getElementById("ccBillingDay").value.trim();
    const dueVal = document.getElementById("ccDueDay").value.trim();
    const payload = {
      name: document.getElementById("ccName").value.trim(),
      bank: document.getElementById("ccBank").value,
      last4: last4 || null,
      color: document.getElementById("ccColor").value || "#ef4444",
      credit_limit: limitVal !== "" ? Number(limitVal) : 0,
      billing_day: billVal !== "" ? Number(billVal) : null,
      due_day: dueVal !== "" ? Number(dueVal) : null,
    };
    try {
      if (cardId) {
        await api(`/api/credit-cards/${cardId}`, {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        toast("Tarjeta actualizada");
      } else {
        await api("/api/credit-cards", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        toast("Tarjeta creada");
      }
      closeModal("creditCardModal");
      await loadCreditCards();
      renderCreditCardsManager();
      if (state.tab === "transactions") loadTransactions();
      if (state.tab === "dashboard") loadDashboard();
    } catch (err) {
      toast(err.message || "Error al guardar tarjeta", true);
    }
  });

  const mobileMql = window.matchMedia("(max-width: 768px)");
  mobileMql.addEventListener("change", () => {
    if (state.tab === "transactions" && state.transactions) {
      renderTransactionsTable(state.transactions);
    }
  });

  window.addEventListener("popstate", handlePopState);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && state.openModal) {
      closeModal(state.openModal);
    }
  });

  await Promise.all([loadCategories(), loadCreditCards()]);

  const savedProjHorizon = readPref(PREF_KEYS.projHorizon, null);
  const projHorizonEl = document.getElementById("projHorizonSelect");
  if (projHorizonEl && savedProjHorizon && ["6", "12", "18"].includes(savedProjHorizon)) {
    projHorizonEl.value = savedProjHorizon;
  }

  if (!window.location.hash) {
    state.dash.month = readPref(PREF_KEYS.month, state.dash.month);
    state.dash.amountMode = readPref(PREF_KEYS.displayMode, state.dash.amountMode);
    state.dash.creditCardId = readPref(PREF_KEYS.activeCard, state.dash.creditCardId);
    state.dash.titular = readPref(PREF_KEYS.titular, state.dash.titular);
    state.txFilters.month = readPref(PREF_KEYS.month, state.txFilters.month);
    state.txFilters.creditCardId = readPref(PREF_KEYS.activeCard, state.txFilters.creditCardId);
    state.txFilters.titular = readPref(PREF_KEYS.titular, state.txFilters.titular);
  }

  const initialSnap = parseHashToSnapshot(window.location.hash);
  if (initialSnap) {
    applySnapshotToState(initialSnap);
    syncFilterControlsFromState();
    if (initialSnap.tab === "dashboard") {
      switchTab("dashboard", { historyMode: "replace", fromHistory: true });
    } else {
      try {
        const meta = await api(`/api/analytics/summary?month=${encodeURIComponent(state.dash.month || "latest")}&month_mode=${encodeURIComponent(state.dash.monthMode)}`);
        syncMonthSelects(meta.available_months || [], meta.selected_month, { preserveTxMonth: true });
        updateUncategorizedBadge(meta.kpis?.total_uncategorized_count ?? meta.kpis?.uncategorized_count ?? 0);
      } catch (_) {}
      syncFilterControlsFromState();
      switchTab(initialSnap.tab, {
        historyMode: "replace",
        fromHistory: true,
        fromDash: initialSnap.cameFromDash,
      });
    }
  } else {
    switchTab("dashboard", { historyMode: "replace" });
  }
}

init();
