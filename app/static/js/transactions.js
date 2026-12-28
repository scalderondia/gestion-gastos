import { loadDashboard, updateUncategorizedBadge } from "./dashboard.js";
import { openModal } from "./navigation.js";
import { getSubcategories, syncSubcategorySelect } from "./selects.js";
import { state } from "./state.js";
import { api, beginRequest, esc, fmtCLP, isAbortError, suggestPattern, toast } from "./utils.js";

export async function loadTransactions({ append = false } = {}) {
  const pag = state.txPagination;
  if (append) {
    if (pag.loading || !pag.hasMore) return;
  } else {
    pag.offset = 0;
    pag.hasMore = false;
  }

  const { signal, isCurrent, release } = beginRequest("transactions");
  const limit = pag.limit || 100;
  const offset = append ? pag.offset : 0;
  const f = state.txFilters;
  const qs = new URLSearchParams({
    month: f.month || "all",
    month_mode: state.dash.monthMode,
    account_type: f.accountType || "all",
    tx_type: f.txType || "all",
    titular: f.titular || "all",
    budget_scope: f.budgetScope || "all",
    only_uncategorized: f.onlyUncat ? "true" : "false",
    limit: String(limit),
    offset: String(offset),
  });
  if (f.categoryId) qs.set("category_id", f.categoryId);
  if (f.subcategoryId) qs.set("subcategory_id", f.subcategoryId);
  if (f.creditCardId && f.creditCardId !== "all") qs.set("credit_card_id", f.creditCardId);
  if (f.uploadId) qs.set("upload_id", String(f.uploadId));
  if (f.search) qs.set("search", f.search);

  const scrollBox = document.querySelector("#tab-transactions .table-scroll");
  const prevScrollTop = !append && scrollBox ? scrollBox.scrollTop : 0;

  pag.loading = true;
  if (append) updateTxSentinel();

  let res;
  try {
    res = await api(`/api/transactions?${qs}`, { signal });
    if (!isCurrent()) return;
  } catch (err) {
    pag.loading = false;
    if (append) updateTxSentinel();
    if (isAbortError(err)) return;
    toast(err.message || "Error al cargar movimientos", true);
    return;
  } finally {
    release();
  }

  const items = Array.isArray(res) ? res : (res.items || []);
  const total = Array.isArray(res) ? items.length : Number(res.total ?? items.length);
  const hasMore = Array.isArray(res) ? false : Boolean(res.has_more);
  const summary = Array.isArray(res) ? null : (res.summary || null);

  if (append) {
    state.transactions = [...(state.transactions || []), ...items];
  } else {
    state.transactions = items;
  }

  pag.limit = Array.isArray(res) ? limit : Number(res.limit ?? limit);
  pag.offset = (Array.isArray(res) ? offset : Number(res.offset ?? offset)) + items.length;
  pag.total = total;
  pag.hasMore = hasMore;
  pag.summary = summary;
  pag.loading = false;

  if (append) {
    appendTxRows(items);
    updateTxSummaryLine();
    updateTxSentinel();
  } else {
    renderTransactionsTable(state.transactions);
    if (scrollBox) scrollBox.scrollTop = prevScrollTop;
  }
}

export function updateTxSummaryLine() {
  const rows = state.transactions || [];
  const pag = state.txPagination || {};
  const summary = pag.summary;
  const totalOwn = summary
    ? Number(summary.own_spent || 0)
    : rows
        .filter((r) => r.tx_type === "gasto" && !r.exclude_from_summary)
        .reduce((acc, r) => acc + Number(r.valor_cuota || 0), 0);
  const totalInBudget = summary
    ? Number(summary.in_budget_total || 0)
    : rows
        .filter((r) => r.in_budget === true)
        .reduce((acc, r) => acc + Number(r.valor_cuota || 0), 0);
  const ignoredCnt = summary
    ? Number(summary.ignored_count || 0)
    : rows.filter((r) => r.exclude_from_summary).length;

  const shownCount = rows.length;
  const totalCount = pag.total || shownCount;
  const countLabel = totalCount > shownCount
    ? `Mostrando ${shownCount} de ${totalCount} movimientos`
    : `${totalCount} movimientos`;
  const budgetNote = totalInBudget !== totalOwn && totalOwn > 0
    ? ` · En presupuesto: ${fmtCLP(totalInBudget)}`
    : "";
  document.getElementById("txSummaryLine").textContent =
    `${countLabel} · Total gastos propios (Valor Cuota): ${fmtCLP(totalOwn)}${budgetNote}${ignoredCnt > 0 ? ` · ${ignoredCnt} ignorado${ignoredCnt === 1 ? "" : "s"}` : ""}`;
}

