import { promptDialog } from "./dialogs.js";
import { loadMonthClosing } from "./history.js";
import { drillDownToTransactions, replaceHistoryState, switchTab } from "./navigation.js";
import { MONTH_SHORT } from "./state.js";
import { loadCreditCards, syncMonthSelects, syncSharedFilterButtons } from "./selects.js";
import { updatePendingReconciliationsBadge } from "./reconciliations.js";
import { state } from "./state.js";
import { api, beginRequest, esc, fmtCLP, fmtMonth, isAbortError, safeColor, toast } from "./utils.js";

export async function loadDashboard() {
  syncSharedFilterButtons();
  const { signal, isCurrent, release } = beginRequest("dashboard");
  const { month, monthMode, titular, accountType, creditCardId, bankAccountId } = state.dash;
  const qs = new URLSearchParams({
    month: month || "latest",
    month_mode: monthMode,
    amount_mode: "valor_cuota",
    titular,
    account_type: accountType || "all",
  });
  if (bankAccountId && bankAccountId !== "all") qs.set("bank_account_id", bankAccountId);
  const isCardFiltered = Boolean(creditCardId && creditCardId !== "all");
  if (isCardFiltered) qs.set("credit_card_id", creditCardId);
  const globalQs = new URLSearchParams({
    month: month || "latest",
    month_mode: monthMode,
    amount_mode: "valor_cuota",
    titular: "all",
    account_type: "all",
  });
  const nwQs = new URLSearchParams();
  if (bankAccountId && bankAccountId !== "all") nwQs.set("bank_account_id", bankAccountId);
  const nwUrl = nwQs.toString() ? `/api/analytics/net-worth?${nwQs}` : "/api/analytics/net-worth";
  let data, globalSummary, nw;
  try {
    [data, globalSummary, nw] = await Promise.all([
      api(`/api/analytics/summary?${qs}`, { signal }),
      isCardFiltered ? api(`/api/analytics/summary?${globalQs}`, { signal }) : Promise.resolve(null),
      api(nwUrl, { signal }).catch((err) => {
        if (isAbortError(err)) throw err;
        return null;
      }),
    ]);
    if (!isCurrent()) return;
  } catch (err) {
    if (isAbortError(err)) return;
    toast(err.message || "Error al cargar resumen", true);
    return;
  } finally {
    release();
  }
  const globalData = isCardFiltered ? (globalSummary || data) : data;
  state.dash.data = data;
  state.dash.globalData = globalData;
  if (nw) state.netWorth = nw;

  const months = globalData.available_months || [];
  if (months.length === 0) {
    syncMonthSelects([], null, { currentMonth: data.current_month });
    document.getElementById("dashEmptyState").classList.remove("hidden");
    document.getElementById("dashContent").classList.add("hidden");
    updateUncategorizedBadge(0);
    return;
  }

  document.getElementById("dashEmptyState").classList.add("hidden");
  document.getElementById("dashContent").classList.remove("hidden");

  syncMonthSelects(months, globalData.selected_month, {
    preserveTxMonth: state.tab === "transactions",
    currentMonth: globalData.current_month ?? data.current_month,
  });
  if (state.tab === "dashboard" && !state.openModal) {
    replaceHistoryState(null);
  }

  updateUncategorizedBadge(globalData.kpis.total_uncategorized_count ?? globalData.kpis.uncategorized_count);
  updatePendingReconciliationsBadge(globalData.kpis.pending_reconciliations_count || 0);
  loadMonthClosing(globalData.selected_month, globalData.kpis, globalData.month_forecast, {
    cards: globalData.credit_cards_breakdown || [],
  });
  renderKPIs(data.kpis, {
    globalKpis: globalData.kpis,
    globalForecast: globalData.month_forecast,
  });
  renderCreditCardsBreakdown(globalData.credit_cards_breakdown || [], creditCardId, accountType);
  renderBankAccountsBreakdown(globalData.bank_accounts_breakdown || [], bankAccountId, accountType);
  renderBudgetBars(data.by_category);
  renderTotalSpentByCategory(data.by_category, data.kpis.own_spent);
  renderTopExpenses(data.top_expenses);
  renderIncomeSection(data.income_by_category, data.income_items, data.kpis.income_total);
  bindDashboardBriefControls();
  syncDashboardBriefForCurrentFilters(globalData.selected_month);

  const dashContent = document.getElementById("dashContent");
  dashContent.style.display = "flex";
  dashContent.style.flexDirection = "column";
  dashContent.style.gap = "18px";
  const detGrid = document.getElementById("detailSectionGrid");
  if (detGrid) detGrid.style.order = state.dash.accountType === "debit_checking" ? "-1" : "5";
  document.getElementById("monthClosingCard").style.order = "-2";
  document.getElementById("kpiGrid").style.order = "-1";
  const aiBriefCard = document.getElementById("aiBriefCard");
  if (aiBriefCard) aiBriefCard.style.order = "-1";
  const ccCard = document.getElementById("dashCreditCardsCard");
  if (ccCard) ccCard.style.order = "-1";
  const baCard = document.getElementById("dashBankAccountsCard");
  if (baCard) baCard.style.order = "-1";
  const healthCard = document.getElementById("monthHealthCard");
  if (healthCard) healthCard.style.order = "0";
}

