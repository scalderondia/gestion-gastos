import { updateUncategorizedBadge } from "./dashboard.js";
import { confirmDialog } from "./dialogs.js";
import { renderCategoryAverages, renderCategoryMatrix } from "./matrix.js";
import { drillDownToTransactions, switchTab } from "./navigation.js";
import { MONTH_SHORT, readPref, state, writePref } from "./state.js";
import { syncMonthSelects, syncSharedFilterButtons } from "./selects.js";
import { api, beginRequest, esc, fmtCLP, fmtMonth, fmtShortCLP, getCurrencyInputConfig, hideTooltip, isAbortError, safeColor, shiftMonth, showTooltip, toast } from "./utils.js";

export async function loadHistory() {
  syncSharedFilterButtons();
  const { signal, isCurrent, release } = beginRequest("history");
  const { month, monthMode, amountMode, titular, accountType, creditCardId, bankAccountId } = state.dash;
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
  if (state.dash.historyMonths === null) {
    const savedMonthsRaw = readPref("history_eligible_months", null);
    if (savedMonthsRaw) {
      try {
        const parsed = JSON.parse(savedMonthsRaw);
        if (Array.isArray(parsed)) {
          state.dash.historyMonths = parsed.map(String);
        }
      } catch {
        state.dash.historyMonths = null;
      }
    }
  }
  if (Array.isArray(state.dash.historyMonths)) {
    mqs.set("months", state.dash.historyMonths.join(","));
  }
  if (creditCardId && creditCardId !== "all") {
    qs.set("credit_card_id", creditCardId);
    mqs.set("credit_card_id", creditCardId);
  }
  if (bankAccountId && bankAccountId !== "all") {
    qs.set("bank_account_id", bankAccountId);
    mqs.set("bank_account_id", bankAccountId);
  }
  let data, matrix;
  try {
    [data, matrix] = await Promise.all([
      api(`/api/analytics/summary?${qs}`, { signal }),
      api(`/api/analytics/category-matrix?${mqs}`, { signal }),
    ]);
    if (!isCurrent()) return;
  } catch (err) {
    if (isAbortError(err)) return;
    toast(err.message || "Error al cargar histórico", true);
    return;
  } finally {
    release();
  }
  state.dash.data = data;
  state.dash.matrix = matrix;
  syncMonthSelects(data.available_months || [], data.selected_month, {
    preserveTxMonth: true,
    currentMonth: data.current_month,
  });
  updateUncategorizedBadge(data.kpis?.total_uncategorized_count ?? data.kpis?.uncategorized_count ?? 0);
  renderHistoryMonthsBar(matrix);
  renderCategoryAverages(matrix);
  populateHistoryCategorySelect(matrix);
  populateMatrixSubcatSelect(matrix);
  renderCategoryMatrix(matrix, data.selected_month);
}

