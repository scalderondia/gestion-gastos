import { state } from "./state.js";
import { api, esc, fmtMonth } from "./utils.js";

export async function loadCategories() {
  state.categories = await api("/api/categories");
  populateCategorySelects();
}

export async function loadCreditCards() {
  try {
    state.creditCards = await api("/api/credit-cards");
  } catch (err) {
    state.creditCards = [];
  }
  populateCreditCardSelects();
}

export function formatCreditCardLabel(card) {
  return card.last4 ? `${card.name} (#${card.last4})` : card.name;
}

export function populateCreditCardSelects() {
  const cards = state.creditCards || [];
  const activeCards = cards.filter((c) => Number(c.is_active) === 1);

  const filterOpts = `<option value="all">Todas las tarjetas</option>` +
    cards.map((c) => `<option value="${c.id}">${esc(formatCreditCardLabel(c))}${Number(c.is_active) ? "" : " (Archivada)"}</option>`).join("");

  const dashCc = document.getElementById("dashCreditCardSelect");
  if (dashCc) {
    dashCc.innerHTML = filterOpts;
    dashCc.value = [...dashCc.options].some((o) => o.value === String(state.dash.creditCardId))
      ? String(state.dash.creditCardId)
      : "all";
  }

  const histCc = document.getElementById("histCreditCardSelect");
  if (histCc) {
    histCc.innerHTML = filterOpts;
    histCc.value = [...histCc.options].some((o) => o.value === String(state.dash.creditCardId))
      ? String(state.dash.creditCardId)
      : "all";
  }

  const projCc = document.getElementById("projCreditCardSelect");
  if (projCc) {
    projCc.innerHTML = filterOpts;
    projCc.value = [...projCc.options].some((o) => o.value === String(state.projCreditCardId))
      ? String(state.projCreditCardId)
      : "all";
  }

  const txCc = document.getElementById("txCreditCardSelect");
  if (txCc) {
    txCc.innerHTML = `<option value="all">Todas</option>` +
      cards.map((c) => `<option value="${c.id}">${esc(formatCreditCardLabel(c))}${Number(c.is_active) ? "" : " (Archivada)"}</option>`).join("");
    txCc.value = [...txCc.options].some((o) => o.value === String(state.txFilters.creditCardId))
      ? String(state.txFilters.creditCardId)
      : "all";
  }

  const uploadCc = document.getElementById("uploadCreditCardSelect");
  if (uploadCc) {
    const prev = uploadCc.value;
    uploadCc.innerHTML = `<option value="">Detección automática (por últimos 4 dígitos)</option>` +
      activeCards.map((c) => `<option value="${c.id}">${esc(formatCreditCardLabel(c))} · ${esc(c.bank)}</option>`).join("");
    if (prev && [...uploadCc.options].some((o) => o.value === prev)) {
      uploadCc.value = prev;
    } else if (activeCards.length > 0) {
      uploadCc.value = String(activeCards[0].id);
    }
  }

  const manCc = document.getElementById("manCreditCard");
  if (manCc) {
    const prev = manCc.value;
    manCc.innerHTML = activeCards.length > 0
      ? activeCards.map((c) => `<option value="${c.id}">${esc(formatCreditCardLabel(c))}</option>`).join("")
      : `<option value="">Sin tarjetas activas</option>`;
    if (prev && [...manCc.options].some((o) => o.value === prev)) {
      manCc.value = prev;
    }
  }
}

export function populateCategorySelects() {
  const txCat = document.getElementById("txCategorySelect");
  const curTxCat = txCat.value;
  txCat.innerHTML = `<option value="">Todas las categorías</option><option value="none">Sin categoría</option>` +
    state.categories.map((c) => `<option value="${c.id}">${esc(c.name)}</option>`).join("");
  txCat.value = curTxCat;
  syncTxSubcategoryFilter(state.txFilters.subcategoryId);

  const opts = `<option value="">-- Elegir categoría --</option>` +
    state.categories.map((c) => `<option value="${c.id}">${esc(c.name)}</option>`).join("");
  ["ruleCat", "modalCategory", "editRuleCategory", "manCat"].forEach((id) => {
    const el = document.getElementById(id);
    if (el) el.innerHTML = opts;
  });
  syncSubcategorySelect("ruleCat", "ruleSub");
  syncSubcategorySelect("modalCategory", "modalSubcategory");
  syncSubcategorySelect("editRuleCategory", "editRuleSubcategory");
  syncSubcategorySelect("manCat", "manSub");

  const bulkCat = document.getElementById("bulkCategory");
  if (bulkCat) {
    const prevBulk = bulkCat.value;
    bulkCat.innerHTML = `<option value="">-- Sin cambiar --</option><option value="__clear__">Quitar categoría</option>` +
      state.categories.map((c) => `<option value="${c.id}">${esc(c.name)}</option>`).join("");
    if (prevBulk) bulkCat.value = prevBulk;
  }
}

