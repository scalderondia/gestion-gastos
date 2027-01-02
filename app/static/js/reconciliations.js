import { loadDashboard } from "./dashboard.js";
import { confirmDialog } from "./dialogs.js";
import { closeModal, openModal } from "./navigation.js";
import { state } from "./state.js";
import { loadTransactions } from "./transactions.js";
import { api, esc, fmtCLP, toast } from "./utils.js";

let currentRecStatus = "suggested";
let currentRecMonth = "";

const ACCOUNT_LABELS = {
  credit_cmr: "CMR Crédito",
  debit_checking: "Débito",
  mercado_pago: "Mercado Pago",
  cash: "Efectivo",
};

export function formatAccountLabel(acct) {
  return ACCOUNT_LABELS[acct] || acct || "Cuenta";
}

function isTxIncome(tx) {
  return Boolean(Number(tx?.is_income)) || tx?.tx_type === "ingreso";
}

export function analyzeManualReconciliationPair(txA, txB) {
  if (!txA || !txB) return null;
  if (txA.id == null || txB.id == null || Number(txA.id) === Number(txB.id)) return null;
  if (txA.categorized_by === "split_parent" || txB.categorized_by === "split_parent") return null;

  const aIsCredit = txA.account_type === "credit_cmr";
  const bIsCredit = txB.account_type === "credit_cmr";

  // Case 1: card_payment (1 non-credit outflow + 1 credit_cmr row)
  if (aIsCredit !== bIsCredit) {
    const debitLeg = aIsCredit ? txB : txA;
    const creditLeg = aIsCredit ? txA : txB;
    if (isTxIncome(debitLeg)) return null;
    return {
      kind: "card_payment",
      source_tx_id: Number(debitLeg.id),
      target_tx_id: Number(creditLeg.id),
    };
  }

  // Case 2: internal_transfer (2 non-credit rows from different accounts with opposite direction)
  if (!aIsCredit && !bIsCredit) {
    const sameType = txA.account_type === txB.account_type;
    const diffCheckingAccounts =
      txA.account_type === "debit_checking" &&
      txA.bank_account_id != null &&
      txB.bank_account_id != null &&
      Number(txA.bank_account_id) !== Number(txB.bank_account_id);
    if (sameType && !diffCheckingAccounts) return null;

    const aInc = isTxIncome(txA);
    const bInc = isTxIncome(txB);
    if (aInc === bInc) return null;

    const source = aInc ? txB : txA;
    const target = aInc ? txA : txB;
    return {
      kind: "internal_transfer",
      source_tx_id: Number(source.id),
      target_tx_id: Number(target.id),
    };
  }

  return null;
}

export async function reconcileSelectedPair(txA, txB) {
  const pair = analyzeManualReconciliationPair(txA, txB);
  if (!pair) {
    toast("Los 2 movimientos seleccionados no son compatibles para conciliación.", true);
    return false;
  }
  const kindLabel = pair.kind === "card_payment" ? "Pago de tarjeta" : "Traspaso propio";
  const confirmed = await confirmDialog({
    title: "Conciliar par manualmente",
    message: `¿Vincular estos 2 movimientos como "${kindLabel}"?`,
    confirmText: "Conciliar",
  });
  if (!confirmed) return false;
  try {
    await api("/api/reconciliations/manual", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(pair),
    });
    toast(`Par conciliado (${kindLabel})`);
    const badgeData = await api("/api/reconciliations?status=suggested").catch(() => null);
    if (badgeData?.items) updatePendingReconciliationsBadge(badgeData.items.length);
    await loadTransactions();
    await loadDashboard();
    return true;
  } catch (err) {
    toast(err.message || "Error al conciliar par", true);
    return false;
  }
}

export function updatePendingReconciliationsBadge(count) {
  const badge = document.getElementById("reconcilePendingBadge");
  if (!badge) return;
  const n = Number(count) || 0;
  if (n > 0) {
    badge.textContent = String(n);
    badge.classList.remove("hidden");
  } else {
    badge.textContent = "0";
    badge.classList.add("hidden");
  }
}

export function renderReconciliationCardHtml(item) {
  const kindLabel = item.kind === "card_payment" ? "Pago de tarjeta" : "Traspaso propio";
  const statusLabel = item.status === "confirmed"
    ? "Confirmado"
    : item.status === "suggested"
      ? "Sugerido"
      : "Rechazado";
  const statusClass = item.status === "confirmed"
    ? "pill-ok"
    : item.status === "suggested"
      ? "pill-warn"
      : "pill-info";

  const srcAmt = fmtCLP(Math.abs(Number(item.source_monto || 0)));
  const tgtRawAmt = item.kind === "card_payment"
    ? Math.abs(Number(item.target_valor_cuota || item.target_monto || 0))
    : Math.abs(Number(item.target_monto || 0));
  const tgtAmt = fmtCLP(tgtRawAmt);

  const actionsHtml = item.status === "suggested"
    ? `
      <button type="button" class="btn btn-primary btn-sm rec-confirm-btn" data-rec-id="${item.id}">Confirmar</button>
      <button type="button" class="btn btn-secondary btn-sm rec-reject-btn" data-rec-id="${item.id}">Rechazar</button>
    `
    : item.status === "confirmed"
      ? `<button type="button" class="btn btn-secondary btn-sm rec-unlink-btn" data-rec-id="${item.id}">Desvincular</button>`
      : item.status === "rejected"
        ? `
          <button type="button" class="btn btn-primary btn-sm rec-confirm-btn" data-rec-id="${item.id}">Confirmar</button>
          <button type="button" class="btn btn-secondary btn-sm rec-restore-btn" data-rec-id="${item.id}">Restaurar</button>
        `
        : "";

  return `
    <div class="rec-pair-card" data-rec-id="${item.id}">
      <div class="rec-pair-header">
        <span class="pill ${statusClass}">${esc(statusLabel)}</span>
        <span class="rec-pair-kind">${esc(kindLabel)} · ${Number(item.confidence || 0)}%</span>
      </div>
      <div class="rec-pair-legs">
        <div class="rec-leg">
          <div class="rec-leg-meta">${esc(formatAccountLabel(item.source_account))} · ${esc(item.source_date)}</div>
          <div class="rec-leg-desc">${esc(item.source_description)}</div>
          <div class="rec-leg-amt is-out">-${esc(srcAmt)}</div>
        </div>
        <div class="rec-arrow" aria-hidden="true">⇄</div>
        <div class="rec-leg">
          <div class="rec-leg-meta">${esc(formatAccountLabel(item.target_account))} · ${esc(item.target_date)}</div>
          <div class="rec-leg-desc">${esc(item.target_description)}</div>
          <div class="rec-leg-amt is-in">+${esc(tgtAmt)}</div>
        </div>
      </div>
      ${actionsHtml ? `<div class="rec-pair-actions">${actionsHtml}</div>` : ""}
    </div>
  `;
}

