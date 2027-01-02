import { loadProjections } from "./projections.js";
import { state } from "./state.js";
import { wireTxNoteEditor } from "./transactions.js";
import { api, esc, fmtCLP, fmtMonth, isGenericThirdPartyName, safeColor, toast } from "./utils.js";

export function populateThirdPartySuggestions(plans) {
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

export function renderThirdPartySummary(list, refCycle = null, nextCycle = null) {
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
      <div class="top-item tp-summary-row" data-tp-name="${esc(tp.name)}" role="button" tabindex="0" aria-pressed="${isSelected ? "true" : "false"}" style="cursor:pointer;${isSelected ? "background:#f0fdfa;border-color:#5eead4;" : ""}" title="Haz clic para filtrar sus cuotas abajo">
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
    const togglePerson = () => {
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
    };
    row.addEventListener("click", togglePerson);
    row.addEventListener("keydown", (e) => {
      if (e.target !== row) return;
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        togglePerson();
      }
    });
  });
}

export function syncActivePlansFilterButtons() {
  document.getElementById("activePlansFilterToggle")?.querySelectorAll(".seg-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.val === state.activePlansFilter);
  });
}

export function renderActivePlans(plans, totalActiveInterest = 0) {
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
          <strong>${esc(p.description)}</strong>${p.credit_card_name ? ` <span class="cc-badge"><i class="cc-dot" style="background:${safeColor(p.credit_card_color)}"></i>${esc(p.credit_card_last4 ? `${p.credit_card_name} #${p.credit_card_last4}` : p.credit_card_name)}</span>` : ""}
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
