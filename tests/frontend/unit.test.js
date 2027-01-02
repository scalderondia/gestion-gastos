const test = require("node:test");
const assert = require("node:assert");

// Mock browser globals for testing pure helper logic in app/static/js modules
global.window = {
  location: { hash: "" },
  history: {
    state: { idx: 0 },
    pushState(stateObj, title, url) {
      this.state = stateObj;
      global.window.location.hash = url;
    },
    replaceState(stateObj, title, url) {
      this.state = stateObj;
      global.window.location.hash = url;
    }
  },
  matchMedia: () => ({ addEventListener() {} }),
  addEventListener() {},
  scrollTo() {}
};
global.history = global.window.history;
global.document = {
  getElementById: () => ({
    querySelectorAll: () => [],
    options: [],
    addEventListener() {},
    getAttribute: () => null,
    classList: { add() {}, remove() {}, toggle() {}, contains: () => false }
  }),
  querySelectorAll: () => [],
  addEventListener() {},
  createElement: () => ({ style: {}, classList: { add() {}, remove() {}, toggle() {}, contains: () => false }, appendChild() {} })
};
global.localStorage = {
  store: {},
  getItem(k) { return this.store[k] || null; },
  setItem(k, v) { this.store[k] = String(v); },
  removeItem(k) { delete this.store[k]; },
  clear() { this.store = {}; }
};
global.fetch = async () => ({ ok: true, json: async () => ([]) });

const path = require("path");
const { pathToFileURL } = require("url");
const jsDir = path.join(__dirname, "../../app/static/js");
const load = (name) => import(pathToFileURL(path.join(jsDir, name)).href);

let fmtCLP, fmtCurrency, fmtMonth, esc, safeColor, getCookie, buildRequestHeaders,
  isAbortError, beginRequest, abortRequest, abortAllRequests, api, registerAuthHandlers,
  buildHistorySnapshot, buildHashFromSnapshot,
  parseHashToSnapshot, applySnapshotToState, openModal, closeAllModals, handlePopState, MODAL_IDS,
  state, VALID_TABS, historyNav, renderKPIs, loadDashboard, resolveCardCupoBreakdown, loadTransactions, loadProjections,
  PREF_KEYS, getScopedPrefKey, readPref, writePref,
  clearUserPrefs, resetSessionState, renderBillingCard, handleBillingReturnQueryParams,
  isPurgeConfirmationValid, shouldShowOnboarding, validateOnboardingStep, buildOnboardingPayload, formatWorkspaceSubtitle,
  renderNetWorth, renderMonthHealthCard, getClosingBillingLabel, validateSplitParts, distributeEqualSplit,
  computeManualValorCuota, buildManualTransactionPayload,
  renderTxReconciliationBadgeHtml, renderReconciliationCardHtml, formatAccountLabel, analyzeManualReconciliationPair,
  drillDownToTransactions, switchTab,
  formatWhatIfDelta, buildWhatIfSimulationPayload, summarizeNetWorthHistoryDelta,
  fmtShortCLP, getCurrencyInputConfig, suggestPattern, formatActiveMonths, isGenericThirdPartyName, appliesToMonth,
  formatCreditCardLabel, getSubcategories, buildMonthOptionsHtml,
  renderSubOptionsHtml, renderTxBudgetTagHtml, renderTxRowHtml,
  getMatrixSeriesContext, getDefaultActiveMatrixKeys, ensureActiveMatrixSeries,
  renderMatrixLineChart, renderMatrixStackedChart, renderHistoryChart, computeMonthClosingCmr, filterHistoryByMonths;

test.before(async () => {
  ({ fmtCLP, fmtCurrency, fmtMonth, esc, safeColor, getCookie, buildRequestHeaders,
     isAbortError, beginRequest, abortRequest, abortAllRequests, api, registerAuthHandlers,
     fmtShortCLP, getCurrencyInputConfig, suggestPattern, formatActiveMonths, isGenericThirdPartyName, appliesToMonth } = await load("utils.js"));
  ({ buildHistorySnapshot, buildHashFromSnapshot, parseHashToSnapshot, applySnapshotToState, openModal, closeAllModals, handlePopState, MODAL_IDS,
     drillDownToTransactions, switchTab } =
    await load("navigation.js"));
  ({ state, VALID_TABS, historyNav, PREF_KEYS, getScopedPrefKey, readPref, writePref, clearUserPrefs, resetSessionState } =
    await load("state.js"));
  ({ renderKPIs, loadDashboard, resolveCardCupoBreakdown } = await load("dashboard.js"));
  ({ loadTransactions } = await load("transactions.js"));
  ({ renderBillingCard, handleBillingReturnQueryParams } = await load("billing.js"));
  ({ isPurgeConfirmationValid } = await load("privacy.js"));
  ({ shouldShowOnboarding, validateOnboardingStep, buildOnboardingPayload, formatWorkspaceSubtitle } =
    await load("onboarding.js"));
  ({ renderNetWorth, loadProjections } = await load("projections.js"));
  ({ renderMonthHealthCard, renderHistoryChart, computeMonthClosingCmr, getClosingBillingLabel, filterHistoryByMonths } = await load("history.js"));
  ({ validateSplitParts, distributeEqualSplit, computeManualValorCuota, buildManualTransactionPayload, renderSubOptionsHtml, renderTxBudgetTagHtml, renderTxRowHtml, renderTxReconciliationBadgeHtml } = await load("transactions.js"));
  ({ renderReconciliationCardHtml, formatAccountLabel, analyzeManualReconciliationPair } = await load("reconciliations.js"));
  ({ formatWhatIfDelta, buildWhatIfSimulationPayload, summarizeNetWorthHistoryDelta } = await load("whatif.js"));
  ({ formatCreditCardLabel, getSubcategories, buildMonthOptionsHtml } = await load("selects.js"));
  ({ getMatrixSeriesContext, getDefaultActiveMatrixKeys, ensureActiveMatrixSeries, renderMatrixLineChart, renderMatrixStackedChart } = await load("matrix.js"));
});

test.describe("Frontend Unit Tests - Formatting & Escaping", () => {
  test("fmtCLP formats currency correctly", () => {
    assert.strictEqual(fmtCLP(1500), "$1.500");
    assert.strictEqual(fmtCLP(-25000), "-$25.000");
    assert.strictEqual(fmtCLP(0), "$0");
    assert.strictEqual(fmtCLP("abc"), "$0");
  });

  test("fmtMonth formats YYYY-MM correctly", () => {
    assert.strictEqual(fmtMonth("2026-11"), "Noviembre 2026");
    assert.strictEqual(fmtMonth("2026-01"), "Enero 2026");
    assert.strictEqual(fmtMonth("invalid"), "invalid");
    assert.strictEqual(fmtMonth(""), "");
  });

  test("esc escapes HTML special characters", () => {
    assert.strictEqual(esc("<script>alert('xss')</script>"), "&lt;script&gt;alert(&#39;xss&#39;)&lt;/script&gt;");
    assert.strictEqual(esc('Hello & "World"'), "Hello &amp; &quot;World&quot;");
    assert.strictEqual(esc(null), "");
  });

  test("safeColor allows only hex colors and blocks CSS injection", () => {
    assert.strictEqual(safeColor("#10b981"), "#10b981");
    assert.strictEqual(safeColor("#abc"), "#abc");
    assert.strictEqual(safeColor("  #ABCDEF  "), "#ABCDEF");
    assert.strictEqual(safeColor("red; background-image:url(x)"), "#64748b");
    assert.strictEqual(safeColor("#111111\" onclick=\"alert(1)"), "#64748b");
    assert.strictEqual(safeColor("javascript:alert(1)", "#ef4444"), "#ef4444");
    assert.strictEqual(safeColor(null), "#64748b");
  });
});

test.describe("Frontend Unit Tests - Navigation & Hash Snapshot Serialisation", () => {
  test("buildHashFromSnapshot & parseHashToSnapshot roundtrip", () => {
    state.tab = "dashboard";
    state.dash.month = "2026-11";
    state.dash.accountType = "debit";
    state.dash.creditCardId = "1";

    const snap = buildHistorySnapshot(null);
    assert.strictEqual(snap.tab, "dashboard");
    assert.strictEqual(snap.dash.month, "2026-11");

    const hash = buildHashFromSnapshot(snap);
    assert.strictEqual(hash, "#dashboard?month=2026-11&acct=debit&cc=1");

    const parsed = parseHashToSnapshot(hash);
    assert.strictEqual(parsed.tab, "dashboard");
    assert.strictEqual(parsed.dash.month, "2026-11");
    assert.strictEqual(parsed.dash.accountType, "debit");
    assert.strictEqual(parsed.dash.creditCardId, "1");
  });

  test("parseHashToSnapshot handles transactions tab and filters", () => {
    const hash = "#transactions?month=2026-11&type=expense&q=super&from=dashboard";
    const parsed = parseHashToSnapshot(hash);
    assert.strictEqual(parsed.tab, "transactions");
    assert.strictEqual(parsed.txFilters.month, "2026-11");
    assert.strictEqual(parsed.txFilters.txType, "expense");
    assert.strictEqual(parsed.txFilters.search, "super");
    assert.strictEqual(parsed.cameFromDash, true);
    assert.strictEqual(parsed.returnTab, "dashboard");
  });

  test("parseHashToSnapshot handles invalid tab gracefully", () => {
    const hash = "#unknownTab?foo=bar";
    const parsed = parseHashToSnapshot(hash);
    assert.strictEqual(parsed.tab, "dashboard");
  });
});

test.describe("Frontend Unit Tests - Auth Cookie & CSRF Header Helpers", () => {
  test("getCookie parses cookie values and handles missing cookies", () => {
    global.document.cookie = "foo=bar; gg_csrf_token=tok%2B123; other=1";
    assert.strictEqual(getCookie("gg_csrf_token"), "tok+123");
    assert.strictEqual(getCookie("missing"), null);
    global.document.cookie = "";
  });

  test("buildRequestHeaders attaches X-CSRF-Token only on mutating methods", () => {
    global.document.cookie = "gg_csrf_token=secret-csrf";
    const getHeaders = buildRequestHeaders("GET", { Accept: "application/json" });
    assert.strictEqual(getHeaders["X-CSRF-Token"], undefined);

    const postHeaders = buildRequestHeaders("POST", { "Content-Type": "application/json" });
    assert.strictEqual(postHeaders["X-CSRF-Token"], "secret-csrf");
    assert.strictEqual(postHeaders["Content-Type"], "application/json");
    global.document.cookie = "";
  });
});

test.describe("Frontend Unit Tests - Billing UI Helpers", () => {
  test("renderBillingCard hides card when billing disabled or user missing", () => {
    let hidden = false;
    const prevGetEl = global.document.getElementById;
    global.document.getElementById = (id) => {
      if (id === "billingSettingsCard") {
        return { classList: { add: (c) => { if (c === "hidden") hidden = true; }, remove: () => { hidden = false; } } };
      }
      return null;
    };
    state.billing.enabled = false;
    state.auth.user = { id: "u1" };
    renderBillingCard();
    assert.strictEqual(hidden, true);
    global.document.getElementById = prevGetEl;
  });

  test("handleBillingReturnQueryParams cleans billing and session_id params", async () => {
    let replacedUrl = null;
    const prevReplace = global.window.history.replaceState;
    global.window.history.replaceState = (_st, _t, url) => { replacedUrl = url; };
    global.window.location.pathname = "/";
    global.window.location.search = "?billing=canceled&session_id=cs_123&foo=bar";
    global.window.location.hash = "#settings";

    const prevGetEl = global.document.getElementById;
    const prevSetTimeout = global.setTimeout;
    global.setTimeout = (fn) => { return 0; };
    global.document.getElementById = () => ({ appendChild() {}, classList: { add() {}, remove() {}, toggle() {} } });
    await handleBillingReturnQueryParams();
    global.document.getElementById = prevGetEl;
    global.setTimeout = prevSetTimeout;
    assert.strictEqual(replacedUrl, "/?foo=bar#settings");

    global.window.location.search = "";
    global.window.history.replaceState = prevReplace;
  });
});

test.describe("Frontend Unit Tests - Ley 21.719 Privacy Confirmation", () => {
  test("isPurgeConfirmationValid enforces ELIMINAR and password when required", () => {
    assert.strictEqual(isPurgeConfirmationValid("ELIMINAR", "secret123", true), true);
    assert.strictEqual(isPurgeConfirmationValid("  ELIMINAR  ", "secret123", true), true);
    assert.strictEqual(isPurgeConfirmationValid("eliminar", "secret123", true), false);
    assert.strictEqual(isPurgeConfirmationValid("ELIMINAR", "", true), false);
    assert.strictEqual(isPurgeConfirmationValid("ELIMINAR", "   ", true), false);
    assert.strictEqual(isPurgeConfirmationValid("ELIMINAR", "", false), true);
  });
});

