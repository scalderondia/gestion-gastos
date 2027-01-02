import { openModal } from "./navigation.js";

// --- LocalStorage Preference Persistence Helpers ---
export const PREF_KEYS = {
  month: "gestion_gastos_filter_month",
  displayMode: "gestion_gastos_display_mode",
  activeCard: "gestion_gastos_active_card",
  activeBankAccount: "gestion_gastos_active_bank_account",
  titular: "gestion_gastos_filter_titular",
  projHorizon: "gestion_gastos_proj_horizon",
  theme: "gestion_gastos_theme",
};

export function getScopedPrefKey(key, userId = state.auth?.user?.id) {
  return userId ? `${key}::${userId}` : key;
}

export function readPref(key, fallback) {
  try {
    const val = localStorage.getItem(getScopedPrefKey(key));
    return val !== null ? val : fallback;
  } catch (e) {
    return fallback;
  }
}

export function writePref(key, value) {
  try {
    const scopedKey = getScopedPrefKey(key);
    if (value === null || value === undefined) {
      localStorage.removeItem(scopedKey);
    } else {
      localStorage.setItem(scopedKey, String(value));
    }
  } catch (e) {}
}

export function clearUserPrefs(userId) {
  try {
    for (const key of Object.values(PREF_KEYS)) {
      if (key === PREF_KEYS.theme) continue;
      localStorage.removeItem(getScopedPrefKey(key, userId));
    }
  } catch (e) {}
}

function createInitialWorkspace() {
  return {
    workspace_name: "Mi Espacio",
    workspace_type: "personal",
    default_currency: "CLP",
    primary_bank: "",
    onboarding_completed: false,
    onboarding_skipped: false,
    has_existing_data: false,
    needs_onboarding: false,
  };
}

function createInitialDash() {
  return {
    month: "latest",
    monthMode: "billing_cycle",
    amountMode: "valor_cuota",
    titular: "all",
    accountType: "all",
    creditCardId: "all",
    bankAccountId: "all",
    data: null,
    globalData: null,
    matrix: null,
    expandedCat: null,
    expandedTotalCat: null,
    budgetMode: "single",
    forecastExpanded: false,
    pendingExpanded: false,
    avgMode: "total",
    avgActiveCats: null,
    expandedAvgCat: null,
    historyMonths: null,
    historyCategory: "all",
    historySubcategory: "all",
    matrixView: "total",
    matrixSubcatCategory: "all",
    activeMatrixCats: null,
    activeMatrixSubs: null,
    expandedMatrixCats: new Set(),
  };
}

function createInitialTxFilters() {
  return {
    month: "all",
    months: null,
    accountType: "all",
    creditCardId: "all",
    bankAccountId: "all",
    txType: "all",
    titular: "all",
    categoryId: "",
    subcategoryId: "",
    budgetScope: "all",
    onlyUncat: false,
    uploadId: null,
    search: "",
    sortBy: "purchase_date",
    sortDir: "desc",
  };
}

function createInitialTxPagination() {
  return {
    limit: 100,
    offset: 0,
    total: 0,
    hasMore: false,
    loading: false,
    summary: null,
  };
}

function createInitialWhatIf() {
  return {
    active: false,
    newPurchases: [],
    prepayments: [],
    result: null,
  };
}

export function resetSessionState() {
  abortAllRequests();
  state.tab = "dashboard";
  state.billing.status = null;
  state.workspace = createInitialWorkspace();
  state.categories = [];
  state.creditCards = [];
  state.bankAccounts = [];
  state.dash = createInitialDash();
  state.txFilters = createInitialTxFilters();
  state.txPagination = createInitialTxPagination();
  state.cameFromDash = false;
  state.returnTab = "dashboard";
  state.transactions = [];
  state.projections = null;
  state.projScenario = "plan";
  state.projCreditCardId = "all";
  state.projVarCatsExpanded = false;
  state.netWorth = null;
  state.netWorthHistory = null;
  state.whatIf = createInitialWhatIf();
  state.selectedProjMonth = null;
  state.activePlansFilter = "all";
  state.activePlansPerson = null;
  state.rules = [];
  state.selectedTxIds = new Set();
  state.lastSelectedTxId = null;
  state.openModal = null;
}