export function renderCreditCardsBreakdown(cards, selectedCardId, accountType) {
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
      const color = safeColor(c.color, "#4f46e5");
      const pct = Number(c.utilization_pct || 0);
      const barColor = pct > 90 ? "#e11d48" : pct >= 70 ? "#f59e0b" : color;
      const limit = Number(c.credit_limit || 0);
      const used = Number(c.used_limit || 0);
      const avail = c.available_limit != null ? Number(c.available_limit) : null;
      const titleLabel = c.last4 ? `${c.name} (#${c.last4})` : c.name;
      return `
        <div class="cc-breakdown-card${isActive ? " active" : ""}" style="--cc-color:${color}" ${hasId ? `data-cc-id="${c.credit_card_id}"` : ""}>
          <div class="cc-breakdown-head">
            <div class="cc-breakdown-title">
              <span class="cc-dot" style="background:${color}"></span>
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

export function renderBankAccountsBreakdown(accounts, selectedBankAccountId, accountType) {
  const cardEl = document.getElementById("dashBankAccountsCard");
  const gridEl = document.getElementById("dashBankAccountsGrid");
  if (!cardEl || !gridEl) return;

  const show = Array.isArray(accounts) && accounts.length > 1 && (accountType === "all" || accountType === "debit_checking");
  if (!show) {
    cardEl.classList.add("hidden");
    gridEl.innerHTML = "";
    return;
  }

  cardEl.classList.remove("hidden");
  gridEl.innerHTML = accounts
    .map((a) => {
      const hasId = a.bank_account_id != null;
      const isActive = hasId && String(a.bank_account_id) === String(selectedBankAccountId);
      const color = safeColor(a.color, "#0f766e");
      const titleLabel = a.last4 ? `${a.name} (#${a.last4})` : a.name;
      const bal = Number(a.balance || 0);
      return `
        <div class="cc-breakdown-card${isActive ? " active" : ""}" style="--cc-color:${color}" ${hasId ? `data-ba-id="${a.bank_account_id}"` : ""}>
          <div class="cc-breakdown-head">
            <div class="cc-breakdown-title">
              <span class="cc-dot" style="background:${color}"></span>
              <div>
                <div class="cc-name">${esc(titleLabel)}</div>
                ${a.bank ? `<div class="cc-bank">${esc(a.bank)}</div>` : ""}
              </div>
            </div>
          </div>
          <div class="cc-breakdown-metrics">
            <div><span>Saldo</span><strong>${fmtCLP(bal)}</strong></div>
            <div><span>Gasto mes</span><strong>${fmtCLP(a.period_spent || 0)}</strong></div>
            <div><span>Ingresos mes</span><strong>${fmtCLP(a.period_income || 0)}</strong></div>
            <div><span>Último mov.</span><strong>${a.last_tx_date ? esc(a.last_tx_date) : "—"}</strong></div>
          </div>
        </div>
      `;
    })
    .join("");

  gridEl.querySelectorAll(".cc-breakdown-card[data-ba-id]").forEach((el) => {
    el.addEventListener("click", () => {
      const id = el.dataset.baId;
      state.dash.bankAccountId = String(state.dash.bankAccountId) === String(id) ? "all" : String(id);
      syncSharedFilterButtons();
      replaceHistoryState();
      loadDashboard();
    });
  });
}