export function syncTxSubcategoryFilter(selectedSubId = "") {
  const subEl = document.getElementById("txSubcategorySelect");
  if (!subEl) return;
  const catId = document.getElementById("txCategorySelect")?.value || "";
  if (!catId || catId === "none") {
    subEl.innerHTML = `<option value="">Todas</option>`;
    subEl.value = "";
    subEl.disabled = true;
    state.txFilters.subcategoryId = "";
    return;
  }
  const subs = getSubcategories(catId);
  subEl.innerHTML = `<option value="">Todas</option><option value="none">Sin subcategoría</option>` +
    subs.map((s) => `<option value="${s.id}">${esc(s.name)}</option>`).join("");
  subEl.disabled = false;
  subEl.value = selectedSubId || "";
  state.txFilters.subcategoryId = subEl.value;
}

export function getSubcategories(categoryId) {
  const cat = state.categories.find((c) => String(c.id) === String(categoryId));
  return cat ? cat.subcategories || [] : [];
}

export function syncSubcategorySelect(catSelectId, subSelectId, selectedSubId = "") {
  const catId = document.getElementById(catSelectId).value;
  const subEl = document.getElementById(subSelectId);
  const subs = getSubcategories(catId);
  subEl.innerHTML = `<option value="">(Opcional)</option>` +
    subs.map((s) => `<option value="${s.id}">${esc(s.name)}</option>`).join("");
  if (selectedSubId) subEl.value = String(selectedSubId);
}

/* ---------------- Dashboard ---------------- */

export function syncSharedFilterButtons() {
  const pairs = [
    ["histAmountMode", "amountMode"],
    ["dashAccountType", "accountType"],
    ["histAccountType", "accountType"],
    ["dashTitularFilter", "titular"],
    ["histTitularFilter", "titular"],
  ];
  pairs.forEach(([id, key]) => {
    const el = document.getElementById(id);
    if (!el) return;
    el.querySelectorAll(".seg-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.val === state.dash[key]);
    });
  });
  const ccVal = String(state.dash.creditCardId || "all");
  ["dashCreditCardSelect", "histCreditCardSelect"].forEach((id) => {
    const el = document.getElementById(id);
    if (el && [...el.options].some((o) => o.value === ccVal)) {
      el.value = ccVal;
    }
  });
}

export function buildMonthOptionsHtml(months, selectedMonth, currentMonth = null) {
  if (!months || months.length === 0) {
    return `<option value="latest">Sin datos</option>`;
  }
  const renderOpt = (m) =>
    `<option value="${esc(m)}"${m === selectedMonth ? " selected" : ""}>${esc(fmtMonth(m))}</option>`;
  if (currentMonth) {
    const futureMonths = months.filter((m) => m > currentMonth);
    const pastAndCurrent = months.filter((m) => m <= currentMonth);
    if (futureMonths.length > 0 && pastAndCurrent.length > 0) {
      return (
        `<optgroup label="Meses futuros">${futureMonths.map(renderOpt).join("")}</optgroup>` +
        `<optgroup label="Mes actual e histórico">${pastAndCurrent.map(renderOpt).join("")}</optgroup>`
      );
    }
  }
  return months.map(renderOpt).join("");
}

export function syncMonthSelects(months, selectedMonth, { preserveTxMonth = false, currentMonth = null } = {}) {
  const dashMonthSel = document.getElementById("dashMonthSelect");
  if (dashMonthSel) {
    dashMonthSel.innerHTML = buildMonthOptionsHtml(months, selectedMonth, currentMonth);
  }
  if (selectedMonth) {
    state.dash.month = selectedMonth;
  }

  // Sincronizar también selector de meses en Movimientos
  const txMonthSel = document.getElementById("txMonthSelect");
  if (txMonthSel) {
    const prevTxMonth = preserveTxMonth ? state.txFilters.month : (txMonthSel.value || state.txFilters.month);
    txMonthSel.innerHTML = `<option value="all">Todos los meses</option>` +
      (months || []).map((m) => `<option value="${m}">${fmtMonth(m)}</option>`).join("");
    if (prevTxMonth && prevTxMonth !== "all" && [...txMonthSel.options].some((o) => o.value === prevTxMonth)) {
      txMonthSel.value = prevTxMonth;
      state.txFilters.month = prevTxMonth;
    } else if (preserveTxMonth && prevTxMonth === "all") {
      txMonthSel.value = "all";
      state.txFilters.month = "all";
    } else if (state.dash.month && [...txMonthSel.options].some((o) => o.value === state.dash.month)) {
      txMonthSel.value = state.dash.month;
      state.txFilters.month = state.dash.month;
    }
  }
}
