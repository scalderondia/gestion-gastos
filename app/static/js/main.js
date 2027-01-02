import { initAuth } from "./auth.js";
import { handleBillingReturnQueryParams } from "./billing.js";
import { loadDashboard, renderBudgetBars, updateUncategorizedBadge } from "./dashboard.js";
import { confirmDialog, promptDialog } from "./dialogs.js";
import { loadHistory, loadMonthClosing } from "./history.js";
import { renderCategoryAverages, renderCategoryMatrix } from "./matrix.js";
import { applySnapshotToState, closeAllModals, closeModal, handlePopState, initTabKeyboardNavigation, openModal, parseHashToSnapshot, replaceHistoryState, switchTab, syncFilterControlsFromState } from "./navigation.js";
import { closeOnboardingWizard, initOnboarding, loadWorkspace, openOnboardingWizard, shouldShowOnboarding, syncWorkspaceBranding } from "./onboarding.js";
import { renderActivePlans, renderThirdPartySummary, syncActivePlansFilterButtons } from "./plans.js";
import { wirePrivacyControls } from "./privacy.js";
import { loadProjections } from "./projections.js";
import { initWhatIfControls } from "./whatif.js";
import { loadRules, renderRulesTable, toggleEditRuleFields } from "./rules.js";
import { loadBankAccounts, loadCategories, loadCreditCards, syncMonthSelects, syncSharedFilterButtons, syncSubcategorySelect, syncTxSubcategoryFilter, updateDashFiltersToggleLabel } from "./selects.js";
import { handleUploadBankAccountReassign, handleUploadCardReassign, handleUploadDownload, handleUploadRollback, loadSettings, openBankAccountModal, openCreditCardModal, openUploadModal, renderBankAccountsManager, renderCategoriesManager, renderCreditCardsManager, viewUploadTransactions, wireDropzone } from "./settings.js";
import { PREF_KEYS, clearSessionDOM, historyNav, readPref, resetSessionState, state, writePref } from "./state.js";
import { initTheme } from "./theme.js";
import {
  addSplitPartRow,
  applyBulkDelete,
  applyBulkEdit,
  applyEqualSplit,
  approveSelectedAiSuggestions,
  buildManualTransactionPayload,
  clearTxSelection,
  closeAiSuggestCategoriesModal,
  computeManualValorCuota,
  loadTransactions,
  openAiSuggestCategoriesModal,
  renderTransactionsTable,
  submitSplitForm,
  syncBulkControls,
  toggleModalFields,
  toggleSelectAllAiSuggestions,
  toggleSelectAllTx,
  unsplitCurrentTx,
} from "./transactions.js";
import { initReconciliationPanel, reconcileSelectedPair } from "./reconciliations.js";
import { api, fmtCLP, getCurrencyConfig, toast } from "./utils.js";

function refreshMonthClosing(month) {
  const globalDash = state.dash.globalData || state.dash.data;
  if (!globalDash?.kpis) return;
  loadMonthClosing(month, globalDash.kpis, globalDash.month_forecast ?? null, {
    cards: globalDash.credit_cards_breakdown || [],
  });
}

