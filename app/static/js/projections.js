import { confirmDialog } from "./dialogs.js";
import { populateThirdPartySuggestions, renderActivePlans, renderThirdPartySummary } from "./plans.js";
import { loadCategories, loadCreditCards } from "./selects.js";
import { state } from "./state.js";
import { api, appliesToMonth, beginRequest, esc, fmtCLP, fmtMonth, fmtShortCLP, formatActiveMonths, getCurrencyInputConfig, hideTooltip, isAbortError, safeColor, showTooltip, toast } from "./utils.js";
import { renderWhatIfPanel, runWhatIfSimulation, summarizeNetWorthHistoryDelta } from "./whatif.js";

export async function loadProjections() {
  const { signal, isCurrent, release } = beginRequest("projections");
  const monthsAhead = document.getElementById("projHorizonSelect").value;
  const titular = document.getElementById("projTitularSelect").value;
  const scenario = state.projScenario || "plan";
  const creditCardId = state.projCreditCardId || document.getElementById("projCreditCardSelect")?.value || "all";
  const projQs = new URLSearchParams({
    months_ahead: monthsAhead,
    titular,
    scenario,
  });
  if (creditCardId && creditCardId !== "all") {
    projQs.set("credit_card_id", creditCardId);
  }
  let data, nw, nwHistory;
  try {
    [data, nw, nwHistory] = await Promise.all([
      api(`/api/projections?${projQs}`, { signal }),
      api("/api/analytics/net-worth", { signal }),
      api("/api/analytics/net-worth/history?limit=24", { signal }).catch(() => null),
    ]);
    if (!isCurrent()) return;
  } catch (err) {
    if (isAbortError(err)) return;
    toast(err.message || "Error al cargar proyecciones", true);
    return;
  } finally {
    release();
  }
  state.projections = data;
  state.netWorth = nw;
  state.netWorthHistory = nwHistory;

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
  renderNetWorthHistory(nwHistory);
  renderProjCreditCardsBreakdown(data.by_card || []);
  renderProjectionChart(data.months);
  renderFixedItems(data.fixed_expenses || [], data.active_fixed_total || 0, "fixedExpensesList", "fixedTotalSub");
  renderFixedItems(data.variable_expenses || [], data.active_variable_total || 0, "variableExpensesList", "variableTotalSub");
  renderFixedItems(data.fixed_incomes || [], data.active_fixed_income_total || 0, "fixedIncomesList", "fixedIncomeTotalSub");
  renderThirdPartySummary(data.third_party_summary || [], data.reference_cycle, data.months?.[0]?.month || null);
  populateThirdPartySuggestions(data.active_plans || []);
  renderProjectionMonthCards(data.months);
  renderActivePlans(data.active_plans, data.total_active_interest || 0);
  renderWhatIfPanel();
  if (state.whatIf?.active && ((state.whatIf.newPurchases?.length || 0) > 0 || (state.whatIf.prepayments?.length || 0) > 0)) {
    await runWhatIfSimulation({ onUpdated: (res) => applyWhatIfResultToView(res) });
  } else if (state.selectedProjMonth) {
    selectProjMonth(state.selectedProjMonth);
  }
}

export function applyWhatIfResultToView(simResult) {
  const base = state.projections;
  if (!base) return;
  const activeMonths = simResult ? simResult.months : base.months;
  const activeCards = simResult ? simResult.by_card : (base.by_card || []);
  const baselineOverlay = simResult ? simResult.baseline_months : null;

  renderProjCreditCardsBreakdown(activeCards);
  renderProjectionChart(activeMonths, baselineOverlay);
  renderProjectionMonthCards(activeMonths);
  if (state.selectedProjMonth) {
    selectProjMonth(state.selectedProjMonth);
  }
}

