import { loadDashboard, updateUncategorizedBadge } from "./dashboard.js";
import { closeModal, openModal } from "./navigation.js";
import { analyzeManualReconciliationPair } from "./reconciliations.js";
import { loadRules } from "./rules.js";
import { getSubcategories, syncSubcategorySelect } from "./selects.js";
import { state } from "./state.js";
import { api, beginRequest, esc, fmtCLP, fmtMonth, isAbortError, safeColor, suggestPattern, toast } from "./utils.js";

export function distributeEqualSplit(totalAmount, count) {
  const total = Math.abs(Math.round(Number(totalAmount) || 0));
  const n = Math.max(2, Math.min(20, Math.round(Number(count) || 2)));
  const base = Math.floor(total / n);
  const rem = total - base * n;
  const parts = [];
  for (let i = 0; i < n; i++) {
    parts.push(i === n - 1 ? base + rem : base);
  }
  return parts;
}

export function computeManualValorCuota(monto, cuotasPendientes) {
  const m = Number(monto);
  if (!Number.isFinite(m) || m <= 0) return 0;
  const c = Math.max(0, Math.round(Number(cuotasPendientes) || 0));
  if (c <= 1) return Math.round(m);
  return Math.round(m / c);
}

export function buildManualTransactionPayload(values = {}) {
  const accountType = values.accountType || "credit_cmr";
  const isCmr = accountType === "credit_cmr";
  const rawType = values.rawType || "gasto";
  const txType = rawType === "transferencia_in" ? "transferencia" : rawType;
  const isIncome = rawType === "ingreso" || rawType === "transferencia_in";
  const monto = Math.round(Number(values.monto) || 0);
  const cuotasPendientes = isCmr ? Math.max(0, Math.round(Number(values.cuotasPendientes) || 0)) : 0;

  let valorCuota = null;
  if (isCmr && cuotasPendientes > 0) {
    const rawVc = values.valorCuota;
    const parsedVc = rawVc !== null && rawVc !== undefined && String(rawVc).trim() !== ""
      ? Math.round(Number(rawVc))
      : NaN;
    valorCuota = Number.isFinite(parsedVc) && parsedVc > 0
      ? parsedVc
      : computeManualValorCuota(Math.abs(monto), cuotasPendientes);
  }

  const showCats = txType !== "terceros" && txType !== "pago_anticipado";
  const categoryId = showCats && values.categoryId ? Number(values.categoryId) : null;
  const subcategoryId = showCats && values.subcategoryId ? Number(values.subcategoryId) : null;
  const thirdPartyName = txType === "terceros"
    ? String(values.thirdPartyName || "").trim() || null
    : null;
  const billingCycle = String(values.billingCycle || "").trim() || null;
  const notes = String(values.notes || "").trim() || null;

  return {
    account_type: accountType,
    credit_card_id: isCmr && values.creditCardId ? Number(values.creditCardId) : null,
    bank_account_id: accountType === "debit_checking" && values.bankAccountId ? Number(values.bankAccountId) : null,
    tx_type: txType,
    is_income: isIncome,
    purchase_date: values.purchaseDate || "",
    titular_adicional: isCmr ? (values.titularAdicional || "Titular") : "Titular",
    description: String(values.description || ""),
    monto,
    cuotas_pendientes: cuotasPendientes,
    valor_cuota: valorCuota,
    category_id: categoryId,
    subcategory_id: subcategoryId,
    third_party_name: thirdPartyName,
    billing_cycle: billingCycle,
    notes,
  };
}

export function validateSplitParts(totalAmount, parts) {
  const target = Math.abs(Math.round(Number(totalAmount) || 0));
  if (!Array.isArray(parts) || parts.length < 2) {
    return { valid: false, sum: 0, remaining: target, reason: "Se requieren al menos 2 partes." };
  }
  if (parts.length > 20) {
    return { valid: false, sum: 0, remaining: target, reason: "Máximo 20 partes." };
  }
  let sum = 0;
  for (const p of parts) {
    const amt = Number(p?.amount);
    if (!Number.isInteger(amt) || amt <= 0) {
      return { valid: false, sum, remaining: target - sum, reason: "Cada parte debe tener un monto entero mayor a 0." };
    }
    sum += amt;
  }
  const remaining = target - sum;
  if (remaining !== 0) {
    return {
      valid: false,
      sum,
      remaining,
      reason: remaining > 0 ? `Faltan ${fmtCLP(remaining)}` : `Sobran ${fmtCLP(Math.abs(remaining))}`,
    };
  }
  return { valid: true, sum, remaining: 0, reason: "" };
}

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
  updateTxMonthsScopeBadge();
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
  if (Array.isArray(f.months) && f.months.length > 0) qs.set("months", f.months.join(","));
  if (f.categoryId) qs.set("category_id", f.categoryId);
  if (f.subcategoryId) qs.set("subcategory_id", f.subcategoryId);
  if (f.creditCardId && f.creditCardId !== "all") qs.set("credit_card_id", f.creditCardId);
  if (f.bankAccountId && f.bankAccountId !== "all") qs.set("bank_account_id", f.bankAccountId);
  if (f.uploadId) qs.set("upload_id", String(f.uploadId));
  if (f.search) qs.set("search", f.search);
  qs.set("sort_by", f.sortBy || "purchase_date");
  qs.set("sort_dir", f.sortDir === "asc" ? "asc" : "desc");
  syncTxSortHeaders();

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

