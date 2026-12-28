import { loadBillingSection } from "./billing.js";
import { loadDashboard } from "./dashboard.js";
import { openModal } from "./navigation.js";
import { loadWorkspace } from "./onboarding.js";
import { loadCategories, loadCreditCards } from "./selects.js";
import { state } from "./state.js";
import { api, beginRequest, esc, fmtCLP, fmtMonth, isAbortError, safeColor, toast } from "./utils.js";

export async function loadSettings() {
  const { signal, isCurrent, release } = beginRequest("settings");
  let uploads, settings;
  try {
    [uploads, settings] = await Promise.all([
      api("/api/uploads", { signal }),
      api("/api/settings", { signal }),
      loadWorkspace({ signal }),
    ]);
    if (!isCurrent()) return;
  } catch (err) {
    if (isAbortError(err)) return;
    toast(err.message || "Error al cargar configuración", true);
    return;
  } finally {
    release();
  }
  const limitInp = document.getElementById("cmrLimitInput");
  if (limitInp) limitInp.value = settings.cmr_credit_limit || "";
  const mpInp = document.getElementById("initMpInput");
  if (mpInp) mpInp.value = settings.initial_balance_mercado_pago ?? 0;
  const cashInp = document.getElementById("initCashInput");
  if (cashInp) cashInp.value = settings.initial_balance_cash ?? 0;
  const finInp = document.getElementById("initFintualInput");
  if (finInp) finInp.value = settings.investment_balance_fintual ?? 0;
  const tbody = document.getElementById("uploadsHistoryBody");
  tbody.innerHTML = uploads.length === 0
    ? `<tr><td colspan="6" style="text-align:center;color:#64748b">Aún no subes archivos.</td></tr>`
    : uploads
        .map(
          (u) => `
        <tr>
          <td data-label="Archivo"><strong>${esc(u.filename)}</strong></td>
          <td data-label="Cuenta"><span class="pill ${u.account_type === "debit_checking" ? "pill-ok" : "pill-info"}">${u.account_type === "debit_checking" ? "Débito" : "CMR"}</span></td>
          <td data-label="Ciclo">${fmtMonth(u.billing_cycle)}</td>
          <td class="num" data-label="Leídos">${u.total_rows}</td>
          <td class="num" data-label="Nuevos" style="color:#047857;font-weight:700">+${u.inserted_rows}</td>
          <td class="num" data-label="Omitidos" style="color:#64748b">${u.skipped_rows}</td>
        </tr>
      `
        )
        .join("");

  if (signal.aborted) return;
  await loadCreditCards();
  if (signal.aborted) return;
  renderCreditCardsManager();
  renderCategoriesManager();
  await loadBillingSection();
}