export async function loadReconciliations(status = currentRecStatus, month = undefined) {
  currentRecStatus = status;
  if (month !== undefined) {
    currentRecMonth = String(month || "").trim();
  } else {
    const monthEl = document.getElementById("reconcileMonthFilter");
    if (monthEl && typeof monthEl.value === "string") {
      currentRecMonth = monthEl.value.trim();
    }
  }
  const listEl = document.getElementById("reconcileList");
  if (!listEl) return;
  listEl.innerHTML = `<p style="color:#64748b;padding:12px 0;">Cargando conciliaciones...</p>`;

  try {
    const qs = new URLSearchParams({ status });
    if (currentRecMonth) qs.set("month", currentRecMonth);
    const data = await api(`/api/reconciliations?${qs}`);
    const items = data.items || [];
    if (status === "suggested" && !currentRecMonth) {
      updatePendingReconciliationsBadge(items.length);
    }
    if (items.length === 0) {
      listEl.innerHTML = `<p style="color:#64748b;padding:12px 0;">No hay pares en estado "${esc(status)}".</p>`;
      return;
    }
    listEl.innerHTML = items.map((item) => renderReconciliationCardHtml(item)).join("");
    listEl.querySelectorAll(".rec-confirm-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await handleRecAction(`/api/reconciliations/${btn.dataset.recId}/confirm`, "POST", "Conciliación confirmada");
      });
    });
    listEl.querySelectorAll(".rec-reject-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await handleRecAction(`/api/reconciliations/${btn.dataset.recId}/reject`, "POST", "Sugerencia rechazada");
      });
    });
    listEl.querySelectorAll(".rec-unlink-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await handleRecAction(`/api/reconciliations/${btn.dataset.recId}?suppress_auto=true`, "DELETE", "Vínculo revertido");
      });
    });
    listEl.querySelectorAll(".rec-restore-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await handleRecAction(`/api/reconciliations/${btn.dataset.recId}?suppress_auto=false`, "DELETE", "Par restaurado");
      });
    });
  } catch (err) {
    listEl.innerHTML = `<p style="color:#be123c;padding:12px 0;">${esc(err.message || "Error al cargar conciliaciones")}</p>`;
  }
}

async function handleRecAction(url, method, okMsg) {
  try {
    await api(url, { method });
    toast(okMsg);
    await loadReconciliations(currentRecStatus);
    if (currentRecMonth) {
      const badgeData = await api("/api/reconciliations?status=suggested").catch(() => null);
      if (badgeData?.items) updatePendingReconciliationsBadge(badgeData.items.length);
    }
    if (state.tab === "transactions") await loadTransactions();
    await loadDashboard();
  } catch (err) {
    toast(err.message || "Error al actualizar conciliación", true);
  }
}

export async function openReconciliationModal() {
  openModal("reconcileModal");
  await loadReconciliations(currentRecStatus);
}

export function initReconciliationPanel() {
  const openBtn = document.getElementById("openReconcileBtn");
  const closeBtn = document.getElementById("closeReconcileModal");
  const runBtn = document.getElementById("runReconcileScanBtn");

  if (openBtn) {
    openBtn.addEventListener("click", () => {
      openReconciliationModal();
    });
  }
  if (closeBtn) {
    closeBtn.addEventListener("click", () => {
      closeModal("reconcileModal");
    });
  }
  if (runBtn) {
    runBtn.addEventListener("click", async () => {
      try {
        const monthVal = document.getElementById("reconcileMonthFilter")?.value?.trim() || "";
        const res = await api("/api/reconciliations/run", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(monthVal ? { month: monthVal } : {}),
        });
        toast(`Escaneo listo: ${res.auto_confirmed} confirmados, ${res.suggested} sugeridos`);
        await loadReconciliations(currentRecStatus, monthVal);
        if (state.tab === "transactions") await loadTransactions();
        await loadDashboard();
      } catch (err) {
        toast(err.message || "Error al buscar coincidencias", true);
      }
    });
  }

  const monthFilterEl = document.getElementById("reconcileMonthFilter");
  if (monthFilterEl) {
    monthFilterEl.addEventListener("change", () => {
      loadReconciliations(currentRecStatus, monthFilterEl.value || "");
    });
  }

  document.querySelectorAll(".rec-filter-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".rec-filter-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      loadReconciliations(btn.dataset.recStatus || "suggested");
    });
  });
}