export function updateUncategorizedBadge(count) {
  const safeCount = Math.max(0, Number(count) || 0);
  const b = document.getElementById("uncategorizedBadge");
  if (b) {
    if (safeCount > 0) {
      b.textContent = safeCount;
      b.classList.remove("hidden");
    } else {
      b.classList.add("hidden");
    }
  }
  const suggestBtn = document.getElementById("aiSuggestCatBtn");
  const suggestCount = document.getElementById("aiSuggestCatCount");
  if (suggestBtn) {
    suggestBtn.classList.toggle("hidden", safeCount <= 0);
  }
  if (suggestCount) {
    suggestCount.textContent = String(safeCount);
  }
}

export function resolveCardCupoBreakdown(nw, kpis, creditCardId) {
  const used = Number(kpis?.cmr_credit_used || 0);
  const isFiltered = Boolean(creditCardId && creditCardId !== "all");
  if (!nw?.liabilities) {
    return { ownCmrUsed: used, thirdDebt: 0 };
  }
  if (isFiltered) {
    const byCard = nw.liabilities.by_card || [];
    const match = byCard.find((c) => String(c.credit_card_id) === String(creditCardId));
    if (match) {
      return {
        ownCmrUsed: Number(match.own_installments_debt || 0) + Number(match.current_cycle_1c || 0),
        thirdDebt: Number(match.third_party_installments_debt || 0),
      };
    }
    return { ownCmrUsed: used, thirdDebt: 0 };
  }
  return {
    ownCmrUsed: Number(nw.liabilities.own_installments_debt || 0) + Number(nw.liabilities.cmr_current_1c || 0),
    thirdDebt: Number(nw.liabilities.third_party_installments_debt || 0),
  };
}

