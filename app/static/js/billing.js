import { state } from "./state.js";
import { api, esc, toast } from "./utils.js";

const STATUS_LABELS = {
  active: { text: "Activa", cls: "pill-ok" },
  trialing: { text: "En prueba", cls: "pill-info" },
  past_due: { text: "Pago pendiente", cls: "pill-warn" },
  canceled: { text: "Cancelada", cls: "pill-warn" },
  unpaid: { text: "Impaga", cls: "pill-warn" },
  incomplete: { text: "Incompleta", cls: "pill-warn" },
  incomplete_expired: { text: "Expirada", cls: "pill-warn" },
  paused: { text: "Pausada", cls: "pill-warn" },
};

function fmtDateIso(isoStr) {
  if (!isoStr) return "--";
  const d = new Date(isoStr);
  if (Number.isNaN(d.getTime())) return String(isoStr).slice(0, 10);
  return d.toLocaleDateString("es-CL", { year: "numeric", month: "short", day: "numeric" });
}

export function renderBillingCard() {
  const card = document.getElementById("billingSettingsCard");
  if (!card) return;

  if (!state.billing.enabled || !state.auth?.user) {
    card.classList.add("hidden");
    return;
  }

  card.classList.remove("hidden");
  const statusEl = document.getElementById("billingStatusSummary");
  const actionsEl = document.getElementById("billingActions");
  if (!statusEl || !actionsEl) return;

  const st = state.billing.status;
  const sub = st?.subscription;
  const isPro = Boolean(st?.is_pro);
  const tierLabel = isPro ? "Plan Pro" : "Plan Gratuito";
  const tierPill = isPro ? "pill-ok" : "pill-info";

  let detailsHtml = `<span class="pill ${tierPill}">${esc(tierLabel)}</span>`;
  if (sub) {
    const meta = STATUS_LABELS[sub.status] || { text: sub.status, cls: "pill-info" };
    detailsHtml += ` <span class="pill ${meta.cls}">${esc(meta.text)}</span>`;
    if (sub.cancel_at_period_end) {
      detailsHtml += ` <span class="pill pill-warn">Cancela al final del período</span>`;
    }
    const planLabel = sub.plan_code === "pro_yearly" ? "Anual" : sub.plan_code === "pro_monthly" ? "Mensual" : sub.plan_code;
    const dateLabel = sub.cancel_at_period_end ? "Finaliza el" : "Renueva el";
    detailsHtml += `<p class="card-sub" style="margin-top:8px;">Plan: <strong>${esc(planLabel)}</strong>`;
    if (sub.current_period_end) {
      detailsHtml += ` · ${dateLabel} <strong>${esc(fmtDateIso(sub.current_period_end))}</strong>`;
    }
    detailsHtml += `</p>`;
  } else {
    detailsHtml += `<p class="card-sub" style="margin-top:8px;">Estás en el plan gratuito. Mejora a Pro para desbloquear funciones avanzadas.</p>`;
  }
  statusEl.innerHTML = detailsHtml;

  const buttons = [];
  if (!isPro) {
    for (const plan of state.billing.plans || []) {
      if (!plan.configured) continue;
      const label = plan.interval === "year" ? "Suscribirse Anual" : "Suscribirse Mensual";
      buttons.push(
        `<button type="button" class="btn btn-primary btn-billing-checkout" data-plan="${esc(plan.code)}">${esc(label)}</button>`
      );
    }
  }
  if (st?.can_manage_billing) {
    buttons.push(
      `<button type="button" class="btn btn-secondary" id="openBillingPortalBtn">Gestionar Suscripción</button>`
    );
  }
  actionsEl.innerHTML = buttons.join("");

  actionsEl.querySelectorAll(".btn-billing-checkout").forEach((btn) => {
    btn.addEventListener("click", () => startCheckout(btn.dataset.plan));
  });
  document.getElementById("openBillingPortalBtn")?.addEventListener("click", openBillingPortal);
}

export async function loadBillingSection() {
  const card = document.getElementById("billingSettingsCard");
  if (!card) return;
  try {
    const cfg = await api("/api/billing/config");
    state.billing.enabled = Boolean(cfg.billing_enabled);
    state.billing.plans = cfg.plans || [];
    if (!state.billing.enabled || !state.auth?.user) {
      state.billing.status = null;
      renderBillingCard();
      return;
    }
    state.billing.status = await api("/api/billing/status");
    renderBillingCard();
  } catch (err) {
    card.classList.add("hidden");
  }
}

export async function startCheckout(planCode) {
  try {
    const res = await api("/api/billing/checkout-session", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ plan_code: planCode }),
    });
    if (res?.checkout_url) {
      window.location.assign(res.checkout_url);
    }
  } catch (err) {
    toast(err.message || "Error al iniciar suscripción", true);
  }
}

export async function openBillingPortal() {
  try {
    const res = await api("/api/billing/portal-session", { method: "POST" });
    if (res?.portal_url) {
      window.location.assign(res.portal_url);
    }
  } catch (err) {
    toast(err.message || "Error al abrir portal de facturación", true);
  }
}

export async function handleBillingReturnQueryParams() {
  if (typeof window === "undefined" || !window.location?.search) return;
  const params = new URLSearchParams(window.location.search);
  const billingParam = params.get("billing");
  if (!billingParam) return;

  if (billingParam === "success") {
    toast("¡Suscripción activada! Actualizando estado...");
    await loadBillingSection();
  } else if (billingParam === "canceled") {
    toast("Proceso de suscripción cancelado");
  }

  params.delete("billing");
  params.delete("session_id");
  const nextQuery = params.toString();
  const nextUrl = `${window.location.pathname}${nextQuery ? `?${nextQuery}` : ""}${window.location.hash || ""}`;
  window.history.replaceState(window.history.state, "", nextUrl);
}
