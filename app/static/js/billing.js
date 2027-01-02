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
  const trialDays = Number(state.billing.trialDays || 0);
  const entitlements = Array.isArray(state.billing.entitlements) ? state.billing.entitlements : [];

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
    if (trialDays > 0) {
      detailsHtml += ` <span class="pill pill-teal">${esc(String(trialDays))} días de prueba gratis</span>`;
    }
    detailsHtml += `<p class="card-sub" style="margin-top:8px;">Estás en el plan gratuito. Mejora a Pro para desbloquear funciones avanzadas.</p>`;
  }

  if (entitlements.length > 0) {
    const rowsHtml = entitlements
      .map((item) => {
        const freeVal = item.free === true ? "✓" : item.free === false ? "—" : esc(String(item.free));
        const proVal = item.pro === true ? "✓" : item.pro === false ? "—" : esc(String(item.pro));
        return `
          <tr>
            <td>${esc(item.label || item.key)}</td>
            <td class="num">${freeVal}</td>
            <td class="num billing-pro-col">${proVal}</td>
          </tr>
        `;
      })
      .join("");
    detailsHtml += `
      <div class="billing-compare-wrap">
        <table class="data-table compact billing-compare-table">
          <thead>
            <tr>
              <th>Funcionalidad</th>
              <th class="num">Gratuito</th>
              <th class="num billing-pro-col">Pro</th>
            </tr>
          </thead>
          <tbody>${rowsHtml}</tbody>
        </table>
      </div>
    `;
  }
  statusEl.innerHTML = detailsHtml;

  const parts = [];
  if (!isPro) {
    const configuredPlans = (state.billing.plans || []).filter((p) => p.configured);
    if (configuredPlans.length > 0) {
      const cardsHtml = configuredPlans
        .map((plan) => {
          const isYearly = plan.interval === "year";
          const ctaLabel = trialDays > 0 && !sub
            ? `Probar ${trialDays} días gratis`
            : (isYearly ? "Elegir Anual" : "Elegir Mensual");
          const priceHtml = plan.display_price
            ? `<div class="billing-plan-price">${esc(plan.display_price)}</div>`
            : "";
          const savingsHtml = plan.savings_pct > 0
            ? `<span class="pill pill-ok billing-savings-badge">Ahorras ${esc(String(plan.savings_pct))}%</span>`
            : "";
          return `
            <div class="billing-plan-card${isYearly ? " is-featured" : ""}">
              <div class="billing-plan-head">
                <strong>${esc(plan.name || (isYearly ? "Pro Anual" : "Pro Mensual"))}</strong>
                ${savingsHtml}
              </div>
              ${priceHtml}
              <button type="button" class="btn btn-primary btn-sm btn-billing-checkout" data-plan="${esc(plan.code)}">${esc(ctaLabel)}</button>
            </div>
          `;
        })
        .join("");
      parts.push(`<div class="billing-plans-grid">${cardsHtml}</div>`);
    }
  }
  if (st?.can_manage_billing) {
    parts.push(
      `<button type="button" class="btn btn-secondary" id="openBillingPortalBtn">Gestionar Suscripción</button>`
    );
  }
  actionsEl.innerHTML = parts.join("");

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
    state.billing.trialDays = Number(cfg.trial_days || 0);
    state.billing.plans = cfg.plans || [];
    state.billing.entitlements = Array.isArray(cfg.entitlements) ? cfg.entitlements : [];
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