test.describe("Frontend Unit Tests - Onboarding & Multi-Currency Helpers", () => {
  test("fmtCurrency formats CLP, USD, EUR and preserves fmtCLP default", () => {
    assert.strictEqual(fmtCurrency(1500, "CLP"), "$1.500");
    assert.strictEqual(fmtCurrency(-25000, "CLP"), "-$25.000");
    assert.match(fmtCurrency(1250.5, "USD"), /US\$1,250\.50|\$1,250\.50/);
    assert.match(fmtCurrency(99.95, "EUR"), /€|99[.,]95/);
    state.workspace = { default_currency: "CLP" };
    assert.strictEqual(fmtCLP(1500), "$1.500");
  });

  test("shouldShowOnboarding returns true only when needs_onboarding is true", () => {
    assert.strictEqual(shouldShowOnboarding(null), false);
    assert.strictEqual(shouldShowOnboarding({ needs_onboarding: false }), false);
    assert.strictEqual(shouldShowOnboarding({ needs_onboarding: true }), true);
  });

  test("validateOnboardingStep validates steps 1, 2, and 3", () => {
    const s1Bad = validateOnboardingStep(1, { workspace_name: "   ", workspace_type: "personal" });
    assert.strictEqual(s1Bad.valid, false);

    const s1Ok = validateOnboardingStep(1, { workspace_name: "Mi Hogar", workspace_type: "household" });
    assert.strictEqual(s1Ok.valid, true);

    const s2Bad = validateOnboardingStep(2, { default_currency: "XYZ" });
    assert.strictEqual(s2Bad.valid, false);

    const s2Ok = validateOnboardingStep(2, { default_currency: "USD" });
    assert.strictEqual(s2Ok.valid, true);

    const s3BadCard = validateOnboardingStep(3, {
      account_type: "credit_card",
      account_name: " ",
      last4: "12a",
      credit_limit: -10,
    });
    assert.strictEqual(s3BadCard.valid, false);
    assert.ok(s3BadCard.errors.length >= 2);

    const s3OkCard = validateOnboardingStep(3, {
      account_type: "credit_card",
      account_name: "CMR Visa",
      last4: "4321",
      credit_limit: 1000000,
    });
    assert.strictEqual(s3OkCard.valid, true);

    const s3OkCash = validateOnboardingStep(3, {
      account_type: "cash",
      initial_balance: 50000,
    });
    assert.strictEqual(s3OkCash.valid, true);
  });

  test("buildOnboardingPayload trims strings and formats account types", () => {
    const ccPayload = buildOnboardingPayload({
      workspace_name: "  Empresa Norte  ",
      workspace_type: "business",
      default_currency: "USD",
      account_type: "credit_card",
      account_name: "  Visa Corp  ",
      bank: "  Santander  ",
      last4: "8899",
      credit_limit: "3000000",
      billing_day: "25",
      due_day: "10",
      color: "#2563eb",
    });
    assert.strictEqual(ccPayload.workspace_name, "Empresa Norte");
    assert.strictEqual(ccPayload.initial_account.account_type, "credit_card");
    assert.strictEqual(ccPayload.initial_account.name, "Visa Corp");
    assert.strictEqual(ccPayload.initial_account.last4, "8899");
    assert.strictEqual(ccPayload.initial_account.credit_limit, 3000000);
    assert.strictEqual(ccPayload.initial_account.billing_day, 25);
    assert.strictEqual(ccPayload.initial_account.due_day, 10);

    const debitPayload = buildOnboardingPayload({
      workspace_name: "Casa",
      workspace_type: "personal",
      default_currency: "CLP",
      account_type: "debit_checking",
      bank: "Banco Estado",
      initial_balance: "250000",
    });
    assert.strictEqual(debitPayload.initial_account.account_type, "debit_checking");
    assert.strictEqual(debitPayload.initial_account.bank, "Banco Estado");
    assert.strictEqual(debitPayload.initial_account.initial_balance, 250000);
  });

  test("formatWorkspaceSubtitle formats name and currency", () => {
    assert.strictEqual(
      formatWorkspaceSubtitle({ workspace_name: "Hogar Silva", default_currency: "CLP" }),
      "Hogar Silva · CLP"
    );
    assert.strictEqual(formatWorkspaceSubtitle(null), "Mi Espacio · CLP");
  });
});

function createMockClassList(initialClasses = []) {
  const set = new Set(initialClasses);
  return {
    add: (...cls) => cls.forEach((c) => set.add(c)),
    remove: (...cls) => cls.forEach((c) => set.delete(c)),
    contains: (c) => set.has(c),
    toggle: (c, force) => {
      if (force === undefined) {
        if (set.has(c)) {
          set.delete(c);
          return false;
        }
        set.add(c);
        return true;
      }
      if (force) set.add(c);
      else set.delete(c);
      return Boolean(force);
    },
  };
}

test.describe("Frontend Unit Tests - Issue #46 Regressions", () => {
  test("renderKPIs in debit_checking mode does not throw ReferenceError (TDZ)", () => {
    const prevGetElementById = global.document.getElementById;
    const prevAccountType = state.dash.accountType;
    const prevCreditCardId = state.dash.creditCardId;
    const prevCreditCards = state.creditCards;
    const prevData = state.dash.data;

    try {
      const scenarios = [
        { creditCards: [], creditCardId: "all" },
        { creditCards: [{ id: 1, is_active: 1 }], creditCardId: "all" },
        { creditCards: [{ id: 1, is_active: 1 }, { id: 2, is_active: 1 }], creditCardId: "1" },
      ];

      for (const sc of scenarios) {
        const kpiGridEl = { innerHTML: "" };
        let clickListener = null;
        const kpiUncatCardEl = {
          addEventListener: (evt, fn) => {
            if (evt === "click") clickListener = fn;
          },
        };

        global.document.getElementById = (id) => {
          if (id === "kpiGrid") return kpiGridEl;
          if (id === "kpiUncatCard") return kpiUncatCardEl;
          return prevGetElementById(id);
        };

        state.dash.accountType = "debit_checking";
        state.dash.creditCardId = sc.creditCardId;
        state.creditCards = sc.creditCards;
        state.dash.data = { kpis: { uncategorized_count: 2 } };

        assert.doesNotThrow(() => {
          renderKPIs({
            debit_balance: 500000,
            debit_raw_balance: 500000,
            debit_future_income: 0,
            income_total: 1000000,
            debit_spent: 200000,
            transfers_total: 50000,
            payments_total: 100000,
            tx_count: 12,
            uncategorized_count: 2,
          });
        });

        assert.ok(kpiGridEl.innerHTML.includes("Saldo Disponible"));
        assert.ok(kpiGridEl.innerHTML.includes("Ingresos del Período"));
        assert.ok(kpiGridEl.innerHTML.includes("Egresos Débito"));
        assert.ok(kpiGridEl.innerHTML.includes("Flujo Neto del Mes"));
        assert.strictEqual(typeof clickListener, "function");
      }
    } finally {
      global.document.getElementById = prevGetElementById;
      state.dash.accountType = prevAccountType;
      state.dash.creditCardId = prevCreditCardId;
      state.creditCards = prevCreditCards;
      state.dash.data = prevData;
    }
  });

  test("closeAllModals closes creditCardModal and purgeAccountModal", () => {
    const prevGetElementById = global.document.getElementById;
    const prevOpenModal = state.openModal;
    const prevHistoryState = global.history.state;
    const prevSuppress = historyNav.suppressPopstate;

    try {
      assert.ok(Array.isArray(MODAL_IDS));
      assert.ok(MODAL_IDS.includes("creditCardModal"));
      assert.ok(MODAL_IDS.includes("purgeAccountModal"));

      for (const modalId of ["creditCardModal", "purgeAccountModal"]) {
        const modalEl = { classList: createMockClassList(["hidden"]) };
        global.document.getElementById = (id) => (id === modalId ? modalEl : null);

        state.openModal = null;
        openModal(modalId);
        assert.strictEqual(modalEl.classList.contains("hidden"), false);
        assert.strictEqual(state.openModal, modalId);

        closeAllModals({ fromHistory: true });
        assert.strictEqual(modalEl.classList.contains("hidden"), true);
        assert.strictEqual(state.openModal, null);
      }
    } finally {
      global.document.getElementById = prevGetElementById;
      state.openModal = prevOpenModal;
      global.history.state = prevHistoryState;
      historyNav.suppressPopstate = prevSuppress;
    }
  });

  test("handlePopState closes creditCardModal / purgeAccountModal on Back without reloading view", () => {
    const prevGetElementById = global.document.getElementById;
    const prevOpenModal = state.openModal;
    const prevTab = state.tab;
    const prevHistoryState = global.history.state;
    const prevSuppress = historyNav.suppressPopstate;
    const prevIdx = historyNav.index;

    try {
      for (const modalId of ["creditCardModal", "purgeAccountModal"]) {
        const modalEl = { classList: createMockClassList(["hidden"]) };
        global.document.getElementById = (id) => (id === modalId ? modalEl : null);

        state.tab = "settings";
        state.openModal = null;
        openModal(modalId);
        assert.strictEqual(modalEl.classList.contains("hidden"), false);
        assert.strictEqual(state.openModal, modalId);

        const baseSnap = { ...buildHistorySnapshot(null), tab: "settings", modal: null, idx: 0 };
        handlePopState({ state: baseSnap });

        assert.strictEqual(modalEl.classList.contains("hidden"), true);
        assert.strictEqual(state.openModal, null);
      }
    } finally {
      global.document.getElementById = prevGetElementById;
      state.openModal = prevOpenModal;
      state.tab = prevTab;
      global.history.state = prevHistoryState;
      historyNav.suppressPopstate = prevSuppress;
      historyNav.index = prevIdx;
    }
  });

  test("closeAllModals applies defensive fallback for dynamic modals in state.openModal", () => {
    const prevGetElementById = global.document.getElementById;
    const prevOpenModal = state.openModal;
    const prevHistoryState = global.history.state;
    const prevSuppress = historyNav.suppressPopstate;

    try {
      const dynamicId = "customDynamicModal";
      const modalEl = { classList: createMockClassList(["hidden"]) };
      global.document.getElementById = (id) => (id === dynamicId ? modalEl : null);

      state.openModal = null;
      openModal(dynamicId);
      assert.strictEqual(modalEl.classList.contains("hidden"), false);
      assert.strictEqual(state.openModal, dynamicId);

      closeAllModals({ fromHistory: true });
      assert.strictEqual(modalEl.classList.contains("hidden"), true);
      assert.strictEqual(state.openModal, null);
    } finally {
      global.document.getElementById = prevGetElementById;
      state.openModal = prevOpenModal;
      global.history.state = prevHistoryState;
      historyNav.suppressPopstate = prevSuppress;
    }
  });
});

test.describe("Frontend Unit Tests - Emergency Fund Net Liquidity (Issue #65)", () => {
  test("renderNetWorth displays net liquidity, cycle deduction, deficit, and zero-cycle states", () => {
    const prevGetEl = global.document.getElementById;
    const wrap = { innerHTML: "" };
    const subEl = { textContent: "" };
    global.document.getElementById = (id) => {
      if (id === "netWorthSummary") return wrap;
      if (id === "netWorthSub") return subEl;
      return null;
    };

    try {
      state.workspace = { default_currency: "CLP" };

      // Normal case with current_cycle_due > 0
      renderNetWorth({
        assets: {
          debit_balance: 1000000,
          mercado_pago_balance: 0,
          cash_balance: 0,
          fintual_balance: 0,
          liquid_cash: 1000000,
          net_liquid_cash: 890000,
          emergency_liquid_cash: 890000,
          third_party_receivable: 0,
        },
        liabilities: {
          own_installments_debt: 60000,
          third_party_installments_debt: 0,
          cmr_current_1c: 80000,
          current_cycle_due: 110000,
          total_liabilities: 140000,
          by_card: [],
        },
        net_worth: 860000,
        monthly_base_burn: 500000,
        emergency_months: 1.78,
        emergency_target_months: 6,
        emergency_target_amount: 3000000,
      });
      assert.ok(wrap.innerHTML.includes("Liquidez neta $890.000 (−$110.000 ciclo)"));

      // Deficit case: net_liquid_cash < 0 and progress bar clamped to 0%
      renderNetWorth({
        assets: {
          debit_balance: 200000,
          mercado_pago_balance: 0,
          cash_balance: 0,
          fintual_balance: 0,
          liquid_cash: 200000,
          net_liquid_cash: -300000,
          emergency_liquid_cash: 0,
          third_party_receivable: 0,
        },
        liabilities: {
          own_installments_debt: 0,
          third_party_installments_debt: 0,
          cmr_current_1c: 500000,
          current_cycle_due: 500000,
          total_liabilities: 500000,
          by_card: [],
        },
        net_worth: -300000,
        monthly_base_burn: 500000,
        emergency_months: 0,
        emergency_target_months: 6,
        emergency_target_amount: 3000000,
      });
      assert.ok(wrap.innerHTML.includes("Déficit de liquidez -$300.000 (Bruto $200.000 − Ciclo $500.000)"));
      assert.ok(wrap.innerHTML.includes("width:0%"));

      // Zero cycle due case
      renderNetWorth({
        assets: {
          debit_balance: 1000000,
          mercado_pago_balance: 0,
          cash_balance: 0,
          fintual_balance: 0,
          liquid_cash: 1000000,
          net_liquid_cash: 1000000,
          emergency_liquid_cash: 1000000,
          third_party_receivable: 0,
        },
        liabilities: {
          own_installments_debt: 0,
          third_party_installments_debt: 0,
          cmr_current_1c: 0,
          current_cycle_due: 0,
          total_liabilities: 0,
          by_card: [],
        },
        net_worth: 1000000,
        monthly_base_burn: 500000,
        emergency_months: 2.0,
        emergency_target_months: 6,
        emergency_target_amount: 3000000,
      });
      assert.ok(wrap.innerHTML.includes("de tu colchón objetivo en liquidez neta"));
    } finally {
      global.document.getElementById = prevGetEl;
    }
  });

  test("renderMonthHealthCard displays net liquidity and cycle deduction", () => {
    const prevGetEl = global.document.getElementById;
    const card = { classList: { add() {}, remove() {} } };
    const grid = { innerHTML: "", querySelectorAll: () => [] };
    const badge = { textContent: "", style: {} };
    const titleEl = { textContent: "" };
    const subEl = { textContent: "" };
    global.document.getElementById = (id) => {
      if (id === "monthHealthCard") return card;
      if (id === "monthHealthGrid") return grid;
      if (id === "monthHealthBadge") return badge;
      if (id === "monthHealthTitle") return titleEl;
      if (id === "monthHealthSub") return subEl;
      return null;
    };

    try {
      state.dash.accountType = "all";
      state.dash.titular = "all";
      state.dash.data = { by_category: [] };
      state.netWorth = {
        active_fixed_total: 400000,
        emergency_months: 1.78,
        emergency_target_months: 6,
        assets: { fintual_balance: 0, liquid_cash: 1000000, net_liquid_cash: 890000 },
        liabilities: { current_cycle_due: 110000 },
      };

      renderMonthHealthCard("2026-11", { income_total: 2000000 }, null);
      assert.ok(grid.innerHTML.includes("Liquidez neta $890.000 (−$110.000 ciclo)"));

      state.netWorth.liabilities.current_cycle_due = 0;
      state.netWorth.assets.net_liquid_cash = 1000000;
      renderMonthHealthCard("2026-11", { income_total: 2000000 }, null);
      assert.ok(grid.innerHTML.includes("Liquidez neta $1.000.000 · Fintual en $0 (Config.)"));
    } finally {
      global.document.getElementById = prevGetEl;
    }
  });
});