export function renderHistoryMonthsBar(matrix) {
  const bar = document.getElementById("historyMonthsBar");
  const subEl = document.getElementById("historyMonthsSub");
  if (!bar) return;

  const avail = matrix?.available_months || matrix?.months || [];
  const availClosed = matrix?.available_closed_months || matrix?.closed_months || [];
  const availPartial = new Set(matrix?.available_partial_months || matrix?.partial_months || []);

  if (avail.length === 0) {
    bar.innerHTML = `<span class="card-sub">Sin meses con gastos registrados.</span>`;
    if (subEl) subEl.textContent = "";
    return;
  }

  let activeSet;
  if (Array.isArray(state.dash.historyMonths)) {
    const valid = state.dash.historyMonths.filter((m) => avail.includes(m));
    activeSet = new Set(valid);
  } else {
    activeSet = new Set(availClosed);
  }

  if (subEl) {
    subEl.textContent = `${activeSet.size} de ${avail.length} seleccionados`;
  }

  const formatChipLabel = (ym) => {
    const [y, m] = String(ym).split("-");
    const mName = MONTH_SHORT[Number(m)] || m;
    return `${mName} ${y}`;
  };

  const chipsHtml = avail
    .map((m) => {
      const isOn = activeSet.has(m);
      const isPart = availPartial.has(m);
      return `<button type="button" class="cat-chip-toggle ${isOn ? "active" : "inactive"}" data-hist-month="${esc(m)}" aria-pressed="${isOn ? "true" : "false"}" style="--chip-color:#3b82f6" title="Incluir o excluir ${esc(fmtMonth(m))}"><span>${esc(formatChipLabel(m))}${isPart ? " (en curso)" : ""}</span></button>`;
    })
    .join("");

  bar.innerHTML = `${chipsHtml}
    <button type="button" class="chip-quick-btn" id="histMonthsClosedBtn">Todos cerrados</button>
    <button type="button" class="chip-quick-btn" id="histMonthsLast3Btn">Últimos 3</button>
    <button type="button" class="chip-quick-btn" id="histMonthsLast6Btn">Últimos 6</button>
    <button type="button" class="chip-quick-btn" id="histMonthsAllBtn">Todos</button>
    <button type="button" class="chip-quick-btn" id="histMonthsNoneBtn">Ninguno</button>
  `;

  const applyMonths = (nextListOrNull) => {
    if (nextListOrNull === null) {
      state.dash.historyMonths = null;
      writePref("history_eligible_months", "");
    } else {
      const ordered = avail.filter((m) => nextListOrNull.includes(m));
      const sameAsDefault =
        ordered.length === availClosed.length &&
        ordered.every((m, idx) => m === availClosed[idx]);
      if (sameAsDefault) {
        state.dash.historyMonths = null;
        writePref("history_eligible_months", "");
      } else {
        state.dash.historyMonths = ordered;
        writePref("history_eligible_months", JSON.stringify(ordered));
      }
    }
    loadHistory();
  };

  bar.querySelectorAll("[data-hist-month]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const m = btn.dataset.histMonth;
      const next = new Set(activeSet);
      if (next.has(m)) next.delete(m);
      else next.add(m);
      applyMonths([...next]);
    });
  });

  document.getElementById("histMonthsClosedBtn")?.addEventListener("click", () => applyMonths(null));
  document.getElementById("histMonthsLast3Btn")?.addEventListener("click", () => applyMonths(availClosed.slice(-3)));
  document.getElementById("histMonthsLast6Btn")?.addEventListener("click", () => applyMonths(availClosed.slice(-6)));
  document.getElementById("histMonthsAllBtn")?.addEventListener("click", () => applyMonths([...avail]));
  document.getElementById("histMonthsNoneBtn")?.addEventListener("click", () => applyMonths([]));
}