export function updateTxMonthsScopeBadge() {
  const badge = document.getElementById("txMonthsScopeBadge");
  const textEl = document.getElementById("txMonthsScopeText");
  if (!badge) return;
  const months = state.txFilters?.months;
  if (Array.isArray(months) && months.length > 0) {
    badge.classList.remove("hidden");
    if (textEl) {
      textEl.textContent = months.length <= 4
        ? `Meses: ${months.map(fmtMonth).join(", ")}`
        : `Meses elegidos: ${months.length}`;
    }
  } else {
    badge.classList.add("hidden");
    if (textEl) textEl.textContent = "";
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

export function renderTxReconciliationBadgeHtml(tx) {
  if (!tx || !tx.reconciliation_status) return "";
  const isConfirmed = tx.reconciliation_status === "confirmed";
  const label = isConfirmed ? "⇄ Conciliado" : "⇄ Sugerido";
  const kindText = tx.reconciliation_kind === "card_payment" ? "Pago tarjeta" : "Traspaso propio";
  const counterpart = tx.reconciliation_counterpart_description
    ? `${kindText} · ${tx.reconciliation_counterpart_account || ""} (${tx.reconciliation_counterpart_description})`
    : kindText;
  return `<span class="tx-rec-badge ${isConfirmed ? "is-confirmed" : "is-suggested"}" title="${esc(counterpart)}">${label}</span>`;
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

export function syncTxSortHeaders() {
  const sortBy = state.txFilters?.sortBy || "purchase_date";
  const sortDir = state.txFilters?.sortDir === "asc" ? "asc" : "desc";
  document.querySelectorAll("#tab-transactions .th-sort-btn").forEach((btn) => {
    const col = btn.dataset.sortBy;
    const isActive = col === sortBy;
    btn.classList.toggle("is-active", isActive);
    const th = btn.closest("th");
    if (th) {
      th.setAttribute("aria-sort", isActive ? (sortDir === "asc" ? "ascending" : "descending") : "none");
    }
    const icon = btn.querySelector(".th-sort-icon");
    if (icon) {
      icon.textContent = isActive ? (sortDir === "asc" ? "↑" : "↓") : "↕";
    }
  });
}

export function renderTransactionsTable(rows) {
  const tbody = document.getElementById("txTableBody");
  const visibleIds = new Set(rows.map((r) => r.id));
  for (const id of Array.from(state.selectedTxIds)) {
    if (!visibleIds.has(id)) state.selectedTxIds.delete(id);
  }
  updateTxSummaryLine();
  updateBulkBar();

  if (rows.length === 0) {
    tbody.innerHTML = `<tr class="tx-empty-row"><td colspan="13" style="text-align:center;color:#64748b;padding:24px;">No hay movimientos con los filtros actuales.</td></tr>`;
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
    const ccColor = safeColor(tx.credit_card_color, "#4338ca");
    const ccLabel = tx.credit_card_last4
      ? `${tx.credit_card_name} #${tx.credit_card_last4}`
      : tx.credit_card_name;
    acctPill = `<span class="card-badge" style="--card-color:${ccColor}"><span class="card-badge-dot"></span>${esc(ccLabel)}</span>`;
  } else if (tx.account_type === "debit_checking") {
    if (tx.bank_account_name) {
      const baColor = safeColor(tx.bank_account_color, "#0f766e");
      const baLabel = tx.bank_account_last4 ? `${tx.bank_account_name} #${tx.bank_account_last4}` : tx.bank_account_name;
      acctPill = `<span class="card-badge" style="--card-color:${baColor}"><span class="card-badge-dot"></span>${esc(baLabel)}</span>`;
    } else {
      acctPill = `<span class="pill ${isIncome ? "pill-ok" : "pill-over"}">${isIncome ? "Débito · Abono" : "Débito · Cargo"}</span>`;
    }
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

  const isSelected = state.selectedTxIds.has(tx.id);
  const splitBadge = tx.parent_tx_id
    ? `<span class="tx-split-badge" title="Parte de un movimiento dividido">✂ Dividido (${tx.split_group_count || 2})</span>`
    : "";

  return `
    <tr data-id="${tx.id}" class="${isIgnored ? "row-ignored" : isUncat ? "row-uncat" : ""}${isSelected ? " row-selected" : ""}">
      <td class="col-select"><input type="checkbox" class="tx-select-cb" ${isSelected ? "checked" : ""} aria-label="Seleccionar movimiento" /></td>
      <td class="col-date" style="white-space:nowrap">
        <div>${tx.purchase_date}</div>
        <input type="month" class="inline-input tx-cycle" value="${tx.billing_cycle || tx.purchase_month}" title="Mes contable" style="font-size:10.5px;padding:1px 3px;margin-top:2px;width:108px;color:#475569;" />
      </td>
      <td class="col-account" style="white-space:nowrap">${acctPill}</td>
      <td class="col-desc">
        <div style="font-weight:600">${esc(tx.description_clean)}</div>
        ${tx.description_raw !== tx.description_clean ? `<div style="font-size:11px;color:#64748b">${esc(tx.description_raw)}</div>` : ""}
        <div class="tx-meta-tags">
          ${splitBadge}
          <span class="tx-budget-tag-slot">${renderTxBudgetTagHtml(tx)}</span>
          ${renderTxReconciliationBadgeHtml(tx)}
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
        <button class="btn btn-secondary btn-sm btn-split-tx" title="${tx.parent_tx_id ? "Editar división" : "Dividir movimiento"}">${tx.parent_tx_id ? "Editar div." : "Dividir"}</button>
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

  const cb = tr.querySelector(".tx-select-cb");
  if (cb) {
    cb.addEventListener("click", (e) => {
      const checked = cb.checked;
      if (e.shiftKey && state.lastSelectedTxId != null && state.lastSelectedTxId !== id) {
        const rows = state.transactions || [];
        const i1 = rows.findIndex((r) => r.id === state.lastSelectedTxId);
        const i2 = rows.findIndex((r) => r.id === id);
        if (i1 !== -1 && i2 !== -1) {
          const [start, end] = i1 < i2 ? [i1, i2] : [i2, i1];
          for (let i = start; i <= end; i++) {
            const rid = rows[i].id;
            if (checked) state.selectedTxIds.add(rid);
            else state.selectedTxIds.delete(rid);
            const rowEl = document.querySelector(`#txTableBody tr[data-id="${rid}"]`);
            if (rowEl) {
              rowEl.classList.toggle("row-selected", checked);
              const rcb = rowEl.querySelector(".tx-select-cb");
              if (rcb) rcb.checked = checked;
            }
          }
        }
      } else {
        if (checked) state.selectedTxIds.add(id);
        else state.selectedTxIds.delete(id);
        tr.classList.toggle("row-selected", checked);
      }
      state.lastSelectedTxId = id;
      updateBulkBar();
    });
  }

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

  tr.querySelector(".btn-split-tx")?.addEventListener("click", () => openSplitModal(tx));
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
  const exclEl = document.getElementById("modalExcludeSummary");
  if (exclEl) exclEl.checked = Boolean(tx.exclude_from_summary);
  toggleModalFields();
  openModal("ruleModal");
}