test.describe("Frontend Unit Tests - Session & Storage Isolation", () => {
  test("getScopedPrefKey, readPref, writePref isolate preferences per user and keep flat keys without user", () => {
    localStorage.clear();
    state.auth.user = null;
    assert.strictEqual(getScopedPrefKey(PREF_KEYS.activeCard), PREF_KEYS.activeCard);
    writePref(PREF_KEYS.activeCard, "99");
    assert.strictEqual(readPref(PREF_KEYS.activeCard, "all"), "99");

    state.auth.user = { id: "user-a", email: "a@example.com" };
    assert.strictEqual(getScopedPrefKey(PREF_KEYS.activeCard), `${PREF_KEYS.activeCard}::user-a`);
    writePref(PREF_KEYS.activeCard, "5");
    writePref(PREF_KEYS.month, "2026-03");
    assert.strictEqual(readPref(PREF_KEYS.activeCard, "all"), "5");

    state.auth.user = { id: "user-b", email: "b@example.com" };
    assert.strictEqual(readPref(PREF_KEYS.activeCard, "all"), "all");
    assert.strictEqual(readPref(PREF_KEYS.month, "latest"), "latest");
    writePref(PREF_KEYS.activeCard, "12");
    assert.strictEqual(readPref(PREF_KEYS.activeCard, "all"), "12");

    clearUserPrefs("user-a");
    state.auth.user = { id: "user-a", email: "a@example.com" };
    assert.strictEqual(readPref(PREF_KEYS.activeCard, "all"), "all");

    state.auth.user = { id: "user-b", email: "b@example.com" };
    assert.strictEqual(readPref(PREF_KEYS.activeCard, "all"), "12");
    state.auth.user = null;
    localStorage.clear();
  });

  test("resetSessionState clears business state, filters, workspace and billing status", () => {
    state.tab = "transactions";
    state.categories = [{ id: 1, name: "Comida" }];
    state.creditCards = [{ id: 5, name: "CMR A" }];
    state.workspace.workspace_name = "Usuario A";
    state.dash.month = "2026-03";
    state.dash.creditCardId = "5";
    state.txFilters.creditCardId = "5";
    state.txFilters.search = "uber";
    state.transactions = [{ id: 100 }];
    state.projections = { months: [1] };
    state.netWorth = { net_worth: 500000 };
    state.rules = [{ id: 1 }];
    state.billing.status = { tier: "pro", is_pro: true };
    state.openModal = "txModal";
    state.cameFromDash = true;

    resetSessionState();

    assert.strictEqual(state.tab, "dashboard");
    assert.deepStrictEqual(state.categories, []);
    assert.deepStrictEqual(state.creditCards, []);
    assert.strictEqual(state.workspace.workspace_name, "Mi Espacio");
    assert.strictEqual(state.dash.month, "latest");
    assert.strictEqual(state.dash.creditCardId, "all");
    assert.strictEqual(state.txFilters.creditCardId, "all");
    assert.strictEqual(state.txFilters.search, "");
    assert.deepStrictEqual(state.transactions, []);
    assert.strictEqual(state.projections, null);
    assert.strictEqual(state.netWorth, null);
    assert.deepStrictEqual(state.rules, []);
    assert.strictEqual(state.billing.status, null);
    assert.strictEqual(state.openModal, null);
    assert.strictEqual(state.cameFromDash, false);
  });
});

test.describe("Frontend Unit Tests - AbortController & Concurrent Fetch Cancellation (Issue #53)", () => {
  test("isAbortError identifies DOMException and Error with name AbortError", () => {
    assert.strictEqual(isAbortError(new DOMException("Aborted", "AbortError")), true);
    const err = new Error("Aborted");
    err.name = "AbortError";
    assert.strictEqual(isAbortError(err), true);
    assert.strictEqual(isAbortError(new Error("Network error")), false);
    assert.strictEqual(isAbortError(null), false);
    assert.strictEqual(isAbortError(undefined), false);
  });

  test("beginRequest aborts previous controller for same key without affecting other keys", () => {
    abortAllRequests();
    const req1 = beginRequest("transactions");
    const reqDash = beginRequest("dashboard");
    assert.strictEqual(req1.signal.aborted, false);
    assert.strictEqual(reqDash.signal.aborted, false);

    const req2 = beginRequest("transactions");
    assert.strictEqual(req1.signal.aborted, true);
    assert.strictEqual(req2.signal.aborted, false);
    assert.strictEqual(reqDash.signal.aborted, false);

    abortRequest("dashboard");
    assert.strictEqual(reqDash.signal.aborted, true);
    assert.strictEqual(req2.signal.aborted, false);

    abortAllRequests();
    assert.strictEqual(req2.signal.aborted, true);
  });

  test("resetSessionState aborts all in-flight requests", () => {
    abortAllRequests();
    const req = beginRequest("history");
    assert.strictEqual(req.signal.aborted, false);
    resetSessionState();
    assert.strictEqual(req.signal.aborted, true);
  });

  test("api() aborts without retry when signal is aborted during 401 refresh", async () => {
    const prevFetch = global.fetch;
    let fetchCount = 0;
    const controller = new AbortController();
    registerAuthHandlers({
      onRefresh: async () => {
        controller.abort();
        return true;
      },
    });
    global.fetch = async () => {
      fetchCount += 1;
      return { status: 401, ok: false, json: async () => ({}) };
    };
    try {
      await assert.rejects(
        () => api("/api/transactions", { signal: controller.signal }),
        (err) => isAbortError(err)
      );
      assert.strictEqual(fetchCount, 1);
    } finally {
      registerAuthHandlers({});
      global.fetch = prevFetch;
    }
  });

  test("concurrent loadTransactions calls abort previous request, avoid error toast, and keep latest state", async () => {
    const prevFetch = global.fetch;
    const prevGetEl = global.document.getElementById;
    const prevQuerySel = global.document.querySelector;
    const prevCreateEl = global.document.createElement;
    const toasts = [];
    global.document.querySelector = () => null;
    global.document.createElement = (tag) => {
      if (tag === "template") {
        return { innerHTML: "", content: { querySelectorAll: () => [] } };
      }
      return prevCreateEl(tag);
    };
    global.document.getElementById = (id) => {
      if (id === "toastContainer") {
        return { appendChild(el) { toasts.push(el); } };
      }
      return { ...prevGetEl(id), appendChild() {}, querySelector: () => null };
    };

    const resolvers = [];
    global.fetch = (url, opts = {}) => {
      return new Promise((resolve, reject) => {
        const idx = resolvers.length;
        resolvers.push({ resolve, reject, url, signal: opts.signal });
        if (opts.signal) {
          opts.signal.addEventListener("abort", () => {
            reject(new DOMException("Aborted", "AbortError"));
          });
        }
      });
    };

    try {
      state.transactions = [];
      const p1 = loadTransactions();
      const p2 = loadTransactions();

      assert.strictEqual(resolvers.length, 2);
      assert.strictEqual(resolvers[0].signal.aborted, true);
      assert.strictEqual(resolvers[1].signal.aborted, false);

      resolvers[1].resolve({
        ok: true,
        status: 200,
        json: async () => [{ id: 999, description_clean: "Latest" }],
      });

      await Promise.all([p1, p2]);
      assert.strictEqual(state.transactions.length, 1);
      assert.strictEqual(state.transactions[0].id, 999);
      assert.strictEqual(toasts.length, 0);
    } finally {
      abortAllRequests();
      global.fetch = prevFetch;
      global.document.getElementById = prevGetEl;
      global.document.querySelector = prevQuerySel;
      global.document.createElement = prevCreateEl;
    }
  });

  test("concurrent loadDashboard and loadProjections abort previous requests without error toast", async () => {
    const prevFetch = global.fetch;
    const prevGetEl = global.document.getElementById;
    const toasts = [];
    global.document.getElementById = (id) => {
      if (id === "toastContainer") {
        return { appendChild(el) { toasts.push(el); } };
      }
      return prevGetEl(id);
    };

    const calls = [];
    global.fetch = (url, opts = {}) => {
      return new Promise((resolve, reject) => {
        calls.push({ url, signal: opts.signal, resolve, reject });
        if (opts.signal) {
          opts.signal.addEventListener("abort", () => {
            reject(new DOMException("Aborted", "AbortError"));
          });
        }
      });
    };

    try {
      const d1 = loadDashboard();
      const d2 = loadDashboard();
      assert.strictEqual(calls[0].signal.aborted, true);
      assert.strictEqual(calls[1].signal.aborted, true);
      // Resolve d2 calls with minimal valid payloads or let them fail? Wait:
      // resolve d2 with minimal payloads so d2 completes cleanly without error toast
      calls[2].resolve({ ok: true, status: 200, json: async () => ({ months: [], active_month: "2026-11", kpis: {}, by_category: [] }) });
      calls[3].resolve({ ok: true, status: 200, json: async () => ({ assets: {}, liabilities: {} }) });
      await Promise.all([d1, d2]);

      const projCallsStart = calls.length;
      const pr1 = loadProjections();
      const pr2 = loadProjections();
      assert.strictEqual(calls[projCallsStart].signal.aborted, true);
      assert.strictEqual(calls[projCallsStart + 1].signal.aborted, true);
      assert.strictEqual(calls[projCallsStart + 2].signal.aborted, true);
      calls[projCallsStart + 3].resolve({ ok: true, status: 200, json: async () => ({ months: [] }) });
      calls[projCallsStart + 4].resolve({ ok: true, status: 200, json: async () => ({ assets: {}, liabilities: {} }) });
      calls[projCallsStart + 5].resolve({ ok: true, status: 200, json: async () => ({ items: [], count: 0 }) });
      await Promise.all([pr1, pr2]);

      assert.strictEqual(toasts.length, 0);
    } finally {
      abortAllRequests();
      global.fetch = prevFetch;
      global.document.getElementById = prevGetEl;
    }
  });
});

test.describe("Frontend Unit Tests - Bulk Edit & Split Transactions (Issue #56)", () => {
  test("MODAL_IDS includes splitTxModal and resetSessionState clears selectedTxIds", () => {
    assert.ok(MODAL_IDS.includes("splitTxModal"));
    state.selectedTxIds.add(10);
    state.selectedTxIds.add(20);
    state.lastSelectedTxId = 20;
    resetSessionState();
    assert.strictEqual(state.selectedTxIds.size, 0);
    assert.strictEqual(state.lastSelectedTxId, null);
  });

  test("distributeEqualSplit splits integer amounts with exact sum", () => {
    const p2 = distributeEqualSplit(10000, 2);
    assert.deepStrictEqual(p2, [5000, 5000]);

    const p3 = distributeEqualSplit(10000, 3);
    assert.strictEqual(p3.length, 3);
    assert.strictEqual(p3.reduce((a, b) => a + b, 0), 10000);
    assert.ok(p3.every((v) => Number.isInteger(v) && v > 0));
  });

  test("validateSplitParts enforces >=2 parts, positive amounts, and exact sum", () => {
    assert.strictEqual(validateSplitParts(10000, [{ amount: 6000 }, { amount: 4000 }]).valid, true);

    const missing = validateSplitParts(10000, [{ amount: 6000 }, { amount: 3000 }]);
    assert.strictEqual(missing.valid, false);
    assert.strictEqual(missing.remaining, 1000);

    const over = validateSplitParts(10000, [{ amount: 6000 }, { amount: 5000 }]);
    assert.strictEqual(over.valid, false);
    assert.strictEqual(over.remaining, -1000);

    const nonPos = validateSplitParts(10000, [{ amount: 10000 }, { amount: 0 }]);
    assert.strictEqual(nonPos.valid, false);

    const tooFew = validateSplitParts(10000, [{ amount: 10000 }]);
    assert.strictEqual(tooFew.valid, false);
  });
});