export function renderCreditCardsManager() {
  const tbody = document.getElementById("creditCardsTableBody");
  if (!tbody) return;
  const cards = state.creditCards || [];
  if (cards.length === 0) {
    tbody.innerHTML = `<tr><td colspan="6" style="text-align:center;color:#64748b;padding:16px;">No hay tarjetas de crédito registradas.</td></tr>`;
    return;
  }

  tbody.innerHTML = cards
    .map((c) => {
      const isActive = Number(c.is_active) === 1;
      const color = safeColor(c.color, "#ef4444");
      return `
        <tr data-card-id="${c.id}" class="${isActive ? "" : "cc-row-archived"}">
          <td data-label="Tarjeta">
            <span class="card-badge" style="--card-color:${esc(color)}">
              <span class="card-badge-dot"></span>${esc(c.name)}
            </span>
          </td>
          <td data-label="Banco">${esc(c.bank || "Falabella")}</td>
          <td data-label="Últimos 4">${c.last4 ? `•••• ${esc(c.last4)}` : "<span style='color:#94a3b8'>--</span>"}</td>
          <td class="num" data-label="Cupo">${c.credit_limit > 0 ? fmtCLP(c.credit_limit) : "<span style='color:#94a3b8'>--</span>"}</td>
          <td data-label="Estado">
            <span class="pill ${isActive ? "pill-ok" : "pill-warn"}">${isActive ? "Activa" : "Archivada"}</span>
          </td>
          <td class="col-actions" style="text-align:right;white-space:nowrap;">
            <button type="button" class="btn btn-secondary btn-sm btn-edit-cc">Editar</button>
            <button type="button" class="btn btn-secondary btn-sm btn-toggle-cc">${isActive ? "Archivar" : "Activar"}</button>
          </td>
        </tr>
      `;
    })
    .join("");

  tbody.querySelectorAll("tr[data-card-id]").forEach((tr) => {
    const cardId = Number(tr.dataset.cardId);
    const card = cards.find((c) => c.id === cardId);
    if (!card) return;

    tr.querySelector(".btn-edit-cc").addEventListener("click", () => {
      openCreditCardModal(card);
    });

    tr.querySelector(".btn-toggle-cc").addEventListener("click", async () => {
      const nextActive = Number(card.is_active) === 1 ? 0 : 1;
      try {
        await api(`/api/credit-cards/${cardId}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ is_active: nextActive }),
        });
        toast(nextActive ? "Tarjeta activada" : "Tarjeta archivada");
        await loadCreditCards();
        renderCreditCardsManager();
      } catch (err) {
        toast(err.message || "Error al actualizar tarjeta", true);
      }
    });
  });
}

export function openCreditCardModal(card = null) {
  const titleEl = document.getElementById("creditCardModalTitle");
  const idEl = document.getElementById("ccId");
  const nameEl = document.getElementById("ccName");
  const bankEl = document.getElementById("ccBank");
  const last4El = document.getElementById("ccLast4");
  const colorEl = document.getElementById("ccColor");
  const limitEl = document.getElementById("ccLimit");
  const billEl = document.getElementById("ccBillingDay");
  const dueEl = document.getElementById("ccDueDay");

  if (card) {
    titleEl.textContent = "Editar Tarjeta de Crédito";
    idEl.value = String(card.id);
    nameEl.value = card.name || "";
    if (![...bankEl.options].some((o) => o.value === card.bank)) {
      const opt = document.createElement("option");
      opt.value = card.bank;
      opt.textContent = card.bank;
      bankEl.appendChild(opt);
    }
    bankEl.value = card.bank || "Falabella";
    last4El.value = card.last4 || "";
    colorEl.value = card.color || "#ef4444";
    limitEl.value = card.credit_limit > 0 ? card.credit_limit : "";
    billEl.value = card.billing_day ?? "";
    dueEl.value = card.due_day ?? "";
  } else {
    titleEl.textContent = "Nueva Tarjeta de Crédito";
    idEl.value = "";
    nameEl.value = "";
    bankEl.value = "Falabella";
    last4El.value = "";
    colorEl.value = "#ef4444";
    limitEl.value = "";
    billEl.value = "";
    dueEl.value = "";
  }
  openModal("creditCardModal");
}

export function renderCategoriesManager() {
  const wrap = document.getElementById("categoriesManagerList");
  wrap.innerHTML = state.categories
    .map(
      (c) => `
      <div class="cat-item" data-cat-id="${c.id}">
        <div class="cat-item-head">
          <div class="cat-name-wrap">
            <span class="dot" style="background:${safeColor(c.color)}"></span>
            <strong>${esc(c.name)}</strong>
          </div>
          <div class="cat-item-budget">
            <span style="font-size:12px;color:#64748b">Tope $:</span>
            <input type="number" class="input input-md cat-budget-input" value="${c.monthly_budget}" min="0" step="5000" />
            <button class="btn-danger-ghost btn-del-cat" title="Eliminar categoría">✕</button>
          </div>
        </div>
        <div class="cat-item-subs">
          ${(c.subcategories || [])
            .map((s) => `<span class="sub-pill">${esc(s.name)} <button class="btn-del-sub" data-sub-id="${s.id}" title="Quitar">✕</button></span>`)
            .join("")}
          <input type="text" class="inline-input add-sub-input" placeholder="+ Subcategoría" />
        </div>
      </div>
    `
    )
    .join("");

  wrap.querySelectorAll(".cat-item").forEach((el) => {
    const cid = Number(el.dataset.catId);
    el.querySelector(".cat-budget-input").addEventListener("change", async (e) => {
      await api(`/api/categories/${cid}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ monthly_budget: Number(e.target.value || 0) }),
      });
      toast("Presupuesto actualizado");
      await Promise.all([loadCategories(), loadCreditCards()]);
    });

    el.querySelector(".add-sub-input").addEventListener("keydown", async (e) => {
      if (e.key !== "Enter") return;
      e.preventDefault();
      const name = e.target.value.trim();
      if (!name) return;
      try {
        await api(`/api/categories/${cid}/subcategories`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ name }),
        });
        toast("Subcategoría agregada");
        await Promise.all([loadCategories(), loadCreditCards()]);
        renderCategoriesManager();
      } catch (err) {
        toast(err.message, true);
      }
    });

    el.querySelector(".btn-del-cat").addEventListener("click", async () => {
      if (!confirm("¿Eliminar esta categoría?")) return;
      await api(`/api/categories/${cid}`, { method: "DELETE" });
      toast("Categoría eliminada");
      await Promise.all([loadCategories(), loadCreditCards()]);
      renderCategoriesManager();
    });

    el.querySelectorAll(".btn-del-sub").forEach((b) => {
      b.addEventListener("click", async () => {
        await api(`/api/subcategories/${b.dataset.subId}`, { method: "DELETE" });
        await Promise.all([loadCategories(), loadCreditCards()]);
        renderCategoriesManager();
      });
    });
  });
}