export function toggleModalFields() {
  const t = document.getElementById("modalTxType").value;
  const showCats = t === "gasto" || t === "ingreso" || t === "transferencia";
  document.getElementById("modalCatFields").classList.toggle("hidden", !showCats);
  document.getElementById("modalThirdPartyWrap").classList.toggle("hidden", t !== "terceros");
}

/* ---------------- Bulk Edit & Delete ---------------- */

export function updateBulkBar() {
  const bar = document.getElementById("txBulkBar");
  const countEl = document.getElementById("txBulkCount");
  const selectAllEl = document.getElementById("txSelectAll");
  const n = state.selectedTxIds.size;
  if (bar) bar.classList.toggle("hidden", n === 0);
  if (countEl) countEl.textContent = `${n} seleccionado${n === 1 ? "" : "s"}`;
  if (selectAllEl) {
    const total = (state.transactions || []).length;
    selectAllEl.checked = total > 0 && n === total;
    selectAllEl.indeterminate = n > 0 && n < total;
  }
  const recBtn = document.getElementById("txBulkReconcileBtn");
  if (recBtn) {
    let canReconcile = false;
    if (n === 2) {
      const [idA, idB] = Array.from(state.selectedTxIds);
      const txA = (state.transactions || []).find((r) => r.id === idA);
      const txB = (state.transactions || []).find((r) => r.id === idB);
      canReconcile = Boolean(analyzeManualReconciliationPair(txA, txB));
    }
    recBtn.classList.toggle("hidden", !canReconcile);
  }
}

export function clearTxSelection() {
  state.selectedTxIds.clear();
  state.lastSelectedTxId = null;
  document.querySelectorAll("#txTableBody tr[data-id]").forEach((tr) => {
    tr.classList.remove("row-selected");
    const cb = tr.querySelector(".tx-select-cb");
    if (cb) cb.checked = false;
  });
  updateBulkBar();
}

export function toggleSelectAllTx(checked) {
  const rows = state.transactions || [];
  if (checked) {
    rows.forEach((r) => state.selectedTxIds.add(r.id));
  } else {
    state.selectedTxIds.clear();
  }
  document.querySelectorAll("#txTableBody tr[data-id]").forEach((tr) => {
    tr.classList.toggle("row-selected", checked);
    const cb = tr.querySelector(".tx-select-cb");
    if (cb) cb.checked = checked;
  });
  updateBulkBar();
}

export function syncBulkControls() {
  const txType = document.getElementById("bulkTxType")?.value || "";
  const catVal = document.getElementById("bulkCategory")?.value || "";
  const subEl = document.getElementById("bulkSubcategory");
  const thirdEl = document.getElementById("bulkThirdParty");
  const catEl = document.getElementById("bulkCategory");

  const disableCat = ["terceros", "pago_tarjeta", "pago_anticipado", "ahorro_inversion", "traspaso_propio"].includes(txType);
  if (catEl) {
    catEl.disabled = disableCat;
    if (disableCat) catEl.value = "";
  }
  if (thirdEl) {
    thirdEl.classList.toggle("hidden", txType !== "terceros");
    if (txType !== "terceros") thirdEl.value = "";
  }
  if (subEl) {
    if (disableCat || !catVal || catVal === "__clear__") {
      subEl.innerHTML = `<option value="">Subcat. (sin cambio)</option>`;
      subEl.value = "";
      subEl.disabled = true;
    } else {
      const subs = getSubcategories(Number(catVal));
      subEl.innerHTML = `<option value="">Subcat. (sin cambio)</option><option value="__clear__">Quitar subcategoría</option>` +
        subs.map((s) => `<option value="${s.id}">${esc(s.name)}</option>`).join("");
      subEl.disabled = false;
    }
  }
}

export async function applyBulkEdit() {
  const ids = Array.from(state.selectedTxIds);
  if (ids.length === 0) return;
  const txType = document.getElementById("bulkTxType")?.value || "";
  const catVal = document.getElementById("bulkCategory")?.value || "";
  const subVal = document.getElementById("bulkSubcategory")?.value || "";
  const thirdVal = document.getElementById("bulkThirdParty")?.value?.trim() || "";
  const cycleVal = document.getElementById("bulkBillingCycle")?.value || "";
  const exclVal = document.getElementById("bulkExclude")?.value || "";

  const payload = { ids };
  if (txType) payload.tx_type = txType;
  if (catVal === "__clear__") payload.clear_category = true;
  else if (catVal) payload.category_id = Number(catVal);
  if (subVal === "__clear__") payload.clear_subcategory = true;
  else if (subVal) payload.subcategory_id = Number(subVal);
  if (txType === "terceros" && thirdVal) payload.third_party_name = thirdVal;
  if (cycleVal) payload.billing_cycle = cycleVal;
  if (exclVal === "true") payload.exclude_from_summary = true;
  else if (exclVal === "false") payload.exclude_from_summary = false;

  if (Object.keys(payload).length <= 1) {
    toast("Elige al menos un campo para actualizar", true);
    return;
  }

  try {
    const res = await api("/api/transactions/bulk", {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    toast(`${res.updated_count} movimiento${res.updated_count === 1 ? "" : "s"} actualizado${res.updated_count === 1 ? "" : "s"}`);
    clearTxSelection();
    await loadTransactions();
    await loadDashboard();
  } catch (err) {
    toast(err.message || "Error al actualizar en lote", true);
  }
}

export async function applyBulkDelete() {
  const ids = Array.from(state.selectedTxIds);
  if (ids.length === 0) return;
  const btn = document.getElementById("txBulkDeleteBtn");
  if (btn && btn.dataset.confirming !== "1") {
    btn.dataset.confirming = "1";
    btn.textContent = `¿Borrar ${ids.length}?`;
    setTimeout(() => {
      if (btn.isConnected && btn.dataset.confirming === "1") {
        btn.dataset.confirming = "0";
        btn.textContent = "Eliminar";
      }
    }, 3000);
    return;
  }
  if (btn) {
    btn.dataset.confirming = "0";
    btn.textContent = "Eliminar";
  }

  try {
    const res = await api("/api/transactions/bulk-delete", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ids }),
    });
    toast(`${res.deleted_count} movimiento${res.deleted_count === 1 ? "" : "s"} eliminado${res.deleted_count === 1 ? "" : "s"}`);
    clearTxSelection();
    await loadTransactions();
    await loadDashboard();
  } catch (err) {
    toast(err.message || "Error al eliminar en lote", true);
  }
}

/* ---------------- Split Transaction Modal ---------------- */