const SESSION_DOM_CLEAR_IDS = [
  "kpiGrid",
  "dashCreditCardsGrid",
  "dashBankAccountsGrid",
  "budgetBarsContainer",
  "pendingPayableList",
  "pendingReceivableList",
  "aiBriefMeta",
  "aiBriefBody",
  "aiSuggestCatMeta",
  "aiSuggestCatBody",
  "historyMonthsBar",
  "categoryAvgFilterBar",
  "categoryAvgSummary",
  "categoryAvgContainer",
  "categoryMatrixContainer",
  "txTableBody",
  "projCreditCardsBreakdown",
  "projChartContainer",
  "fixedExpensesList",
  "fixedIncomesList",
  "projMonthsCards",
  "projMonthDetail",
  "activePlansBody",
  "netWorthHistorySection",
  "rulesTableBody",
  "uploadsHistoryBody",
  "categoriesManagerList",
  "creditCardsTableBody",
  "bankAccountsTableBody",
];

const SESSION_DOM_HIDE_IDS = [
  "dashCreditCardsCard",
  "dashBankAccountsCard",
  "pendingListsWrap",
  "aiBriefMeta",
  "aiBriefBody",
  "aiSuggestCatBtn",
  "txBulkBar",
  "txMonthsScopeBadge",
  "projMonthDetail",
  "activePlansPersonChip",
  "billingSettingsCard",
];

export function clearSessionDOM() {
  for (const id of SESSION_DOM_CLEAR_IDS) {
    const el = document.getElementById(id);
    if (el) el.innerHTML = "";
  }
  for (const id of SESSION_DOM_HIDE_IDS) {
    const el = document.getElementById(id);
    if (el) el.classList?.add("hidden");
  }
  const txSummary = document.getElementById("txSummaryLine");
  if (txSummary) txSummary.textContent = "0 movimientos";
  const rulesCount = document.getElementById("rulesCountLine");
  if (rulesCount) rulesCount.textContent = "0 reglas";
  const txSearch = document.getElementById("txSearchInput");
  if (txSearch) txSearch.value = "";
  const payTotal = document.getElementById("pendingPayableTotal");
  if (payTotal) payTotal.textContent = "$0";
  const recTotal = document.getElementById("pendingReceivableTotal");
  if (recTotal) recTotal.textContent = "$0";
}

export const state = {
  tab: "dashboard",
  auth: {
    enabled: false,
    registrationOpen: true,
    user: null,
  },
  billing: {
    enabled: false,
    trialDays: 0,
    plans: [],
    entitlements: [],
    status: null,
  },
  workspace: {
    workspace_name: "Mi Espacio",
    workspace_type: "personal",
    default_currency: "CLP",
    primary_bank: "",
    onboarding_completed: false,
    onboarding_skipped: false,
    has_existing_data: false,
    needs_onboarding: false,
  },
  categories: [],
  creditCards: [],
  bankAccounts: [],
  dash: {
    month: "latest",
    monthMode: "billing_cycle",
    amountMode: "valor_cuota",
    titular: "all",
    accountType: "all",
    creditCardId: "all",
    bankAccountId: "all",
    data: null,
    globalData: null,
    matrix: null,
    expandedCat: null,
    expandedTotalCat: null,
    budgetMode: "single",
    forecastExpanded: false,
    pendingExpanded: false,
    avgMode: "total",
    avgActiveCats: null,
    expandedAvgCat: null,
    historyMonths: null,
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
    bankAccountId: "all",
    txType: "all",
    titular: "all",
    categoryId: "",
    subcategoryId: "",
    budgetScope: "all",
    onlyUncat: false,
    uploadId: null,
    search: "",
    sortBy: "purchase_date",
    sortDir: "desc",
  },
  cameFromDash: false,
  returnTab: "dashboard",
  transactions: [],
  txPagination: createInitialTxPagination(),
  projections: null,
  projScenario: "plan",
  projCreditCardId: "all",
  projVarCatsExpanded: false,
  netWorth: null,
  netWorthHistory: null,
  whatIf: createInitialWhatIf(),
  selectedProjMonth: null,
  activePlansFilter: "all",
  activePlansPerson: null,
  rules: [],
  selectedTxIds: new Set(),
  lastSelectedTxId: null,
  openModal: null,
};

export const VALID_TABS = new Set(["dashboard", "history", "transactions", "projections", "rules", "settings"]);

export const historyNav = {
  index: 0,
  suppressPopstate: 0,
};

import { abortAllRequests } from "./utils.js";

export const MONTH_NAMES = [
  "Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio",
  "Julio", "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre",
];

export const MONTH_SHORT = ["", "Ene", "Feb", "Mar", "Abr", "May", "Jun", "Jul", "Ago", "Sep", "Oct", "Nov", "Dic"];
