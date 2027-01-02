import { confirmDialog } from "./dialogs.js";
import { openModal } from "./navigation.js";
import { syncSubcategorySelect } from "./selects.js";
import { state } from "./state.js";
import { api, beginRequest, esc, fmtCLP, isAbortError, safeColor, toast } from "./utils.js";

export async function loadRules() {
  const { signal, isCurrent, release } = beginRequest("rules");
  let rules, suggRes;
  try {
    [rules, suggRes] = await Promise.all([
      api("/api/rules", { signal }),
      api("/api/rules/suggestions", { signal }),
    ]);
    if (!isCurrent()) return;
  } catch (err) {
    if (isAbortError(err)) return;
    toast(err.message || "Error al cargar diccionario", true);
    return;
  } finally {
    release();
  }
  state.rules = rules;
  renderRuleSuggestions(suggRes?.suggestions || []);
  renderRulesTable();
}

export function renderRuleSuggestions(list) {
  const card = document.getElementById("ruleSuggestionsCard");
  const wrap = document.getElementById("ruleSuggestionsList");
  const subEl = document.getElementById("ruleSuggestionsSub");
  if (!card || !wrap) return;
  if (!list || list.length === 0) {
    card.classList.add("hidden");
    return;
  }
  card.classList.remove("hidden");
  if (subEl) {
    subEl.textContent = `${list.length} comercio(s) clasificados manualmente >= 2 veces con la misma categoría — agrégalos al diccionario en 1 clic`;
  }
  wrap.innerHTML = list
    .map(
      (s, idx) => `
      <div class="top-item" style="padding:8px 10px;">
        <div style="min-width:0;">
          <div class="top-item-title"><code>${esc(s.pattern)}</code> <span class="pill pill-info" style="font-size:10.5px;">${s.count}x manual</span></div>
          <div class="top-item-meta">
            ${s.category_name ? `<span class="dot" style="background:${safeColor(s.category_color)}"></span> <strong>${esc(s.category_name)}</strong>${s.subcategory_name ? ` / ${esc(s.subcategory_name)}` : ""}` : `Tipo: <strong>${esc(s.tx_type)}</strong>${s.third_party_name ? ` (${esc(s.third_party_name)})` : ""}`}
            · Total ${fmtCLP(s.total_amount)}
          </div>
        </div>
        <button type="button" class="btn btn-primary btn-sm btn-accept-sugg" data-sugg-idx="${idx}" style="white-space:nowrap;">+ Crear regla</button>
      </div>
    `
    )
    .join("");

  wrap.querySelectorAll(".btn-accept-sugg").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const s = list[Number(btn.dataset.suggIdx)];
      if (!s) return;
      btn.disabled = true;
      try {
        await api("/api/rules", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            pattern: s.pattern,
            match_type: "contains",
            tx_type: s.tx_type,
            category_id: s.category_id,
            subcategory_id: s.subcategory_id,
            third_party_name: s.third_party_name,
            priority: 35,
            apply_now: true,
          }),
        });
        toast(`Regla creada para "${s.pattern}"`);
        loadRules();
      } catch (err) {
        toast(err.message || "Error al crear regla", true);
        btn.disabled = false;
      }
    });
  });
}

