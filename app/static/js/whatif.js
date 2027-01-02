import { state } from "./state.js";
import { api, esc, fmtCLP, fmtMonth, toast } from "./utils.js";

export function formatWhatIfDelta(val) {
  const n = Number(val || 0);
  if (n === 0) return fmtCLP(0);
  return `${n > 0 ? "+" : "−"}${fmtCLP(Math.abs(n))}`;
}

export function summarizeNetWorthHistoryDelta(history) {
  if (!history || !Array.isArray(history.items) || history.items.length === 0) {
    return { hasHistory: false, momLabel: "Sin historial", periodLabel: "" };
  }
  const mom = history.mom_delta;
  const pct = history.mom_pct;
  const period = history.period_delta;
  const momLabel =
    mom === null || mom === undefined
      ? "1er snapshot"
      : `${mom >= 0 ? "+" : "−"}${fmtCLP(Math.abs(mom))}${pct !== null && pct !== undefined ? ` (${pct >= 0 ? "+" : ""}${pct}%)` : ""} vs mes ant.`;
  const periodLabel =
    period !== null && period !== undefined && history.items.length >= 2
      ? `Período: ${period >= 0 ? "+" : "−"}${fmtCLP(Math.abs(period))}`
      : "";
  return { hasHistory: true, momLabel, periodLabel, momDelta: mom };
}

export function buildWhatIfSimulationPayload(whatIfState, controls = {}) {
  return {
    months_ahead: Number(controls.monthsAhead || 12),
    titular: controls.titular || "all",
    scenario: controls.scenario || state.projScenario || "plan",
    credit_card_id:
      controls.creditCardId && controls.creditCardId !== "all"
        ? Number(controls.creditCardId)
        : null,
    new_purchases: (whatIfState?.newPurchases || []).map((p) => ({
      label: p.label,
      total_amount: Number(p.total_amount),
      installments: Number(p.installments),
      start_month: p.start_month || null,
      monthly_interest_rate_pct: Number(p.monthly_interest_rate_pct || 0),
      credit_card_id: p.credit_card_id ? Number(p.credit_card_id) : null,
    })),
    prepayments: (whatIfState?.prepayments || []).map((pp) => ({
      transaction_id: Number(pp.transaction_id),
      prepay_month: pp.prepay_month,
      mode: pp.mode || "full",
      extra_amount: pp.mode === "partial" ? Number(pp.extra_amount) : null,
    })),
  };
}

function getControlsSnapshot() {
  return {
    monthsAhead: document.getElementById("projHorizonSelect")?.value || 12,
    titular: document.getElementById("projTitularSelect")?.value || "all",
    scenario: state.projScenario || "plan",
    creditCardId: state.projCreditCardId || document.getElementById("projCreditCardSelect")?.value || "all",
  };
}