let splitModalState = {
  targetTxId: null,
  totalAmount: 0,
  isExistingSplit: false,
  parts: [],
};

function renderSplitCategoryOptions(selectedCatId) {
  return `<option value="">Sin categoría</option>` +
    state.categories
      .map((c) => `<option value="${c.id}" ${Number(c.id) === Number(selectedCatId) ? "selected" : ""}>${esc(c.name)}</option>`)
      .join("");
}

function updateSplitRemainingBadge() {
  const badge = document.getElementById("splitRemainingBadge");
  const saveBtn = document.getElementById("splitSaveBtn");
  const check = validateSplitParts(splitModalState.totalAmount, splitModalState.parts);
  if (badge) {
    badge.classList.toggle("is-valid", check.valid);
    badge.classList.toggle("is-invalid", !check.valid);
    if (check.valid) {
      badge.textContent = "Suma exacta ✓";
    } else if (check.remaining > 0) {
      badge.textContent = `Falta: ${fmtCLP(check.remaining)}`;
    } else if (check.remaining < 0) {
      badge.textContent = `Excede: ${fmtCLP(Math.abs(check.remaining))}`;
    } else {
      badge.textContent = check.reason;
    }
  }
  if (saveBtn) saveBtn.disabled = !check.valid;
}

export function renderSplitParts() {
  const listEl = document.getElementById("splitPartsList");
  if (!listEl) return;

  listEl.innerHTML = splitModalState.parts
    .map((part, idx) => {
      const canCat = part.tx_type === "gasto" || part.tx_type === "transferencia" || part.tx_type === "ingreso";
      const subOpts = renderSubOptionsHtml(part.category_id, part.subcategory_id);
      return `
        <div class="split-part-row" data-idx="${idx}">
          <div class="split-part-field split-part-amt">
            <label>Monto</label>
            <input type="number" min="1" step="1" class="input input-sm split-part-amount" value="${part.amount}" required />
          </div>
          <div class="split-part-field split-part-desc">
            <label>Descripción</label>
            <input type="text" maxlength="200" class="input input-sm split-part-description" value="${esc(part.description)}" placeholder="Ej. Supermercado" required />
          </div>
          <div class="split-part-field">
            <label>Tipo</label>
            <select class="input input-sm split-part-type">
              <option value="gasto" ${part.tx_type === "gasto" ? "selected" : ""}>Gasto</option>
              <option value="terceros" ${part.tx_type === "terceros" ? "selected" : ""}>Terceros</option>
              <option value="ingreso" ${part.tx_type === "ingreso" ? "selected" : ""}>Ingreso</option>
              <option value="ahorro_inversion" ${part.tx_type === "ahorro_inversion" ? "selected" : ""}>Ahorro/Inv.</option>
              <option value="traspaso_propio" ${part.tx_type === "traspaso_propio" ? "selected" : ""}>Traspaso</option>
              <option value="transferencia" ${part.tx_type === "transferencia" ? "selected" : ""}>Transf.</option>
            </select>
          </div>
          <div class="split-part-field">
            <label>Categoría</label>
            <select class="input input-sm split-part-cat" ${!canCat ? "disabled" : ""}>${renderSplitCategoryOptions(part.category_id)}</select>
          </div>
          <div class="split-part-field">
            <label>${part.tx_type === "terceros" ? "Tercero" : "Subcategoría"}</label>
            ${part.tx_type === "terceros"
              ? `<input type="text" class="input input-sm split-part-third" value="${esc(part.third_party_name || "")}" placeholder="Nombre tercero" />`
              : `<select class="input input-sm split-part-sub" ${!canCat ? "disabled" : ""}>${subOpts}</select>`}
          </div>
          <div class="split-part-field split-part-actions">
            <button type="button" class="btn-danger-ghost split-remove-part" title="Quitar parte" ${splitModalState.parts.length <= 2 ? "disabled" : ""}>✕</button>
          </div>
        </div>
      `;
    })
    .join("");

  listEl.querySelectorAll(".split-part-row").forEach((rowEl) => {
    const idx = Number(rowEl.dataset.idx);
    const part = splitModalState.parts[idx];
    rowEl.querySelector(".split-part-amount")?.addEventListener("input", (e) => {
      part.amount = Math.round(Number(e.target.value) || 0);
      updateSplitRemainingBadge();
    });
    rowEl.querySelector(".split-part-description")?.addEventListener("input", (e) => {
      part.description = e.target.value;
    });
    rowEl.querySelector(".split-part-type")?.addEventListener("change", (e) => {
      part.tx_type = e.target.value;
      if (!["gasto", "transferencia", "ingreso"].includes(part.tx_type)) {
        part.category_id = null;
        part.subcategory_id = null;
      }
      if (part.tx_type !== "terceros") part.third_party_name = null;
      renderSplitParts();
    });
    rowEl.querySelector(".split-part-cat")?.addEventListener("change", (e) => {
      part.category_id = e.target.value ? Number(e.target.value) : null;
      part.subcategory_id = null;
      renderSplitParts();
    });
    rowEl.querySelector(".split-part-sub")?.addEventListener("change", (e) => {
      part.subcategory_id = e.target.value ? Number(e.target.value) : null;
    });
    rowEl.querySelector(".split-part-third")?.addEventListener("input", (e) => {
      part.third_party_name = e.target.value;
    });
    rowEl.querySelector(".split-remove-part")?.addEventListener("click", () => {
      if (splitModalState.parts.length <= 2) return;
      splitModalState.parts.splice(idx, 1);
      renderSplitParts();
    });
  });

  updateSplitRemainingBadge();
}