test.describe("Frontend Unit Tests - Reconciliation UI Helpers", () => {
  test("renderTxReconciliationBadgeHtml renders confirmed and suggested badges safely", () => {
    assert.strictEqual(renderTxReconciliationBadgeHtml({}), "");
    const conf = renderTxReconciliationBadgeHtml({
      reconciliation_status: "confirmed",
      reconciliation_kind: "card_payment",
      reconciliation_counterpart_account: "credit_cmr",
      reconciliation_counterpart_description: "PAGO CMR <script>",
    });
    assert.ok(conf.includes("tx-rec-badge is-confirmed"));
    assert.ok(conf.includes("⇄ Conciliado"));
    assert.ok(!conf.includes("<script>"));

    const sugg = renderTxReconciliationBadgeHtml({
      reconciliation_status: "suggested",
      reconciliation_kind: "internal_transfer",
    });
    assert.ok(sugg.includes("tx-rec-badge is-suggested"));
    assert.ok(sugg.includes("⇄ Sugerido"));
  });

  test("renderReconciliationCardHtml renders pair legs and actions by status", () => {
    assert.strictEqual(formatAccountLabel("mercado_pago"), "Mercado Pago");
    const cardSugg = renderReconciliationCardHtml({
      id: 42,
      kind: "internal_transfer",
      status: "suggested",
      confidence: 80,
      source_account: "debit_checking",
      source_date: "2026-11-05",
      source_description: "TRASPASO MP",
      source_monto: 50000,
      target_account: "mercado_pago",
      target_date: "2026-11-05",
      target_description: "ABONO MP",
      target_monto: 50000,
    });
    assert.ok(cardSugg.includes("Sugerido"));
    assert.ok(cardSugg.includes("Traspaso propio · 80%"));
    assert.ok(cardSugg.includes("rec-confirm-btn"));
    assert.ok(cardSugg.includes("rec-reject-btn"));
    assert.ok(cardSugg.includes("-$50.000"));
    assert.ok(cardSugg.includes("+$50.000"));

    const cardConf = renderReconciliationCardHtml({
      id: 43,
      kind: "card_payment",
      status: "confirmed",
      confidence: 98,
      source_account: "debit_checking",
      source_date: "2026-11-10",
      source_description: "PAGO CMR",
      source_monto: 120000,
      target_account: "credit_cmr",
      target_date: "2026-11-10",
      target_description: "PAGO EN LINEA",
      target_valor_cuota: -120000,
    });
    assert.ok(cardConf.includes("Confirmado"));
    assert.ok(cardConf.includes("rec-unlink-btn"));
    assert.ok(!cardConf.includes("rec-confirm-btn"));
  });

  test("resetSessionState clears netWorthHistory and whatIf state", () => {
    state.netWorthHistory = { count: 2, items: [] };
    state.whatIf = {
      active: true,
      newPurchases: [{ label: "Test", total_amount: 100000, installments: 3 }],
      prepayments: [],
      result: { delta: { total_savings: -100000 } },
    };
    resetSessionState();
    assert.strictEqual(state.netWorthHistory, null);
    assert.strictEqual(state.whatIf.active, false);
    assert.deepStrictEqual(state.whatIf.newPurchases, []);
    assert.deepStrictEqual(state.whatIf.prepayments, []);
    assert.strictEqual(state.whatIf.result, null);
  });

  test("whatif pure helpers format deltas, build payload, and summarize net worth history", () => {
    assert.strictEqual(formatWhatIfDelta(150000), "+$150.000");
    assert.strictEqual(formatWhatIfDelta(-50000), "−$50.000");
    assert.strictEqual(formatWhatIfDelta(0), "$0");

    const payload = buildWhatIfSimulationPayload(
      {
        newPurchases: [{ label: "Bike", total_amount: "300000", installments: "6", monthly_interest_rate_pct: "1.5", credit_card_id: "2" }],
        prepayments: [{ transaction_id: "10", prepay_month: "2026-07", mode: "full" }],
      },
      { monthsAhead: 12, titular: "Titular", scenario: "plan", creditCardId: "2" }
    );
    assert.strictEqual(payload.months_ahead, 12);
    assert.strictEqual(payload.credit_card_id, 2);
    assert.strictEqual(payload.new_purchases[0].total_amount, 300000);
    assert.strictEqual(payload.new_purchases[0].monthly_interest_rate_pct, 1.5);
    assert.strictEqual(payload.prepayments[0].extra_amount, null);

    const emptyHist = summarizeNetWorthHistoryDelta(null);
    assert.strictEqual(emptyHist.hasHistory, false);

    const twoHist = summarizeNetWorthHistoryDelta({
      items: [{ month: "2026-05", net_worth: 100000 }, { month: "2026-06", net_worth: 250000 }],
      mom_delta: 150000,
      mom_pct: 150.0,
      period_delta: 150000,
    });
    assert.strictEqual(twoHist.hasHistory, true);
    assert.ok(twoHist.momLabel.includes("+$150.000"));
    assert.ok(twoHist.momLabel.includes("+150%"));
    assert.ok(twoHist.periodLabel.includes("+$150.000"));
  });
});