export async function handlePdfUpload(file) {
  if (!file) return;
  const formData = new FormData();
  formData.append("file", file);
  const pwd = document.getElementById("pdfPasswordInput")?.value;
  if (pwd) formData.append("password", pwd);
  const cardId = document.getElementById("uploadCreditCardSelect")?.value;
  if (cardId) formData.append("credit_card_id", cardId);

  try {
    toast(`Procesando ${file.name}...`);
    const res = await api("/api/uploads/pdf", { method: "POST", body: formData });
    const box = document.getElementById("uploadResultBox");
    const bankNames = {
      falabella: "Banco Falabella",
      banco_chile: "Banco de Chile",
      santander: "Banco Santander",
      bci: "Banco BCI",
    };
    const bankLabel = bankNames[res.bank_id] || res.bank_id || "";
    const accountLabel = res.account_type === "debit_checking" ? "Cuenta Corriente / Débito" : "Tarjeta de Crédito";
    box.classList.remove("hidden");
    box.innerHTML = `
      <strong>¡Carga completada!</strong> (${esc(res.filename)}${bankLabel ? ` · ${esc(bankLabel)}` : ""} · ${accountLabel} · Ciclo ${fmtMonth(res.billing_cycle)})<br>
      Leídos: <strong>${res.total_rows}</strong> ·
      Nuevos agregados: <strong style="color:#047857">+${res.inserted_rows}</strong> ·
      Ya existentes omitidos: <strong>${res.skipped_rows}</strong> ·
      Actualizados: <strong>${res.updated_rows || 0}</strong><br>
      ${res.uncategorized_new > 0 ? `Quedaron <strong>${res.uncategorized_new}</strong> movimientos nuevos sin categorizar.` : "Todos los movimientos nuevos quedaron clasificados."}
    `;
    toast(`+${res.inserted_rows} nuevos movimientos importados`);
    if (state.tab === "dashboard") {
      state.dash.month = res.billing_cycle;
      await loadDashboard();
    } else {
      await loadSettings();
      await loadDashboard();
    }
  } catch (err) {
    toast(err.message, true);
  }
}

export function wireDropzone(zoneId, inputId) {
  const zone = document.getElementById(zoneId);
  const input = document.getElementById(inputId);
  if (!zone || !input) return;
  zone.addEventListener("click", () => input.click());
  input.addEventListener("change", () => {
    if (input.files[0]) handlePdfUpload(input.files[0]);
    input.value = "";
  });
  zone.addEventListener("dragover", (e) => {
    e.preventDefault();
    zone.classList.add("dragover");
  });
  zone.addEventListener("dragleave", () => zone.classList.remove("dragover"));
  zone.addEventListener("drop", (e) => {
    e.preventDefault();
    zone.classList.remove("dragover");
    if (e.dataTransfer.files[0]) handlePdfUpload(e.dataTransfer.files[0]);
  });
}

/* ---------------- Init & Event Wiring ---------------- */