export async function openSplitModal(tx) {
  let parentTx = tx;
  let initialParts = null;
  let isExistingSplit = Boolean(tx.parent_tx_id);

  if (isExistingSplit) {
    try {
      const bundle = await api(`/api/transactions/${tx.id}/split`);
      parentTx = bundle.parent;
      initialParts = (bundle.children || []).map((c) => ({
        amount: Math.abs(Number(c.valor_cuota || 0)),
        description: c.description_clean || parentTx.description_clean,
        tx_type: c.tx_type || "gasto",
        category_id: c.category_id || null,
        subcategory_id: c.subcategory_id || null,
        third_party_name: c.third_party_name || "",
        notes: c.notes || "",
      }));
    } catch (err) {
      toast(err.message || "Error al cargar división", true);
      return;
    }
  }

  const totalAmount = Math.abs(Number(parentTx.valor_cuota || 0));
  if (!initialParts || initialParts.length < 2) {
    const equal = distributeEqualSplit(totalAmount, 2);
    initialParts = equal.map((amt, idx) => ({
      amount: amt,
      description: `${parentTx.description_clean} (${idx + 1}/2)`,
      tx_type: parentTx.tx_type || "gasto",
      category_id: parentTx.category_id || null,
      subcategory_id: parentTx.subcategory_id || null,
      third_party_name: parentTx.third_party_name || "",
      notes: "",
    }));
  }

  splitModalState = {
    targetTxId: parentTx.id,
    totalAmount,
    isExistingSplit,
    parts: initialParts,
  };

  document.getElementById("splitTxId").value = String(parentTx.id);
  document.getElementById("splitTxDesc").textContent = parentTx.description_clean;
  document.getElementById("splitTxMeta").textContent = `${parentTx.purchase_date} · Ciclo ${parentTx.billing_cycle}`;
  document.getElementById("splitTxTotalLabel").textContent = fmtCLP(totalAmount);
  document.getElementById("splitUnsplitBtn")?.classList.toggle("hidden", !isExistingSplit);

  renderSplitParts();
  openModal("splitTxModal");
}

export function addSplitPartRow() {
  if (splitModalState.parts.length >= 20) {
    toast("Máximo 20 partes por división", true);
    return;
  }
  const check = validateSplitParts(splitModalState.totalAmount, splitModalState.parts);
  const suggested = check.remaining > 0 ? check.remaining : 0;
  splitModalState.parts.push({
    amount: suggested,
    description: document.getElementById("splitTxDesc")?.textContent || "Parte",
    tx_type: "gasto",
    category_id: null,
    subcategory_id: null,
    third_party_name: "",
    notes: "",
  });
  renderSplitParts();
}

export function applyEqualSplit() {
  const n = Math.max(2, splitModalState.parts.length);
  const amounts = distributeEqualSplit(splitModalState.totalAmount, n);
  splitModalState.parts.forEach((p, idx) => {
    p.amount = amounts[idx];
  });
  renderSplitParts();
}