export function renderRulesTable() {
  const q = (document.getElementById("ruleSearchInput").value || "").toLowerCase().trim();
  const list = q
    ? state.rules.filter(
        (r) =>
          r.pattern.toLowerCase().includes(q) ||
          (r.category_name || "").toLowerCase().includes(q) ||
          (r.third_party_name || "").toLowerCase().includes(q)
      )
    : state.rules;

  document.getElementById("rulesCountLine").textContent = `${list.length} regla(s)`;
  const tbody = document.getElementById("rulesTableBody");
  tbody.innerHTML = list
    .map((r) => {
      let rangeTxt = "-";
      if (r.min_amount != null && r.max_amount != null) {
        rangeTxt = `${fmtCLP(r.min_amount)} – ${fmtCLP(r.max_amount)}`;
      } else if (r.min_amount != null) {
        rangeTxt = `≥ ${fmtCLP(r.min_amount)}`;
      } else if (r.max_amount != null) {
        rangeTxt = `≤ ${fmtCLP(r.max_amount)}`;
      }
      return `
      <tr>
        <td data-label="Patrón"><code>${esc(r.pattern)}</code></td>
        <td data-label="Coincidencia">${esc(r.match_type)}</td>
        <td data-label="Tipo"><span class="pill ${r.tx_type === "terceros" || r.tx_type === "pago_anticipado" ? "pill-teal" : r.tx_type === "pago_tarjeta" ? "pill-warn" : "pill-info"}">${esc(r.tx_type)}</span>${r.exclude_from_summary ? ` <span class="pill pill-over" title="Ignorada en el resumen">Ignorada</span>` : ""}</td>
        <td data-label="Categoría">${r.category_name ? `<span class="dot" style="background:${safeColor(r.category_color)}"></span> ${esc(r.category_name)}` : "-"}</td>
        <td data-label="Subcategoría / Tercero">${esc(r.third_party_name || r.subcategory_name || "-")}</td>
        <td data-label="Rango $" style="white-space:nowrap;font-size:12px;color:#475569">${rangeTxt}</td>
        <td class="num" data-label="Prioridad">${r.priority}</td>
        <td class="col-actions" style="white-space:nowrap">
          <button class="btn btn-secondary btn-sm" data-edit-rule="${r.id}" title="Editar regla">Editar</button>
          <button class="btn-danger-ghost" data-del-rule="${r.id}" title="Eliminar regla">✕</button>
        </td>
      </tr>
    `;
    })
    .join("");

  tbody.querySelectorAll("[data-edit-rule]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const rule = state.rules.find((r) => String(r.id) === String(btn.dataset.editRule));
      if (rule) openEditRuleModal(rule);
    });
  });

  tbody.querySelectorAll("[data-del-rule]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const rule = state.rules.find((r) => String(r.id) === String(btn.dataset.delRule));
      const label = rule?.pattern ? `"${rule.pattern}"` : "esta regla";
      const confirmed = await confirmDialog({
        title: "Eliminar regla",
        message: `¿Eliminar ${label} del diccionario? Los movimientos ya clasificados no cambiarán.`,
        confirmText: "Eliminar",
        danger: true,
      });
      if (!confirmed) return;
      await api(`/api/rules/${btn.dataset.delRule}`, { method: "DELETE" });
      toast("Regla eliminada");
      loadRules();
    });
  });
}

export function toggleEditRuleFields() {
  const t = document.getElementById("editRuleTxType").value;
  const showCats = t === "gasto" || t === "ingreso" || t === "transferencia";
  document.getElementById("editRuleCatFields").classList.toggle("hidden", !showCats);
  document.getElementById("editRuleThirdPartyWrap").classList.toggle("hidden", t !== "terceros");
}

export function openEditRuleModal(rule) {
  document.getElementById("editRuleId").value = rule.id;
  document.getElementById("editRulePattern").value = rule.pattern || "";
  document.getElementById("editRuleMatchType").value = rule.match_type || "contains";
  document.getElementById("editRuleTxType").value = rule.tx_type || "gasto";
  document.getElementById("editRuleCategory").value = rule.category_id ? String(rule.category_id) : "";
  syncSubcategorySelect("editRuleCategory", "editRuleSubcategory", rule.subcategory_id || "");
  document.getElementById("editRuleThirdParty").value = rule.third_party_name || "";
  document.getElementById("editRuleMinAmount").value = rule.min_amount != null ? String(rule.min_amount) : "";
  document.getElementById("editRuleMaxAmount").value = rule.max_amount != null ? String(rule.max_amount) : "";
  document.getElementById("editRulePriority").value = rule.priority ?? 30;
  document.getElementById("editRuleTitular").value = rule.titular_filter || "all";
  const exclEl = document.getElementById("editRuleExcludeSummary");
  if (exclEl) exclEl.checked = Boolean(rule.exclude_from_summary);
  toggleEditRuleFields();
  openModal("editRuleModal");
}

/* ---------------- Settings, Upload & Categories ---------------- */
