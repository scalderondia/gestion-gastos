import { loadBillingSection } from "./billing.js";
import { loadDashboard } from "./dashboard.js";
import { confirmDialog } from "./dialogs.js";
import { closeModal, drillDownToTransactions, openModal } from "./navigation.js";
import { loadWorkspace } from "./onboarding.js";
import { loadBankAccounts, loadCategories, loadCreditCards } from "./selects.js";
import { state } from "./state.js";
import { loadTransactions } from "./transactions.js";
import { api, beginRequest, esc, fmtCLP, fmtMonth, getCurrencyInputConfig, isAbortError, safeColor, toast } from "./utils.js";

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
  const efInp = document.getElementById("emergencyFundMonthsInput");
  if (efInp) efInp.value = settings.emergency_fund_target_months ?? 6;
  const tbody = document.getElementById("uploadsHistoryBody");
  tbody.innerHTML = uploads.length === 0
    ? `<tr><td colspan="7" style="text-align:center;color:#64748b">Aún no subes archivos.</td></tr>`
    : uploads
        .map((u) => {
          const isDebit = u.account_type === "debit_checking";
          const acctBadge = isDebit
            ? `<span class="pill pill-ok">Débito</span>`
            : u.credit_card_name
              ? `<span class="card-badge" style="--card-color:${esc(safeColor(u.credit_card_color, "#ef4444"))}"><span class="card-badge-dot"></span>${esc(u.credit_card_name)}</span>`
              : `<span class="pill pill-info">CMR</span>`;
          return `
        <tr data-upload-id="${u.id}">
          <td data-label="Archivo"><strong>${esc(u.filename)}</strong></td>
          <td data-label="Cuenta / Tarjeta">${acctBadge}</td>
          <td data-label="Ciclo">${fmtMonth(u.billing_cycle)}</td>
          <td class="num" data-label="Leídos">${u.total_rows} <span style="color:#64748b;font-size:11px;">(${u.current_tx_count ?? u.inserted_rows} act.)</span></td>
          <td class="num" data-label="Nuevos" style="color:#047857;font-weight:700">+${u.inserted_rows}</td>
          <td class="num" data-label="Omitidos" style="color:#64748b">${u.skipped_rows}</td>
          <td class="col-actions" style="text-align:right;white-space:nowrap;">
            <button type="button" class="btn btn-secondary btn-sm btn-manage-upload" data-upload-id="${u.id}">Gestionar</button>
          </td>
        </tr>
      `;
        })
        .join("");

  if (signal.aborted) return;
  tbody.querySelectorAll(".btn-manage-upload").forEach((btn) => {
    btn.addEventListener("click", () => {
      openUploadDetailModal(Number(btn.dataset.uploadId));
    });
  });
  await Promise.all([loadCreditCards(), loadBankAccounts()]);
  if (signal.aborted) return;
  renderCreditCardsManager();
  renderBankAccountsManager();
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
      const canDelete = Number(c.tx_count || 0) === 0 && Number(c.upload_count || 0) === 0;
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
            ${canDelete ? `<button type="button" class="btn-danger-ghost btn-sm btn-del-cc" title="Eliminar tarjeta sin movimientos">Eliminar</button>` : ""}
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

    tr.querySelector(".btn-del-cc")?.addEventListener("click", async () => {
      const confirmed = await confirmDialog({
        title: "Eliminar tarjeta",
        message: `¿Eliminar la tarjeta "${card.name}"? Esta tarjeta no tiene movimientos ni cartolas vinculadas.`,
        confirmText: "Eliminar",
        danger: true,
      });
      if (!confirmed) return;
      try {
        await api(`/api/credit-cards/${cardId}`, { method: "DELETE" });
        toast("Tarjeta eliminada");
        await loadCreditCards();
        renderCreditCardsManager();
      } catch (err) {
        toast(err.message || "Error al eliminar tarjeta", true);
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

export function renderBankAccountsManager() {
  const tbody = document.getElementById("bankAccountsTableBody");
  if (!tbody) return;
  const accounts = state.bankAccounts || [];
  if (accounts.length === 0) {
    tbody.innerHTML = `<tr><td colspan="6" style="text-align:center;color:#64748b;padding:16px;">No hay cuentas bancarias registradas.</td></tr>`;
    return;
  }

  const typeLabels = { checking: "Corriente", vista: "Vista", savings: "Ahorro" };
  tbody.innerHTML = accounts
    .map((a) => {
      const isActive = Number(a.is_active) === 1;
      const color = safeColor(a.color, "#0f766e");
      const numInfo = a.last4 ? `•••• ${esc(a.last4)}` : (a.account_number ? esc(a.account_number) : "<span style='color:#94a3b8'>--</span>");
      return `
        <tr data-ba-id="${a.id}" class="${isActive ? "" : "cc-row-archived"}">
          <td data-label="Cuenta">
            <span class="card-badge" style="--card-color:${esc(color)}">
              <span class="card-badge-dot"></span>${esc(a.name)}
            </span>
          </td>
          <td data-label="Banco">${esc(a.bank || "Falabella")}</td>
          <td data-label="Tipo">${esc(typeLabels[a.account_type] || a.account_type || "Corriente")}</td>
          <td data-label="N° / Últ. 4">${numInfo}</td>
          <td data-label="Estado">
            <span class="pill ${isActive ? "pill-ok" : "pill-warn"}">${isActive ? "Activa" : "Archivada"}</span>
          </td>
          <td class="col-actions" style="text-align:right;white-space:nowrap;">
            <button type="button" class="btn btn-secondary btn-sm btn-edit-ba">Editar</button>
            <button type="button" class="btn btn-secondary btn-sm btn-toggle-ba">${isActive ? "Archivar" : "Activar"}</button>
          </td>
        </tr>
      `;
    })
    .join("");

  tbody.querySelectorAll("tr[data-ba-id]").forEach((tr) => {
    const baId = Number(tr.dataset.baId);
    const acct = accounts.find((a) => a.id === baId);
    if (!acct) return;

    tr.querySelector(".btn-edit-ba").addEventListener("click", () => {
      openBankAccountModal(acct);
    });

    tr.querySelector(".btn-toggle-ba").addEventListener("click", async () => {
      const nextActive = Number(acct.is_active) === 1 ? 0 : 1;
      try {
        await api(`/api/bank-accounts/${baId}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ is_active: nextActive }),
        });
        toast(nextActive ? "Cuenta bancaria activada" : "Cuenta bancaria archivada");
        await loadBankAccounts();
        renderBankAccountsManager();
      } catch (err) {
        toast(err.message || "Error al actualizar cuenta bancaria", true);
      }
    });
  });
}

export function openBankAccountModal(acct = null) {
  const titleEl = document.getElementById("bankAccountModalTitle");
  const idEl = document.getElementById("baId");
  const nameEl = document.getElementById("baName");
  const bankEl = document.getElementById("baBank");
  const typeEl = document.getElementById("baType");
  const numEl = document.getElementById("baAccountNumber");
  const last4El = document.getElementById("baLast4");
  const initBalEl = document.getElementById("baInitialBalance");
  const colorEl = document.getElementById("baColor");

  if (acct) {
    titleEl.textContent = "Editar Cuenta Bancaria";
    idEl.value = String(acct.id);
    nameEl.value = acct.name || "";
    if (![...bankEl.options].some((o) => o.value === acct.bank)) {
      const opt = document.createElement("option");
      opt.value = acct.bank;
      opt.textContent = acct.bank;
      bankEl.appendChild(opt);
    }
    bankEl.value = acct.bank || "Falabella";
    typeEl.value = acct.account_type || "checking";
    numEl.value = acct.account_number || "";
    last4El.value = acct.last4 || "";
    initBalEl.value = acct.initial_balance ?? 0;
    colorEl.value = acct.color || "#0f766e";
  } else {
    titleEl.textContent = "Nueva Cuenta Bancaria";
    idEl.value = "";
    nameEl.value = "";
    bankEl.value = "Falabella";
    typeEl.value = "checking";
    numEl.value = "";
    last4El.value = "";
    initBalEl.value = "0";
    colorEl.value = "#0f766e";
  }
  openModal("bankAccountModal");
}

export function renderCategoriesManager() {
  const wrap = document.getElementById("categoriesManagerList");
  const { budgetStep } = getCurrencyInputConfig();
  wrap.innerHTML = state.categories
    .map(
      (c) => `
      <div class="cat-item" data-cat-id="${c.id}">
        <div class="cat-item-head">
          <div class="cat-name-wrap">
            <input type="color" class="cat-color-input" value="${safeColor(c.color)}" title="Cambiar color de categoría" aria-label="Color de ${esc(c.name)}" />
            <input type="text" class="inline-input cat-name-input" value="${esc(c.name)}" title="Editar nombre de categoría" aria-label="Nombre de categoría" />
          </div>
          <div class="cat-item-budget">
            <span style="font-size:12px;color:#64748b">Tope:</span>
            <input type="number" class="input input-md cat-budget-input" value="${c.monthly_budget}" min="0" step="${budgetStep}" />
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

    const colorInp = el.querySelector(".cat-color-input");
    colorInp.addEventListener("change", async (e) => {
      const cat = state.categories.find((c) => c.id === cid);
      const prevColor = safeColor(cat?.color);
      const nextColor = e.target.value;
      try {
        await api(`/api/categories/${cid}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ color: nextColor }),
        });
        toast("Color actualizado");
        await loadCategories();
      } catch (err) {
        e.target.value = prevColor;
        toast(err.message || "Error al actualizar color", true);
      }
    });

    const nameInp = el.querySelector(".cat-name-input");
    nameInp.addEventListener("change", async (e) => {
      const cat = state.categories.find((c) => c.id === cid);
      const prevName = cat?.name || "";
      const nextName = e.target.value.trim();
      if (!nextName) {
        e.target.value = prevName;
        toast("El nombre de la categoría no puede estar vacío.", true);
        return;
      }
      if (nextName === prevName) {
        e.target.value = prevName;
        return;
      }
      try {
        await api(`/api/categories/${cid}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ name: nextName }),
        });
        e.target.value = nextName;
        colorInp.setAttribute("aria-label", `Color de ${nextName}`);
        toast("Categoría actualizada");
        await loadCategories();
      } catch (err) {
        e.target.value = prevName;
        toast(err.message || "Error al actualizar categoría", true);
      }
    });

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
      const confirmed = await confirmDialog({
        title: "Eliminar categoría",
        message: "¿Eliminar esta categoría? Los movimientos asociados quedarán sin categoría.",
        confirmText: "Eliminar",
        danger: true,
      });
      if (!confirmed) return;
      await api(`/api/categories/${cid}`, { method: "DELETE" });
      toast("Categoría eliminada");
      await Promise.all([loadCategories(), loadCreditCards()]);
      renderCategoriesManager();
    });

    el.querySelectorAll(".btn-del-sub").forEach((b) => {
      b.addEventListener("click", async () => {
        const subName = b.closest(".sub-chip")?.querySelector("span")?.textContent?.trim() || "esta subcategoría";
        const confirmed = await confirmDialog({
          title: "Eliminar subcategoría",
          message: `¿Eliminar "${subName}"? Los movimientos asociados conservarán su categoría principal.`,
          confirmText: "Eliminar",
          danger: true,
        });
        if (!confirmed) return;
        await api(`/api/subcategories/${b.dataset.subId}`, { method: "DELETE" });
        toast("Subcategoría eliminada");
        await Promise.all([loadCategories(), loadCreditCards()]);
        renderCategoriesManager();
      });
    });
  });
}

let isUploadingPdf = false;

export function openUploadModal() {
  const modalResult = document.getElementById("modalUploadResultBox");
  if (modalResult) {
    modalResult.classList.add("hidden");
    modalResult.innerHTML = "";
  }
  const progress = document.getElementById("modalUploadProgress");
  if (progress && !isUploadingPdf) progress.classList.add("hidden");
  openModal("uploadModal");
}

function setUploadBusyUI(busy, filename = "", source = "settings") {
  const zoneIds = source === "modal" ? ["modalUploadDropzone"] : ["settingsDropzone", "dashDropzone"];
  const ctrlIds = source === "modal"
    ? ["modalUploadCreditCardSelect", "modalUploadBankAccountSelect", "modalPdfPasswordInput", "modalUploadFileInput"]
    : ["uploadCreditCardSelect", "uploadBankAccountSelect", "pdfPasswordInput", "settingsFileInput", "dashFileInput"];
  zoneIds.forEach((id) => {
    const z = document.getElementById(id);
    if (!z) return;
    z.classList.toggle("is-uploading", busy);
    z.setAttribute("aria-busy", busy ? "true" : "false");
  });
  ctrlIds.forEach((id) => {
    const el = document.getElementById(id);
    if (el) el.disabled = busy;
  });
  if (source === "modal") {
    const prog = document.getElementById("modalUploadProgress");
    const progText = document.getElementById("modalUploadProgressText");
    if (prog) prog.classList.toggle("hidden", !busy);
    if (progText && busy) progText.textContent = `Procesando ${filename || "cartola"}...`;
  }
}

export async function handlePdfUpload(file, opts = {}) {
  if (!file || isUploadingPdf) return;
  const source = opts.source || "settings";
  isUploadingPdf = true;

  const pwdId = source === "modal" ? "modalPdfPasswordInput" : "pdfPasswordInput";
  const cardIdSel = source === "modal" ? "modalUploadCreditCardSelect" : "uploadCreditCardSelect";
  const baIdSel = source === "modal" ? "modalUploadBankAccountSelect" : "uploadBankAccountSelect";
  const boxId = source === "modal" ? "modalUploadResultBox" : "uploadResultBox";

  const formData = new FormData();
  formData.append("file", file);
  const pwdEl = document.getElementById(pwdId);
  const pwd = pwdEl?.value;
  if (pwd) formData.append("password", pwd);
  const cardId = document.getElementById(cardIdSel)?.value;
  if (cardId) formData.append("credit_card_id", cardId);
  const baId = document.getElementById(baIdSel)?.value;
  if (baId) formData.append("bank_account_id", baId);

  setUploadBusyUI(true, file.name, source);
  try {
    toast(`Procesando ${file.name}...`);
    const res = await api("/api/uploads/pdf", { method: "POST", body: formData });
    if (pwdEl) pwdEl.value = "";

    const box = document.getElementById(boxId);
    const bankNames = {
      falabella: "Banco Falabella",
      banco_chile: "Banco de Chile",
      santander: "Banco Santander",
      bci: "Banco BCI",
    };
    const bankLabel = bankNames[res.bank_id] || res.bank_id || "";
    const accountLabel = res.account_type === "debit_checking" ? "Cuenta Corriente / Débito" : "Tarjeta de Crédito";
    const viewBtnHtml = res.upload_id
      ? `<div class="upload-result-actions"><button type="button" class="btn btn-primary btn-sm btn-view-uploaded-tx" data-upload-id="${res.upload_id}">Ver movimientos cargados →</button></div>`
      : "";
    if (box) {
      box.classList.remove("hidden");
      box.innerHTML = `
        <strong>¡Carga completada!</strong> (${esc(res.filename)}${bankLabel ? ` · ${esc(bankLabel)}` : ""} · ${accountLabel} · Ciclo ${fmtMonth(res.billing_cycle)})<br>
        Leídos: <strong>${res.total_rows}</strong> ·
        Nuevos agregados: <strong style="color:#047857">+${res.inserted_rows}</strong> ·
        Ya existentes omitidos: <strong>${res.skipped_rows}</strong> ·
        Actualizados: <strong>${res.updated_rows || 0}</strong><br>
        ${res.skipped_foreign_currency_rows > 0 ? `<span style="color:#b45309">Advertencia: se omitieron <strong>${res.skipped_foreign_currency_rows}</strong> movimientos en moneda extranjera (USD) para evitar corrupción en CLP.</span><br>` : ""}
        ${res.uncategorized_new > 0 ? `Quedaron <strong>${res.uncategorized_new}</strong> movimientos nuevos sin categorizar.` : "Todos los movimientos nuevos quedaron clasificados."}
        ${viewBtnHtml}
      `;
      box.querySelector(".btn-view-uploaded-tx")?.addEventListener("click", () => {
        if (source === "modal") closeModal("uploadModal");
        drillDownToTransactions({ txType: "all", uploadId: res.upload_id });
      });
    }
    toast(`+${res.inserted_rows} nuevos movimientos importados`);
    if (state.tab === "dashboard") {
      state.dash.month = res.billing_cycle;
      await loadDashboard();
    } else if (state.tab === "settings") {
      await loadSettings();
      await loadDashboard();
    } else {
      await loadDashboard();
    }
  } catch (err) {
    toast(err.message, true);
    const box = document.getElementById(boxId);
    if (box && source === "modal") {
      box.classList.remove("hidden");
      box.innerHTML = `<strong style="color:#be123c">No se pudo procesar la cartola</strong><br>${esc(err.message || "Error inesperado")}`;
    }
  } finally {
    isUploadingPdf = false;
    setUploadBusyUI(false, "", source);
  }
}

export function wireDropzone(zoneId, inputId, opts = {}) {
  const zone = document.getElementById(zoneId);
  const input = document.getElementById(inputId);
  if (!zone || !input) return;
  zone.addEventListener("click", () => {
    if (isUploadingPdf) return;
    input.click();
  });
  input.addEventListener("change", () => {
    if (input.files[0]) handlePdfUpload(input.files[0], opts);
    input.value = "";
  });
  zone.addEventListener("dragover", (e) => {
    e.preventDefault();
    if (!isUploadingPdf) zone.classList.add("dragover");
  });
  zone.addEventListener("dragleave", () => zone.classList.remove("dragover"));
  zone.addEventListener("drop", (e) => {
    e.preventDefault();
    zone.classList.remove("dragover");
    if (!isUploadingPdf && e.dataTransfer.files[0]) handlePdfUpload(e.dataTransfer.files[0], opts);
  });
}

/* ---------------- Upload Detail, Reassign & Rollback ---------------- */

let activeUploadDetail = null;

export async function openUploadDetailModal(uploadId) {
  try {
    const detail = await api(`/api/uploads/${uploadId}`);
    activeUploadDetail = detail;
    renderUploadDetailModal(detail);
    openModal("uploadDetailModal");
  } catch (err) {
    toast(err.message || "Error al cargar detalle de la cartola", true);
  }
}

export function renderUploadDetailModal(detail) {
  document.getElementById("uploadDetailId").value = String(detail.id);
  document.getElementById("uploadDetailTitle").textContent = detail.filename;
  const subParts = [
    detail.account_type === "debit_checking" ? "Cuenta Corriente / Débito" : "Tarjeta de Crédito",
    detail.billing_cycle ? `Ciclo ${fmtMonth(detail.billing_cycle)}` : null,
    detail.uploaded_at ? `Subido ${detail.uploaded_at.slice(0, 10)}` : null,
  ].filter(Boolean);
  document.getElementById("uploadDetailSub").textContent = subParts.join(" · ");

  const cardBadge = detail.credit_card_name
    ? `<span class="card-badge" style="--card-color:${esc(safeColor(detail.credit_card_color, "#ef4444"))}"><span class="card-badge-dot"></span>${esc(detail.credit_card_name)}</span>`
    : detail.bank_account_name
      ? `<span class="card-badge" style="--card-color:${esc(safeColor(detail.bank_account_color, "#0f766e"))}"><span class="card-badge-dot"></span>${esc(detail.bank_account_name)}</span>`
      : detail.account_type === "debit_checking"
        ? `<span class="pill pill-ok">Débito</span>`
        : `<span class="pill pill-info">CMR (sin tarjeta)</span>`;

  document.getElementById("uploadDetailMeta").innerHTML = `
    ${cardBadge}
    ${detail.min_date && detail.max_date ? `<span class="pill">Rango: ${esc(detail.min_date)} → ${esc(detail.max_date)}</span>` : ""}
    ${detail.stored_in_r2 ? `<span class="pill pill-ok">Respaldo PDF en R2</span>` : ""}
  `;

  document.getElementById("uploadDetailKpis").innerHTML = `
    <div class="upload-kpi-box"><span>Leídos PDF</span><strong>${detail.total_rows}</strong></div>
    <div class="upload-kpi-box"><span>Nuevos</span><strong style="color:#047857">+${detail.inserted_rows}</strong></div>
    <div class="upload-kpi-box"><span>Omitidos</span><strong>${detail.skipped_rows}</strong></div>
    <div class="upload-kpi-box"><span>Activos en BD</span><strong>${detail.linked_transactions_count}</strong></div>
    <div class="upload-kpi-box"><span>Total cuota</span><strong>${fmtCLP(detail.total_valor_cuota)}</strong></div>
  `;

  const reassignBox = document.getElementById("uploadReassignBox");
  const cardSel = document.getElementById("uploadReassignCardSelect");
  if (detail.can_reassign_card && (state.creditCards || []).length > 0) {
    reassignBox.classList.remove("hidden");
    cardSel.innerHTML = (state.creditCards || [])
      .map(
        (c) =>
          `<option value="${c.id}" ${c.id === detail.credit_card_id ? "selected" : ""}>${esc(c.name)}${c.last4 ? ` (•••• ${esc(c.last4)})` : ""}</option>`
      )
      .join("");
  } else {
    reassignBox.classList.add("hidden");
  }

  const reassignBaBox = document.getElementById("uploadReassignBankBox");
  const baSel = document.getElementById("uploadReassignBankSelect");
  if (reassignBaBox && baSel) {
    if (detail.can_reassign_bank_account && (state.bankAccounts || []).length > 0) {
      reassignBaBox.classList.remove("hidden");
      baSel.innerHTML = (state.bankAccounts || [])
        .map(
          (a) =>
            `<option value="${a.id}" ${a.id === detail.bank_account_id ? "selected" : ""}>${esc(a.name)}${a.last4 ? ` (•••• ${esc(a.last4)})` : ""}</option>`
        )
        .join("");
    } else {
      reassignBaBox.classList.add("hidden");
    }
  }

  const dlBtn = document.getElementById("uploadDownloadPdfBtn");
  dlBtn.classList.toggle("hidden", !detail.stored_in_r2);

  const txListEl = document.getElementById("uploadDetailTxList");
  if (!detail.transactions || detail.transactions.length === 0) {
    txListEl.innerHTML = `<p style="color:#64748b;font-size:13px;margin:8px 0;">No hay movimientos vinculados actualmente a esta cartola.</p>`;
  } else {
    txListEl.innerHTML = detail.transactions
      .map(
        (tx) => `
        <div class="upload-tx-row">
          <div class="upload-tx-main">
            <span class="upload-tx-date">${esc(tx.purchase_date)}</span>
            <strong class="upload-tx-desc">${esc(tx.description_clean)}</strong>
            ${tx.is_manual_edited ? `<span class="pill pill-warn" title="Editado manualmente">Editado</span>` : ""}
          </div>
          <div class="upload-tx-right">
            <span class="upload-tx-cat">${esc(tx.category_name || "Sin categoría")}</span>
            <strong class="num">${fmtCLP(tx.valor_cuota)}</strong>
          </div>
        </div>
      `
      )
      .join("");
  }

  const impactParts = [
    `Se eliminarán <strong>${detail.linked_transactions_count}</strong> movimiento(s) vinculado(s).`,
  ];
  if (detail.manual_edited_count > 0) {
    impactParts.push(
      `<span class="danger-warning-text">Atención: ${detail.manual_edited_count} movimiento(s) tienen ediciones manuales que se perderán.</span>`
    );
  }
  if (detail.receipts_count > 0) {
    impactParts.push(
      `${detail.receipts_count} comprobante(s) adjunto(s) se conservarán desvinculados.`
    );
  }
  document.getElementById("uploadRollbackImpact").innerHTML = impactParts.join(" ");

  const confirmChk = document.getElementById("uploadRollbackConfirmCheck");
  const rollbackBtn = document.getElementById("uploadRollbackBtn");
  confirmChk.checked = false;
  rollbackBtn.disabled = true;
}

export async function handleUploadCardReassign() {
  const uploadId = Number(document.getElementById("uploadDetailId").value);
  const targetCardId = Number(document.getElementById("uploadReassignCardSelect").value);
  if (!uploadId || !targetCardId) return;
  try {
    const res = await api(`/api/uploads/${uploadId}/credit-card`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ credit_card_id: targetCardId }),
    });
    toast(
      res.updated_transactions > 0
        ? `Tarjeta reasignada a ${res.credit_card_name} (${res.updated_transactions} mov.)`
        : "La cartola ya estaba asociada a esa tarjeta"
    );
    await openUploadDetailModal(uploadId);
    await loadSettings();
    await loadDashboard();
    if (state.tab === "transactions") await loadTransactions();
  } catch (err) {
    toast(err.message || "Error al reasignar tarjeta", true);
  }
}