export function renderKPIs(k, opts = {}) {
  if (state.dash.accountType === "debit_checking") {
    const totalOut = k.debit_spent + k.transfers_total + k.payments_total;
    const netFlow = k.income_total - totalOut;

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
  const ccId = state.dash.creditCardId;
  const isCardFiltered = Boolean(ccId && ccId !== "all");
  const allCards = state.creditCards || [];
  const activeCards = allCards.filter((c) => Number(c.is_active) === 1);
  const selectedCard = isCardFiltered
    ? allCards.find((c) => String(c.id) === String(ccId))
    : null;
  const singleTargetCard = !selectedCard && activeCards.length === 1 ? activeCards[0] : null;
  const targetCard = selectedCard || singleTargetCard;
  const globalCards = state.dash.globalData?.credit_cards_breakdown || state.dash.data?.credit_cards_breakdown || [];
  const isMultiCardAll = !selectedCard && (activeCards.length > 1 || globalCards.length > 1);

  const nw = state.netWorth || null;
  const limit = Number(k.cmr_credit_limit || 0);
  const used = Number(k.cmr_credit_used || 0);
  const { ownCmrUsed, thirdDebt } = resolveCardCupoBreakdown(nw, k, ccId);
  const availCmr = limit > 0 ? limit - used : null;
  const pctCmr = limit > 0 ? Math.round((used / limit) * 100) : 0;
  const pctOwnCmr = limit > 0 ? Math.round((ownCmrUsed / limit) * 1000) / 10 : 0;
  const barColorCmr = pctCmr >= 90 ? "#e11d48" : pctCmr >= 70 ? "#f59e0b" : "#4f46e5";
  const limitBtnLabel = isMultiCardAll
    ? "Gestionar"
    : (limit > 0 ? "Editar cupo" : "Configurar");

  const savK = isCardFiltered ? (opts.globalKpis || state.dash.globalData?.kpis || k) : k;
  const mf = isCardFiltered
    ? (opts.globalForecast ?? state.dash.globalData?.month_forecast ?? state.dash.data?.month_forecast ?? null)
    : (state.dash.data?.month_forecast || null);
  const isCurMonth = Boolean(mf?.is_current_month);
  const savRate = savK.savings_rate_pct;
  const netMonthCash = (savK.income_total || 0) - (savK.own_spent || 0);
  const netSavFlow = savK.net_savings_flow || 0;
  const savCardHtml = `
    <div class="kpi-card">
      <div class="kpi-label">
        <span>${isCurMonth ? "Ahorro Proyectado del Mes" : "Tasa de Ahorro Real"}</span>
        <span class="pill ${savRate == null ? "pill-info" : savRate >= 15 ? "pill-ok" : savRate >= 5 ? "pill-warn" : "pill-over"}" id="savRatePill">${savRate != null ? `${savRate}%` : "Sin ingresos"}</span>
      </div>
      <div class="kpi-value" id="savCardValue" style="color:${netMonthCash >= 0 ? "#059669" : "#e11d48"}">${savK.income_total > 0 ? `${netMonthCash >= 0 ? "+" : ""}${fmtCLP(netMonthCash)}` : "—"}</div>
      <div class="kpi-meta">
        Ingresos: <strong>${fmtCLP(savK.income_total || 0)}</strong>
        ${netSavFlow !== 0 ? ` · Apartado: <strong style="color:#0284c7">+${fmtCLP(netSavFlow)}</strong>` : ""}
        <div id="savProjectedLine" style="margin-top:3px;">${isCurMonth ? `<span style="color:#64748b;">Calculando proyección al cierre...</span>` : ""}</div>
        ${(savK.self_transfers_total || 0) > 0 ? `<div>Traspasos propios excluidos: ${fmtCLP(savK.self_transfers_total)}</div>` : ""}
      </div>
    </div>
  `;

  const cardBreakdownLabel = isMultiCardAll
    ? "Tarjetas"
    : (targetCard ? targetCard.name : "CMR");
  const spendMetaParts = [];
  if (selectedCard) {
    spendMetaParts.push(`Propio: <strong>${fmtCLP(k.credit_spent || 0)}</strong>`);
    if ((k.third_party_total || 0) > 0) spendMetaParts.push(`Terc.: <strong>${fmtCLP(k.third_party_total)}</strong>`);
    if ((k.ignored_credit_total || 0) > 0) spendMetaParts.push(`Ignor.: <strong>${fmtCLP(k.ignored_credit_total)}</strong>`);
    if ((k.early_payments_total || 0) > 0) spendMetaParts.push(`Antic.: <strong>−${fmtCLP(k.early_payments_total)}</strong>`);
    if ((k.titular_spent || 0) > 0 || (k.adicional_spent || 0) > 0) {
      spendMetaParts.push(`Titular: <strong>${fmtCLP(k.titular_spent || 0)}</strong> / Adicional: <strong>${fmtCLP(k.adicional_spent || 0)}</strong>`);
    }
  } else {
    spendMetaParts.push(`Cuotas/Fijos/Otros: <strong>${fmtCLP(otherOwnSpent)}</strong>`);
    spendMetaParts.push(`${esc(cardBreakdownLabel)}: <strong>${fmtCLP(k.credit_spent)}</strong>`);
    if (k.debit_spent > 0) spendMetaParts.push(`Déb.: <strong>${fmtCLP(k.debit_spent)}</strong>`);
  }

  document.getElementById("kpiGrid").innerHTML = `
    <div class="kpi-card">
      <div class="kpi-label">
        <span>${selectedCard ? `Gasto ${esc(selectedCard.name)}` : "Gasto Propio del Período"}</span>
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
        <br>${spendMetaParts.join(" · ")}
      </div>
    </div>

    ${savCardHtml}

    <div class="kpi-card">
      <div class="kpi-label">
        <span>${selectedCard ? `Cupo ${esc(selectedCard.name)}` : (isMultiCardAll ? "Cupo Tarjetas de Crédito" : `Cupo ${esc(targetCard ? targetCard.name : "Tarjeta CMR")}`)}</span>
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
    const valStr = await promptDialog({
      title: `Cupo total de ${cardLabel}`,
      message: "Ingresa el cupo total en pesos CLP (sin puntos):",
      defaultValue: limit > 0 ? String(limit) : "",
      placeholder: "Ej. 2000000",
      inputType: "text",
    });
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

export function renderBudgetBars(byCat) {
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
      const barColor = pct > 100 ? "#e11d48" : pct >= 85 ? "#f59e0b" : safeColor(c.color);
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
        <div class="budget-row" data-cat-key="${catKey}" role="button" tabindex="0" aria-expanded="${isExpanded ? "true" : "false"}">
          <div class="budget-row-top">
            <div class="cat-name-wrap">
              <span class="dot" style="background:${safeColor(c.color)}"></span>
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
      const valStr = await promptDialog({
        title: `Tope mensual: ${name}`,
        message: `Tope solo para ${fmtMonth(selectedMonth)} (base: ${fmtCLP(baseBud)}). Deja vacío para volver al tope base:`,
        defaultValue: String(curBud),
        placeholder: "Monto en CLP o vacío",
        inputType: "text",
        allowEmpty: true,
      });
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
    const toggleRow = () => {
      const key = el.dataset.catKey;
      state.dash.expandedCat = state.dash.expandedCat === key ? null : key;
      renderBudgetBars(byCat);
      container.querySelector(`.budget-row[data-cat-key="${typeof CSS !== "undefined" && CSS.escape ? CSS.escape(key) : key}"]`)?.focus?.();
    };
    el.addEventListener("click", toggleRow);
    el.addEventListener("keydown", (e) => {
      if (e.target !== el) return;
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        toggleRow();
      }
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

export function renderTotalSpentByCategory(byCat, totalOwnSpent = 0) {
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
        <div class="budget-row total-cat-row" data-cat-key="${catKey}" role="button" tabindex="0" aria-expanded="${isExpanded ? "true" : "false"}">
          <div class="budget-row-top">
            <div class="cat-name-wrap">
              <span class="dot" style="background:${safeColor(c.color)}"></span>
              <span>${esc(c.name)}</span>
              <span style="color:#94a3b8;font-weight:500;font-size:12px">(${c.count})</span>
            </div>
            <div class="budget-numbers">
              <strong>${fmtCLP(c.spent)}</strong>
              <span class="pill pill-info">${sharePct}%</span>
            </div>
          </div>
          <div class="progress-track">
            <div class="progress-fill" style="width:${barPct}%; background:${safeColor(c.color)}"></div>
          </div>
          ${splitNote}
          ${subsHtml}
        </div>
      `;
    })
    .join("");

  container.querySelectorAll(".total-cat-row").forEach((el) => {
    const toggleRow = () => {
      const key = el.dataset.catKey;
      state.dash.expandedTotalCat = state.dash.expandedTotalCat === key ? null : key;
      renderTotalSpentByCategory(byCat, totalOwnSpent);
      container.querySelector(`.total-cat-row[data-cat-key="${typeof CSS !== "undefined" && CSS.escape ? CSS.escape(key) : key}"]`)?.focus?.();
    };
    el.addEventListener("click", toggleRow);
    el.addEventListener("keydown", (e) => {
      if (e.target !== el) return;
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        toggleRow();
      }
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

export function renderTopExpenses(items) {
  const container = document.getElementById("topExpensesContainer");
  if (!items || items.length === 0) {
    container.innerHTML = `<p class="card-sub">No hay gastos en este período.</p>`;
    return;
  }
  container.innerHTML = items
    .map(
      (it) => {
        const catKey = it.category_id == null ? "none" : String(it.category_id);
        return `
      <div class="top-item clickable" role="button" tabindex="0" data-cat-key="${catKey}" data-search="${esc(it.description || "")}" title="Ver movimientos de ${esc(it.description || "este comercio")}">
        <div>
          <div class="top-item-title">${esc(it.description)}${it.notes ? ` <span class="tx-note-pill">🏷 ${esc(it.notes)}</span>` : ""}</div>
          <div class="top-item-meta">
            <span>${it.purchase_date}</span>
            <span>·</span>
            <span style="color:${safeColor(it.category_color)};font-weight:600">${esc(it.category_name)}${it.subcategory_name ? " / " + esc(it.subcategory_name) : ""}</span>
            <span>·</span>
            <span>${esc(it.titular_adicional)}</span>
            ${it.cuotas_pendientes > 0 ? `<span class="pill pill-info">${it.cuotas_pendientes} cuotas rest.</span>` : ""}
          </div>
        </div>
        <div class="top-item-amount">${fmtCLP(it.amount)}</div>
      </div>
    `;
      }
    )
    .join("");

  container.querySelectorAll(".top-item.clickable").forEach((el) => {
    const drill = () => {
      const catKey = el.dataset.catKey;
      drillDownToTransactions({
        txType: "gasto",
        categoryId: catKey === "none" ? "none" : (catKey || ""),
        subcategoryId: "",
        onlyUncat: catKey === "none",
        search: el.dataset.search || "",
      });
    };
    el.addEventListener("click", drill);
    el.addEventListener("keydown", (e) => {
      if (e.target !== el) return;
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        drill();
      }
    });
  });
}

export function renderIncomeSection(groups, items, totalIncome) {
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
        <div class="budget-row income-drill-row" data-cat-key="${catKey}" data-sub-key="${subKey}" role="button" tabindex="0" title="Ver abonos de ${esc(g.label)}">
          <div class="budget-row-top">
            <div class="cat-name-wrap">
              <span class="dot" style="background:${safeColor(g.color)}"></span>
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
    const drill = () => {
      const catKey = el.dataset.catKey;
      const subKey = el.dataset.subKey;
      drillDownToTransactions({
        txType: "ingreso",
        categoryId: catKey,
        subcategoryId: catKey === "none" ? "" : subKey,
        onlyUncat: false,
      });
    };
    el.addEventListener("click", drill);
    el.addEventListener("keydown", (e) => {
      if (e.target !== el) return;
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        drill();
      }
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

/* ---------------- AI Dashboard Briefing ---------------- */

const _ANOMALY_REASON_LABELS = {
  posible_duplicado: { label: "Posible duplicado", cls: "pill-over" },
  monto_inusual_categoria: { label: "Pico en categoría", cls: "pill-warn" },
  comercio_nuevo_grande: { label: "Comercio nuevo", cls: "pill-info" },
};

let _briefControlsBound = false;
let _lastBriefFilterKey = null;

function _buildBriefFilterKey(overrideMonth = null) {
  const m = overrideMonth || state.dash.data?.selected_month || state.dash.month || "";
  const acct = state.dash.accountType || "all";
  const tit = state.dash.titular || "all";
  const cc = state.dash.creditCardId || "all";
  const ba = state.dash.bankAccountId || "all";
  return `${m}|${acct}|${tit}|${cc}|${ba}`;
}

export function bindDashboardBriefControls() {
  if (_briefControlsBound) return;
  const analyzeBtn = document.getElementById("aiBriefAnalyzeBtn");
  const regenBtn = document.getElementById("aiBriefRegenerateBtn");
  if (!analyzeBtn || typeof analyzeBtn.addEventListener !== "function") return;
  _briefControlsBound = true;
  analyzeBtn.addEventListener("click", () => loadDashboardBrief({ forceRefresh: false }));
  if (regenBtn && typeof regenBtn.addEventListener === "function") {
    regenBtn.addEventListener("click", () => loadDashboardBrief({ forceRefresh: true }));
  }
}

export function syncDashboardBriefForCurrentFilters(selectedMonth = null) {
  const key = _buildBriefFilterKey(selectedMonth);
  if (_lastBriefFilterKey !== null && _lastBriefFilterKey !== key) {
    resetDashboardBrief();
  }
  _lastBriefFilterKey = key;
}

export function resetDashboardBrief() {
  const metaEl = document.getElementById("aiBriefMeta");
  const bodyEl = document.getElementById("aiBriefBody");
  const regenBtn = document.getElementById("aiBriefRegenerateBtn");
  if (metaEl) {
    metaEl.classList.add("hidden");
    metaEl.innerHTML = "";
  }
  if (bodyEl) {
    bodyEl.classList.add("hidden");
    bodyEl.innerHTML = "";
  }
  if (regenBtn) regenBtn.classList.add("hidden");
}

function _formatBriefTime(isoStr) {
  if (!isoStr) return "";
  try {
    const dt = new Date(isoStr);
    if (Number.isNaN(dt.getTime())) return String(isoStr);
    return dt.toLocaleString("es-CL", { dateStyle: "short", timeStyle: "short" });
  } catch {
    return String(isoStr);
  }
}

export function renderDashboardBrief(brief) {
  const metaEl = document.getElementById("aiBriefMeta");
  const bodyEl = document.getElementById("aiBriefBody");
  const regenBtn = document.getElementById("aiBriefRegenerateBtn");
  if (!bodyEl) return;

  const isAgy = brief?.source === "agy";
  const sourceBadge = isAgy
    ? `<span class="pill pill-ok">IA (agy)</span>`
    : `<span class="pill pill-info">Análisis local</span>`;
  const cacheBadge = brief?.cached ? `<span class="pill pill-info">Caché</span>` : "";
  const timeText = brief?.generated_at ? `<span>Actualizado: ${esc(_formatBriefTime(brief.generated_at))}</span>` : "";

  if (metaEl) {
    metaEl.innerHTML = `${sourceBadge}${cacheBadge}${timeText}`;
    metaEl.classList.remove("hidden");
  }
  if (regenBtn) regenBtn.classList.remove("hidden");

  const findings = Array.isArray(brief?.findings) ? brief.findings : [];
  const findingsHtml = findings.length > 0
    ? `<ul class="ai-brief-findings">${findings.map((f) => `<li>${esc(f)}</li>`).join("")}</ul>`
    : `<p class="card-sub">Sin hallazgos adicionales.</p>`;

  const rvn = brief?.real_vs_noise || {};
  const rvnHtml = `
    <div>
      <div class="ai-brief-section-title">Gasto propio real vs. ruido</div>
      <div class="ai-brief-rvn-grid">
        <div class="ai-brief-rvn-item">
          <span>Gasto propio</span>
          <strong>${fmtCLP(rvn.own_spent || 0)}</strong>
        </div>
        <div class="ai-brief-rvn-item">
          <span>Terceros</span>
          <strong>${fmtCLP(rvn.third_party_total || 0)}</strong>
        </div>
        <div class="ai-brief-rvn-item">
          <span>Adicional</span>
          <strong>${fmtCLP(rvn.adicional_spent || 0)}</strong>
        </div>
        <div class="ai-brief-rvn-item">
          <span>Pago tarjeta</span>
          <strong>${fmtCLP(rvn.payments_total || 0)}</strong>
        </div>
      </div>
      ${rvn.summary_note ? `<p class="ai-brief-rvn-note">${esc(rvn.summary_note)}</p>` : ""}
    </div>
  `;

  const anomalies = Array.isArray(brief?.anomalies) ? brief.anomalies : [];
  const anomaliesHtml = anomalies.length > 0
    ? `
      <div class="ai-brief-anomalies">
        ${anomalies
          .map((a, idx) => {
            const meta = _ANOMALY_REASON_LABELS[a.reason] || { label: a.reason || "Alerta", cls: "pill-warn" };
            const expId = `aiBriefExp-${idx}`;
            return `
              <div class="ai-brief-anomaly">
                <div class="ai-brief-anomaly-top">
                  <div class="ai-brief-anomaly-info">
                    <div class="ai-brief-anomaly-title">${esc(a.description)}</div>
                    <div class="ai-brief-anomaly-meta">
                      <span>${esc(a.date)}</span>
                      <span>·</span>
                      <span class="pill ${meta.cls}">${esc(meta.label)}</span>
                    </div>
                  </div>
                  <div class="ai-brief-anomaly-right">
                    <span class="ai-brief-anomaly-amount">${fmtCLP(a.amount || 0)}</span>
                    <button type="button" class="btn btn-secondary btn-sm ai-brief-why-btn" aria-expanded="false" aria-controls="${expId}" data-target="${expId}">
                      ¿Por qué me aparece esto?
                    </button>
                  </div>
                </div>
                <div id="${expId}" class="ai-brief-explanation hidden">${esc(a.explanation || "Sin explicación adicional.")}</div>
              </div>
            `;
          })
          .join("")}
      </div>
    `
    : `<div class="ai-brief-empty-anomalies">No se detectaron anomalías en este período con los filtros activos.</div>`;

  bodyEl.innerHTML = `
    <div class="ai-brief-headline">${esc(brief?.headline || "")}</div>
    <div>
      <div class="ai-brief-section-title">Hallazgos clave</div>
      ${findingsHtml}
    </div>
    ${rvnHtml}
    <div>
      <div class="ai-brief-section-title">Anomalías y alertas (${anomalies.length})</div>
      ${anomaliesHtml}
    </div>
  `;
  bodyEl.classList.remove("hidden");

  bodyEl.querySelectorAll(".ai-brief-why-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const targetId = btn.dataset.target;
      const expEl = document.getElementById(targetId);
      if (!expEl) return;
      const isHidden = expEl.classList.toggle("hidden");
      btn.setAttribute("aria-expanded", isHidden ? "false" : "true");
    });
  });
}

export async function loadDashboardBrief({ forceRefresh = false } = {}) {
  const analyzeBtn = document.getElementById("aiBriefAnalyzeBtn");
  const regenBtn = document.getElementById("aiBriefRegenerateBtn");
  const metaEl = document.getElementById("aiBriefMeta");
  const bodyEl = document.getElementById("aiBriefBody");
  if (!bodyEl) return;

  const selectedMonth = state.dash.data?.selected_month || state.dash.month || null;
  const payload = {
    month: selectedMonth && selectedMonth !== "latest" ? selectedMonth : null,
    account_type: state.dash.accountType || "all",
    titular_adicional: state.dash.titular || "all",
    credit_card_id: state.dash.creditCardId && state.dash.creditCardId !== "all" ? Number(state.dash.creditCardId) : null,
    bank_account_id: state.dash.bankAccountId && state.dash.bankAccountId !== "all" ? Number(state.dash.bankAccountId) : null,
    force_refresh: Boolean(forceRefresh),
  };

  const requestKey = _buildBriefFilterKey(selectedMonth);
  _lastBriefFilterKey = requestKey;

  if (analyzeBtn) analyzeBtn.disabled = true;
  if (regenBtn) regenBtn.disabled = true;
  if (metaEl) metaEl.classList.add("hidden");
  bodyEl.innerHTML = `<div class="ai-brief-loading">${forceRefresh ? "Regenerando briefing del mes..." : "Analizando movimientos y anomalías del mes..."}</div>`;
  bodyEl.classList.remove("hidden");

  try {
    const data = await api("/api/ai/dashboard-brief", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (_lastBriefFilterKey !== requestKey) return;
    renderDashboardBrief(data);
  } catch (err) {
    if (_lastBriefFilterKey !== requestKey) return;
    const isProGate = Number(err?.status) === 402;
    const msg = err?.message || "No se pudo generar el briefing del mes. Intenta nuevamente.";
    bodyEl.innerHTML = isProGate
      ? `<div class="ai-brief-error">${esc(msg)} <button type="button" class="btn btn-secondary btn-sm btn-go-billing">Ver planes en Configuración →</button></div>`
      : `<div class="ai-brief-error">${esc(msg)}</div>`;
    bodyEl.querySelector(".btn-go-billing")?.addEventListener("click", async () => {
      const nav = await import("./navigation.js");
      nav.switchTab("settings");
    });
    bodyEl.classList.remove("hidden");
    toast(msg, true);
  } finally {
    if (analyzeBtn) analyzeBtn.disabled = false;
    if (regenBtn) regenBtn.disabled = false;
  }
}

/* ---------------- Transactions ---------------- */