export function syncWhatIfSelectors() {
  const baseline = state.projections;
  const cardSel = document.getElementById("whatIfCardSelect");
  if (cardSel) {
    const cards = (state.creditCards || []).filter((c) => c.is_active);
    const curVal = cardSel.value;
    cardSel.innerHTML = `<option value="">Sin tarjeta específica</option>` +
      cards.map((c) => `<option value="${c.id}">${esc(c.last4 ? `${c.name} #${c.last4}` : c.name)}</option>`).join("");
    if (curVal) cardSel.value = curVal;
  }

  const startSel = document.getElementById("whatIfStartMonth");
  const prepayMonthSel = document.getElementById("whatIfPrepayMonth");
  const months = baseline?.months || [];
  if (startSel && months.length > 0) {
    const cur = startSel.value;
    startSel.innerHTML = months
      .map((m) => `<option value="${m.month}">${fmtMonth(m.month)}</option>`)
      .join("");
    if (cur && months.some((m) => m.month === cur)) startSel.value = cur;
  }
  if (prepayMonthSel && months.length > 0) {
    const cur = prepayMonthSel.value;
    prepayMonthSel.innerHTML = months
      .map((m) => `<option value="${m.month}">${fmtMonth(m.month)}</option>`)
      .join("");
    if (cur && months.some((m) => m.month === cur)) prepayMonthSel.value = cur;
  }

  const planSel = document.getElementById("whatIfPlanSelect");
  if (planSel) {
    const plans = (baseline?.active_plans || []).filter((p) => p.tx_type !== "terceros");
    const cur = planSel.value;
    if (plans.length === 0) {
      planSel.innerHTML = `<option value="">Sin planes activos</option>`;
    } else {
      planSel.innerHTML = plans
        .map(
          (p) =>
            `<option value="${p.id}">${esc(p.description)} (${p.cuotas_pendientes}x ${fmtCLP(p.valor_cuota)})</option>`
        )
        .join("");
      if (cur && plans.some((p) => String(p.id) === String(cur))) planSel.value = cur;
    }
  }
}

export function renderWhatIfPanel() {
  syncWhatIfSelectors();
  const chipsEl = document.getElementById("whatIfChips");
  const summaryEl = document.getElementById("whatIfSummaryBar");
  const clearBtn = document.getElementById("whatIfClearBtn");
  if (!chipsEl || !summaryEl) return;

  const purchases = state.whatIf?.newPurchases || [];
  const prepayments = state.whatIf?.prepayments || [];
  const hasItems = purchases.length > 0 || prepayments.length > 0;
  if (clearBtn) clearBtn.classList.toggle("hidden", !hasItems);

  if (!hasItems) {
    chipsEl.innerHTML = `<span class="card-sub">Agrega una compra en cuotas o un prepago para comparar contra tu proyección base.</span>`;
    summaryEl.classList.add("hidden");
    summaryEl.innerHTML = "";
    return;
  }

  const purchaseChips = purchases.map(
    (p, idx) => `
      <span class="whatif-chip whatif-chip-buy">
        <span>+ ${esc(p.label)} · ${fmtCLP(p.total_amount)} en ${p.installments}c${Number(p.monthly_interest_rate_pct || 0) > 0 ? ` (${p.monthly_interest_rate_pct}%/m)` : ""}</span>
        <button type="button" class="whatif-chip-del" data-kind="buy" data-idx="${idx}" title="Quitar">&times;</button>
      </span>
    `
  );
  const prepayChips = prepayments.map((pp, idx) => {
    const plan = (state.projections?.active_plans || []).find((x) => Number(x.id) === Number(pp.transaction_id));
    const name = plan ? plan.description : `Plan #${pp.transaction_id}`;
    const desc = pp.mode === "full" ? "Prepago total" : `Prepago ${fmtCLP(pp.extra_amount)}`;
    return `
      <span class="whatif-chip whatif-chip-prepay">
        <span>⚡ ${esc(name)} · ${desc} (${fmtMonth(pp.prepay_month).slice(0, 3)})</span>
        <button type="button" class="whatif-chip-del" data-kind="prepay" data-idx="${idx}" title="Quitar">&times;</button>
      </span>
    `;
  });

  chipsEl.innerHTML = [...purchaseChips, ...prepayChips].join("");
  chipsEl.querySelectorAll(".whatif-chip-del").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const idx = Number(btn.dataset.idx);
      if (btn.dataset.kind === "buy") {
        state.whatIf.newPurchases.splice(idx, 1);
      } else {
        state.whatIf.prepayments.splice(idx, 1);
      }
      if (state.whatIf.newPurchases.length === 0 && state.whatIf.prepayments.length === 0) {
        await clearWhatIfSimulation();
      } else {
        await runWhatIfSimulation();
      }
    });
  });

  const res = state.whatIf.result;
  if (!res) {
    summaryEl.classList.add("hidden");
    return;
  }

  const baseSum = res.baseline_summary || {};
  const simSum = res.simulated_summary || {};
  const delta = res.delta || {};
  const overLimitCards = (res.by_card || []).filter((c) => c.over_limit);
  const deficitMonths = Number(simSum.deficit_months || 0);

  summaryEl.classList.remove("hidden");
  summaryEl.innerHTML = `
    <div class="whatif-kpi">
      <span class="whatif-kpi-lbl">Ahorro Base</span>
      <strong>${fmtCLP(baseSum.total_savings || 0)}</strong>
    </div>
    <div class="whatif-kpi">
      <span class="whatif-kpi-lbl">Ahorro Simulado</span>
      <strong style="color:${(simSum.total_savings || 0) >= 0 ? "#059669" : "#e11d48"}">${fmtCLP(simSum.total_savings || 0)}</strong>
    </div>
    <div class="whatif-kpi">
      <span class="whatif-kpi-lbl">Impacto Neto</span>
      <strong style="color:${(delta.total_savings || 0) >= 0 ? "#059669" : "#e11d48"}">${formatWhatIfDelta(delta.total_savings)}</strong>
    </div>
    <div class="whatif-kpi">
      <span class="whatif-kpi-lbl">Intereses</span>
      <strong>${delta.interest_added > 0 ? `+${fmtCLP(delta.interest_added)}` : ""}${delta.interest_saved > 0 ? ` −${fmtCLP(delta.interest_saved)}` : ""}${!delta.interest_added && !delta.interest_saved ? "$0" : ""}</strong>
    </div>
    ${
      deficitMonths > 0 || overLimitCards.length > 0
        ? `<div class="whatif-alert">
            ${deficitMonths > 0 ? `<span>⚠ ${deficitMonths} mes(es) con saldo negativo (mín: ${fmtCLP(simSum.min_balance)} en ${fmtMonth(simSum.min_balance_month || "")}).</span>` : ""}
            ${overLimitCards.length > 0 ? `<span>⚠ Sobre-cupo en ${overLimitCards.map((c) => esc(c.name)).join(", ")}.</span>` : ""}
          </div>`
        : ""
    }
  `;
}