export function renderNetWorthHistory(history) {
  const wrap = document.getElementById("netWorthHistorySection");
  if (!wrap) return;
  if (!history || !Array.isArray(history.items) || history.items.length === 0) {
    wrap.innerHTML = `<p class="card-sub" style="margin:10px 0 0;">Aún no hay snapshots mensuales. Haz clic en <strong>Guardar snapshot</strong> para registrar la evolución de tu Patrimonio Neto.</p>`;
    return;
  }

  const items = history.items;
  const { momLabel, periodLabel, momDelta } = summarizeNetWorthHistoryDelta(history);
  const momColor = momDelta === null || momDelta === undefined ? "#64748b" : momDelta >= 0 ? "#059669" : "#be123c";
  const momBg = momDelta === null || momDelta === undefined ? "#f1f5f9" : momDelta >= 0 ? "#ecfdf5" : "#fff1f2";

  const w = 680;
  const h = 150;
  const padL = 58;
  const padR = 20;
  const padT = 18;
  const padB = 26;
  const cw = w - padL - padR;
  const ch = h - padT - padB;
  const vals = items.map((x) => Number(x.net_worth || 0));
  const chartFloor = getCurrencyInputConfig().chartFloor;
  const minV = Math.min(...vals, 0);
  const maxV = Math.max(...vals, chartFloor);
  const span = Math.max(1, maxV - minV);
  const stepX = items.length > 1 ? cw / (items.length - 1) : 0;

  const pts = items.map((it, i) => {
    const x = items.length === 1 ? padL + cw / 2 : padL + i * stepX;
    const y = padT + ch - ((Number(it.net_worth || 0) - minV) / span) * ch;
    return { x, y, item: it };
  });

  const lineD = pts.map((p, i) => `${i === 0 ? "M" : "L"} ${p.x.toFixed(1)} ${p.y.toFixed(1)}`).join(" ");
  const zeroY = padT + ch - ((0 - minV) / span) * ch;

  wrap.innerHTML = `
    <div class="nw-history-header">
      <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
        <span style="font-weight:700;font-size:13px;color:var(--text);">Evolución Mensual (${items.length})</span>
        <span class="pill" style="background:${momBg};color:${momColor};font-weight:600;">${esc(momLabel)}</span>
        ${periodLabel ? `<span class="card-sub">${esc(periodLabel)}</span>` : ""}
      </div>
    </div>
    ${items.length >= 1 ? `
      <svg class="nw-history-svg" viewBox="0 0 ${w} ${h}" style="width:100%;height:auto;max-height:160px;">
        <line x1="${padL}" y1="${zeroY.toFixed(1)}" x2="${w - padR}" y2="${zeroY.toFixed(1)}" stroke="var(--chart-grid)" stroke-dasharray="3 3" />
        <text x="${padL - 6}" y="${padT + 8}" text-anchor="end" font-size="10" fill="var(--chart-label)">${fmtShortCLP(maxV)}</text>
        <text x="${padL - 6}" y="${padT + ch}" text-anchor="end" font-size="10" fill="var(--chart-label)">${fmtShortCLP(minV)}</text>
        ${pts.length > 1 ? `<path d="${lineD}" fill="none" stroke="#0284c7" stroke-width="2.5" />` : ""}
        ${pts.map((p) => `
          <g class="nw-pt" data-m="${p.item.month}" data-nw="${p.item.net_worth}" data-assets="${p.item.total_assets}" data-liab="${p.item.total_liabilities}" data-ef="${p.item.emergency_months}" style="cursor:pointer;">
            <circle cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="4.5" fill="#0284c7" stroke="var(--chart-stroke-contrast)" stroke-width="1.5" />
            <text x="${p.x.toFixed(1)}" y="${h - 6}" text-anchor="middle" font-size="10" fill="var(--chart-label-strong)">${fmtMonth(p.item.month).slice(0, 3)} ${p.item.month.slice(2, 4)}</text>
          </g>
        `).join("")}
      </svg>
    ` : ""}
    <div class="nw-snapshot-list">
      ${[...items].reverse().slice(0, 6).map((it) => `
        <div class="nw-snapshot-row">
          <span><strong>${fmtMonth(it.month)}</strong> <span class="pill" style="font-size:10px;padding:1px 6px;background:${it.source === "manual" ? "#eff6ff" : "#f1f5f9"};color:${it.source === "manual" ? "#1d4ed8" : "#475569"};">${it.source === "manual" ? "Manual" : "Auto"}</span>${it.notes ? ` <span class="card-sub">· ${esc(it.notes)}</span>` : ""}</span>
          <span style="display:flex;align-items:center;gap:8px;">
            <strong style="color:${it.net_worth >= 0 ? "#0284c7" : "#be123c"};">${fmtCLP(it.net_worth)}</strong>
            <button type="button" class="btn-icon nw-del-btn" data-m="${it.month}" title="Eliminar snapshot">&times;</button>
          </span>
        </div>
      `).join("")}
    </div>
  `;

  wrap.querySelectorAll(".nw-pt").forEach((pt) => {
    pt.addEventListener("mousemove", (e) => {
      const d = pt.dataset;
      showTooltip(
        e,
        `<strong>${esc(fmtMonth(d.m))}</strong><br>
        Patrimonio Neto: <strong>${fmtCLP(Number(d.nw))}</strong><br>
        Activos: ${fmtCLP(Number(d.assets))} · Pasivos: −${fmtCLP(Number(d.liab))}<br>
        Fondo Emergencia: ${Number(d.ef).toFixed(1)} meses`
      );
    });
    pt.addEventListener("mouseleave", hideTooltip);
  });

  wrap.querySelectorAll(".nw-del-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const m = btn.dataset.m;
      const confirmed = await confirmDialog({
        title: "Eliminar snapshot",
        message: `¿Eliminar el snapshot de Patrimonio Neto de ${fmtMonth(m)}?`,
        confirmText: "Eliminar",
        danger: true,
      });
      if (!confirmed) return;
      await api(`/api/analytics/net-worth/snapshots/${encodeURIComponent(m)}`, { method: "DELETE" });
      toast(`Snapshot ${fmtMonth(m)} eliminado`);
      loadProjections();
    });
  });
}