export function renderMonthForecastBand(month, closingBalance, forecast) {
  const el = document.getElementById("monthForecastBand");
  if (!el) return;
  const showBand = Boolean(forecast && (forecast.is_current_month || forecast.is_future_month) && forecast.estimated_total > 0);
  if (!showBand) {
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

  const floor = getCurrencyInputConfig().chartFloor;
  const projColor = projectedClosing >= floor ? "#047857" : projectedClosing >= 0 ? "#b45309" : "#be123c";
  const projBg = projectedClosing >= floor ? "#ecfdf5" : projectedClosing >= 0 ? "#fffbeb" : "#fff1f2";
  const projBorder = projectedClosing >= floor ? "#6ee7b7" : projectedClosing >= 0 ? "#fcd34d" : "#fda4af";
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
                    <span class="dot" style="background:${safeColor(c.color)};flex-shrink:0;"></span>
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

  const forecastTitle = forecast.is_future_month
    ? `📈 Proyección de ${fmtMonth(month)} (Por iniciar · ${forecast.days_in_month} días)`
    : `📈 Cómo va ${fmtMonth(month)} — Proyección de cierre (Día ${forecast.day_of_month} de ${forecast.days_in_month})`;

  el.innerHTML = `
    <div class="forecast-band-head">
      <div class="forecast-band-title">${forecastTitle}</div>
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

export function getClosingBillingLabel({ cards = [], useProjected = false, mode = null } = {}) {
  let suffix = useProjected ? " (proyectada)" : "";
  if (mode === "projected") suffix = " (proyectada)";
  else if (mode === "mixed") suffix = " (real + proy.)";
  else if (mode === "real") suffix = "";
  if (Array.isArray(cards) && cards.length > 1) {
    return `− Facturación Tarjetas${suffix}`;
  }
  if (Array.isArray(cards) && cards.length === 1 && cards[0]?.name) {
    return `− Facturación ${cards[0].name}${suffix}`;
  }
  return `− Facturación CMR${suffix}`;
}

export function renderMonthHealthCard(month, kpis, forecast, byCatArg) {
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
  const byCat = byCatArg ?? state.dash.globalData?.by_category ?? state.dash.data?.by_category ?? [];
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
  const netLiq = nw?.assets?.net_liquid_cash ?? liqCash;
  const cycleDue = nw?.liabilities?.current_cycle_due ?? 0;
  const emStatus = emMonths == null ? "warn" : emMonths >= 3 ? "ok" : emMonths >= 1.5 ? "warn" : "bad";
  tiles.push({
    label: "Fondo de Emergencia",
    value: emMonths != null ? `${emMonths.toFixed(2).replace(".", ",")} meses` : "—",
    sub: nw
      ? (cycleDue > 0
        ? `Liquidez neta ${fmtCLP(netLiq)} (−${fmtCLP(cycleDue)} ciclo)${fintualBal === 0 ? " · Fintual en $0 (Config.)" : ""}`
        : `Liquidez neta ${fmtCLP(netLiq)}${fintualBal === 0 ? " · Fintual en $0 (Config.)" : ""}`)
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

export function computeMonthClosingCmr(kpis = {}) {
  const creditSpent = kpis.credit_spent ?? 0;
  const thirdPartyTotal = kpis.third_party_total ?? 0;
  const ignoredCmr = kpis.ignored_credit_total ?? 0;
  const earlyPay = kpis.early_payments_total ?? 0;
  const realCmrBilling = creditSpent + thirdPartyTotal + ignoredCmr - earlyPay;
  const projectedCmrOwn = kpis.projected_cmr_own ?? 0;
  const projectedCmrThirdParty = kpis.projected_cmr_third_party ?? 0;
  const projectedCmrTotal = kpis.projected_cmr_total ?? 0;
  const cmrBilling = realCmrBilling + projectedCmrTotal;

  let mode = "real";
  if (projectedCmrTotal > 0) {
    mode = realCmrBilling === 0 ? "projected" : "mixed";
  }

  let label = "− Facturación CMR";
  let subtext = `Propio ${fmtCLP(creditSpent)} · Terc. ${fmtCLP(thirdPartyTotal)}${ignoredCmr > 0 ? ` · Ignor. ${fmtCLP(ignoredCmr)}` : ""}${earlyPay > 0 ? ` · Antic. −${fmtCLP(earlyPay)}` : ""}`;
  if (mode === "projected") {
    label = "− Facturación CMR (proyectada)";
    subtext = `Cuotas proyectadas: Propio ${fmtCLP(projectedCmrOwn)} · Terc. ${fmtCLP(projectedCmrThirdParty)}`;
  } else if (mode === "mixed") {
    const realParts = [
      `Propio ${fmtCLP(creditSpent)}`,
      ...(thirdPartyTotal > 0 ? [`Terc. ${fmtCLP(thirdPartyTotal)}`] : []),
      ...(ignoredCmr > 0 ? [`Ignor. ${fmtCLP(ignoredCmr)}`] : []),
      ...(earlyPay > 0 ? [`Antic. −${fmtCLP(earlyPay)}`] : []),
    ].join(" · ");
    const projParts = `Propio ${fmtCLP(projectedCmrOwn)} · Terc. ${fmtCLP(projectedCmrThirdParty)}`;
    label = "− Facturación CMR (real + proy.)";
    subtext = `Real ${fmtCLP(realCmrBilling)} (${realParts}) + Cuotas proy. ${fmtCLP(projectedCmrTotal)} (${projParts})`;
  }

  return {
    realCmrBilling,
    projectedCmrTotal,
    projectedCmrOwn,
    projectedCmrThirdParty,
    cmrBilling,
    mode,
    label,
    subtext,
  };
}

export async function loadMonthClosing(month, kpis, forecast = null, opts = {}) {
  const { signal, isCurrent, release } = beginRequest("monthClosing");
  const activeForecast = forecast ?? state.dash.globalData?.month_forecast ?? state.dash.data?.month_forecast ?? null;
  const cards = opts.cards ?? state.dash.globalData?.credit_cards_breakdown ?? state.dash.data?.credit_cards_breakdown ?? [];
  const globalByCat = state.dash.globalData?.by_category ?? state.dash.data?.by_category ?? [];
  const titleEl = document.getElementById("monthClosingTitle");
  if (titleEl) titleEl.textContent = `Cierre de ${fmtMonth(month)} — Pendientes`;
  let data;
  try {
    data = await api(`/api/pending-items?month=${encodeURIComponent(month)}`, { signal });
    if (!isCurrent()) return;
    if (data.needs_seed) {
      try {
        await api(`/api/pending-items/seed?month=${encodeURIComponent(month)}`, { method: "POST", signal });
        if (!isCurrent()) return;
        data = await api(`/api/pending-items?month=${encodeURIComponent(month)}`, { signal });
        if (!isCurrent()) return;
      } catch (seedErr) {
        if (isAbortError(seedErr)) return;
      }
    }
  } catch (err) {
    if (isAbortError(err)) return;
    throw err;
  } finally {
    release();
  }
  const items = data.items || [];
  const payables = items.filter((i) => i.direction === "payable");
  const receivables = items.filter((i) => i.direction === "receivable");
  const payableTotal = data.payable_total || 0;
  const receivableTotal = data.receivable_total || 0;

  const debitBal = kpis.debit_balance ?? 0;
  const mpBal = kpis.mercado_pago_balance ?? 0;
  const cashBal = kpis.cash_balance ?? 0;
  const availCash = debitBal + mpBal + cashBal;
  const cmrInfo = computeMonthClosingCmr(kpis);
  const cmrBilling = cmrInfo.cmrBilling;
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
    <div class="closing-box closing-box--neutral">
      <div class="closing-box-label">Disponible Hoy</div>
      <div class="closing-box-val" style="color:${availCash >= 0 ? "var(--primary)" : "var(--danger-val)"};">${fmtCLP(availCash)}</div>
      <div class="closing-box-sub">${debitSub}</div>
    </div>
    <div class="closing-box closing-box--ok">
      <div class="closing-box-label">+ Por Cobrar</div>
      <div class="closing-box-val">+${fmtCLP(receivableTotal)}</div>
      <div class="closing-box-sub">${activeRecCount} pendiente${activeRecCount === 1 ? "" : "s"}${carryRec > 0 ? ` · incl. +${fmtCLP(carryRec)} mes ant.` : ""}</div>
    </div>
    <div class="closing-box closing-box--danger">
      <div class="closing-box-label">− Por Pagar</div>
      <div class="closing-box-val">−${fmtCLP(payableTotal)}</div>
      <div class="closing-box-sub">${activePayCount} pendiente${activePayCount === 1 ? "" : "s"}${carryPay > 0 ? ` · incl. ${fmtCLP(carryPay)} mes ant.` : ""}</div>
    </div>
    <div class="closing-box closing-box--warn">
      <div class="closing-box-label">${esc(getClosingBillingLabel({ cards, mode: cmrInfo.mode }))}</div>
      <div class="closing-box-val">−${fmtCLP(cmrBilling)}</div>
      <div class="closing-box-sub">${cmrInfo.subtext}</div>
    </div>
    <div class="closing-box closing-box-net ${closingBalance >= 0 ? "closing-box--ok" : "closing-box--danger"}" style="border-width:2px;">
      <div class="closing-box-label" style="font-weight:700;">= Saldo Total Neto</div>
      <div class="closing-box-val" style="font-size:22px;">${closingBalance >= 0 ? "" : "−"}${fmtCLP(Math.abs(closingBalance))}</div>
      <div class="closing-box-sub">Cierre estimado de ${fmtMonth(month)}</div>
    </div>
  `;

  renderMonthForecastBand(month, closingBalance, activeForecast);

  const pendBtn = document.getElementById("togglePendingListsBtn");
  const pendWrap = document.getElementById("pendingListsWrap");
  if (pendBtn && pendWrap) {
    const isExp = Boolean(state.dash.pendingExpanded);
    pendWrap.classList.toggle("hidden", !isExp);
    pendBtn.textContent = `📋 Gestionar pendientes (${activePayCount} pagar · ${activeRecCount} cobrar) ${isExp ? "▴" : "▾"}`;
    pendBtn.setAttribute("aria-expanded", isExp ? "true" : "false");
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

  renderMonthHealthCard(month, kpis, activeForecast, globalByCat);

  const nextMonth = shiftMonth(month, 1);
  const nextMonthLabel = fmtMonth(nextMonth);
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
          const movedTag = it.is_forwarded && it.forwarded_to_month
            ? ` <span class="pill" style="font-size:10px;padding:1px 6px;background:#eff6ff;color:#1d4ed8;border:1px solid #bfdbfe;" title="Contabilizado al cierre de ${fmtMonth(month)}; pasado a ${fmtMonth(it.forwarded_to_month)}">→ ${esc(fmtMonth(it.forwarded_to_month).slice(0, 3))} ${String(it.forwarded_to_month).slice(2, 4)}</span>`
            : "";
          const rowHighlight = it.is_carryover && openInView ? "background:#fffbeb;border-color:#fde68a;" : "";
          const moveBtn = openInView && !it.is_forwarded
            ? `<button type="button" class="btn-move-ghost pend-move" title="Pasar a ${esc(nextMonthLabel)}" aria-label="Pasar a ${esc(nextMonthLabel)}">→</button>`
            : "";
          return `
        <div class="top-item pend-row" data-pend-id="${it.id}" data-carryover="${it.is_carryover ? "1" : "0"}" data-origin="${esc(it.origin_month || "")}" style="padding:6px 8px;${rowHighlight}">
          <label class="checkbox-label" style="flex:1;min-width:0;">
            <input type="checkbox" class="pend-done" ${closedInView ? "checked" : ""} />
            <span class="item-label-text" style="font-weight:600;${closedInView ? "text-decoration:line-through;color:#94a3b8;" : ""}">${esc(it.name)}${carryTag}${movedTag}${settledTag}</span>
          </label>
          <div class="item-controls">
            <input type="number" class="inline-input pend-amt" value="${it.amount}" min="0" step="1" style="width:88px;text-align:right;${closedInView ? "opacity:0.5;" : ""}" />
            ${moveBtn}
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
        loadMonthClosing(month, kpis, activeForecast, { cards });
      });
      row.querySelector(".pend-amt").addEventListener("change", async (e) => {
        await api(`/api/pending-items/${id}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ amount: Number(e.target.value || 0) }),
        });
        toast("Monto actualizado");
        loadMonthClosing(month, kpis, activeForecast, { cards });
      });
      const moveEl = row.querySelector(".pend-move");
      if (moveEl) {
        moveEl.addEventListener("click", async () => {
          await api(`/api/pending-items/${id}`, {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ month: nextMonth }),
          });
          toast(`Pasado a ${nextMonthLabel} (el cierre de ${fmtMonth(month)} se mantiene congelado)`);
          loadMonthClosing(month, kpis, activeForecast, { cards });
        });
      }
      row.querySelector(".pend-del").addEventListener("click", async () => {
        const name = row.querySelector(".item-label-text")?.textContent?.trim() || "este pendiente";
        const confirmed = await confirmDialog({
          title: "Eliminar pendiente",
          message: `¿Eliminar "${name}" de la lista de pendientes?`,
          confirmText: "Eliminar",
          danger: true,
        });
        if (!confirmed) return;
        await api(`/api/pending-items/${id}`, { method: "DELETE" });
        loadMonthClosing(month, kpis, activeForecast, { cards });
      });
    });
  };

  renderPendList(payables, "pendingPayableList", "Nada pendiente por pagar.");
  renderPendList(receivables, "pendingReceivableList", "Nada pendiente por cobrar.");
}