export function adjustUncategorizedBadge(delta) {
  if (!delta) return;
  const b = document.getElementById("uncategorizedBadge");
  const cur = b.classList.contains("hidden") ? 0 : Number(b.textContent || 0);
  updateUncategorizedBadge(Math.max(0, cur + delta));
}

export function renderSubOptionsHtml(categoryId, selectedSubId) {
  const subs = getSubcategories(categoryId);
  return `<option value="">--</option>` +
    subs
      .map((s) => `<option value="${s.id}" ${s.id === selectedSubId ? "selected" : ""}>${esc(s.name)}</option>`)
      .join("");
}

export function wireSubOrThirdListeners(tr, tx) {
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

export function renderTxBudgetTagHtml(tx) {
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

export function updateTxRowInPlace(tr, tx, updated) {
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

let txScrollAttached = false;

export function appendTxRows(rowsSlice) {
  if (!rowsSlice || rowsSlice.length === 0) return;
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

export function updateTxSentinel() {
  const sentinel = document.getElementById("txMobileSentinel");
  const textEl = document.getElementById("txMobileSentinelText");
  const spinnerEl = sentinel ? sentinel.querySelector(".tx-mobile-sentinel-spinner") : null;
  if (!sentinel) return;

  const shown = (state.transactions || []).length;
  const pag = state.txPagination || {};
  const total = pag.total || shown;

  if (total === 0) {
    sentinel.classList.add("hidden");
    return;
  }

  if (!pag.hasMore) {
    if (total > (pag.limit || 100)) {
      sentinel.classList.remove("hidden");
      if (spinnerEl) spinnerEl.style.display = "none";
      if (textEl) textEl.textContent = `Mostrando todos los movimientos (${total})`;
    } else {
      sentinel.classList.add("hidden");
    }
    return;
  }

  sentinel.classList.remove("hidden");
  if (spinnerEl) spinnerEl.style.display = pag.loading ? "" : "none";
  if (textEl) {
    textEl.textContent = pag.loading
      ? `Cargando más movimientos... (${shown} de ${total})`
      : `Mostrando ${shown} de ${total} movimientos · Cargar más`;
  }
}

export function loadNextTxBatch() {
  const pag = state.txPagination;
  if (!pag || pag.loading || !pag.hasMore) return;
  loadTransactions({ append: true });
}

export function initTxScrollListener() {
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
  if (sentinel) {
    sentinel.addEventListener("click", () => loadNextTxBatch());
    if (typeof IntersectionObserver !== "undefined") {
      const obs = new IntersectionObserver((entries) => {
        if (entries.some((e) => e.isIntersecting)) {
          loadNextTxBatch();
        }
      }, { rootMargin: "300px" });
      obs.observe(sentinel);
    }
  }
}

export function renderTransactionsTable(rows) {
  const tbody = document.getElementById("txTableBody");
  updateTxSummaryLine();

  if (rows.length === 0) {
    tbody.innerHTML = `<tr class="tx-empty-row"><td colspan="12" style="text-align:center;color:#64748b;padding:24px;">No hay movimientos con los filtros actuales.</td></tr>`;
    updateTxSentinel();
    return;
  }

  tbody.innerHTML = "";
  initTxScrollListener();
  appendTxRows(rows);
  updateTxSentinel();
}

export function renderTxRowHtml(tx) {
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

export function wireTxNoteEditor(container, tx, onSaved = null) {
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

export function wireSingleTxRow(tr, tx) {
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

export async function patchTx(id, body) {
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

export function openRuleModal(tx) {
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

export function toggleModalFields() {
  const t = document.getElementById("modalTxType").value;
  const showCats = t === "gasto" || t === "ingreso" || t === "transferencia";
  document.getElementById("modalCatFields").classList.toggle("hidden", !showCats);
  document.getElementById("modalThirdPartyWrap").classList.toggle("hidden", t !== "terceros");
}

/* ---------------- Projections ---------------- */