export function renderNetWorth(nw) {
  const wrap = document.getElementById("netWorthSummary");
  const subEl = document.getElementById("netWorthSub");
  if (!wrap || !nw) return;
  const a = nw.assets || {};
  const l = nw.liabilities || {};
  const efMonths = Number(nw.emergency_months || 0);
  const efTarget = Number(nw.emergency_target_months || 6);
  const efPct = Math.max(0, Math.min(Math.round((efMonths / Math.max(efTarget, 1)) * 100), 100));
  const efColor = efMonths >= efTarget ? "#059669" : efMonths >= 3 ? "#d97706" : "#e11d48";
  const netLiq = a.net_liquid_cash ?? a.liquid_cash ?? 0;
  const emCash = a.emergency_liquid_cash ?? Math.max(0, netLiq);
  const cycleDue = l.current_cycle_due ?? 0;
  const efSub = cycleDue > 0
    ? (netLiq >= 0
      ? `${efPct}% de meta · Liquidez neta ${fmtCLP(emCash)} (−${fmtCLP(cycleDue)} ciclo)`
      : `Déficit de liquidez ${fmtCLP(netLiq)} (Bruto ${fmtCLP(a.liquid_cash || 0)} − Ciclo ${fmtCLP(cycleDue)})`)
    : `${efPct}% de tu colchón objetivo en liquidez neta`;

  if (subEl) {
    subEl.textContent = `Gasto base mensual (Fijos + Variables Plan): ${fmtCLP(nw.monthly_base_burn)} · Meta Fondo Emergencia (${efTarget}m): ${fmtCLP(nw.emergency_target_amount)}`;
  }

  wrap.innerHTML = `
    <div class="closing-box closing-box--ok">
      <div class="closing-box-label">Activos Líquidos</div>
      <div class="closing-box-val">${fmtCLP(a.liquid_cash || 0)}</div>
      <div class="closing-box-sub">Débito ${fmtCLP(a.debit_balance)} · MP ${fmtCLP(a.mercado_pago_balance)} · Fintual ${fmtCLP(a.fintual_balance)}${(a.cash_balance || 0) !== 0 ? ` · Efec. ${fmtCLP(a.cash_balance)}` : ""}</div>
      ${(a.by_bank_account || []).length > 1
        ? `<div class="nw-card-breakdown">${a.by_bank_account.map((b) => `
            <div class="nw-card-row">
              <span><i class="cc-dot" style="background:${safeColor(b.color, "#0f766e")}"></i>${esc(b.last4 ? `${b.name} #${b.last4}` : b.name)}</span>
              <strong>${fmtCLP(b.balance || 0)}</strong>
            </div>`).join("")}</div>`
        : ""}
    </div>
    <div class="closing-box closing-box--danger">
      <div class="closing-box-label">Pasivos Tarjetas</div>
      <div class="closing-box-val">−${fmtCLP(l.total_liabilities || 0)}</div>
      <div class="closing-box-sub">Propias ${fmtCLP(l.own_installments_debt)}${(l.third_party_installments_debt || 0) > 0 ? ` · Terceros ${fmtCLP(l.third_party_installments_debt)}` : ""} · Ciclo 1c ${fmtCLP(l.cmr_current_1c)}</div>
      ${(l.by_card || []).length > 1
        ? `<div class="nw-card-breakdown">${l.by_card.map((c) => `
            <div class="nw-card-row">
              <span><i class="cc-dot" style="background:${safeColor(c.color)}"></i>${esc(c.last4 ? `${c.name} #${c.last4}` : c.name)}</span>
              <strong>${fmtCLP(c.used_limit || 0)}</strong>
            </div>`).join("")}</div>`
        : ""}
    </div>
    <div class="closing-box closing-box--info">
      <div class="closing-box-label">Patrimonio Neto</div>
      <div class="closing-box-val" style="${nw.net_worth < 0 ? "color:var(--danger-val);" : ""}">${nw.net_worth >= 0 ? "" : "−"}${fmtCLP(Math.abs(nw.net_worth))}</div>
      <div class="closing-box-sub">Líquido − deuda propia CMR (terceros ${fmtCLP(a.third_party_receivable || 0)} se compensa)</div>
    </div>
    <div class="closing-box closing-box-net closing-box--neutral">
      <div class="closing-box-label">Fondo de Emergencia</div>
      <div class="closing-box-val" style="color:${efColor};">${efMonths.toFixed(1)} <span style="font-size:13px;font-weight:600;color:var(--muted);">/ ${efTarget} meses</span></div>
      <div class="progress-track" style="margin-top:6px;">
        <div class="progress-fill" style="width:${efPct}%;background:${efColor}"></div>
      </div>
      <div class="closing-box-sub">${efSub}</div>
    </div>
  `;
}

export function renderProjCreditCardsBreakdown(byCard) {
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
      const color = safeColor(c.color, "#4f46e5");
      const pct = Number(c.utilization_pct || 0);
      const barColor = pct > 90 ? "#e11d48" : pct >= 70 ? "#f59e0b" : color;
      const limit = Number(c.credit_limit || 0);
      const used = Number(c.used_limit || 0);
      const titleLabel = c.last4 ? `${c.name} (#${c.last4})` : c.name;
      return `
        <div class="cc-breakdown-card" style="--cc-color:${color};cursor:default;">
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


export const SEASON_PRESETS = [
  { value: "", label: "Todos" },
  { value: "7,8,9", label: "Jul-Sep" },
  { value: "6,7,8", label: "Jun-Ago" },
  { value: "9,12", label: "Sep, Dic" },
  { value: "1,2", label: "Ene-Feb" },
  { value: "12", label: "Dic" },
];

export function renderFixedItems(list, activeTotal, listElId, subElId) {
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
                <span class="dot" style="background:${safeColor(c.color)};flex-shrink:0;"></span>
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
              <div class="checkbox-label" style="flex:1;min-width:0;align-items:flex-start;">
                <input type="checkbox" class="fx-toggle" ${f.is_active ? "checked" : ""} aria-label="Activar ${esc(f.name)}" style="margin-top:2px;" />
                <div style="display:flex;flex-direction:column;gap:3px;min-width:0;flex:1;margin-left:4px;">
                  <input type="text" class="inline-input fx-name" value="${esc(f.name)}" aria-label="Nombre del ítem" style="font-weight:600;padding:2px 5px;font-size:12.5px;${f.is_active ? "" : "text-decoration:line-through;color:#94a3b8;"}" />
                  <input type="text" class="inline-input fx-notes" value="${esc(f.notes || "")}" placeholder="Notas (opcional)" aria-label="Notas del ítem" style="font-size:10.5px;color:#64748b;padding:1px 5px;" />
                </div>
              </div>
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
      row.querySelector(".fx-name")?.addEventListener("change", async (e) => {
        const name = e.target.value.trim();
        if (!name) {
          toast("El nombre no puede estar vacío", true);
          loadProjections();
          return;
        }
        await api(`/api/fixed-expenses/${id}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ name }),
        });
        toast("Nombre actualizado");
        loadProjections();
      });
      row.querySelector(".fx-notes")?.addEventListener("change", async (e) => {
        await api(`/api/fixed-expenses/${id}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ notes: e.target.value.trim() }),
        });
        toast("Notas actualizadas");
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
        const name = row.querySelector(".item-label-text")?.textContent?.trim() || "este extra variable";
        const confirmed = await confirmDialog({
          title: "Eliminar extra variable",
          message: `¿Eliminar "${name}" de tus proyecciones?`,
          confirmText: "Eliminar",
          danger: true,
        });
        if (!confirmed) return;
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
        <div class="checkbox-label" style="flex:1;min-width:0;align-items:flex-start;">
          <input type="checkbox" class="fx-toggle" ${f.is_active ? "checked" : ""} aria-label="Activar ${esc(f.name)}" style="margin-top:2px;" />
          <div style="display:flex;flex-direction:column;gap:3px;min-width:0;flex:1;margin-left:4px;">
            <input type="text" class="inline-input fx-name" value="${esc(f.name)}" aria-label="Nombre del ítem" style="font-weight:600;padding:2px 5px;font-size:12.5px;${f.is_active ? "" : "text-decoration:line-through;color:#94a3b8;"}" />
            <input type="text" class="inline-input fx-notes" value="${esc(f.notes || "")}" placeholder="Notas (opcional)" aria-label="Notas del ítem" style="font-size:10.5px;color:#64748b;padding:1px 5px;" />
          </div>
        </div>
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
    row.querySelector(".fx-name")?.addEventListener("change", async (e) => {
      const name = e.target.value.trim();
      if (!name) {
        toast("El nombre no puede estar vacío", true);
        loadProjections();
        return;
      }
      await api(`/api/fixed-expenses/${id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name }),
      });
      toast("Nombre actualizado");
      loadProjections();
    });
    row.querySelector(".fx-notes")?.addEventListener("change", async (e) => {
      await api(`/api/fixed-expenses/${id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ notes: e.target.value.trim() }),
      });
      toast("Notas actualizadas");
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
      const name = row.querySelector(".item-label-text")?.textContent?.trim() || "este ítem";
      const confirmed = await confirmDialog({
        title: "Eliminar ítem fijo",
        message: `¿Eliminar "${name}" de tus proyecciones?`,
        confirmText: "Eliminar",
        danger: true,
      });
      if (!confirmed) return;
      await api(`/api/fixed-expenses/${id}`, { method: "DELETE" });
      toast("Ítem eliminado");
      loadProjections();
    });
  });
}

export function renderProjectionChart(months, baselineOverlay = null) {
  const container = document.getElementById("projChartContainer");
  if (!months || months.length === 0) {
    container.innerHTML = `<p class="card-sub">No hay datos para proyectar.</p>`;
    return;
  }

  // 1. Calculate cumulative savings and executive KPIs
  let cumSavings = 0;
  const cumSavingsArr = [];
  let baseCumSavings = 0;
  const baseCumArr = [];
  let maxDrop = 0;
  let reliefMonth = "—";
  let reliefDropAmt = 0;

  months.forEach((m, i) => {
    const bal = Number(m.projected_balance || 0);
    cumSavings += bal;
    cumSavingsArr.push(cumSavings);
    if (Array.isArray(baselineOverlay) && baselineOverlay[i]) {
      baseCumSavings += Number(baselineOverlay[i].projected_balance || 0);
      baseCumArr.push(baseCumSavings);
    }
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

  const chartFloor = getCurrencyInputConfig().chartFloor;

  // Left axis (Saldo Libre & Cuotas CMR)
  const maxLeft = Math.max(
    ...months.map((m) => Math.max(Math.abs(Number(m.projected_balance || 0)), Number(m.cmr_total || 0))),
    chartFloor
  ) * 1.25;

  // Right axis (Ahorro Acumulado)
  const maxRight = Math.max(...cumSavingsArr.map((v) => Math.abs(v)), ...baseCumArr.map((v) => Math.abs(v)), chartFloor) * 1.15;

  const step = chartW / months.length;
  const bw = Math.min(34, step * 0.52);

  // Left grid lines and tick labels
  const grid = [0, 0.25, 0.5, 0.75, 1].map((t) => {
    const y = padT + chartH * (1 - t);
    const leftVal = Math.round(maxLeft * t);
    const rightVal = Math.round(maxRight * t);
    const leftText = fmtShortCLP(leftVal);
    const rightText = fmtShortCLP(rightVal);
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

    const valLabel = fmtShortCLP(bal);

    return `
      <g class="proj-col" data-m="${m.month}" data-bal="${bal}" data-cmr="${cmr}" data-cum="${cum}" data-inc="${m.total_income || 0}" data-fijos="${m.fixed_total || 0}" data-var="${m.variable_total || 0}" style="cursor:pointer">
        <!-- Transparent hover zone -->
        <rect x="${padL + i * step}" y="${padT}" width="${step}" height="${chartH}" fill="transparent" />
        <!-- Bar: Saldo Libre -->
        <rect x="${barX}" y="${barY}" width="${bw}" height="${barH}" rx="3" fill="${barColor}" opacity="0.88" />
        <!-- Label above bar -->
        <text x="${cx}" y="${Math.max(padT + 12, barY - 5)}" text-anchor="middle" font-size="10" fill="${isPos ? "#047857" : "#be123c"}" font-weight="600">${valLabel}</text>
        <!-- X-axis Month Label -->
        <text x="${cx}" y="${h - 14}" text-anchor="middle" font-size="11" fill="var(--chart-label-strong)" font-weight="${state.selectedProjMonth === m.month ? "700" : "500"}">${fmtMonth(m.month).slice(0, 3)}</text>
        <text x="${cx}" y="${h - 2}" text-anchor="middle" font-size="9" fill="var(--muted)">${m.month.slice(2, 4)}</text>
      </g>
    `;
  }).join("");

  // Build SVG polyline/path for Cuotas CMR
  const cmrPathD = cmrPoints.map((p, i) => `${i === 0 ? "M" : "L"} ${p.x.toFixed(1)} ${p.y.toFixed(1)}`).join(" ");
  const cmrDots = cmrPoints.map((p) => `<circle cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="3.5" fill="#8b5cf6" stroke="var(--chart-stroke-contrast)" stroke-width="1.5" />`).join("");

  // Build SVG polyline/path for Ahorro Acumulado
  const cumPathD = cumPoints.map((p, i) => `${i === 0 ? "M" : "L"} ${p.x.toFixed(1)} ${p.y.toFixed(1)}`).join(" ");
  const cumDots = cumPoints.map((p) => `<circle cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="4" fill="#0284c7" stroke="var(--chart-stroke-contrast)" stroke-width="1.5" />`).join("");

  let baseOverlaySvg = "";
  if (baseCumArr.length === months.length && baseCumArr.length > 0) {
    const basePts = baseCumArr.map((v, i) => {
      const cx = padL + i * step + step / 2;
      const cy = padT + chartH - (v / maxRight) * chartH;
      return `${i === 0 ? "M" : "L"} ${cx.toFixed(1)} ${cy.toFixed(1)}`;
    }).join(" ");
    baseOverlaySvg = `<path d="${basePts}" fill="none" stroke="#94a3b8" stroke-width="2" stroke-dasharray="5 4" opacity="0.9" />`;
  }

  const linesSvg = `
    ${baseOverlaySvg}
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
        `<strong>${esc(fmtMonth(d.m))}</strong><br>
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

export function renderProjectionMonthCards(months) {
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

export function renderDetailMiniList(title, color, total, rowsHtml, emptyText) {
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

export function selectProjMonth(ym) {
  state.selectedProjMonth = ym;
  const activeMonths = state.whatIf?.active && state.whatIf?.result ? state.whatIf.result.months : state.projections.months;
  renderProjectionMonthCards(activeMonths);
  const bucket = activeMonths.find((m) => m.month === ym);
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
                  <td data-label="Compra"><strong>${esc(it.description)}</strong> <span style="color:#64748b">(${it.purchase_date})</span>${it.is_simulated ? ` <span class="pill" style="background:#f3e8ff;color:#7e22ce;font-size:10px;padding:1px 6px;">Simulado</span>` : ""}${it.is_prepaid ? ` <span class="pill" style="background:#ecfdf5;color:#047857;font-size:10px;padding:1px 6px;">Prepagado</span>` : ""}${it.credit_card_name ? ` <span class="cc-badge"><i class="cc-dot" style="background:${safeColor(it.credit_card_color)}"></i>${esc(it.credit_card_last4 ? `${it.credit_card_name} #${it.credit_card_last4}` : it.credit_card_name)}</span>` : ""}</td>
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
      <div class="surface-box--accent">
        <div style="font-size:11.5px;color:var(--primary);">Saldo sin variables</div>
        <div style="font-size:16px;font-weight:700;color:var(--primary);">${fmtCLP(bucket.projected_balance_no_vars ?? 0)}</div>
        <div style="font-size:11px;color:var(--info-val);font-weight:600;">Por día (${bucket.days_in_month || 30}d): ${fmtCLP(bucket.daily_balance_no_vars ?? 0)}</div>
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