export function populateHistoryCategorySelect(matrix) {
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

export function filterHistoryByMonths(monthlyHistory, selectedMonths) {
  const rows = (monthlyHistory || []).filter((d) => d.own_spent > 0);
  if (!Array.isArray(selectedMonths)) return rows;
  const sel = new Set(selectedMonths);
  return rows.filter((d) => sel.has(d.month));
}

export function populateHistorySubcategorySelect(matrix) {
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

export function populateMatrixSubcatSelect(matrix) {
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

export function renderHistoryChartFiltered() {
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
    const validHist = filterHistoryByMonths(data.monthly_history, state.dash.historyMonths);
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

export function renderHistoryChart(history, refVal, opts = {}) {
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
      <line x1="${padL}" y1="${y}" x2="${w - padR}" y2="${y}" stroke="var(--chart-grid)" stroke-width="1" />
      <text x="${padL - 8}" y="${y + 4}" text-anchor="end" font-size="10.5" fill="var(--chart-label)">${fmtShortCLP(val)}</text>
    `;
  }).join("");

  let refLine = "";
  if (refVal > 0) {
    const ry = padT + chartH * (1 - refVal / maxVal);
    const label = opts.refLabel || "Prom.";
    refLine = `
      <line x1="${padL}" y1="${ry}" x2="${w - padR}" y2="${ry}" stroke="var(--chart-label)" stroke-dasharray="5 4" stroke-width="1.5" />
      <rect x="${w - padR - 118}" y="${ry - 18}" width="118" height="16" rx="4" fill="var(--chart-stroke-contrast)" fill-opacity="0.88" />
      <text x="${w - padR - 3}" y="${ry - 6}" text-anchor="end" font-size="10" fill="var(--chart-label-strong)" font-weight="700">${label} ${fmtCLP(refVal)}</text>
    `;
  }

  const baseColor = safeColor(opts.barBaseColor, "#4f46e5");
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
    const partialStroke = isPartial ? ' stroke="var(--chart-label)" stroke-width="1.2" stroke-dasharray="3 2"' : "";
    const monthLbl = `${fmtShortM(d.month)}${isPartial ? "*" : ""}`;

    return `
      <g class="hist-bar" data-ym="${d.month}" data-month="${fmtMonth(d.month)}" data-partial="${isPartial ? "1" : "0"}" data-own="${d.own_spent}" data-cred="${credRaw}" data-deb="${debRaw}" data-inc="${d.income_total || 0}" data-third="${d.third_party_total}" style="cursor:pointer">
        ${credDraw > 0 ? `<rect x="${x}" y="${yCred}" width="${barW}" height="${Math.max(credH, 2)}" rx="4" fill="${baseColor}"${barOpacity}${debDraw <= 0 ? partialStroke : ""} />` : ""}
        ${debDraw > 0 ? `<rect x="${x}" y="${yDeb}" width="${barW}" height="${Math.max(debH, 2)}" rx="4" fill="#10b981"${barOpacity}${credDraw <= 0 ? partialStroke : ""} />` : ""}
        ${isPartial && credDraw > 0 && debDraw > 0 ? `<rect x="${x}" y="${yTop}" width="${barW}" height="${Math.max(totalBarH, 2)}" rx="4" fill="none" stroke="var(--chart-label)" stroke-width="1.2" stroke-dasharray="3 2" />` : ""}
        ${showBarVals && own > 0 ? `<text x="${x + barW / 2}" y="${Math.max(padT - 4, yTop - 5)}" text-anchor="middle" font-size="9.5" font-weight="600" fill="${isPartial ? "var(--chart-label)" : "var(--chart-label-strong)"}">${fmtShortCLP(own)}</text>` : ""}
        <text x="${x + barW / 2}" y="${h - 12}" text-anchor="middle" font-size="10.5" fill="${isPartial ? "var(--chart-label)" : "var(--chart-label-strong)"}" font-style="${isPartial ? "italic" : "normal"}">${monthLbl}</text>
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
    legendItems.push(`<span class="legend-item"><span style="display:inline-block;width:14px;border-top:2px dashed var(--chart-label);vertical-align:middle;margin-right:4px;"></span>Promedio cerrados</span>`);
  }
  if (hasPartial) {
    legendItems.push(`<span class="legend-item" style="color:var(--chart-label);">* Mes en curso (fuera del promedio)</span>`);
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
        `<strong>${esc(b.dataset.month)}${opts.categoryName ? ` · ${esc(opts.categoryName)}` : ""}</strong><br>Total Gasto: ${fmtCLP(b.dataset.own)}${extra}`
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