export async function runWhatIfSimulation(callbacks = {}) {
  const hasItems =
    (state.whatIf?.newPurchases?.length || 0) > 0 ||
    (state.whatIf?.prepayments?.length || 0) > 0;
  if (!hasItems) {
    state.whatIf.active = false;
    state.whatIf.result = null;
    renderWhatIfPanel();
    return null;
  }

  const payload = buildWhatIfSimulationPayload(state.whatIf, getControlsSnapshot());
  try {
    const res = await api("/api/projections/simulate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    state.whatIf.active = true;
    state.whatIf.result = res;
    renderWhatIfPanel();
    if (callbacks.onUpdated) {
      callbacks.onUpdated(res);
    } else {
      const projMod = await import("./projections.js");
      projMod.applyWhatIfResultToView(res);
    }
    return res;
  } catch (err) {
    if (Number(err?.status) === 402) {
      toast(`${err.message || "Función Pro"} · Revisa tu plan en Configuración`, true);
    } else {
      toast(err.message || "Error al simular escenario", true);
    }
    return null;
  }
}

export async function clearWhatIfSimulation() {
  state.whatIf = { active: false, newPurchases: [], prepayments: [], result: null };
  renderWhatIfPanel();
  const projMod = await import("./projections.js");
  if (state.projections) {
    projMod.applyWhatIfResultToView(null);
  }
}

export function initWhatIfControls() {
  const buyForm = document.getElementById("whatIfPurchaseForm");
  buyForm?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const label = document.getElementById("whatIfLabel")?.value.trim();
    const totalAmount = Number(document.getElementById("whatIfAmount")?.value || 0);
    const installments = Number(document.getElementById("whatIfInstallments")?.value || 1);
    const rate = Number(document.getElementById("whatIfInterest")?.value || 0);
    const startMonth = document.getElementById("whatIfStartMonth")?.value || null;
    const cardId = document.getElementById("whatIfCardSelect")?.value || null;
    if (!label || totalAmount <= 0 || installments < 1) {
      toast("Completa descripción, monto y cuotas válidas", true);
      return;
    }
    state.whatIf.newPurchases.push({
      label,
      total_amount: totalAmount,
      installments,
      monthly_interest_rate_pct: rate,
      start_month: startMonth,
      credit_card_id: cardId ? Number(cardId) : null,
    });
    buyForm.reset();
    document.getElementById("whatIfInstallments").value = "6";
    document.getElementById("whatIfInterest").value = "0";
    await runWhatIfSimulation();
  });

  const prepayModeSel = document.getElementById("whatIfPrepayMode");
  const extraInput = document.getElementById("whatIfPrepayExtra");
  prepayModeSel?.addEventListener("change", () => {
    if (extraInput) {
      const isPartial = prepayModeSel.value === "partial";
      extraInput.classList.toggle("hidden", !isPartial);
      extraInput.required = isPartial;
    }
  });

  const prepayForm = document.getElementById("whatIfPrepayForm");
  prepayForm?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const txId = Number(document.getElementById("whatIfPlanSelect")?.value || 0);
    const prepayMonth = document.getElementById("whatIfPrepayMonth")?.value;
    const mode = document.getElementById("whatIfPrepayMode")?.value || "full";
    const extraAmount = Number(document.getElementById("whatIfPrepayExtra")?.value || 0);
    if (!txId || !prepayMonth) {
      toast("Selecciona un plan activo y mes de prepago", true);
      return;
    }
    if (mode === "partial" && extraAmount <= 0) {
      toast("Ingresa un monto de prepago parcial válido", true);
      return;
    }
    state.whatIf.prepayments.push({
      transaction_id: txId,
      prepay_month: prepayMonth,
      mode,
      extra_amount: mode === "partial" ? extraAmount : null,
    });
    if (extraInput) extraInput.value = "";
    await runWhatIfSimulation();
  });

  document.getElementById("whatIfClearBtn")?.addEventListener("click", () => {
    clearWhatIfSimulation();
  });
}