export async function submitSplitForm() {
  const check = validateSplitParts(splitModalState.totalAmount, splitModalState.parts);
  if (!check.valid) {
    toast(check.reason || "Los montos no cuadran", true);
    return;
  }
  const payload = {
    parts: splitModalState.parts.map((p) => ({
      amount: Number(p.amount),
      description: (p.description || "").trim() || "Parte",
      tx_type: p.tx_type || "gasto",
      category_id: p.category_id ? Number(p.category_id) : null,
      subcategory_id: p.subcategory_id ? Number(p.subcategory_id) : null,
      third_party_name: p.tx_type === "terceros" ? (p.third_party_name || "").trim() || null : null,
      notes: p.notes ? p.notes.trim() : null,
    })),
  };
  try {
    await api(`/api/transactions/${splitModalState.targetTxId}/split`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    closeModal("splitTxModal");
    toast("Movimiento dividido");
    await loadTransactions();
    await loadDashboard();
  } catch (err) {
    toast(err.message || "Error al dividir movimiento", true);
  }
}

export async function unsplitCurrentTx() {
  if (!splitModalState.targetTxId) return;
  try {
    await api(`/api/transactions/${splitModalState.targetTxId}/split`, { method: "DELETE" });
    closeModal("splitTxModal");
    toast("División deshecha");
    await loadTransactions();
    await loadDashboard();
  } catch (err) {
    toast(err.message || "Error al deshacer división", true);
  }
}

/* ---------------- AI Category Suggestions Modal ---------------- */

const CATEGORIZABLE_TX_TYPES = new Set(["gasto", "ingreso", "transferencia"]);

export function formatConfidenceBadge(confidence) {
  const num = Number(confidence);
  const clamped = Number.isFinite(num) ? Math.max(0, Math.min(1, num)) : 0;
  const pct = Math.round(clamped * 100);
  if (clamped >= 0.75) {
    return { label: `Alta · ${pct}%`, level: "high", pct };
  }
  if (clamped >= 0.5) {
    return { label: `Media · ${pct}%`, level: "mid", pct };
  }
  return { label: `Baja · ${pct}%`, level: "low", pct };
}

export function buildSuggestionPatchPayload(item = {}, edits = {}) {
  const txType = edits.txType || item.tx_type || "gasto";
  const canCat = CATEGORIZABLE_TX_TYPES.has(txType);
  const rawCat = edits.categoryId !== undefined ? edits.categoryId : item.category_id;
  const rawSub = edits.subcategoryId !== undefined ? edits.subcategoryId : item.subcategory_id;
  const categoryId = canCat && rawCat ? Number(rawCat) : null;
  const subcategoryId = canCat && categoryId && rawSub ? Number(rawSub) : null;
  const rawThird = edits.thirdPartyName !== undefined ? edits.thirdPartyName : item.third_party_name;
  const thirdPartyName = txType === "terceros" ? (String(rawThird || "").trim() || null) : null;

  const payload = {
    tx_type: txType,
    category_id: categoryId,
    clear_category: !canCat || !categoryId,
    subcategory_id: subcategoryId,
    clear_subcategory: !canCat || !subcategoryId,
    third_party_name: thirdPartyName,
  };

  const rule = item.suggested_rule || null;
  const createRule = Boolean(edits.createRule);
  const rulePattern = String(edits.rulePattern !== undefined ? edits.rulePattern : (rule?.pattern || "")).trim();
  if (createRule && rulePattern) {
    const rawPriority = edits.rulePriority !== undefined ? edits.rulePriority : (rule?.priority ?? 40);
    const priority = Math.max(1, Math.min(100, Math.round(Number(rawPriority) || 40)));
    payload.save_rule = true;
    payload.rule_pattern = rulePattern;
    payload.rule_match_type = edits.ruleMatchType || rule?.match_type || "contains";
    payload.rule_titular_filter = edits.ruleTitularFilter || rule?.titular_filter || "all";
    payload.rule_priority = priority;
    payload.apply_rule_to_existing = true;
  } else {
    payload.save_rule = false;
  }

  return payload;
}

let aiSuggestState = {
  items: [],
  selectedIds: new Set(),
  editsById: new Map(),
  source: null,
  cached: false,
  totalUncategorized: 0,
  loading: false,
};

function _initSuggestionEdit(item) {
  const rule = item.suggested_rule || null;
  const defaultCreateRule = Boolean(rule && rule.pattern && !rule.already_exists && Number(item.confidence || 0) >= 0.6);
  return {
    txType: item.tx_type || "gasto",
    categoryId: item.category_id ? String(item.category_id) : "",
    subcategoryId: item.subcategory_id ? String(item.subcategory_id) : "",
    thirdPartyName: item.third_party_name || "",
    createRule: defaultCreateRule,
    rulePattern: rule?.pattern || suggestPattern(item.description_clean || ""),
    ruleMatchType: rule?.match_type || "contains",
    ruleTitularFilter: rule?.titular_filter || "all",
    rulePriority: Number(rule?.priority || 40),
  };
}

function _updateAiSuggestFooter() {
  const selectAllEl = document.getElementById("aiSuggestCatSelectAll");
  const selectedEl = document.getElementById("aiSuggestCatSelectedCount");
  const approveBtn = document.getElementById("aiSuggestCatApproveBtn");
  const summaryEl = document.getElementById("aiSuggestCatSummary");
  const total = aiSuggestState.items.length;
  const sel = aiSuggestState.selectedIds.size;

  if (selectAllEl) {
    selectAllEl.checked = total > 0 && sel === total;
    selectAllEl.indeterminate = sel > 0 && sel < total;
  }
  if (selectedEl) {
    selectedEl.textContent = `${sel} seleccionada${sel === 1 ? "" : "s"}`;
  }
  if (approveBtn) {
    approveBtn.disabled = sel === 0 || aiSuggestState.loading;
  }
  if (summaryEl) {
    summaryEl.textContent = total > 0
      ? `Mostrando ${total} de ${aiSuggestState.totalUncategorized || total} sin categorizar`
      : "Sin sugerencias pendientes";
  }
}

function _renderAiSuggestBody() {
  const bodyEl = document.getElementById("aiSuggestCatBody");
  const toolbarEl = document.getElementById("aiSuggestCatToolbar");
  const metaEl = document.getElementById("aiSuggestCatMeta");
  if (!bodyEl) return;

  if (metaEl) {
    if (aiSuggestState.source) {
      const srcLabel = aiSuggestState.source === "agy" ? "Generado por agy" : "Sugerencia local (fallback)";
      const cacheLabel = aiSuggestState.cached ? " · caché" : "";
      metaEl.textContent = `${srcLabel}${cacheLabel} · Revisa y edita antes de aprobar`;
    } else {
      metaEl.textContent = "";
    }
  }

  if (aiSuggestState.items.length === 0) {
    toolbarEl?.classList.add("hidden");
    bodyEl.innerHTML = `<div class="ai-suggest-empty">No quedan movimientos sin categorizar en este filtro.</div>`;
    _updateAiSuggestFooter();
    return;
  }

  toolbarEl?.classList.remove("hidden");
  bodyEl.innerHTML = aiSuggestState.items
    .map((item) => {
      const tid = item.transaction_id;
      const edits = aiSuggestState.editsById.get(tid) || _initSuggestionEdit(item);
      const checked = aiSuggestState.selectedIds.has(tid);
      const conf = formatConfidenceBadge(item.confidence);
      const canCat = CATEGORIZABLE_TX_TYPES.has(edits.txType);
      const catOptions = `<option value="">Sin categoría</option>` +
        state.categories
          .map((c) => `<option value="${c.id}" ${String(c.id) === String(edits.categoryId) ? "selected" : ""}>${esc(c.name)}</option>`)
          .join("");
      const subOptions = renderSubOptionsHtml(edits.categoryId ? Number(edits.categoryId) : null, edits.subcategoryId ? Number(edits.subcategoryId) : null);
      const ruleExists = Boolean(item.suggested_rule?.already_exists);

      return `
        <div class="ai-suggest-card" data-tx-id="${tid}">
          <div class="ai-suggest-card-top">
            <div class="ai-suggest-card-title">
              <input type="checkbox" class="ai-suggest-cb" ${checked ? "checked" : ""} aria-label="Seleccionar sugerencia" />
              <div>
                <div class="ai-suggest-desc">${esc(item.description_clean)}</div>
                <div class="ai-suggest-submeta">${esc(item.purchase_date)} · ${esc(item.titular_adicional || "Titular")} · ${esc(item.account_type || "")}</div>
              </div>
            </div>
            <div class="ai-suggest-amount-wrap">
              <span class="ai-suggest-amount">${fmtCLP(item.valor_cuota || 0)}</span>
              <span class="ai-suggest-conf is-${conf.level}">${esc(conf.label)}</span>
            </div>
          </div>
          ${item.reason ? `<div class="ai-suggest-reason">${esc(item.reason)}</div>` : ""}
          <div class="ai-suggest-grid">
            <div class="ai-suggest-field">
              <label>Tipo</label>
              <select class="inline-select ai-sug-type">
                <option value="gasto" ${edits.txType === "gasto" ? "selected" : ""}>Gasto</option>
                <option value="terceros" ${edits.txType === "terceros" ? "selected" : ""}>Terceros</option>
                <option value="ingreso" ${edits.txType === "ingreso" ? "selected" : ""}>Ingreso</option>
                <option value="ahorro_inversion" ${edits.txType === "ahorro_inversion" ? "selected" : ""}>Ahorro/Inv.</option>
                <option value="traspaso_propio" ${edits.txType === "traspaso_propio" ? "selected" : ""}>Traspaso</option>
                <option value="transferencia" ${edits.txType === "transferencia" ? "selected" : ""}>Transf.</option>
                <option value="pago_tarjeta" ${edits.txType === "pago_tarjeta" ? "selected" : ""}>Pago</option>
                <option value="pago_anticipado" ${edits.txType === "pago_anticipado" ? "selected" : ""}>Pago antic.</option>
              </select>
            </div>
            <div class="ai-suggest-field">
              <label>Categoría</label>
              <select class="inline-select ai-sug-cat" ${!canCat ? "disabled" : ""}>${catOptions}</select>
            </div>
            <div class="ai-suggest-field">
              <label>${edits.txType === "terceros" ? "Tercero" : "Subcategoría"}</label>
              ${edits.txType === "terceros"
                ? `<input type="text" class="inline-input ai-sug-third" placeholder="Ej. Familiar, Amigo" value="${esc(edits.thirdPartyName || "")}" />`
                : `<select class="inline-select ai-sug-sub" ${!canCat ? "disabled" : ""}>${subOptions}</select>`}
            </div>
          </div>
          <div class="ai-suggest-rule-box">
            <div class="ai-suggest-rule-head">
              <label class="checkbox-label" style="font-size:12px;">
                <input type="checkbox" class="ai-sug-rule-toggle" ${edits.createRule ? "checked" : ""} />
                Crear regla de diccionario (y aplicar a existentes)
              </label>
              ${ruleExists ? `<span class="pill pill-warn" style="font-size:10.5px;">Ya existe una regla similar</span>` : ""}
            </div>
            <div class="ai-suggest-rule-grid${edits.createRule ? "" : " hidden"}">
              <div class="ai-suggest-field">
                <label>Patrón</label>
                <input type="text" class="inline-input ai-sug-rule-pattern" maxlength="120" value="${esc(edits.rulePattern)}" />
              </div>
              <div class="ai-suggest-field">
                <label>Coincidencia</label>
                <select class="inline-select ai-sug-rule-match">
                  <option value="contains" ${edits.ruleMatchType === "contains" ? "selected" : ""}>Contiene</option>
                  <option value="exact" ${edits.ruleMatchType === "exact" ? "selected" : ""}>Exacta</option>
                  <option value="regex" ${edits.ruleMatchType === "regex" ? "selected" : ""}>Regex</option>
                </select>
              </div>
              <div class="ai-suggest-field">
                <label>Titular</label>
                <select class="inline-select ai-sug-rule-titular">
                  <option value="all" ${edits.ruleTitularFilter === "all" ? "selected" : ""}>Todos</option>
                  <option value="Titular" ${edits.ruleTitularFilter === "Titular" ? "selected" : ""}>Titular</option>
                  <option value="Adicional" ${edits.ruleTitularFilter === "Adicional" ? "selected" : ""}>Adicional</option>
                </select>
              </div>
              <div class="ai-suggest-field">
                <label>Prioridad</label>
                <input type="number" class="inline-input ai-sug-rule-priority" min="1" max="100" value="${Number(edits.rulePriority || 40)}" />
              </div>
            </div>
          </div>
          <div class="ai-suggest-card-actions">
            <button type="button" class="btn btn-secondary btn-sm ai-sug-discard-btn">Descartar</button>
            <button type="button" class="btn btn-primary btn-sm ai-sug-approve-btn">Aprobar</button>
          </div>
        </div>
      `;
    })
    .join("");

  bodyEl.querySelectorAll(".ai-suggest-card[data-tx-id]").forEach((card) => {
    const tid = Number(card.dataset.txId);
    const item = aiSuggestState.items.find((x) => x.transaction_id === tid);
    const edits = aiSuggestState.editsById.get(tid);
    if (!item || !edits) return;

    card.querySelector(".ai-suggest-cb")?.addEventListener("change", (e) => {
      if (e.target.checked) aiSuggestState.selectedIds.add(tid);
      else aiSuggestState.selectedIds.delete(tid);
      _updateAiSuggestFooter();
    });
    card.querySelector(".ai-sug-type")?.addEventListener("change", (e) => {
      edits.txType = e.target.value;
      if (!CATEGORIZABLE_TX_TYPES.has(edits.txType)) {
        edits.categoryId = "";
        edits.subcategoryId = "";
      }
      if (edits.txType !== "terceros") edits.thirdPartyName = "";
      _renderAiSuggestBody();
    });
    card.querySelector(".ai-sug-cat")?.addEventListener("change", (e) => {
      edits.categoryId = e.target.value || "";
      edits.subcategoryId = "";
      _renderAiSuggestBody();
    });
    card.querySelector(".ai-sug-sub")?.addEventListener("change", (e) => {
      edits.subcategoryId = e.target.value || "";
    });
    card.querySelector(".ai-sug-third")?.addEventListener("input", (e) => {
      edits.thirdPartyName = e.target.value;
    });
    card.querySelector(".ai-sug-rule-toggle")?.addEventListener("change", (e) => {
      edits.createRule = Boolean(e.target.checked);
      card.querySelector(".ai-suggest-rule-grid")?.classList.toggle("hidden", !edits.createRule);
    });
    card.querySelector(".ai-sug-rule-pattern")?.addEventListener("input", (e) => {
      edits.rulePattern = e.target.value;
    });
    card.querySelector(".ai-sug-rule-match")?.addEventListener("change", (e) => {
      edits.ruleMatchType = e.target.value;
    });
    card.querySelector(".ai-sug-rule-titular")?.addEventListener("change", (e) => {
      edits.ruleTitularFilter = e.target.value;
    });
    card.querySelector(".ai-sug-rule-priority")?.addEventListener("input", (e) => {
      edits.rulePriority = Number(e.target.value) || 40;
    });
    card.querySelector(".ai-sug-discard-btn")?.addEventListener("click", () => {
      aiSuggestState.items = aiSuggestState.items.filter((x) => x.transaction_id !== tid);
      aiSuggestState.selectedIds.delete(tid);
      aiSuggestState.editsById.delete(tid);
      _renderAiSuggestBody();
    });
    card.querySelector(".ai-sug-approve-btn")?.addEventListener("click", async () => {
      await _applySingleAiSuggestion(item, edits);
    });
  });

  _updateAiSuggestFooter();
}

async function _applySingleAiSuggestion(item, edits) {
  const tid = item.transaction_id;
  const payload = buildSuggestionPatchPayload(item, edits);
  try {
    const res = await api(`/api/transactions/${tid}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const updatedTx = res.transaction;
    if (updatedTx) {
      const tr = document.querySelector(`#txTableBody tr[data-id="${tid}"]`);
      const localTx = (state.transactions || []).find((t) => t.id === tid);
      if (tr && localTx) {
        updateTxRowInPlace(tr, localTx, updatedTx);
      } else {
        adjustUncategorizedBadge(-1);
      }
    }
    aiSuggestState.items = aiSuggestState.items.filter((x) => x.transaction_id !== tid);
    aiSuggestState.selectedIds.delete(tid);
    aiSuggestState.editsById.delete(tid);
    aiSuggestState.totalUncategorized = Math.max(0, (aiSuggestState.totalUncategorized || 1) - 1);
    _renderAiSuggestBody();

    const retroMsg = res.retro_updated > 0 ? ` · ${res.retro_updated} adicionales` : "";
    toast(`Sugerencia aplicada${payload.save_rule ? " + regla guardada" : ""}${retroMsg}`);

    await Promise.all([
      loadTransactions(),
      loadDashboard(),
      payload.save_rule ? loadRules() : Promise.resolve(),
    ]);
  } catch (err) {
    toast(err.message || "Error al aprobar sugerencia", true);
  }
}

export function toggleSelectAllAiSuggestions(checked) {
  if (checked) {
    aiSuggestState.items.forEach((item) => aiSuggestState.selectedIds.add(item.transaction_id));
  } else {
    aiSuggestState.selectedIds.clear();
  }
  document.querySelectorAll("#aiSuggestCatBody .ai-suggest-cb").forEach((cb) => {
    cb.checked = Boolean(checked);
  });
  _updateAiSuggestFooter();
}

export async function approveSelectedAiSuggestions() {
  const targets = aiSuggestState.items.filter((item) => aiSuggestState.selectedIds.has(item.transaction_id));
  if (targets.length === 0) return;

  const approveBtn = document.getElementById("aiSuggestCatApproveBtn");
  if (approveBtn) {
    approveBtn.disabled = true;
    approveBtn.textContent = `Aplicando (${targets.length})...`;
  }

  let applied = 0;
  let rulesCreated = 0;
  let failed = 0;
  const succeededIds = new Set();

  for (const item of targets) {
    const tid = item.transaction_id;
    const edits = aiSuggestState.editsById.get(tid) || _initSuggestionEdit(item);
    const payload = buildSuggestionPatchPayload(item, edits);
    try {
      const res = await api(`/api/transactions/${tid}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      applied += 1;
      if (payload.save_rule) rulesCreated += 1;
      succeededIds.add(tid);
      if (res.transaction) {
        const tr = document.querySelector(`#txTableBody tr[data-id="${tid}"]`);
        const localTx = (state.transactions || []).find((t) => t.id === tid);
        if (tr && localTx) updateTxRowInPlace(tr, localTx, res.transaction);
      }
    } catch (_) {
      failed += 1;
    }
  }

  aiSuggestState.items = aiSuggestState.items.filter((x) => !succeededIds.has(x.transaction_id));
  for (const sid of succeededIds) {
    aiSuggestState.selectedIds.delete(sid);
    aiSuggestState.editsById.delete(sid);
  }
  aiSuggestState.totalUncategorized = Math.max(0, (aiSuggestState.totalUncategorized || 0) - applied);

  if (approveBtn) {
    approveBtn.textContent = "Aprobar seleccionadas";
  }
  _renderAiSuggestBody();

  if (applied > 0) {
    await Promise.all([
      loadTransactions(),
      loadDashboard(),
      rulesCreated > 0 ? loadRules() : Promise.resolve(),
    ]);
  }

  if (failed > 0) {
    toast(`${applied} aplicada(s), ${failed} con error`, true);
  } else {
    toast(`${applied} sugerencia(s) aplicada(s)${rulesCreated > 0 ? ` · ${rulesCreated} regla(s)` : ""}`);
  }
}

export function closeAiSuggestCategoriesModal() {
  closeModal("aiSuggestCatModal");
}

export async function openAiSuggestCategoriesModal({ forceRefresh = false } = {}) {
  const bodyEl = document.getElementById("aiSuggestCatBody");
  const toolbarEl = document.getElementById("aiSuggestCatToolbar");
  const metaEl = document.getElementById("aiSuggestCatMeta");
  const regenBtn = document.getElementById("aiSuggestCatRegenBtn");

  openModal("aiSuggestCatModal");
  aiSuggestState.loading = true;
  if (regenBtn) regenBtn.disabled = true;
  toolbarEl?.classList.add("hidden");
  if (metaEl) metaEl.textContent = "Analizando movimientos sin categorizar...";
  if (bodyEl) bodyEl.innerHTML = `<div class="ai-suggest-loading">Analizando movimientos sin categorizar...</div>`;
  _updateAiSuggestFooter();

  const f = state.txFilters || {};
  const payload = {
    account_type: f.accountType || "all",
    limit: 25,
    force_refresh: Boolean(forceRefresh),
  };
  if (f.month && /^\d{4}-(0[1-9]|1[0-2])$/.test(f.month)) {
    payload.month = f.month;
  }
  if (f.creditCardId && f.creditCardId !== "all") {
    payload.credit_card_id = Number(f.creditCardId);
  }
  if (f.bankAccountId && f.bankAccountId !== "all") {
    payload.bank_account_id = Number(f.bankAccountId);
  }

  try {
    let data = await api("/api/ai/suggest-categories", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });

    // Si el filtro activo no devolvió sugerencias, reintentar sin filtro de mes/cuenta.
    if ((!data.suggestions || data.suggestions.length === 0) && (payload.month || payload.account_type !== "all" || payload.credit_card_id || payload.bank_account_id)) {
      data = await api("/api/ai/suggest-categories", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ limit: 25, force_refresh: Boolean(forceRefresh) }),
      });
    }

    aiSuggestState.items = Array.isArray(data.suggestions) ? data.suggestions : [];
    aiSuggestState.source = data.source || "fallback";
    aiSuggestState.cached = Boolean(data.cached);
    aiSuggestState.totalUncategorized = Number(data.total_uncategorized || aiSuggestState.items.length);
    aiSuggestState.selectedIds = new Set();
    aiSuggestState.editsById = new Map();

    for (const item of aiSuggestState.items) {
      aiSuggestState.editsById.set(item.transaction_id, _initSuggestionEdit(item));
      if (Number(item.confidence || 0) >= 0.6 && (item.category_id || !CATEGORIZABLE_TX_TYPES.has(item.tx_type))) {
        aiSuggestState.selectedIds.add(item.transaction_id);
      }
    }

    _renderAiSuggestBody();
  } catch (err) {
    if (metaEl) metaEl.textContent = "Error al obtener sugerencias";
    if (bodyEl) bodyEl.innerHTML = `<div class="ai-suggest-error">${esc(err.message || "No se pudieron generar sugerencias")}</div>`;
  } finally {
    aiSuggestState.loading = false;
    if (regenBtn) regenBtn.disabled = false;
    _updateAiSuggestFooter();
  }
}

/* ---------------- Projections ---------------- */