export async function handleUploadBankAccountReassign() {
  const uploadId = Number(document.getElementById("uploadDetailId").value);
  const targetBaId = Number(document.getElementById("uploadReassignBankSelect").value);
  if (!uploadId || !targetBaId) return;
  try {
    const res = await api(`/api/uploads/${uploadId}/bank-account`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ bank_account_id: targetBaId }),
    });
    toast(
      res.updated_transactions > 0
        ? `Cuenta reasignada a ${res.bank_account_name} (${res.updated_transactions} mov.)`
        : "La cartola ya estaba asociada a esa cuenta"
    );
    await openUploadDetailModal(uploadId);
    await loadSettings();
    await loadDashboard();
    if (state.tab === "transactions") await loadTransactions();
  } catch (err) {
    toast(err.message || "Error al reasignar cuenta bancaria", true);
  }
}

export async function handleUploadRollback() {
  const uploadId = Number(document.getElementById("uploadDetailId").value);
  if (!uploadId) return;
  const needsForce = Boolean(activeUploadDetail && activeUploadDetail.manual_edited_count > 0);
  try {
    const res = await api(`/api/uploads/${uploadId}?force=${needsForce ? "true" : "false"}`, {
      method: "DELETE",
    });
    toast(`Cartola revertida (${res.deleted_transactions} movimientos eliminados)`);
    closeModal("uploadDetailModal");
    await loadSettings();
    await loadDashboard();
    if (state.tab === "transactions") await loadTransactions();
  } catch (err) {
    toast(err.message || "Error al revertir cartola", true);
  }
}

export async function handleUploadDownload() {
  const uploadId = Number(document.getElementById("uploadDetailId").value);
  if (!uploadId) return;
  try {
    const res = await api(`/api/uploads/${uploadId}/download-url`);
    if (res.url) window.open(res.url, "_blank", "noopener");
  } catch (err) {
    toast(err.message || "No se pudo obtener enlace de descarga", true);
  }
}

export function viewUploadTransactions() {
  const uploadId = Number(document.getElementById("uploadDetailId").value);
  if (!uploadId) return;
  closeModal("uploadDetailModal");
  drillDownToTransactions({ txType: "all", uploadId });
}

/* ---------------- Init & Event Wiring ---------------- */