async function init() {
  initTheme();
  initTabKeyboardNavigation();
  document.querySelectorAll(".nav-tab").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  document.getElementById("quickUploadBtn").addEventListener("click", () => openUploadModal());
  document.getElementById("dashEmptyUploadBtn")?.addEventListener("click", () => openUploadModal());
  document.getElementById("closeUploadModal")?.addEventListener("click", () => closeModal("uploadModal"));
  document.getElementById("uploadModal")?.addEventListener("click", (e) => {
    if (e.target.id === "uploadModal") closeModal("uploadModal");
  });
  wirePrivacyControls();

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
      btn.setAttribute("aria-expanded", state.dash.pendingExpanded ? "true" : "false");
    }
  });
  document.getElementById("toggleDashFiltersBtn")?.addEventListener("click", () => {
    const sec = document.getElementById("dashSecondaryFilters");
    const btn = document.getElementById("toggleDashFiltersBtn");
    if (!sec) return;
    const isOpen = sec.classList.toggle("open");
    if (btn) {
      btn.setAttribute("aria-expanded", isOpen ? "true" : "false");
    }
    updateDashFiltersToggleLabel();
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

  document.getElementById("dashBankAccountSelect")?.addEventListener("change", (e) => {
    state.dash.bankAccountId = e.target.value || "all";
    syncSharedFilterButtons();
    replaceHistoryState();
    loadDashboard();
  });

  document.getElementById("histBankAccountSelect")?.addEventListener("change", (e) => {
    state.dash.bankAccountId = e.target.value || "all";
    syncSharedFilterButtons();
    replaceHistoryState();
    loadHistory();
  });

  // Transactions filters
  document.getElementById("txMonthSelect").addEventListener("change", (e) => {
    state.txFilters.month = e.target.value;
    state.txFilters.months = null;
    replaceHistoryState();
    loadTransactions();
  });
  document.getElementById("txMonthsScopeClearBtn")?.addEventListener("click", () => {
    state.txFilters.months = null;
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
  document.getElementById("txBankAccountSelect")?.addEventListener("change", (e) => {
    state.txFilters.bankAccountId = e.target.value || "all";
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
  document.querySelectorAll("#tab-transactions .th-sort-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const col = btn.dataset.sortBy;
      if (!col) return;
      if (state.txFilters.sortBy === col) {
        state.txFilters.sortDir = state.txFilters.sortDir === "asc" ? "desc" : "asc";
      } else {
        state.txFilters.sortBy = col;
        state.txFilters.sortDir = "desc";
      }
      replaceHistoryState();
      loadTransactions();
    });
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
  initWhatIfControls();
  document.getElementById("saveNetWorthSnapshotBtn")?.addEventListener("click", async () => {
    const notesStr = await promptDialog({
      title: "Guardar snapshot de Patrimonio Neto",
      message: "Nota opcional para este snapshot (dejar vacío para omitir):",
      defaultValue: "",
      placeholder: "Ej. Cierre mensual",
      allowEmpty: true,
    });
    if (notesStr === null) return;
    await api("/api/analytics/net-worth/snapshots", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ notes: notesStr.trim() || null }),
    });
    toast("Snapshot de Patrimonio Neto guardado");
    loadProjections();
  });
  document.getElementById("editFintualInlineBtn")?.addEventListener("click", async () => {
    const cur = state.netWorth?.assets?.fintual_balance ?? 0;
    const currCfg = getCurrencyConfig();
    const valStr = await promptDialog({
      title: "Saldo Fintual / Inversiones",
      message: `Ingresa tu saldo actual en Fintual / Inversiones (en ${currCfg.code}, sin puntos):`,
      defaultValue: String(cur),
      placeholder: "Ej. 500000",
      inputType: "text",
    });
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
    refreshMonthClosing(m);
  });
  document.getElementById("importThirdPartyPendingBtn")?.addEventListener("click", async () => {
    const m = state.dash.month || new Date().toISOString().slice(0, 7);
    const res = await api(`/api/pending-items/import-third-party?month=${encodeURIComponent(m)}`, { method: "POST" });
    toast(res.inserted > 0 ? `${res.inserted} cuota(s) de terceros importadas` : "Todas las cuotas de terceros de este mes ya estaban cargadas");
    refreshMonthClosing(m);
  });
  document.getElementById("exportCsvBtn")?.addEventListener("click", async () => {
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
    if (f.bankAccountId && f.bankAccountId !== "all") qs.set("bank_account_id", f.bankAccountId);
    if (f.search) qs.set("search", f.search);
    if (f.budgetScope && f.budgetScope !== "all") qs.set("budget_scope", f.budgetScope);
    if (f.uploadId) qs.set("upload_id", f.uploadId);
    try {
      const res = await api(`/api/export/transactions.csv?${qs}`, { _blob: true });
      const blob = await res.blob();
      const cd = res.headers.get("Content-Disposition") || "";
      const fname = (cd.match(/filename="([^"]+)"/) || [])[1] || "gastos.csv";
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = fname;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(a.href), 1000);
    } catch (err) {
      toast(err.message || "No se pudo exportar el CSV", true);
    }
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

  // Bulk selection & actions
  document.getElementById("txSelectAll")?.addEventListener("change", (e) => toggleSelectAllTx(e.target.checked));
  document.getElementById("txBulkClearBtn")?.addEventListener("click", clearTxSelection);
  document.getElementById("bulkTxType")?.addEventListener("change", syncBulkControls);
  document.getElementById("bulkCategory")?.addEventListener("change", syncBulkControls);
  document.getElementById("txBulkReconcileBtn")?.addEventListener("click", async () => {
    if (state.selectedTxIds.size !== 2) return;
    const [idA, idB] = Array.from(state.selectedTxIds);
    const txA = (state.transactions || []).find((r) => r.id === idA);
    const txB = (state.transactions || []).find((r) => r.id === idB);
    const ok = await reconcileSelectedPair(txA, txB);
    if (ok) clearTxSelection();
  });
  document.getElementById("txBulkApplyBtn")?.addEventListener("click", applyBulkEdit);
  document.getElementById("txBulkDeleteBtn")?.addEventListener("click", applyBulkDelete);

  // AI Category Suggestions modal
  document.getElementById("aiSuggestCatBtn")?.addEventListener("click", () => openAiSuggestCategoriesModal());
  document.getElementById("aiSuggestCatRegenBtn")?.addEventListener("click", () => openAiSuggestCategoriesModal({ forceRefresh: true }));
  document.getElementById("closeAiSuggestCatModal")?.addEventListener("click", closeAiSuggestCategoriesModal);
  document.getElementById("cancelAiSuggestCatModal")?.addEventListener("click", closeAiSuggestCategoriesModal);
  document.getElementById("aiSuggestCatModal")?.addEventListener("click", (e) => {
    if (e.target.id === "aiSuggestCatModal") closeAiSuggestCategoriesModal();
  });
  document.getElementById("aiSuggestCatSelectAll")?.addEventListener("change", (e) => toggleSelectAllAiSuggestions(e.target.checked));
  document.getElementById("aiSuggestCatApproveBtn")?.addEventListener("click", approveSelectedAiSuggestions);

  // Split transaction modal
  document.getElementById("closeSplitTxModal")?.addEventListener("click", () => closeModal("splitTxModal"));
  document.getElementById("cancelSplitTxModal")?.addEventListener("click", () => closeModal("splitTxModal"));
  document.getElementById("splitTxModal")?.addEventListener("click", (e) => {
    if (e.target.id === "splitTxModal") closeModal("splitTxModal");
  });
  document.getElementById("splitEqualBtn")?.addEventListener("click", applyEqualSplit);
  document.getElementById("splitAddPartBtn")?.addEventListener("click", addSplitPartRow);
  document.getElementById("splitUnsplitBtn")?.addEventListener("click", unsplitCurrentTx);
  document.getElementById("splitTxForm")?.addEventListener("submit", (e) => {
    e.preventDefault();
    submitSplitForm();
  });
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
          exclude_from_summary: Boolean(document.getElementById("modalExcludeSummary")?.checked),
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
          exclude_from_summary: Boolean(document.getElementById("editRuleExcludeSummary")?.checked),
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
  let manualValorCuotaEdited = false;
  const syncManualTxFormState = () => {
    const acct = document.getElementById("manAccount").value;
    const isCmr = acct === "credit_cmr";
    const rawType = document.getElementById("manTxType").value;
    const cuotasEl = document.getElementById("manCuotas");
    const titularEl = document.getElementById("manTitular");
    const montoEl = document.getElementById("manMonto");
    const valorCuotaEl = document.getElementById("manValorCuota");
    const valorCuotaWrap = document.getElementById("manValorCuotaWrap");
    const valorCuotaHint = document.getElementById("manValorCuotaHint");
    const manCcWrap = document.getElementById("manCreditCardWrap");
    const manBaWrap = document.getElementById("manBankAccountWrap");
    const catFields = document.getElementById("manCatFields");
    const thirdWrap = document.getElementById("manThirdPartyWrap");

    cuotasEl.disabled = !isCmr;
    titularEl.disabled = !isCmr;
    if (manCcWrap) manCcWrap.classList.toggle("hidden", !isCmr);
    if (manBaWrap) manBaWrap.classList.toggle("hidden", acct !== "debit_checking");
    if (!isCmr) {
      cuotasEl.value = 0;
      titularEl.value = "Titular";
    }

    const cuotas = isCmr ? Math.max(0, Math.round(Number(cuotasEl.value) || 0)) : 0;
    const showValorCuota = isCmr && cuotas > 0;
    if (valorCuotaWrap) valorCuotaWrap.classList.toggle("hidden", !showValorCuota);

    if (showValorCuota) {
      const autoCuota = computeManualValorCuota(montoEl.value, cuotas);
      if (!manualValorCuotaEdited) {
        valorCuotaEl.value = autoCuota > 0 ? String(autoCuota) : "";
      }
      const effectiveCuota = Math.round(Number(valorCuotaEl.value) || 0) || autoCuota;
      if (valorCuotaHint) {
        if (effectiveCuota > 0) {
          const totalEst = effectiveCuota * cuotas;
          const montoNum = Math.round(Number(montoEl.value) || 0);
          if (manualValorCuotaEdited && montoNum > 0 && totalEst !== montoNum) {
            const diff = totalEst - montoNum;
            const sign = diff > 0 ? "+" : "-";
            valorCuotaHint.textContent = `${cuotas} cuotas × ${fmtCLP(effectiveCuota)} = ${fmtCLP(totalEst)} (${sign}${fmtCLP(Math.abs(diff))} vs monto)`;
          } else {
            valorCuotaHint.textContent = `${cuotas} cuotas × ${fmtCLP(effectiveCuota)} = ${fmtCLP(totalEst)}`;
          }
        } else {
          valorCuotaHint.textContent = "";
        }
      }
    } else {
      manualValorCuotaEdited = false;
      valorCuotaEl.value = "";
      if (valorCuotaHint) valorCuotaHint.textContent = "";
    }

    const showCats = rawType !== "terceros" && rawType !== "pago_anticipado";
    if (catFields) catFields.classList.toggle("hidden", !showCats);
    if (thirdWrap) thirdWrap.classList.toggle("hidden", rawType !== "terceros");
  };

  document.getElementById("openManualTxBtn").addEventListener("click", () => {
    manualValorCuotaEdited = false;
    document.getElementById("manDate").value = new Date().toISOString().slice(0, 10);
    const activeAcct = state.txFilters.accountType && state.txFilters.accountType !== "all"
      ? state.txFilters.accountType
      : "credit_cmr";
    document.getElementById("manAccount").value = activeAcct;
    const manCcSel = document.getElementById("manCreditCard");
    if (manCcSel && state.txFilters.creditCardId && state.txFilters.creditCardId !== "all") {
      manCcSel.value = String(state.txFilters.creditCardId);
    }
    const manBaSel = document.getElementById("manBankAccount");
    if (manBaSel && state.txFilters.bankAccountId && state.txFilters.bankAccountId !== "all") {
      manBaSel.value = String(state.txFilters.bankAccountId);
    }
    document.getElementById("manValorCuota").value = "";
    document.getElementById("manThirdParty").value = "";
    document.getElementById("manBillingCycle").value = "";
    document.getElementById("manNotes").value = "";
    syncManualTxFormState();
    openModal("manualModal");
  });
  document.getElementById("manAccount").addEventListener("change", syncManualTxFormState);
  document.getElementById("manTxType").addEventListener("change", syncManualTxFormState);
  document.getElementById("manMonto").addEventListener("input", syncManualTxFormState);
  document.getElementById("manCuotas").addEventListener("input", syncManualTxFormState);
  document.getElementById("manValorCuota").addEventListener("input", (e) => {
    manualValorCuotaEdited = e.target.value.trim() !== "";
    syncManualTxFormState();
  });
  document.getElementById("manCat").addEventListener("change", () => syncSubcategorySelect("manCat", "manSub"));
  document.getElementById("closeManualModal").addEventListener("click", () => closeModal("manualModal"));
  document.getElementById("cancelManualModal").addEventListener("click", () => closeModal("manualModal"));
  document.getElementById("manualModal").addEventListener("click", (e) => {
    if (e.target.id === "manualModal") closeModal("manualModal");
  });
  document.getElementById("manualTxForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const payload = buildManualTransactionPayload({
      accountType: document.getElementById("manAccount").value,
      creditCardId: document.getElementById("manCreditCard")?.value,
      bankAccountId: document.getElementById("manBankAccount")?.value,
      rawType: document.getElementById("manTxType").value,
      purchaseDate: document.getElementById("manDate").value,
      titularAdicional: document.getElementById("manTitular").value,
      description: document.getElementById("manDesc").value,
      monto: document.getElementById("manMonto").value,
      cuotasPendientes: document.getElementById("manCuotas").value,
      valorCuota: document.getElementById("manValorCuota").value,
      categoryId: document.getElementById("manCat").value,
      subcategoryId: document.getElementById("manSub").value,
      thirdPartyName: document.getElementById("manThirdParty").value,
      billingCycle: document.getElementById("manBillingCycle").value,
      notes: document.getElementById("manNotes").value,
    });
    if (payload.account_type === "credit_cmr" && payload.cuotas_pendientes > 0 && (!payload.valor_cuota || payload.valor_cuota <= 0)) {
      toast("Ingresa un valor de cuota mayor a 0.", true);
      return;
    }
    try {
      await api("/api/transactions/manual", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      closeModal("manualModal");
      e.target.reset();
      manualValorCuotaEdited = false;
      syncManualTxFormState();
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
          titular_filter: document.getElementById("ruleTitular")?.value || "all",
          tx_type: txType,
          category_id: showCats && catId ? Number(catId) : null,
          subcategory_id: showCats && subId ? Number(subId) : null,
          third_party_name: txType === "terceros" ? document.getElementById("ruleThirdParty").value.trim() : null,
          min_amount: minAmtStr !== "" ? Number(minAmtStr) : null,
          max_amount: maxAmtStr !== "" ? Number(maxAmtStr) : null,
          priority: Number(document.getElementById("rulePriority").value || 30),
          exclude_from_summary: Boolean(document.getElementById("ruleExcludeSummary")?.checked),
        }),
      });
      e.target.reset();
      document.getElementById("rulePriority").value = 30;
      const ruleTitularEl = document.getElementById("ruleTitular");
      if (ruleTitularEl) ruleTitularEl.value = "all";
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
  document.getElementById("reapplyAllRulesBtn")?.addEventListener("click", async () => {
    const confirmed = await confirmDialog({
      title: "Re-aplicar reglas",
      message: "Se volverán a aplicar las reglas del diccionario a todos los movimientos clasificados automáticamente. Las categorizaciones manuales se preservan.",
      confirmText: "Re-aplicar",
    });
    if (!confirmed) return;
    try {
      const res = await api("/api/rules/apply?only_uncategorized=false", { method: "POST" });
      toast(`Reglas re-aplicadas: ${res.updated} movimientos actualizados`);
      loadDashboard();
      if (state.tab === "transactions") loadTransactions();
    } catch (err) {
      toast(err.message || "Error al re-aplicar reglas", true);
    }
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
    refreshMonthClosing(m);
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
    refreshMonthClosing(m);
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
    const efMonths = Number(document.getElementById("emergencyFundMonthsInput")?.value || 6);
    await api("/api/settings", {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        initial_balance_mercado_pago: mp,
        initial_balance_cash: cash,
        investment_balance_fintual: fintual,
        emergency_fund_target_months: efMonths,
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

  wireDropzone("dashDropzone", "dashFileInput", { source: "dash" });
  wireDropzone("settingsDropzone", "settingsFileInput", { source: "settings" });
  wireDropzone("modalUploadDropzone", "modalUploadFileInput", { source: "modal" });

  // Credit Cards management modal
  document.getElementById("openCreditCardModalBtn")?.addEventListener("click", () => openCreditCardModal(null));
  document.getElementById("closeCreditCardModal")?.addEventListener("click", () => closeModal("creditCardModal"));
  document.getElementById("cancelCreditCardModal")?.addEventListener("click", () => closeModal("creditCardModal"));
  document.getElementById("creditCardModal")?.addEventListener("click", (e) => {
    if (e.target.id === "creditCardModal") closeModal("creditCardModal");
  });

  // Upload detail, reassign & rollback modal
  document.getElementById("closeUploadDetailModal")?.addEventListener("click", () => closeModal("uploadDetailModal"));
  document.getElementById("cancelUploadDetailModal")?.addEventListener("click", () => closeModal("uploadDetailModal"));
  document.getElementById("uploadDetailModal")?.addEventListener("click", (e) => {
    if (e.target.id === "uploadDetailModal") closeModal("uploadDetailModal");
  });
  document.getElementById("uploadRollbackConfirmCheck")?.addEventListener("change", (e) => {
    const btn = document.getElementById("uploadRollbackBtn");
    if (btn) btn.disabled = !e.target.checked;
  });
  document.getElementById("uploadReassignBtn")?.addEventListener("click", handleUploadCardReassign);
  document.getElementById("uploadReassignBankBtn")?.addEventListener("click", handleUploadBankAccountReassign);
  document.getElementById("uploadRollbackBtn")?.addEventListener("click", handleUploadRollback);
  document.getElementById("uploadDownloadPdfBtn")?.addEventListener("click", handleUploadDownload);
  document.getElementById("uploadViewTxBtn")?.addEventListener("click", viewUploadTransactions);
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

  // Bank Accounts management modal
  document.getElementById("openBankAccountModalBtn")?.addEventListener("click", () => openBankAccountModal(null));
  document.getElementById("closeBankAccountModal")?.addEventListener("click", () => closeModal("bankAccountModal"));
  document.getElementById("cancelBankAccountModal")?.addEventListener("click", () => closeModal("bankAccountModal"));
  document.getElementById("bankAccountModal")?.addEventListener("click", (e) => {
    if (e.target.id === "bankAccountModal") closeModal("bankAccountModal");
  });
  document.getElementById("bankAccountForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const baId = document.getElementById("baId").value;
    const last4 = document.getElementById("baLast4").value.trim();
    const acctNum = document.getElementById("baAccountNumber").value.trim();
    const initBalVal = document.getElementById("baInitialBalance").value.trim();
    const payload = {
      name: document.getElementById("baName").value.trim(),
      bank: document.getElementById("baBank").value,
      account_type: document.getElementById("baType").value || "checking",
      account_number: acctNum || null,
      last4: last4 || null,
      initial_balance: initBalVal !== "" ? Number(initBalVal) : 0,
      color: document.getElementById("baColor").value || "#0f766e",
    };
    try {
      if (baId) {
        await api(`/api/bank-accounts/${baId}`, {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        toast("Cuenta bancaria actualizada");
      } else {
        await api("/api/bank-accounts", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        toast("Cuenta bancaria creada");
      }
      closeModal("bankAccountModal");
      await loadBankAccounts();
      renderBankAccountsManager();
      if (state.tab === "transactions") loadTransactions();
      if (state.tab === "dashboard") loadDashboard();
    } catch (err) {
      toast(err.message || "Error al guardar cuenta bancaria", true);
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

  initReconciliationPanel();
  initOnboarding({
    onCompleted: async () => {
      await loadCreditCards();
      await loadDashboard();
      if (state.tab === "settings") {
        await loadSettings();
      }
    },
  });

  document.getElementById("reopenOnboardingBtn")?.addEventListener("click", () => {
    openOnboardingWizard({ force: true });
  });

  document.getElementById("workspaceSettingsForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const workspace_name = document.getElementById("wsNameInput")?.value?.trim() || "";
    const workspace_type = document.getElementById("wsTypeSelect")?.value || "personal";
    const default_currency = document.getElementById("wsCurrencySelect")?.value || "CLP";
    if (!workspace_name) {
      toast("Ingresa un nombre para el espacio.", true);
      return;
    }
    try {
      const ws = await api("/api/workspace", {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ workspace_name, workspace_type, default_currency }),
      });
      state.workspace = ws;
      syncWorkspaceBranding();
      toast("Espacio de trabajo actualizado");
      await loadDashboard();
    } catch (err) {
      toast(err.message || "Error al actualizar espacio", true);
    }
  });

  let appDataLoaded = false;
  let lastLoadedUserId = null;

  function clearAppSession() {
    appDataLoaded = false;
    lastLoadedUserId = null;
    closeAllModals({ fromHistory: true });
    closeOnboardingWizard();
    resetSessionState();
    clearSessionDOM();
    if (window.location.hash) {
      window.history.replaceState(null, "", window.location.pathname || "/");
    }
    const subtitleEl = document.getElementById("workspaceSubtitle");
    if (subtitleEl) subtitleEl.textContent = "Mi Espacio · CLP";
    updateUncategorizedBadge(0);
  }

  async function loadAppData() {
    const currentUserId = state.auth?.user?.id || null;
    if (appDataLoaded && lastLoadedUserId === currentUserId) {
      loadDashboard();
      return;
    }
    appDataLoaded = true;
    lastLoadedUserId = currentUserId;
    await Promise.all([loadCategories(), loadCreditCards(), loadBankAccounts(), loadWorkspace()]);

    const savedProjHorizon = readPref(PREF_KEYS.projHorizon, null);
    const projHorizonEl = document.getElementById("projHorizonSelect");
    if (projHorizonEl && savedProjHorizon && ["6", "12", "18"].includes(savedProjHorizon)) {
      projHorizonEl.value = savedProjHorizon;
    }

    if (!window.location.hash) {
      state.dash.month = readPref(PREF_KEYS.month, state.dash.month);
      state.dash.amountMode = readPref(PREF_KEYS.displayMode, state.dash.amountMode);
      state.dash.creditCardId = readPref(PREF_KEYS.activeCard, state.dash.creditCardId);
      state.dash.bankAccountId = readPref(PREF_KEYS.activeBankAccount, state.dash.bankAccountId);
      state.dash.titular = readPref(PREF_KEYS.titular, state.dash.titular);
      state.txFilters.month = readPref(PREF_KEYS.month, state.txFilters.month);
      state.txFilters.creditCardId = readPref(PREF_KEYS.activeCard, state.txFilters.creditCardId);
      state.txFilters.bankAccountId = readPref(PREF_KEYS.activeBankAccount, state.txFilters.bankAccountId);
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
          syncMonthSelects(meta.available_months || [], meta.selected_month, {
            preserveTxMonth: true,
            currentMonth: meta.current_month,
          });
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

    if (shouldShowOnboarding(state.workspace)) {
      openOnboardingWizard();
    }
  }

  const ready = await initAuth(loadAppData, { onSessionCleared: clearAppSession });
  if (ready) {
    await loadAppData();
    await handleBillingReturnQueryParams();
  }
}

init();
