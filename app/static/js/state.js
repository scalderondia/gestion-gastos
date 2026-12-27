import { openModal } from "./navigation.js";

// --- LocalStorage Preference Persistence Helpers ---
export const PREF_KEYS = {
  month: "gestion_gastos_filter_month",
  displayMode: "gestion_gastos_display_mode",
  activeCard: "gestion_gastos_active_card",
  titular: "gestion_gastos_filter_titular",
  projHorizon: "gestion_gastos_proj_horizon",
};

export function readPref(key, fallback) {
  try {
    const val = localStorage.getItem(key);
    return val !== null ? val : fallback;
  } catch (e) {
    return fallback;
  }
}

export function writePref(key, value) {
  try {
    if (value === null || value === undefined) {
      localStorage.removeItem(key);
    } else {
      localStorage.setItem(key, String(value));
    }
  } catch (e) {}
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
    plans: [],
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

export const VALID_TABS = new Set(["dashboard", "history", "transactions", "projections", "rules", "settings"]);

export const historyNav = {
  index: 0,
  suppressPopstate: 0,
};

export const MONTH_NAMES = [
  "Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio",
  "Julio", "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre",
];

export const MONTH_SHORT = ["", "Ene", "Feb", "Mar", "Abr", "May", "Jun", "Jul", "Ago", "Sep", "Oct", "Nov", "Dic"];