test.describe("Frontend Unit Tests - Theme, Custom Dialogs & Accessibility", () => {
  test("no native prompt/confirm/alert calls remain in app/static/js", () => {
    const fs = require("fs");
    const files = fs.readdirSync(jsDir).filter((f) => f.endsWith(".js"));
    const offenders = [];
    for (const file of files) {
      const content = fs.readFileSync(path.join(jsDir, file), "utf8");
      const lines = content.split(/\r?\n/);
      lines.forEach((line, idx) => {
        if (/^\s*\/\//.test(line)) return;
        if (/\b(prompt|confirm|alert)\s*\(/.test(line)) {
          offenders.push(`${file}:${idx + 1}: ${line.trim()}`);
        }
      });
    }
    assert.deepStrictEqual(offenders, []);
  });

  test("theme.js resolves initial theme, applies, toggles, and persists", async () => {
    const { resolveInitialTheme, applyTheme, toggleTheme } = await load("theme.js");
    global.localStorage.clear();
    global.document.documentElement = { dataset: {} };
    global.window.matchMedia = (q) => ({
      matches: q === "(prefers-color-scheme: dark)",
      addEventListener() {},
    });

    assert.strictEqual(resolveInitialTheme(), "dark");
    global.localStorage.setItem(PREF_KEYS.theme, "light");
    assert.strictEqual(resolveInitialTheme(), "light");

    applyTheme("dark");
    assert.strictEqual(global.document.documentElement.dataset.theme, "dark");
    assert.strictEqual(global.localStorage.getItem(PREF_KEYS.theme), "dark");

    const next = toggleTheme();
    assert.strictEqual(next, "light");
    assert.strictEqual(global.document.documentElement.dataset.theme, "light");
    assert.strictEqual(global.localStorage.getItem(PREF_KEYS.theme), "light");
  });

  test("dialogs.js exports confirmDialog and promptDialog", async () => {
    const dialogs = await load("dialogs.js");
    assert.strictEqual(typeof dialogs.confirmDialog, "function");
    assert.strictEqual(typeof dialogs.promptDialog, "function");
  });
});

test("Frontend Unit Tests - Historical Category Filter & Median (Issue #88)", async (t) => {
  await t.test("computeMedian handles empty, odd, and even series", async () => {
    const { computeMedian } = await load("matrix.js");
    assert.strictEqual(computeMedian([]), 0);
    assert.strictEqual(computeMedian([300, 100, 200]), 200);
    assert.strictEqual(computeMedian([100, 200, 300, 1000]), 250);
  });

  await t.test("computeCategoryAvgSummary recalculates totals, median, and shares when filtering categories", async () => {
    const { computeCategoryAvgSummary } = await load("matrix.js");
    const matrix = {
      closed_months: ["2026-09", "2026-10", "2026-11"],
      avg_total: 1000,
      median_total: 900,
      rows: [
        {
          category_id: 1,
          name: "Supermercado",
          color: "#10b981",
          by_month: { "2026-09": 300, "2026-10": 400, "2026-11": 500 },
          by_month_no_installments: { "2026-09": 300, "2026-10": 350, "2026-11": 400 },
          avg: 400,
          avg_no_installments: 350,
          median: 400,
          median_no_installments: 350,
          min_month: 300,
          max_month: 500,
        },
        {
          category_id: 2,
          name: "Viajes",
          color: "#4f46e5",
          by_month: { "2026-09": 0, "2026-10": 300, "2026-11": 1500 },
          by_month_no_installments: { "2026-09": 0, "2026-10": 150, "2026-11": 900 },
          avg: 600,
          avg_no_installments: 350,
          median: 300,
          median_no_installments: 150,
          min_month: 0,
          max_month: 1500,
        },
      ],
    };

    const all = computeCategoryAvgSummary(matrix, { noInst: false, activeCatKeys: null });
    assert.strictEqual(all.avgTotal, 1000);
    assert.strictEqual(all.medianTotal, 900);
    assert.strictEqual(all.sortedRows.length, 2);
    assert.strictEqual(all.topCat.name, "Viajes");

    const onlyMarket = computeCategoryAvgSummary(matrix, {
      noInst: false,
      activeCatKeys: new Set(["1"]),
    });
    assert.strictEqual(onlyMarket.avgTotal, 400);
    assert.strictEqual(onlyMarket.medianTotal, 400);
    assert.strictEqual(onlyMarket.closedAccumTotal, 1200);
    assert.strictEqual(onlyMarket.sortedRows.length, 1);
    assert.strictEqual(onlyMarket.sortedRows[0]._share, 100);

    const onlyMarketNoInst = computeCategoryAvgSummary(matrix, {
      noInst: true,
      activeCatKeys: new Set(["1"]),
    });
    assert.strictEqual(onlyMarketNoInst.avgTotal, 350);
    assert.strictEqual(onlyMarketNoInst.medianTotal, 350);

    const none = computeCategoryAvgSummary(matrix, {
      noInst: false,
      activeCatKeys: new Set(),
    });
    assert.strictEqual(none.avgTotal, 0);
    assert.strictEqual(none.medianTotal, 0);
    assert.strictEqual(none.sortedRows.length, 0);
    assert.strictEqual(none.topCat, null);
  });

  test("drillDownToTransactions with eligible months preserves months filter and passes months query param", () => {
    const prevFetch = global.fetch;
    const prevQuerySel = global.document.querySelector;
    const prevGetEl = global.document.getElementById;
    const prevScrollTo = global.window.scrollTo;
    const els = new Map();
    const fetchedUrls = [];
    global.document.getElementById = (id) => {
      if (!els.has(id)) {
        els.set(id, { ...prevGetEl(id), id, value: "", checked: false, disabled: false, innerHTML: "", textContent: "", querySelector: () => null, classList: { toggle() {}, add() {}, remove() {} } });
      }
      return els.get(id);
    };
    global.document.querySelector = () => null;
    global.window.scrollTo = () => {};
    global.fetch = (url, opts = {}) => {
      fetchedUrls.push(String(url));
      return new Promise((_resolve, reject) => {
        opts?.signal?.addEventListener("abort", () => {
          reject(new DOMException("Aborted", "AbortError"));
        });
      });
    };
    try {
      state.tab = "history";
      state.dash.month = "2026-12";
      state.categories = [{ id: 1, name: "Supermercado", subcategories: [{ id: 2, name: "Super" }] }];

      drillDownToTransactions({
        month: "all",
        months: ["2026-08", "2026-10"],
        txType: "gasto",
        categoryId: "1",
        subcategoryId: "2",
        onlyUncat: false,
      });

      assert.strictEqual(state.tab, "transactions");
      assert.strictEqual(state.txFilters.month, "all");
      assert.deepStrictEqual(state.txFilters.months, ["2026-08", "2026-10"]);
      assert.strictEqual(state.txFilters.categoryId, "1");
      assert.strictEqual(state.txFilters.subcategoryId, "2");
      assert.ok(fetchedUrls[0].includes("months=2026-08%2C2026-10"));

      // Direct tab switch (without fromDash/fromHistory) still syncs "all" to dash.month
      state.tab = "dashboard";
      state.txFilters.month = "all";
      state.txFilters.months = null;
      switchTab("transactions");
      assert.strictEqual(state.txFilters.month, "2026-12");
    } finally {
      abortAllRequests();
      global.fetch = prevFetch;
      global.document.querySelector = prevQuerySel;
      global.document.getElementById = prevGetEl;
      global.window.scrollTo = prevScrollTo;
    }
  });
});

test.describe("Frontend Unit Tests - Extended Utils, API & Storage Helpers", () => {
  test("fmtShortCLP, suggestPattern, formatActiveMonths, isGenericThirdPartyName, appliesToMonth", () => {
    assert.strictEqual(fmtShortCLP(1500000), "$1.5M");
    assert.strictEqual(fmtShortCLP(-1500000), "-$1.5M");
    assert.strictEqual(fmtShortCLP(50000), "$50k");
    assert.strictEqual(fmtShortCLP(500), "$500");
    assert.strictEqual(fmtShortCLP(null), "$0");

    assert.strictEqual(suggestPattern("MERPAGO*UBER EATS*"), "UBER EATS");
    assert.strictEqual(suggestPattern("TUU*CAFE"), "CAFE");
    assert.strictEqual(suggestPattern("DL*SPOTIFY"), "SPOTIFY");
    assert.strictEqual(suggestPattern("PAYU *STORE"), "STORE");
    assert.strictEqual(suggestPattern("CUOTAS SIN INTERES TIENDA"), "TIENDA");
    assert.strictEqual(suggestPattern("REDGLOBA*FARMACIA"), "FARMACIA");

    assert.strictEqual(formatActiveMonths("7,8,9"), "Jul, Ago, Sep");
    assert.strictEqual(formatActiveMonths(""), "Todos");
    assert.strictEqual(formatActiveMonths(null), "Todos");

    assert.strictEqual(isGenericThirdPartyName(""), true);
    assert.strictEqual(isGenericThirdPartyName("Avance por cobrar"), true);
    assert.strictEqual(isGenericThirdPartyName("por cobrar"), true);
    assert.strictEqual(isGenericThirdPartyName("Juan"), false);

    assert.strictEqual(appliesToMonth({ is_active: 0, active_months: "7" }, "2026-07"), false);
    assert.strictEqual(appliesToMonth({ is_active: 1, active_months: "" }, "2026-07"), true);
    assert.strictEqual(appliesToMonth({ is_active: 1, active_months: "7,8" }, "2026-07"), true);
    assert.strictEqual(appliesToMonth({ is_active: 1, active_months: "7,8" }, "2026-09"), false);
  });

  test("fmtCurrency handles PEN/COP/MXN/ARS/unknown/NaN and fmtCLP delegates to workspace currency", () => {
    assert.ok(fmtCurrency(1500, "PEN").includes("S/"));
    assert.ok(fmtCurrency(1500, "COP").includes("$"));
    assert.ok(fmtCurrency(1500, "MXN").includes("MX$"));
    assert.ok(fmtCurrency(1500, "ARS").includes("$"));
    assert.strictEqual(fmtCurrency(1500, "UNKNOWN"), "$1.500");
    assert.strictEqual(fmtCurrency(NaN, "CLP"), "$0");
    assert.strictEqual(fmtCurrency(Infinity, "CLP"), "$0");

    const prevWs = state.workspace;
    state.workspace = { default_currency: "USD" };
    try {
      assert.ok(fmtCLP(100).includes("US$"));
    } finally {
      state.workspace = prevWs;
    }
  });

  test("api handles happy path, 401 refresh retry, 401 failure, and non-OK errors", async () => {
    const prevFetch = global.fetch;
    try {
      // Happy path
      global.fetch = async () => ({
        ok: true,
        status: 200,
        json: async () => ({ ok: true, count: 3 }),
      });
      const okRes = await api("/api/test");
      assert.deepStrictEqual(okRes, { ok: true, count: 3 });

      // 401 -> refresh true -> single retry succeeds
      let calls = 0;
      global.fetch = async () => {
        calls++;
        if (calls === 1) return { ok: false, status: 401, json: async () => ({ detail: "Expired" }) };
        return { ok: true, status: 200, json: async () => ({ retried: true }) };
      };
      registerAuthHandlers({ onRefresh: async () => true, onUnauthorized: () => {} });
      const retryRes = await api("/api/retry");
      assert.deepStrictEqual(retryRes, { retried: true });
      assert.strictEqual(calls, 2);

      // 401 -> refresh false -> onUnauthorized called
      let unauthCalled = false;
      global.fetch = async () => ({ ok: false, status: 401, json: async () => ({}) });
      registerAuthHandlers({ onRefresh: async () => false, onUnauthorized: () => { unauthCalled = true; } });
      await assert.rejects(() => api("/api/fail401"), /Sesión expirada/);
      assert.strictEqual(unauthCalled, true);

      // Non-OK with detail vs fallback
      global.fetch = async () => ({ ok: false, status: 400, json: async () => ({ detail: "Dato inválido" }) });
      await assert.rejects(() => api("/api/bad"), /Dato inválido/);

      global.fetch = async () => ({ ok: false, status: 500, json: async () => { throw new Error("not json"); } });
      await assert.rejects(() => api("/api/err500"), /Error 500/);
    } finally {
      global.fetch = prevFetch;
      registerAuthHandlers({ onRefresh: null, onUnauthorized: null });
    }
  });

  test("writePref null removes key and localStorage errors are caught", () => {
    localStorage.clear();
    writePref("test_k", "val");
    assert.strictEqual(readPref("test_k", "fb"), "val");
    writePref("test_k", null);
    assert.strictEqual(readPref("test_k", "fb"), "fb");

    const prevStorage = global.localStorage;
    global.localStorage = {
      getItem() { throw new Error("disabled"); },
      setItem() { throw new Error("quota"); },
      removeItem() { throw new Error("disabled"); },
    };
    try {
      assert.strictEqual(readPref("k", "fallback"), "fallback");
      assert.doesNotThrow(() => writePref("k", "v"));
    } finally {
      global.localStorage = prevStorage;
    }
  });
});

test.describe("Frontend Unit Tests - Navigation Snapshots, Selects & Matrix Helpers", () => {
  test("buildHashFromSnapshot, parseHashToSnapshot, and applySnapshotToState cover history, projections, transactions", () => {
    assert.strictEqual(parseHashToSnapshot(""), null);

    const baseSnap = buildHistorySnapshot();
    const histSnap = {
      ...baseSnap,
      tab: "history",
      dash: {
        ...baseSnap.dash,
        amountMode: "monto",
        accountType: "debit_checking",
        creditCardId: "2",
        titular: "Titular",
        historyCategory: "Alimentación",
        matrixView: "lines",
        avgMode: "no_inst",
      },
    };
    const histHash = buildHashFromSnapshot(histSnap);
    const parsedHist = parseHashToSnapshot(histHash);
    assert.strictEqual(parsedHist.tab, "history");
    assert.strictEqual(parsedHist.dash.amountMode, "monto");
    assert.strictEqual(parsedHist.dash.matrixView, "lines");
    assert.strictEqual(parsedHist.dash.avgMode, "no_inst");

    const projSnap = { ...baseSnap, tab: "projections", projScenario: "optimistic", projCreditCardId: "3" };
    const parsedProj = parseHashToSnapshot(buildHashFromSnapshot(projSnap));
    assert.strictEqual(parsedProj.tab, "projections");
    assert.strictEqual(parsedProj.projScenario, "optimistic");
    assert.strictEqual(parsedProj.projCreditCardId, "3");

    const txSnap = {
      ...baseSnap,
      tab: "transactions",
      txFilters: {
        month: "2026-03",
        monthMode: "purchase_month",
        accountType: "credit_cmr",
        creditCardId: "1",
        titular: "Adicional",
        categoryId: "5",
        subcategoryId: "12",
        budgetScope: "in_budget",
        onlyUncat: true,
        uploadId: "9",
      },
    };
    const parsedTx = parseHashToSnapshot(buildHashFromSnapshot(txSnap));
    assert.strictEqual(parsedTx.txFilters.onlyUncat, true);
    assert.strictEqual(parsedTx.txFilters.budgetScope, "in_budget");
    assert.strictEqual(parsedTx.txFilters.uploadId, 9);

    applySnapshotToState(parsedHist);
    assert.strictEqual(state.dash.matrixView, "lines");
    assert.strictEqual(state.dash.avgMode, "no_inst");
  });

  test("selects helpers & formatAccountLabel & rejected reconciliation card", () => {
    assert.strictEqual(formatCreditCardLabel({ name: "CMR", last4: "1234" }), "CMR (#1234)");
    assert.strictEqual(formatCreditCardLabel({ name: "Visa", last4: "" }), "Visa");

    state.categories = [{ id: 10, name: "Salud", subcategories: [{ id: 101, name: "Farmacia" }] }];
    assert.strictEqual(getSubcategories("10").length, 1);
    assert.strictEqual(getSubcategories(999).length, 0);

    assert.strictEqual(formatAccountLabel("credit_cmr"), "CMR Crédito");
    assert.strictEqual(formatAccountLabel("debit_checking"), "Débito");
    assert.strictEqual(formatAccountLabel("cash"), "Efectivo");
    assert.strictEqual(formatAccountLabel(null), "Cuenta");

    const rejCard = renderReconciliationCardHtml({
      id: 44,
      kind: "card_payment",
      status: "rejected",
      confidence: 70,
      source_account: "debit_checking",
      source_date: "2026-11-10",
      source_description: "<img src=x onerror=alert(1)>",
      source_monto: 10000,
      target_account: "credit_cmr",
      target_date: "2026-11-10",
      target_description: "PAGO",
      target_valor_cuota: -10000,
    });
    assert.ok(rejCard.includes("Rechazado"));
    assert.ok(rejCard.includes("rec-confirm-btn"));
    assert.ok(rejCard.includes("rec-restore-btn"));
    assert.ok(!rejCard.includes("rec-unlink-btn"));
    assert.ok(!rejCard.includes("<img src=x"));
  });

  test("transactions pure HTML renderers (renderSubOptionsHtml, renderTxBudgetTagHtml, renderTxRowHtml)", () => {
    state.categories = [{ id: 1, name: "Comida", subcategories: [{ id: 11, name: "Super" }] }];
    const opts = renderSubOptionsHtml(1, 11);
    assert.ok(opts.includes('value="11" selected'));
    assert.ok(opts.includes("Super"));

    assert.ok(renderTxBudgetTagHtml({ in_budget: true }).includes("En presupuesto"));
    assert.ok(renderTxBudgetTagHtml({ in_budget: false, budget_exclusion_reason: "gasto_fijo" }).includes("Gasto fijo"));
    assert.ok(renderTxBudgetTagHtml({ in_budget: false, budget_exclusion_reason: "cuota" }).includes("Cuota"));
    assert.ok(renderTxBudgetTagHtml({ in_budget: false, budget_exclusion_reason: "ignorado" }).includes("Ignorado"));
    assert.ok(renderTxBudgetTagHtml({ in_budget: false, budget_exclusion_reason: "sin_presupuesto", tx_type: "gasto" }).includes("Sin tope"));

    const rowHtml = renderTxRowHtml({
      id: 5,
      purchase_date: "2026-03-10",
      billing_cycle: "2026-03",
      account_type: "mercado_pago",
      tx_type: "gasto",
      description_clean: "COMPRA <script>",
      titular_adicional: "Titular",
      monto: 15000,
      valor_cuota: 15000,
      cuotas_pendientes: 0,
      is_split_child: true,
      category_id: 1,
      subcategory_id: 11,
    });
    assert.ok(rowHtml.includes("MP"));
    assert.ok(!rowHtml.includes("<script>"));
    assert.ok(rowHtml.includes("$15.000"));
  });

  test("matrix series helpers (getMatrixSeriesContext, getDefaultActiveMatrixKeys, ensureActiveMatrixSeries)", () => {
    const matrix = {
      months: ["2026-01", "2026-02"],
      rows: [
        { category_id: 1, name: "Comida", color: "#10b981", by_month: { "2026-01": 100, "2026-02": 200 }, avg: 150, total: 300 },
        { category_id: null, name: "Sin categoría", color: "#64748b", by_month: { "2026-01": 50, "2026-02": 50 }, avg: 50, total: 100 },
      ],
    };
    state.dash.matrixSubcatCategory = "all";
    const ctx = getMatrixSeriesContext(matrix);
    assert.strictEqual(ctx.isSubMode, false);
    assert.strictEqual(ctx.items.length, 2);

    const defaults = getDefaultActiveMatrixKeys(ctx.items);
    assert.ok(defaults.has("1"));
    assert.ok(!defaults.has("none"));

    state.dash.activeMatrixCats = new Set(["nonexistent_key"]);
    const active = ensureActiveMatrixSeries(ctx);
    assert.ok(!active.has("nonexistent_key"));
    assert.ok(active.has("1"));
  });

  test("computeManualValorCuota and buildManualTransactionPayload", () => {
    assert.strictEqual(computeManualValorCuota(120000, 6), 20000);
    assert.strictEqual(computeManualValorCuota(100000, 3), 33333);
    assert.strictEqual(computeManualValorCuota(120000, 1), 120000);
    assert.strictEqual(computeManualValorCuota(120000, 0), 120000);
    assert.strictEqual(computeManualValorCuota("", 3), 0);
    assert.strictEqual(computeManualValorCuota(NaN, 3), 0);

    // credit_cmr in cuotas with auto valor_cuota
    const p1 = buildManualTransactionPayload({
      accountType: "credit_cmr",
      creditCardId: "2",
      rawType: "gasto",
      purchaseDate: "2026-04-10",
      titularAdicional: "Titular",
      description: "Notebook",
      monto: "120000",
      cuotasPendientes: "6",
      valorCuota: "",
      categoryId: "1",
      subcategoryId: "11",
      thirdPartyName: "Ignored",
      billingCycle: "",
      notes: "  sin interes  ",
    });
    assert.deepStrictEqual(p1, {
      account_type: "credit_cmr",
      credit_card_id: 2,
      bank_account_id: null,
      tx_type: "gasto",
      is_income: false,
      purchase_date: "2026-04-10",
      titular_adicional: "Titular",
      description: "Notebook",
      monto: 120000,
      cuotas_pendientes: 6,
      valor_cuota: 20000,
      category_id: 1,
      subcategory_id: 11,
      third_party_name: null,
      billing_cycle: null,
      notes: "sin interes",
    });

    // credit_cmr in cuotas with explicit valor_cuota (interest)
    const p2 = buildManualTransactionPayload({
      accountType: "credit_cmr",
      creditCardId: "1",
      rawType: "gasto",
      purchaseDate: "2026-04-10",
      titularAdicional: "Adicional",
      description: "TV",
      monto: 120000,
      cuotasPendientes: 6,
      valorCuota: 22000,
      categoryId: "1",
      subcategoryId: "",
      thirdPartyName: "",
      billingCycle: "2026-05",
      notes: "",
    });
    assert.strictEqual(p2.valor_cuota, 22000);
    assert.strictEqual(p2.billing_cycle, "2026-05");
    assert.strictEqual(p2.notes, null);
    assert.strictEqual(p2.subcategory_id, null);

    // credit_cmr 1 payment -> valor_cuota: null
    const p3 = buildManualTransactionPayload({
      accountType: "credit_cmr",
      rawType: "pago_anticipado",
      purchaseDate: "2026-04-10",
      description: "Abono",
      monto: 50000,
      cuotasPendientes: 0,
      valorCuota: 50000,
      categoryId: "1",
      subcategoryId: "11",
    });
    assert.strictEqual(p3.valor_cuota, null);
    assert.strictEqual(p3.category_id, null);
    assert.strictEqual(p3.subcategory_id, null);

    // debit_checking -> forces cuotas=0, valor_cuota=null, credit_card_id=null, titular="Titular"
    const p4 = buildManualTransactionPayload({
      accountType: "debit_checking",
      creditCardId: "1",
      rawType: "transferencia_in",
      purchaseDate: "2026-04-10",
      titularAdicional: "Adicional",
      description: "Traspaso",
      monto: 30000,
      cuotasPendientes: 3,
      valorCuota: 10000,
      categoryId: "1",
    });
    assert.strictEqual(p4.tx_type, "transferencia");
    assert.strictEqual(p4.is_income, true);
    assert.strictEqual(p4.cuotas_pendientes, 0);
    assert.strictEqual(p4.valor_cuota, null);
    assert.strictEqual(p4.credit_card_id, null);
    assert.strictEqual(p4.titular_adicional, "Titular");

    // terceros -> clears category/subcategory and keeps trimmed third_party_name
    const p5 = buildManualTransactionPayload({
      accountType: "credit_cmr",
      rawType: "terceros",
      purchaseDate: "2026-04-10",
      description: "Avance",
      monto: 90000,
      cuotasPendientes: 3,
      categoryId: "1",
      subcategoryId: "11",
      thirdPartyName: "  Amigo B  ",
    });
    assert.strictEqual(p5.category_id, null);
    assert.strictEqual(p5.subcategory_id, null);
    assert.strictEqual(p5.third_party_name, "Amigo B");
    assert.strictEqual(p5.valor_cuota, 30000);
  });
});

test.describe("Frontend Unit Tests - Security UI Regressions (Issue #102)", () => {
  test("renderMatrixLineChart and renderMatrixStackedChart escape dataset values in SVG tooltips", () => {
    const prevGetEl = global.document.getElementById;
    const prevInnerWidth = global.window.innerWidth;
    const prevInnerHeight = global.window.innerHeight;
    global.window.innerWidth = 1024;
    global.window.innerHeight = 768;

    const payload = "<img src=x onerror=alert(1)>";
    const tooltipEl = {
      innerHTML: "",
      style: {},
      classList: { add() {}, remove() {} },
      getBoundingClientRect: () => ({ width: 120, height: 40 }),
    };
    const subEl = { textContent: "" };

    function makeMockContainer(selector, datasetFactory) {
      const listeners = {};
      const node = {
        dataset: datasetFactory(),
        addEventListener(ev, fn) {
          listeners[ev] = fn;
        },
        trigger(ev, e) {
          if (listeners[ev]) listeners[ev](e);
        },
      };
      return {
        innerHTML: "",
        className: "",
        querySelectorAll(sel) {
          return sel === selector ? [node] : [];
        },
        _node: node,
      };
    }

    const matrix = {
      months: ["2026-01", "2026-02"],
      rows: [
        {
          category_id: 1,
          name: payload,
          color: "#10b981",
          by_month: { "2026-01": 15000, "2026-02": 20000 },
          avg: 17500,
          total: 35000,
        },
      ],
    };
    state.dash.matrixSubcatCategory = "all";
    state.dash.activeMatrixCats = new Set(["1"]);

    try {
      const lineWrap = makeMockContainer(".matrix-pt", () => ({
        ym: "2026-01",
        month: "Enero 2026",
        catKey: "1",
        subId: "",
        catName: payload,
        val: "15000",
        avg: "17500",
      }));
      global.document.getElementById = (id) => {
        if (id === "categoryMatrixContainer") return lineWrap;
        if (id === "categoryMatrixSub") return subEl;
        if (id === "chartTooltip") return tooltipEl;
        return null;
      };

      renderMatrixLineChart(matrix, "2026-01");
      lineWrap._node.trigger("mousemove", { clientX: 50, clientY: 50 });
      assert.ok(tooltipEl.innerHTML.includes("&lt;img src=x onerror=alert(1)&gt;"));
      assert.ok(!tooltipEl.innerHTML.includes("<img"));

      tooltipEl.innerHTML = "";
      const stackWrap = makeMockContainer(".matrix-seg", () => ({
        ym: "2026-01",
        month: "Enero 2026",
        catKey: "1",
        subId: "",
        catName: payload,
        val: "15000",
        pct: "100",
      }));
      global.document.getElementById = (id) => {
        if (id === "categoryMatrixContainer") return stackWrap;
        if (id === "categoryMatrixSub") return subEl;
        if (id === "chartTooltip") return tooltipEl;
        return null;
      };

      renderMatrixStackedChart(matrix, "2026-01");
      stackWrap._node.trigger("mousemove", { clientX: 50, clientY: 50 });
      assert.ok(tooltipEl.innerHTML.includes("&lt;img src=x onerror=alert(1)&gt;"));
      assert.ok(!tooltipEl.innerHTML.includes("<img"));
    } finally {
      global.document.getElementById = prevGetEl;
      global.window.innerWidth = prevInnerWidth;
      global.window.innerHeight = prevInnerHeight;
    }
  });

  test("renderTxRowHtml sanitizes credit_card_color against CSS injection", () => {
    state.categories = [{ id: 1, name: "Comida", subcategories: [] }];
    const rowHtml = renderTxRowHtml({
      id: 99,
      purchase_date: "2026-03-10",
      billing_cycle: "2026-03",
      account_type: "credit_cmr",
      credit_card_name: "CMR",
      credit_card_color: "red; background-image:url(https://evil)",
      tx_type: "gasto",
      description_clean: "TEST",
      titular_adicional: "Titular",
      monto: 10000,
      valor_cuota: 10000,
      cuotas_pendientes: 0,
      category_id: 1,
    });
    assert.ok(rowHtml.includes("--card-color:#4338ca"));
    assert.ok(!rowHtml.includes("background-image"));
  });

  test("renderHistoryChart sanitizes barBaseColor and escapes tooltip month", () => {
    const prevGetEl = global.document.getElementById;
    const prevInnerWidth = global.window.innerWidth;
    const prevInnerHeight = global.window.innerHeight;
    global.window.innerWidth = 1024;
    global.window.innerHeight = 768;

    const tooltipEl = {
      innerHTML: "",
      style: {},
      classList: { add() {}, remove() {} },
      getBoundingClientRect: () => ({ width: 120, height: 40 }),
    };
    const listeners = {};
    const barNode = {
      dataset: {
        ym: "2026-01",
        month: "<img src=x onerror=alert(1)>",
        partial: "0",
        own: "10000",
        cred: "10000",
        deb: "0",
        inc: "0",
        third: "0",
      },
      addEventListener(ev, fn) {
        listeners[ev] = fn;
      },
    };
    const containerEl = {
      innerHTML: "",
      querySelectorAll(sel) {
        return sel === ".hist-bar" ? [barNode] : [];
      },
    };

    try {
      global.document.getElementById = (id) => {
        if (id === "categoryMatrixContainer") return containerEl;
        if (id === "chartTooltip") return tooltipEl;
        return null;
      };
      renderHistoryChart(
        [{ month: "2026-01", own_spent: 10000, credit_spent: 10000, debit_spent: 0, third_party_total: 0 }],
        0,
        { barBaseColor: 'red" onload="alert(1)', categoryKey: "1", categoryName: "Comida" }
      );
      assert.ok(containerEl.innerHTML.includes('fill="#4f46e5"'));
      assert.ok(containerEl.innerHTML.includes("background:#4f46e5"));
      assert.ok(!containerEl.innerHTML.includes('onload="alert(1)'));

      listeners.mousemove({ clientX: 50, clientY: 50 });
      assert.ok(tooltipEl.innerHTML.includes("&lt;img src=x onerror=alert(1)&gt;"));
      assert.ok(!tooltipEl.innerHTML.includes("<img"));
    } finally {
      global.document.getElementById = prevGetEl;
      global.window.innerWidth = prevInnerWidth;
      global.window.innerHeight = prevInnerHeight;
    }
  });
});

test.describe("Frontend Unit Tests - buildMonthOptionsHtml", () => {
  test("groups future and current/historical months with optgroup", () => {
    const html = buildMonthOptionsHtml(
      ["2027-02", "2027-01", "2026-12", "2026-11"],
      "2026-12",
      "2026-12"
    );
    assert.ok(html.includes('<optgroup label="Meses futuros">'));
    assert.ok(html.includes('<optgroup label="Mes actual e histórico">'));
    assert.ok(html.indexOf('value="2027-02"') < html.indexOf('value="2027-01"'));
    assert.ok(html.indexOf('value="2027-01"') < html.indexOf('Mes actual e histórico'));
    assert.ok(html.includes('<option value="2026-12" selected>Diciembre 2026</option>'));
    assert.ok(!html.includes('<option value="2027-01" selected>'));
  });

  test("marks selected future month properly", () => {
    const html = buildMonthOptionsHtml(
      ["2027-03", "2026-12"],
      "2027-03",
      "2026-12"
    );
    assert.ok(html.includes('<option value="2027-03" selected>Marzo 2027</option>'));
    assert.ok(html.includes('<option value="2026-12" >Diciembre 2026</option>'));
  });

  test("renders flat list without currentMonth or single group", () => {
    const noCurrent = buildMonthOptionsHtml(["2026-12", "2026-11"], "2026-11", null);
    assert.ok(!noCurrent.includes("<optgroup"));
    assert.ok(noCurrent.includes('<option value="2026-11" selected>Noviembre 2026</option>'));

    const allPast = buildMonthOptionsHtml(["2026-12", "2026-11"], "2026-12", "2026-12");
    assert.ok(!allPast.includes("<optgroup"));
    assert.ok(allPast.includes('<option value="2026-12" selected>Diciembre 2026</option>'));
  });

  test("renders empty placeholder when no months exist", () => {
    assert.strictEqual(buildMonthOptionsHtml([], null, "2026-12"), '<option value="latest">Sin datos</option>');
    assert.strictEqual(buildMonthOptionsHtml(null, null, "2026-12"), '<option value="latest">Sin datos</option>');
  });
});

test.describe("Frontend Unit Tests - Month Closing CMR (computeMonthClosingCmr)", () => {
  test("projected mode when real CMR billing is 0 and projected > 0", () => {
    const res = computeMonthClosingCmr({
      credit_spent: 0,
      third_party_total: 0,
      ignored_credit_total: 0,
      early_payments_total: 0,
      projected_cmr_own: 158421,
      projected_cmr_third_party: 100000,
      projected_cmr_total: 258421,
    });
    assert.strictEqual(res.mode, "projected");
    assert.strictEqual(res.realCmrBilling, 0);
    assert.strictEqual(res.cmrBilling, 258421);
    assert.strictEqual(res.label, "− Facturación CMR (proyectada)");
    assert.ok(res.subtext.includes("$158.421"));
    assert.ok(res.subtext.includes("$100.000"));
  });

  test("mixed mode adds real and projected CMR billing", () => {
    const res = computeMonthClosingCmr({
      credit_spent: 12000,
      third_party_total: 5000,
      ignored_credit_total: 0,
      early_payments_total: 0,
      projected_cmr_own: 158421,
      projected_cmr_third_party: 100000,
      projected_cmr_total: 258421,
    });
    assert.strictEqual(res.mode, "mixed");
    assert.strictEqual(res.realCmrBilling, 17000);
    assert.strictEqual(res.cmrBilling, 275421);
    assert.strictEqual(res.label, "− Facturación CMR (real + proy.)");
    assert.ok(res.subtext.includes("Real $17.000"));
    assert.ok(res.subtext.includes("Cuotas proy. $258.421"));
  });

  test("real mode when projected CMR total is 0", () => {
    const res = computeMonthClosingCmr({
      credit_spent: 80000,
      third_party_total: 20000,
      ignored_credit_total: 1000,
      early_payments_total: 5000,
      projected_cmr_own: 0,
      projected_cmr_third_party: 0,
      projected_cmr_total: 0,
    });
    assert.strictEqual(res.mode, "real");
    assert.strictEqual(res.realCmrBilling, 96000);
    assert.strictEqual(res.cmrBilling, 96000);
    assert.strictEqual(res.label, "− Facturación CMR");
    assert.ok(res.subtext.includes("Ignor. $1.000"));
    assert.ok(res.subtext.includes("Antic. −$5.000"));
  });

  test("nets early payments with projected installments in mixed mode", () => {
    const res = computeMonthClosingCmr({
      credit_spent: 0,
      third_party_total: 0,
      ignored_credit_total: 0,
      early_payments_total: 50000,
      projected_cmr_own: 158421,
      projected_cmr_third_party: 100000,
      projected_cmr_total: 258421,
    });
    assert.strictEqual(res.mode, "mixed");
    assert.strictEqual(res.realCmrBilling, -50000);
    assert.strictEqual(res.cmrBilling, 208421);
    assert.ok(res.subtext.includes("Antic. −$50.000"));
  });
});

test.describe("Frontend Unit Tests - Issue #140 Card Filter Global Isolation", () => {
  test("getClosingBillingLabel formats multi-card, single non-CMR card, and fallback labels", () => {
    assert.strictEqual(
      getClosingBillingLabel({ cards: [{ name: "CMR" }, { name: "Cencosud" }], useProjected: false }),
      "− Facturación Tarjetas"
    );
    assert.strictEqual(
      getClosingBillingLabel({ cards: [{ name: "CMR" }, { name: "Cencosud" }], useProjected: true }),
      "− Facturación Tarjetas (proyectada)"
    );
    assert.strictEqual(
      getClosingBillingLabel({ cards: [{ name: "Cencosud" }], useProjected: false }),
      "− Facturación Cencosud"
    );
    assert.strictEqual(
      getClosingBillingLabel({ cards: [], useProjected: false }),
      "− Facturación CMR"
    );
  });

  test("resolveCardCupoBreakdown & renderKPIs scope cupo and metadata to selected card", () => {
    const prevGetEl = global.document.getElementById;
    const prevAccountType = state.dash.accountType;
    const prevCreditCardId = state.dash.creditCardId;
    const prevCreditCards = state.creditCards;
    const prevNetWorth = state.netWorth;
    const prevData = state.dash.data;
    const prevGlobalData = state.dash.globalData;

    const nw = {
      liabilities: {
        own_installments_debt: 300000,
        cmr_current_1c: 200000,
        third_party_installments_debt: 90000,
        by_card: [
          {
            credit_card_id: 1,
            own_installments_debt: 200000,
            current_cycle_1c: 150000,
            third_party_installments_debt: 50000,
          },
          {
            credit_card_id: 2,
            own_installments_debt: 100000,
            current_cycle_1c: 50000,
            third_party_installments_debt: 40000,
          },
        ],
      },
    };

    assert.deepStrictEqual(resolveCardCupoBreakdown(nw, { cmr_credit_used: 190000 }, "2"), {
      ownCmrUsed: 150000,
      thirdDebt: 40000,
    });
    assert.deepStrictEqual(resolveCardCupoBreakdown(nw, { cmr_credit_used: 590000 }, "all"), {
      ownCmrUsed: 500000,
      thirdDebt: 90000,
    });

    const kpiGridEl = { innerHTML: "" };
    const noopEl = {
      innerHTML: "",
      textContent: "",
      classList: { add() {}, remove() {}, toggle() {} },
      addEventListener() {},
      querySelectorAll: () => [],
      options: [],
    };
    global.document.getElementById = (id) => (id === "kpiGrid" ? kpiGridEl : noopEl);

    try {
      state.dash.accountType = "all";
      state.dash.creditCardId = "2";
      state.creditCards = [
        { id: 1, name: "CMR Falabella", is_active: 1 },
        { id: 2, name: "Cencosud", is_active: 1 },
      ];
      state.netWorth = nw;
      state.dash.data = { by_category: [], month_forecast: null, credit_cards_breakdown: [{ credit_card_id: 2, name: "Cencosud" }] };
      state.dash.globalData = {
        kpis: { income_total: 1500000, own_spent: 500000, savings_rate_pct: 66.7, net_savings_flow: 0 },
        month_forecast: null,
        credit_cards_breakdown: [
          { credit_card_id: 1, name: "CMR Falabella" },
          { credit_card_id: 2, name: "Cencosud" },
        ],
      };

      renderKPIs({
        own_spent: 150000,
        credit_spent: 150000,
        debit_spent: 0,
        total_budget: 0,
        cmr_credit_limit: 1000000,
        cmr_credit_used: 190000,
        third_party_total: 40000,
        ignored_credit_total: 5000,
        early_payments_total: 0,
        titular_spent: 120000,
        adicional_spent: 30000,
        income_total: 0,
        savings_rate_pct: null,
      }, { globalKpis: state.dash.globalData.kpis, globalForecast: null });

      assert.ok(kpiGridEl.innerHTML.includes("Gasto Cencosud"));
      assert.ok(kpiGridEl.innerHTML.includes("Cupo Cencosud"));
      assert.ok(kpiGridEl.innerHTML.includes("Propio: <strong>$150.000</strong>"));
      assert.ok(kpiGridEl.innerHTML.includes("Terc.: <strong>$40.000</strong>"));
      assert.ok(kpiGridEl.innerHTML.includes("Titular: <strong>$120.000</strong>"));
      assert.ok(kpiGridEl.innerHTML.includes("Adicional: <strong>$30.000</strong>"));
      assert.ok(kpiGridEl.innerHTML.includes("66.7%"));
      assert.ok(!kpiGridEl.innerHTML.includes("Sin ingresos"));
    } finally {
      global.document.getElementById = prevGetEl;
      state.dash.accountType = prevAccountType;
      state.dash.creditCardId = prevCreditCardId;
      state.creditCards = prevCreditCards;
      state.netWorth = prevNetWorth;
      state.dash.data = prevData;
      state.dash.globalData = prevGlobalData;
    }
  });

  test("loadDashboard keeps closing, forecast, net-worth, and card breakdown global when a card is selected", async () => {
    const prevFetch = global.fetch;
    const prevGetEl = global.document.getElementById;
    const prevDash = { ...state.dash };
    const prevCards = state.creditCards;
    const requestedUrls = [];
    const els = {};
    const makeEl = (id) => {
      if (!els[id]) {
        els[id] = {
          innerHTML: "",
          textContent: "",
          style: {},
          options: [],
          value: "",
          classList: createMockClassList(["hidden"]),
          addEventListener() {},
          setAttribute() {},
          querySelectorAll: () => [],
        };
      }
      return els[id];
    };
    global.document.getElementById = (id) => makeEl(id);

    const cardsList = [
      { credit_card_id: 1, name: "CMR", bank: "Falabella", credit_limit: 2000000, used_limit: 300000, period_spent: 300000 },
      { credit_card_id: 2, name: "Cencosud", bank: "Scotiabank", credit_limit: 1000000, used_limit: 100000, period_spent: 100000 },
    ];

    global.fetch = async (url) => {
      requestedUrls.push(String(url));
      if (String(url).startsWith("/api/analytics/net-worth")) {
        return {
          ok: true,
          json: async () => ({
            assets: { fintual_balance: 0, liquid_cash: 1000000, net_liquid_cash: 600000 },
            liabilities: { own_installments_debt: 0, cmr_current_1c: 400000, third_party_installments_debt: 0, current_cycle_due: 400000, by_card: [] },
            active_fixed_total: 200000,
            emergency_months: 3.0,
            emergency_target_months: 6,
          }),
        };
      }
      if (String(url).startsWith("/api/pending-items")) {
        return {
          ok: true,
          json: async () => ({ items: [], payable_total: 0, receivable_total: 0, needs_seed: false }),
        };
      }
      if (String(url).startsWith("/api/analytics/summary")) {
        const isFiltered = String(url).includes("credit_card_id=2");
        if (isFiltered) {
          return {
            ok: true,
            json: async () => ({
              available_months: ["2026-12"],
              selected_month: "2026-12",
              kpis: { own_spent: 100000, credit_spent: 100000, debit_spent: 0, debit_balance: 1000000, income_total: 0, total_budget: 0, cmr_credit_limit: 1000000, cmr_credit_used: 100000, uncategorized_count: 0 },
              by_category: [],
              top_expenses: [],
              income_by_category: [],
              income_items: [],
              credit_cards_breakdown: [cardsList[1]],
              month_forecast: { is_current_month: true, day_of_month: 15, days_in_month: 31, days_remaining: 16, estimated_total: 400000, spent_total: 10000, remaining_total: 390000, categories: [] },
            }),
          };
        }
        return {
          ok: true,
          json: async () => ({
            available_months: ["2026-12"],
            selected_month: "2026-12",
            kpis: { own_spent: 400000, credit_spent: 400000, debit_spent: 0, debit_balance: 1000000, income_total: 1500000, total_budget: 400000, cmr_credit_limit: 3000000, cmr_credit_used: 400000, uncategorized_count: 0, savings_rate_pct: 73.3 },
            by_category: [],
            top_expenses: [],
            income_by_category: [],
            income_items: [],
            credit_cards_breakdown: cardsList,
            month_forecast: { is_current_month: true, day_of_month: 15, days_in_month: 31, days_remaining: 16, estimated_total: 400000, spent_total: 300000, remaining_total: 100000, categories: [] },
          }),
        };
      }
      return { ok: true, json: async () => ({}) };
    };

    try {
      state.dash.month = "2026-12";
      state.dash.creditCardId = "2";
      state.dash.accountType = "all";
      state.creditCards = [
        { id: 1, name: "CMR", is_active: 1 },
        { id: 2, name: "Cencosud", is_active: 1 },
      ];
      await loadDashboard();
      await new Promise((r) => setImmediate(r));

      const nwUrl = requestedUrls.find((u) => u.startsWith("/api/analytics/net-worth"));
      assert.strictEqual(nwUrl, "/api/analytics/net-worth");
      assert.ok(requestedUrls.some((u) => u.startsWith("/api/analytics/summary") && u.includes("credit_card_id=2")));
      assert.ok(requestedUrls.some((u) => u.startsWith("/api/analytics/summary") && !u.includes("credit_card_id=")));

      // Global Saldo Total Neto: 1,000,000 - 400,000 = 600,000 (not 900,000)
      assert.ok(makeEl("monthClosingSummary").innerHTML.includes("− Facturación Tarjetas"));
      assert.ok(makeEl("monthClosingSummary").innerHTML.includes("$600.000"));
      assert.ok(!makeEl("monthClosingSummary").innerHTML.includes("$900.000"));

      // Global forecast: spent 300,000 of 400,000 (75%), closing 500,000
      assert.ok(makeEl("monthForecastBand").innerHTML.includes("Gastado $300.000 de $400.000 (75%)"));
      assert.ok(makeEl("monthForecastBand").innerHTML.includes("+$500.000"));

      // Card breakdown remains visible with both cards and card 2 marked active
      assert.strictEqual(makeEl("dashCreditCardsCard").classList.contains("hidden"), false);
      assert.ok(makeEl("dashCreditCardsGrid").innerHTML.includes('cc-breakdown-card active"'));
      assert.ok(makeEl("dashCreditCardsGrid").innerHTML.includes('data-cc-id="1"'));
      assert.ok(makeEl("dashCreditCardsGrid").innerHTML.includes('data-cc-id="2"'));
    } finally {
      global.fetch = prevFetch;
      global.document.getElementById = prevGetEl;
      state.dash = prevDash;
      state.creditCards = prevCards;
    }
  });

  test("loadProjections does not pass credit_card_id to /api/analytics/net-worth", async () => {
    const prevFetch = global.fetch;
    const prevGetEl = global.document.getElementById;
    const prevProjCard = state.projCreditCardId;
    const requestedUrls = [];
    global.document.getElementById = (id) => {
      if (id === "projHorizonSelect") return { value: "6" };
      if (id === "projTitularSelect") return { value: "all" };
      if (id === "projCreditCardSelect") return { value: "2" };
      return {
        innerHTML: "",
        textContent: "",
        classList: createMockClassList([]),
        addEventListener() {},
        querySelectorAll: () => [],
      };
    };
    global.fetch = async (url) => {
      requestedUrls.push(String(url));
      if (String(url).startsWith("/api/projections")) {
        return {
          ok: true,
          json: async () => ({
            months: [],
            by_card: [],
            fixed_expenses: [],
            variable_expenses: [],
            fixed_incomes: [],
            third_party_summary: [],
            active_plans: [],
          }),
        };
      }
      if (String(url).startsWith("/api/analytics/net-worth/history")) {
        return { ok: true, json: async () => ({ items: [] }) };
      }
      if (String(url).startsWith("/api/analytics/net-worth")) {
        return {
          ok: true,
          json: async () => ({
            assets: { debit_balance: 500000, mercado_pago_balance: 0, cash_balance: 0, fintual_balance: 0, liquid_cash: 500000, net_liquid_cash: 500000, emergency_liquid_cash: 500000, third_party_receivable: 0 },
            liabilities: { own_installments_debt: 0, third_party_installments_debt: 0, cmr_current_1c: 0, current_cycle_due: 0, total_liabilities: 0, by_card: [] },
            net_worth: 500000,
            monthly_base_burn: 250000,
            emergency_months: 2,
            emergency_target_months: 6,
            emergency_target_amount: 1500000,
          }),
        };
      }
      return { ok: true, json: async () => ({}) };
    };

    try {
      state.projCreditCardId = "2";
      await loadProjections();
      assert.ok(requestedUrls.some((u) => u.startsWith("/api/projections") && u.includes("credit_card_id=2")));
      assert.ok(requestedUrls.includes("/api/analytics/net-worth"));
      assert.ok(!requestedUrls.some((u) => u.startsWith("/api/analytics/net-worth?") && u.includes("credit_card_id=")));
    } finally {
      global.fetch = prevFetch;
      global.document.getElementById = prevGetEl;
      state.projCreditCardId = prevProjCard;
    }
  });

  test("drillDownToTransactions preserves state.dash.creditCardId", () => {
    const prevFetch = global.fetch;
    const prevQuerySel = global.document.querySelector;
    const prevDashCard = state.dash.creditCardId;
    const prevTxCard = state.txFilters.creditCardId;
    const fetchedUrls = [];
    global.document.querySelector = () => null;
    global.fetch = (url, opts = {}) => {
      fetchedUrls.push(String(url));
      return new Promise((_resolve, reject) => {
        opts?.signal?.addEventListener("abort", () => {
          reject(new DOMException("Aborted", "AbortError"));
        });
      });
    };
    try {
      state.dash.creditCardId = "2";
      state.txFilters.creditCardId = "all";
      drillDownToTransactions({ txType: "gasto", categoryId: "1", onlyUncat: false });
      assert.strictEqual(state.txFilters.creditCardId, "2");
      assert.ok(fetchedUrls.some((u) => u.includes("credit_card_id=2")));
    } finally {
      abortAllRequests();
      global.fetch = prevFetch;
      global.document.querySelector = prevQuerySel;
      state.dash.creditCardId = prevDashCard;
      state.txFilters.creditCardId = prevTxCard;
    }
  });
});

test("filterHistoryByMonths filtra barras por meses elegibles seleccionados", () => {
  const hist = [
    { month: "2026-01", own_spent: 100 },
    { month: "2026-02", own_spent: 0 },
    { month: "2026-03", own_spent: 300 },
  ];
  assert.deepStrictEqual(filterHistoryByMonths(hist, null).map((d) => d.month), ["2026-01", "2026-03"]);
  assert.deepStrictEqual(filterHistoryByMonths(hist, ["2026-03"]).map((d) => d.month), ["2026-03"]);
});

test.describe("Issue #115 - Dark Mode CSS/SVG & Session Clear", () => {
  test("styles.css targets .data-table in dark mode instead of nonexistent .table", () => {
    const fs = require("fs");
    const css = fs.readFileSync(path.join(__dirname, "../../app/static/styles.css"), "utf8");
    assert.ok(!/\[data-theme="dark"\]\s+\.table\b/.test(css), "should not have [data-theme=\"dark\"] .table");
    assert.ok(css.includes('[data-theme="dark"] .data-table thead th'));
    assert.ok(css.includes('[data-theme="dark"] .data-table tbody tr:hover td'));
    assert.ok(css.includes('[data-theme="dark"] #tab-transactions .data-table th'));
  });

  test("renderHistoryChart uses theme CSS variables instead of hardcoded light SVG colors", () => {
    const prevGetEl = global.document.getElementById;
    const containerEl = { innerHTML: "", querySelectorAll: () => [] };
    try {
      global.document.getElementById = (id) => (id === "categoryMatrixContainer" ? containerEl : null);
      renderHistoryChart(
        [{ month: "2026-01", own_spent: 10000, credit_spent: 10000, debit_spent: 0, third_party_total: 0 }],
        8000,
        { categoryKey: "all", partialMonths: new Set(["2026-01"]) }
      );
      assert.ok(containerEl.innerHTML.includes('stroke="var(--chart-grid)"'));
      assert.ok(containerEl.innerHTML.includes('fill="var(--chart-label)"'));
      assert.ok(containerEl.innerHTML.includes('fill="var(--chart-stroke-contrast)"'));
      assert.ok(containerEl.innerHTML.includes('fill="var(--chart-label-strong)"'));
      assert.ok(!containerEl.innerHTML.includes('stroke="#eef2f7"'));
      assert.ok(!containerEl.innerHTML.includes('fill="#ffffff"'));
    } finally {
      global.document.getElementById = prevGetEl;
    }
  });

  test("clearSessionDOM clears user data containers and hides session cards", async () => {
    const { clearSessionDOM } = await load("state.js");
    const prevGetEl = global.document.getElementById;
    const els = {
      kpiGrid: { innerHTML: "<div>secret</div>" },
      txTableBody: { innerHTML: "<tr><td>salary</td></tr>" },
      billingSettingsCard: { classList: { hidden: false, add(c) { if (c === "hidden") this.hidden = true; } } },
      txSummaryLine: { textContent: "42 movimientos" },
      rulesCountLine: { textContent: "9 reglas" },
      txSearchInput: { value: "farmacia" },
      pendingPayableTotal: { textContent: "$500.000" },
      pendingReceivableTotal: { textContent: "$120.000" },
    };
    try {
      global.document.getElementById = (id) => els[id] || null;
      clearSessionDOM();
      assert.strictEqual(els.kpiGrid.innerHTML, "");
      assert.strictEqual(els.txTableBody.innerHTML, "");
      assert.strictEqual(els.billingSettingsCard.classList.hidden, true);
      assert.strictEqual(els.txSummaryLine.textContent, "0 movimientos");
      assert.strictEqual(els.rulesCountLine.textContent, "0 reglas");
      assert.strictEqual(els.txSearchInput.value, "");
      assert.strictEqual(els.pendingPayableTotal.textContent, "$0");
      assert.strictEqual(els.pendingReceivableTotal.textContent, "$0");
    } finally {
      global.document.getElementById = prevGetEl;
    }
  });

  test("logout clears user localStorage prefs while preserving theme", async () => {
    const prevGetEl = global.document.getElementById;
    const prevFetch = global.fetch;
    const prevSetTimeout = global.setTimeout;
    const listeners = {};
    const makeEl = (id) => ({
      id,
      textContent: "",
      value: "",
      classList: { add() {}, remove() {}, toggle() {} },
      setAttribute() {},
      appendChild() {},
      addEventListener(ev, fn) { listeners[`${id}:${ev}`] = fn; },
    });
    try {
      localStorage.clear();
      global.setTimeout = () => 0;
      global.document.getElementById = (id) => makeEl(id);
      global.fetch = async (url) => {
        if (String(url).includes("/api/auth/status")) {
          return { ok: true, json: async () => ({ auth_enabled: true, authenticated: true, user: { id: "u-logout", email: "u@example.com" } }) };
        }
        return { ok: true, json: async () => ({}) };
      };
      const { initAuth } = await load("auth.js");
      let cleared = 0;
      await initAuth(async () => {}, { onSessionCleared: () => { cleared++; } });
      writePref(PREF_KEYS.month, "2026-05");
      writePref(PREF_KEYS.activeCard, "7");
      localStorage.setItem(PREF_KEYS.theme, "dark");

      await listeners["logoutBtn:click"]();

      assert.strictEqual(cleared, 1);
      assert.strictEqual(state.auth.user, null);
      assert.strictEqual(localStorage.getItem(`${PREF_KEYS.month}::u-logout`), null);
      assert.strictEqual(localStorage.getItem(`${PREF_KEYS.activeCard}::u-logout`), null);
      assert.strictEqual(localStorage.getItem(PREF_KEYS.theme), "dark");
    } finally {
      localStorage.clear();
      global.document.getElementById = prevGetEl;
      global.fetch = prevFetch;
      global.setTimeout = prevSetTimeout;
    }
  });
});

test.describe("Issue #154 - Bank Account Modal CSS class", () => {
  test("bankAccountForm uses existing modal-body class instead of nonexistent modal-form", () => {
    const fs = require("fs");
    const html = fs.readFileSync(path.join(__dirname, "../../app/static/index.html"), "utf8");
    const css = fs.readFileSync(path.join(__dirname, "../../app/static/styles.css"), "utf8");
    assert.ok(
      /<form\s+id="bankAccountForm"\s+class="modal-body">/.test(html),
      "bankAccountForm should use class='modal-body'"
    );
    assert.ok(
      !/class="[^"]*\bmodal-form\b[^"]*"/.test(html),
      "index.html should not reference nonexistent modal-form class"
    );
    assert.ok(
      /\.modal-body\s*\{/.test(css),
      "styles.css should define .modal-body"
    );
  });
});

test.describe("Issue #168 - AI category suggestions helpers", () => {
  test("buildSuggestionPatchPayload builds PATCH payload with and without rule", async () => {
    const { buildSuggestionPatchPayload } = await load("transactions.js");

    const withRule = buildSuggestionPatchPayload(
      {
        transaction_id: 10,
        tx_type: "gasto",
        category_id: 3,
        subcategory_id: 7,
        suggested_rule: {
          pattern: "JUMBO",
          match_type: "contains",
          titular_filter: "all",
          priority: 35,
          already_exists: false,
        },
      },
      { createRule: true }
    );
    assert.deepStrictEqual(withRule, {
      tx_type: "gasto",
      category_id: 3,
      clear_category: false,
      subcategory_id: 7,
      clear_subcategory: false,
      third_party_name: null,
      save_rule: true,
      rule_pattern: "JUMBO",
      rule_match_type: "contains",
      rule_titular_filter: "all",
      rule_priority: 35,
      apply_rule_to_existing: true,
    });

    const withoutRule = buildSuggestionPatchPayload(
      { transaction_id: 11, tx_type: "gasto", category_id: 3, subcategory_id: 7 },
      { createRule: false }
    );
    assert.strictEqual(withoutRule.save_rule, false);
    assert.strictEqual(withoutRule.rule_pattern, undefined);

    const terceros = buildSuggestionPatchPayload(
      { transaction_id: 12, tx_type: "gasto", category_id: 3, subcategory_id: 7 },
      { txType: "terceros", thirdPartyName: "  Hermano  ", createRule: false }
    );
    assert.strictEqual(terceros.tx_type, "terceros");
    assert.strictEqual(terceros.category_id, null);
    assert.strictEqual(terceros.clear_category, true);
    assert.strictEqual(terceros.subcategory_id, null);
    assert.strictEqual(terceros.clear_subcategory, true);
    assert.strictEqual(terceros.third_party_name, "Hermano");
  });

  test("formatConfidenceBadge classifies confidence levels", async () => {
    const { formatConfidenceBadge } = await load("transactions.js");
    assert.deepStrictEqual(formatConfidenceBadge(0.9), { label: "Alta · 90%", level: "high", pct: 90 });
    assert.deepStrictEqual(formatConfidenceBadge(0.6), { label: "Media · 60%", level: "mid", pct: 60 });
    assert.deepStrictEqual(formatConfidenceBadge(0.25), { label: "Baja · 25%", level: "low", pct: 25 });
    assert.deepStrictEqual(formatConfidenceBadge(1.5), { label: "Alta · 100%", level: "high", pct: 100 });
  });

  test("MODAL_IDS includes aiSuggestCatModal", async () => {
    const { MODAL_IDS } = await load("navigation.js");
    assert.ok(MODAL_IDS.includes("aiSuggestCatModal"));
  });
});

test.describe("Issue #121 - UX Polish helpers", () => {
  test("countActiveDashFilters counts non-default dashboard filters", async () => {
    const { countActiveDashFilters } = await import(pathToFileURL(path.join(jsDir, "selects.js")).href);
    assert.strictEqual(
      countActiveDashFilters({ accountType: "all", titular: "all", creditCardId: "all", bankAccountId: "all" }),
      0
    );
    assert.strictEqual(
      countActiveDashFilters({ accountType: "credit_cmr", titular: "Titular", creditCardId: "all", bankAccountId: "all" }),
      2
    );
    assert.strictEqual(
      countActiveDashFilters({ accountType: "debit_checking", titular: "all", creditCardId: "3", bankAccountId: "7" }),
      3
    );
  });

  test("navigation hash preserves sort and dir for transactions tab", async () => {
    const { buildHashFromSnapshot, parseHashToSnapshot } = await import(pathToFileURL(path.join(jsDir, "navigation.js")).href);
    const hash = buildHashFromSnapshot({
      tab: "transactions",
      cameFromDash: false,
      returnTab: "dashboard",
      dash: {},
      txFilters: {
        month: "2026-08",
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
        sortBy: "valor_cuota",
        sortDir: "asc",
      },
      projScenario: "plan",
      projCreditCardId: "all",
    });
    assert.ok(hash.includes("sort=valor_cuota"), `Expected sort in hash: ${hash}`);
    assert.ok(hash.includes("dir=asc"), `Expected dir in hash: ${hash}`);

    const parsed = parseHashToSnapshot(hash);
    assert.strictEqual(parsed.txFilters.sortBy, "valor_cuota");
    assert.strictEqual(parsed.txFilters.sortDir, "asc");
  });

  test("renderBillingCard displays pricing, savings badge, trial days and entitlements", async () => {
    const prevGetEl = global.document.getElementById;
    const elements = {
      billingSettingsCard: { classList: { add() {}, remove() {} } },
      billingStatusSummary: { innerHTML: "" },
      billingActions: { innerHTML: "", querySelectorAll: () => [] },
    };
    global.document.getElementById = (id) => elements[id] || null;
    try {
      const { state } = await import(pathToFileURL(path.join(jsDir, "state.js")).href);
      const { renderBillingCard } = await import(pathToFileURL(path.join(jsDir, "billing.js")).href);
      state.auth.user = { id: "u-1", email: "test@example.com" };
      state.billing = {
        enabled: true,
        trialDays: 14,
        plans: [
          {
            code: "pro_monthly",
            name: "Pro Mensual",
            interval: "month",
            configured: true,
            amount: 4990,
            currency: "CLP",
            display_price: "$4.990 CLP/mes",
            savings_pct: null,
          },
          {
            code: "pro_yearly",
            name: "Pro Anual",
            interval: "year",
            configured: true,
            amount: 49900,
            currency: "CLP",
            display_price: "$49.900 CLP/año",
            savings_pct: 17,
          },
        ],
        entitlements: [
          { key: "ai_brief", label: "Briefing Ejecutivo IA", free: false, pro: true },
        ],
        status: { billing_enabled: true, tier: "free", is_pro: false, can_manage_billing: false, subscription: null },
      };

      renderBillingCard();
      assert.ok(elements.billingStatusSummary.innerHTML.includes("14 días de prueba gratis"));
      assert.ok(elements.billingStatusSummary.innerHTML.includes("Briefing Ejecutivo IA"));
      assert.ok(elements.billingActions.innerHTML.includes("$4.990 CLP/mes"));
      assert.ok(elements.billingActions.innerHTML.includes("$49.900 CLP/año"));
      assert.ok(elements.billingActions.innerHTML.includes("Ahorras 17%"));
    } finally {
      global.document.getElementById = prevGetEl;
    }
  });

  test("api() attaches err.status on non-ok HTTP responses (e.g. 402 Pro gate)", async () => {
    const prevFetch = global.fetch;
    global.fetch = async () => ({
      ok: false,
      status: 402,
      json: async () => ({ detail: "Requiere plan Pro" }),
    });
    try {
      const { api } = await import(pathToFileURL(path.join(jsDir, "utils.js")).href);
      await assert.rejects(
        () => api("/api/ai/dashboard-brief"),
        (err) => {
          assert.equal(err.status, 402);
          assert.equal(err.message, "Requiere plan Pro");
          return true;
        },
      );
    } finally {
      global.fetch = prevFetch;
    }
  });
});

test.describe("Issue #120 - Manual reconciliation pair & multi-currency helpers", () => {
  test("analyzeManualReconciliationPair detects card_payment, internal_transfer, and invalid pairs", () => {
    const debitOut = { id: 1, account_type: "debit_checking", bank_account_id: 10, is_income: 0, tx_type: "pago_tarjeta" };
    const creditRow = { id: 2, account_type: "credit_cmr", is_income: 1, tx_type: "pago_anticipado" };
    assert.deepStrictEqual(analyzeManualReconciliationPair(debitOut, creditRow), {
      kind: "card_payment",
      source_tx_id: 1,
      target_tx_id: 2,
    });
    assert.deepStrictEqual(analyzeManualReconciliationPair(creditRow, debitOut), {
      kind: "card_payment",
      source_tx_id: 1,
      target_tx_id: 2,
    });

    const mpIn = { id: 3, account_type: "mercado_pago", is_income: 1, tx_type: "ingreso" };
    assert.deepStrictEqual(analyzeManualReconciliationPair(debitOut, mpIn), {
      kind: "internal_transfer",
      source_tx_id: 1,
      target_tx_id: 3,
    });

    // Different checking accounts with opposite direction
    const debit2In = { id: 4, account_type: "debit_checking", bank_account_id: 20, is_income: 1, tx_type: "ingreso" };
    assert.deepStrictEqual(analyzeManualReconciliationPair(debitOut, debit2In), {
      kind: "internal_transfer",
      source_tx_id: 1,
      target_tx_id: 4,
    });

    // Incompatible: same checking account
    const sameAcctIn = { id: 5, account_type: "debit_checking", bank_account_id: 10, is_income: 1, tx_type: "ingreso" };
    assert.strictEqual(analyzeManualReconciliationPair(debitOut, sameAcctIn), null);

    // Incompatible: split_parent rejected
    const splitParent = { id: 6, account_type: "credit_cmr", is_income: 0, tx_type: "gasto", categorized_by: "split_parent" };
    assert.strictEqual(analyzeManualReconciliationPair(debitOut, splitParent), null);

    // Incompatible: same tx id
    assert.strictEqual(analyzeManualReconciliationPair(debitOut, debitOut), null);
  });

  test("fmtShortCLP and getCurrencyInputConfig adapt to CLP and USD", () => {
    const prevWs = state.workspace;
    try {
      state.workspace = { default_currency: "CLP" };
      const clpCfg = getCurrencyInputConfig();
      assert.strictEqual(clpCfg.budgetStep, 5000);
      assert.strictEqual(clpCfg.limitStep, 10000);
      assert.strictEqual(clpCfg.chartFloor, 100000);
      assert.strictEqual(fmtShortCLP(350), "$350");

      state.workspace = { default_currency: "USD" };
      const usdCfg = getCurrencyInputConfig();
      assert.strictEqual(usdCfg.budgetStep, 1);
      assert.strictEqual(usdCfg.limitStep, 1);
      assert.strictEqual(usdCfg.chartFloor, 100);
      assert.strictEqual(fmtShortCLP(350), "US$350");
      assert.strictEqual(fmtShortCLP(1500), "US$2k");
      assert.strictEqual(fmtShortCLP(1500000), "US$1.5M");
    } finally {
      state.workspace = prevWs;
    }
  });
});
