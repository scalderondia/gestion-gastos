import { renderHistoryChartFiltered } from "./history.js";
import { drillDownToTransactions } from "./navigation.js";
import { MONTH_SHORT, readPref, state, writePref } from "./state.js";
import { esc, fmtCLP, fmtMonth, fmtShortCLP, hideTooltip, safeColor, showTooltip } from "./utils.js";

export const SUBCAT_CHART_PALETTE = [
  "#4f46e5", "#059669", "#e11d48", "#d97706", "#0284c7",
  "#7c3aed", "#0d9488", "#ea580c", "#db2777", "#65a30d",
  "#6366f1", "#64748b",
];

export function getMatrixSeriesContext(matrix) {
  const rows = matrix?.rows || [];
  const subCatKey = state.dash.matrixSubcatCategory || "all";
  if (subCatKey !== "all") {
    const parentRow = rows.find((r) => r.category_id != null && String(r.category_id) === subCatKey);
    const subs = parentRow?.subcategories || [];
    if (parentRow && subs.length > 0) {
      const items = subs.map((s, idx) => ({
        key: s.subcategory_id == null ? "sub:none" : `sub:${s.subcategory_id}`,
        catKey: String(parentRow.category_id),
        subId: s.subcategory_id == null ? "" : String(s.subcategory_id),
        name: s.name,
        fullName: `${parentRow.name} › ${s.name}`,
        color: SUBCAT_CHART_PALETTE[idx % SUBCAT_CHART_PALETTE.length],
        by_month: s.by_month || {},
        avg: s.avg || 0,
        total: s.total || 0,
        isUncat: false,
      }));
      return { isSubMode: true, parentRow, items };
    }
  }
  const items = rows.map((r) => ({
    key: r.category_id == null ? "none" : String(r.category_id),
    catKey: r.category_id == null ? "none" : String(r.category_id),
    subId: "",
    name: r.name,
    fullName: r.name,
    color: r.color,
    by_month: r.by_month || {},
    avg: r.avg || 0,
    total: r.total || 0,
    isUncat: r.category_id == null,
  }));
  return { isSubMode: false, parentRow: null, items };
}

export function getDefaultActiveMatrixKeys(items) {
  const real = items.filter((it) => !it.isUncat && it.total > 0);
  const pick = (real.length > 0 ? real : items).slice(0, 5);
  return new Set(pick.map((it) => it.key));
}

export function ensureActiveMatrixSeries(ctx) {
  const prop = ctx.isSubMode ? "activeMatrixSubs" : "activeMatrixCats";
  const validKeys = new Set(ctx.items.map((it) => it.key));
  if (!state.dash[prop]) {
    state.dash[prop] = getDefaultActiveMatrixKeys(ctx.items);
    return state.dash[prop];
  }
  for (const k of [...state.dash[prop]]) {
    if (!validKeys.has(k)) state.dash[prop].delete(k);
  }
  if (state.dash[prop].size === 0 && ctx.items.length > 0) {
    state.dash[prop] = getDefaultActiveMatrixKeys(ctx.items);
  }
  return state.dash[prop];
}

export function renderMatrixLegendChips(matrix, selectedMonth) {
  const chipsEl = document.getElementById("matrixLegendChips");
  if (!chipsEl) return;
  const ctx = getMatrixSeriesContext(matrix);
  if (state.dash.matrixView === "table" || ctx.items.length === 0) {
    chipsEl.classList.add("hidden");
    chipsEl.innerHTML = "";
    return;
  }
  chipsEl.classList.remove("hidden");
  const activeSet = ensureActiveMatrixSeries(ctx);

  const chipsHtml = ctx.items
    .map((it) => {
      const isOn = activeSet.has(it.key);
      return `
        <button type="button" class="cat-chip-toggle ${isOn ? "active" : "inactive"}" data-series-key="${esc(it.key)}" style="--chip-color:${safeColor(it.color)}" title="Clic para mostrar/ocultar ${esc(it.name)}">
          <span class="dot" style="background:${safeColor(it.color)}"></span>
          <span>${esc(it.name)}</span>
          <span class="cat-chip-avg">${fmtShortCLP(it.avg)}</span>
        </button>
      `;
    })
    .join("");

  chipsEl.innerHTML = `${chipsHtml}
    <button type="button" class="chip-quick-btn" id="matrixTop5Btn">Top 5</button>
    <button type="button" class="chip-quick-btn" id="matrixAllBtn">Todas</button>
  `;

  const prop = ctx.isSubMode ? "activeMatrixSubs" : "activeMatrixCats";
  chipsEl.querySelectorAll(".cat-chip-toggle").forEach((btn) => {
    btn.addEventListener("click", () => {
      const key = btn.dataset.seriesKey;
      const set = state.dash[prop];
      if (set.has(key)) {
        if (set.size > 1) set.delete(key);
      } else {
        set.add(key);
      }
      renderCategoryMatrix(matrix, selectedMonth);
    });
  });

  document.getElementById("matrixTop5Btn")?.addEventListener("click", () => {
    state.dash[prop] = getDefaultActiveMatrixKeys(ctx.items);
    renderCategoryMatrix(matrix, selectedMonth);
  });
  document.getElementById("matrixAllBtn")?.addEventListener("click", () => {
    const nonUncat = ctx.items.filter((it) => !it.isUncat);
    state.dash[prop] = new Set((nonUncat.length > 0 ? nonUncat : ctx.items).map((it) => it.key));
    renderCategoryMatrix(matrix, selectedMonth);
  });
}

export function renderMatrixLineChart(matrix, selectedMonth) {
  const wrap = document.getElementById("categoryMatrixContainer");
  const subEl = document.getElementById("categoryMatrixSub");
  const months = matrix?.months || [];
  const ctx = getMatrixSeriesContext(matrix);
  const activeSet = ensureActiveMatrixSeries(ctx);
  const activeRows = ctx.items.filter((it) => activeSet.has(it.key));

  if (subEl) {
    if (ctx.isSubMode) {
      subEl.textContent = activeRows.length === 1
        ? `${activeRows[0].fullName} · Promedio ${fmtCLP(activeRows[0].avg)} / mes · Toca un punto para ver movimientos`
        : `Subcategorías de ${ctx.parentRow.name} (${activeRows.length} activas) · Activa/desactiva chips o toca un punto para ver movimientos`;
    } else {
      subEl.textContent = activeRows.length === 1
        ? `${activeRows[0].name} · Promedio ${fmtCLP(activeRows[0].avg)} / mes · Toca un punto para ver movimientos`
        : `Tendencia mensual (${activeRows.length} categorías activas) · Activa/desactiva chips o toca un punto para ver movimientos`;
    }
  }

  const w = 760;
  const h = 275;
  const padL = 62;
  const padR = 26;
  const padT = 22;
  const padB = 34;
  const chartW = w - padL - padR;
  const chartH = h - padT - padB;

  const singleAvg = activeRows.length === 1 && activeRows[0].avg > 0 ? activeRows[0].avg : 0;
  const allVals = activeRows.flatMap((r) => months.map((m) => r.by_month[m] || 0));
  const maxVal = Math.max(singleAvg, ...allVals, 1) * 1.14;

  const xFor = (i) => (months.length === 1 ? padL + chartW / 2 : padL + (i / (months.length - 1)) * chartW);
  const yFor = (val) => padT + chartH * (1 - Math.max(val, 0) / maxVal);
  const fmtShortM = (ym) => {
    const [y, m] = ym.split("-");
    return `${MONTH_SHORT[Number(m)] || m} ${y.slice(2)}`;
  };

  const gridLines = [0, 0.25, 0.5, 0.75, 1].map((t) => {
    const y = padT + chartH * (1 - t);
    const val = Math.round(maxVal * t);
    return `
      <line x1="${padL}" y1="${y}" x2="${w - padR}" y2="${y}" stroke="var(--chart-grid)" stroke-width="1" />
      <text x="${padL - 8}" y="${y + 4}" text-anchor="end" font-size="10.5" fill="var(--chart-label)">${val >= 1000000 ? (val / 1000000).toFixed(1) + "M" : Math.round(val / 1000) + "k"}</text>
    `;
  }).join("");

  const xLabels = months.map((m, i) => {
    const x = xFor(i);
    const isSel = m === selectedMonth;
    const band = isSel
      ? `<rect x="${x - 24}" y="${padT}" width="48" height="${chartH}" rx="6" fill="var(--chart-highlight)" />`
      : "";
    return `${band}<text x="${x}" y="${h - 10}" text-anchor="middle" font-size="10.5" font-weight="${isSel ? "700" : "500"}" fill="${isSel ? "var(--primary)" : "var(--chart-label)"}">${fmtShortM(m)}</text>`;
  }).join("");

  let avgLine = "";
  if (singleAvg > 0) {
    const ay = yFor(singleAvg);
    avgLine = `
      <line x1="${padL}" y1="${ay}" x2="${w - padR}" y2="${ay}" stroke="var(--chart-label)" stroke-dasharray="5 4" stroke-width="1.5" />
      <text x="${w - padR}" y="${ay - 5}" text-anchor="end" font-size="10" fill="var(--chart-label-strong)" font-weight="700">Prom. ${fmtCLP(singleAvg)}</text>
    `;
  }

  const seriesSvg = activeRows.map((r) => {
    const pts = months.map((m, i) => `${xFor(i).toFixed(1)},${yFor(r.by_month[m] || 0).toFixed(1)}`).join(" ");
    const line = months.length > 1
      ? `<polyline fill="none" stroke="${safeColor(r.color)}" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round" points="${pts}" />`
      : "";
    const dots = months.map((m, i) => {
      const val = r.by_month[m] || 0;
      const cx = xFor(i).toFixed(1);
      const cy = yFor(val).toFixed(1);
      return `
        <g class="matrix-pt" data-ym="${esc(m)}" data-month="${esc(fmtMonth(m))}" data-cat-key="${esc(r.catKey)}" data-sub-id="${esc(r.subId)}" data-cat-name="${esc(r.fullName)}" data-val="${val}" data-avg="${r.avg}" style="cursor:pointer">
          <circle cx="${cx}" cy="${cy}" r="10" fill="transparent" />
          <circle cx="${cx}" cy="${cy}" r="${val > 0 ? 4.8 : 3.2}" fill="${safeColor(r.color)}" stroke="var(--chart-stroke-contrast)" stroke-width="2" />
        </g>
      `;
    }).join("");
    return `${line}${dots}`;
  }).join("");

  wrap.className = "chart-wrap";
  wrap.innerHTML = `
    <svg class="chart-svg chart-svg-wide" viewBox="0 0 ${w} ${h}" style="width:100%;height:auto;max-height:310px;">
      ${xLabels}
      ${gridLines}
      ${avgLine}
      ${seriesSvg}
    </svg>
  `;

  wrap.querySelectorAll(".matrix-pt").forEach((pt) => {
    pt.addEventListener("mousemove", (e) => {
      showTooltip(
        e,
        `<strong>${esc(pt.dataset.catName)} · ${esc(pt.dataset.month)}</strong><br>Gasto: <strong>${fmtCLP(pt.dataset.val)}</strong><br>Prom. histórico: ${fmtCLP(pt.dataset.avg)}<br><span style="color:#94a3b8">Clic para ver movimientos</span>`
      );
    });
    pt.addEventListener("mouseleave", hideTooltip);
    pt.addEventListener("click", () => {
      hideTooltip();
      const catKey = pt.dataset.catKey;
      drillDownToTransactions({
        month: pt.dataset.ym,
        txType: "gasto",
        categoryId: catKey,
        subcategoryId: pt.dataset.subId || "",
        onlyUncat: catKey === "none",
      });
    });
  });
}

export function renderMatrixStackedChart(matrix, selectedMonth) {
  const wrap = document.getElementById("categoryMatrixContainer");
  const subEl = document.getElementById("categoryMatrixSub");
  const months = matrix?.months || [];
  const ctx = getMatrixSeriesContext(matrix);
  const activeSet = ensureActiveMatrixSeries(ctx);
  const activeRows = ctx.items.filter((it) => activeSet.has(it.key));

  if (subEl) {
    subEl.textContent = ctx.isSubMode
      ? `Composición apilada de ${ctx.parentRow.name} (${activeRows.length} subcategorías activas) · Toca cualquier bloque para ver sus movimientos`
      : `Composición mensual apilada (${activeRows.length} categorías activas) · Toca cualquier bloque para ver sus movimientos`;
  }

  const w = 760;
  const h = 280;
  const padL = 62;
  const padR = 20;
  const padT = 26;
  const padB = 34;
  const chartW = w - padL - padR;
  const chartH = h - padT - padB;

  const stackTotals = months.map((m) =>
    activeRows.reduce((acc, r) => acc + Math.max(r.by_month[m] || 0, 0), 0)
  );
  const maxVal = Math.max(...stackTotals, 1) * 1.15;
  const step = chartW / months.length;
  const barW = Math.min(54, step * 0.56);
  const fmtShortM = (ym) => {
    const [y, m] = ym.split("-");
    return `${MONTH_SHORT[Number(m)] || m} ${y.slice(2)}`;
  };

  const gridLines = [0, 0.25, 0.5, 0.75, 1].map((t) => {
    const y = padT + chartH * (1 - t);
    const val = Math.round(maxVal * t);
    return `
      <line x1="${padL}" y1="${y}" x2="${w - padR}" y2="${y}" stroke="var(--chart-grid)" stroke-width="1" />
      <text x="${padL - 8}" y="${y + 4}" text-anchor="end" font-size="10.5" fill="var(--chart-label)">${val >= 1000000 ? (val / 1000000).toFixed(1) + "M" : Math.round(val / 1000) + "k"}</text>
    `;
  }).join("");

  const barsSvg = months.map((m, idx) => {
    const x = padL + idx * step + (step - barW) / 2;
    const mTotal = stackTotals[idx];
    const isSel = m === selectedMonth;
    let curY = padT + chartH;

    const segs = [...activeRows].reverse().map((r) => {
      const val = Math.max(r.by_month[m] || 0, 0);
      if (val <= 0) return "";
      const segH = (val / maxVal) * chartH;
      curY -= segH;
      const pct = mTotal > 0 ? Math.round((val / mTotal) * 100) : 0;
      return `<rect class="matrix-seg" x="${x.toFixed(1)}" y="${curY.toFixed(1)}" width="${barW.toFixed(1)}" height="${Math.max(segH, 1.5).toFixed(1)}" rx="2" fill="${safeColor(r.color)}" stroke="var(--chart-stroke-contrast)" stroke-width="1" data-ym="${esc(m)}" data-month="${esc(fmtMonth(m))}" data-cat-key="${esc(r.catKey)}" data-sub-id="${esc(r.subId)}" data-cat-name="${esc(r.fullName)}" data-val="${val}" data-pct="${pct}" style="cursor:pointer" />`;
    }).join("");

    const topLbl = mTotal > 0
      ? `<text x="${(x + barW / 2).toFixed(1)}" y="${(curY - 6).toFixed(1)}" text-anchor="middle" font-size="10" font-weight="700" fill="var(--chart-label-strong)">${fmtShortCLP(mTotal)}</text>`
      : "";
    const mLbl = `<text x="${(x + barW / 2).toFixed(1)}" y="${h - 10}" text-anchor="middle" font-size="10.5" font-weight="${isSel ? "700" : "500"}" fill="${isSel ? "var(--primary)" : "var(--chart-label)"}">${fmtShortM(m)}</text>`;
    return `${segs}${topLbl}${mLbl}`;
  }).join("");

  wrap.className = "chart-wrap";
  wrap.innerHTML = `
    <svg class="chart-svg chart-svg-wide" viewBox="0 0 ${w} ${h}" style="width:100%;height:auto;max-height:310px;">
      ${gridLines}
      ${barsSvg}
    </svg>
  `;

  wrap.querySelectorAll(".matrix-seg").forEach((seg) => {
    seg.addEventListener("mousemove", (e) => {
      showTooltip(
        e,
        `<strong>${esc(seg.dataset.catName)} · ${esc(seg.dataset.month)}</strong><br>Monto: <strong>${fmtCLP(seg.dataset.val)}</strong> (${esc(seg.dataset.pct)}% del total mostrado)<br><span style="color:#94a3b8">Clic para ver movimientos</span>`
      );
    });
    seg.addEventListener("mouseleave", hideTooltip);
    seg.addEventListener("click", () => {
      hideTooltip();
      const catKey = seg.dataset.catKey;
      drillDownToTransactions({
        month: seg.dataset.ym,
        txType: "gasto",
        categoryId: catKey,
        subcategoryId: seg.dataset.subId || "",
        onlyUncat: catKey === "none",
      });
    });
  });
}

export function computeMedian(values) {
  if (!Array.isArray(values) || values.length === 0) return 0;
  const sorted = values.map((v) => Number(v) || 0).sort((a, b) => a - b);
  const mid = Math.floor(sorted.length / 2);
  return sorted.length % 2 === 0
    ? Math.round((sorted[mid - 1] + sorted[mid]) / 2)
    : Math.round(sorted[mid]);
}

export function computeCategoryAvgSummary(matrix, { noInst = false, activeCatKeys = null } = {}) {
  const closedMonths = matrix?.closed_months || matrix?.months || [];
  const allRows = matrix?.rows || [];

  const availableRows = allRows
    .map((r) => {
      const catKey = r.category_id == null ? "none" : String(r.category_id);
      const monthMap = noInst ? (r.by_month_no_installments || r.by_month || {}) : (r.by_month || {});
      const closedVals = closedMonths.map((m) => Number(monthMap[m] ?? 0));
      const avgVal = noInst ? (r.avg_no_installments ?? r.avg ?? 0) : (r.avg ?? 0);
      const medianVal = noInst
        ? (r.median_no_installments ?? computeMedian(closedVals))
        : (r.median ?? computeMedian(closedVals));
      const minVal = noInst ? (r.min_month_no_installments ?? r.min_month ?? 0) : (r.min_month ?? 0);
      const maxVal = noInst ? (r.max_month_no_installments ?? r.max_month ?? 0) : (r.max_month ?? 0);
      return {
        ...r,
        _catKey: catKey,
        _monthMap: monthMap,
        _avg: avgVal,
        _median: medianVal,
        _min: minVal,
        _max: maxVal,
      };
    })
    .filter((r) => r._avg !== 0)
    .sort((a, b) => b._avg - a._avg);

  const isFiltered = activeCatKeys instanceof Set;
  const activeRows = isFiltered
    ? availableRows.filter((r) => activeCatKeys.has(r._catKey))
    : availableRows;

  const allSelected = !isFiltered || activeRows.length === availableRows.length;
  const nClosed = Math.max(closedMonths.length, 1);

  let avgTotal = 0;
  let medianTotal = 0;
  let closedAccumTotal = 0;

  if (activeRows.length > 0) {
    if (allSelected) {
      avgTotal = noInst ? (matrix.avg_total_no_installments ?? matrix.avg_total ?? 0) : (matrix.avg_total ?? 0);
      if (avgTotal === 0) {
        avgTotal = activeRows.reduce((acc, r) => acc + r._avg, 0);
      }
      const backendMedian = noInst
        ? (matrix.median_total_no_installments ?? matrix.median_total)
        : matrix.median_total;
      if (backendMedian != null) {
        medianTotal = backendMedian;
      } else {
        const perMonth = closedMonths.map((m) =>
          activeRows.reduce((acc, r) => acc + Number(r._monthMap[m] ?? 0), 0)
        );
        medianTotal = computeMedian(perMonth);
      }
      closedAccumTotal = avgTotal * closedMonths.length;
    } else {
      const perMonth = closedMonths.map((m) =>
        activeRows.reduce((acc, r) => acc + Number(r._monthMap[m] ?? 0), 0)
      );
      closedAccumTotal = perMonth.reduce((acc, v) => acc + v, 0);
      const hasMonthMaps = activeRows.some((r) => Object.keys(r._monthMap || {}).length > 0);
      avgTotal = hasMonthMaps
        ? Math.round(closedAccumTotal / nClosed)
        : activeRows.reduce((acc, r) => acc + r._avg, 0);
      if (!hasMonthMaps) closedAccumTotal = avgTotal * closedMonths.length;
      medianTotal = hasMonthMaps ? computeMedian(perMonth) : 0;
    }
  }

  const sortedRows = activeRows.map((r) => ({
    ...r,
    _share: avgTotal > 0 ? (r._avg / avgTotal) * 100 : 0,
  }));

  return {
    closedMonths,
    availableRows,
    sortedRows,
    avgTotal,
    medianTotal,
    closedAccumTotal,
    topCat: sortedRows[0] || null,
  };
}

export function renderCategoryAverages(matrix) {
  const container = document.getElementById("categoryAvgContainer");
  const summaryEl = document.getElementById("categoryAvgSummary");
  const subEl = document.getElementById("categoryAvgSub");
  const filterBarEl = document.getElementById("categoryAvgFilterBar");
  if (!container) return;

  const closedMonths = matrix?.closed_months || matrix?.months || [];
  const allRows = matrix?.rows || [];
  if (closedMonths.length === 0 || allRows.length === 0) {
    if (subEl && closedMonths.length === 0) {
      subEl.textContent = "Selecciona al menos un mes arriba para calcular el promedio.";
    }
    if (filterBarEl) filterBarEl.innerHTML = "";
    if (summaryEl) summaryEl.innerHTML = "";
    container.innerHTML = closedMonths.length === 0
      ? `<p class="card-sub">Selecciona al menos un mes elegible arriba para calcular promedios.</p>`
      : `<p class="card-sub">No hay gastos registrados en los meses seleccionados.</p>`;
    return;
  }

  const noInst = state.dash.avgMode === "no_inst";
  const fmtShortM = (ym) => {
    const [y, m] = ym.split("-");
    return `${MONTH_SHORT[Number(m)] || m} ${y.slice(2)}`;
  };
  const rangeStr = closedMonths.length === 1
    ? fmtShortM(closedMonths[0])
    : `${fmtShortM(closedMonths[0])} – ${fmtShortM(closedMonths[closedMonths.length - 1])}`;

  if (subEl) {
    const modeTxt = noInst ? "Solo compras en 1 cuota / débito" : "Incluye compras en cuotas";
    subEl.textContent = `${closedMonths.length} meses cerrados (${rangeStr}) · ${modeTxt} · Filtra categorías o haz clic para ver subcategorías`;
  }

  if (state.dash.avgActiveCats === null) {
    const savedRaw = readPref("avg_active_cats", null);
    if (savedRaw) {
      try {
        const parsed = JSON.parse(savedRaw);
        if (Array.isArray(parsed)) {
          state.dash.avgActiveCats = new Set(parsed.map(String));
        }
      } catch {
        state.dash.avgActiveCats = null;
      }
    }
  }

  const initialSummary = computeCategoryAvgSummary(matrix, { noInst, activeCatKeys: null });
  const validKeys = new Set(initialSummary.availableRows.map((r) => r._catKey));
  if (state.dash.avgActiveCats instanceof Set) {
    for (const k of [...state.dash.avgActiveCats]) {
      if (!validKeys.has(k)) state.dash.avgActiveCats.delete(k);
    }
  }

  const activeSet = state.dash.avgActiveCats instanceof Set
    ? state.dash.avgActiveCats
    : new Set(initialSummary.availableRows.map((r) => r._catKey));

  if (filterBarEl) {
    const chipsHtml = initialSummary.availableRows
      .map((r) => {
        const isOn = activeSet.has(r._catKey);
        return `
          <button type="button" class="cat-chip-toggle ${isOn ? "active" : "inactive"}" data-avg-cat-key="${esc(r._catKey)}" aria-pressed="${isOn ? "true" : "false"}" style="--chip-color:${safeColor(r.color)}" title="Incluir o quitar ${esc(r.name)}">
            <span class="dot" style="background:${safeColor(r.color)}"></span>
            <span>${esc(r.name)}</span>
            <span class="cat-chip-avg">${fmtShortCLP(r._avg)}</span>
          </button>
        `;
      })
      .join("");
    filterBarEl.innerHTML = `${chipsHtml}
      <button type="button" class="chip-quick-btn" id="avgCatsAllBtn">Todas</button>
      <button type="button" class="chip-quick-btn" id="avgCatsNoneBtn">Ninguna</button>
    `;

    const persistAvgCats = (nextSet) => {
      if (!nextSet || nextSet.size === validKeys.size) {
        state.dash.avgActiveCats = null;
        writePref("avg_active_cats", "");
      } else {
        state.dash.avgActiveCats = nextSet;
        writePref("avg_active_cats", JSON.stringify([...nextSet]));
      }
      renderCategoryAverages(matrix);
    };

    filterBarEl.querySelectorAll("[data-avg-cat-key]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const key = btn.dataset.avgCatKey;
        const next = new Set(activeSet);
        if (next.has(key)) next.delete(key);
        else next.add(key);
        persistAvgCats(next);
      });
    });

    document.getElementById("avgCatsAllBtn")?.addEventListener("click", () => {
      persistAvgCats(null);
    });
    document.getElementById("avgCatsNoneBtn")?.addEventListener("click", () => {
      persistAvgCats(new Set());
    });
  }

  const {
    sortedRows,
    avgTotal,
    medianTotal,
    closedAccumTotal,
    topCat,
  } = computeCategoryAvgSummary(matrix, {
    noInst,
    activeCatKeys: state.dash.avgActiveCats,
  });

  if (summaryEl) {
    summaryEl.innerHTML = `
      <div class="closing-box closing-box--neutral">
        <div class="closing-box-label">Promedio Mensual Total</div>
        <div class="closing-box-val">${fmtCLP(avgTotal)}</div>
        <div class="closing-box-sub">${closedMonths.length} meses (${rangeStr})</div>
      </div>
      <div class="closing-box closing-box--info">
        <div class="closing-box-label">Mediana Mensual Total</div>
        <div class="closing-box-val">${fmtCLP(medianTotal)}</div>
        <div class="closing-box-sub">Mes típico (${sortedRows.length} de ${initialSummary.availableRows.length} cat.)</div>
      </div>
      <div class="closing-box closing-box--neutral">
        <div class="closing-box-label">Total Período Cerrado</div>
        <div class="closing-box-val">${fmtCLP(closedAccumTotal)}</div>
        <div class="closing-box-sub">${sortedRows.length} categorías activas</div>
      </div>
      <div class="closing-box closing-box-net closing-box--neutral">
        <div class="closing-box-label">Categoría Principal</div>
        <div class="closing-box-val">${topCat ? esc(topCat.name) : "—"}</div>
        <div class="closing-box-sub">${topCat ? `${fmtCLP(topCat._avg)}/mes · ${topCat._share.toFixed(1)}% del gasto` : "Sin categorías seleccionadas"}</div>
      </div>
    `;
  }

  if (sortedRows.length === 0) {
    container.innerHTML = `<p class="card-sub">Selecciona al menos una categoría arriba para ver el desglose.</p>`;
    return;
  }

  const maxAvg = Math.max(...sortedRows.map((r) => r._avg), 1);

  container.innerHTML = sortedRows
    .map((r) => {
      const catKey = r._catKey;
      const isExpanded = state.dash.expandedAvgCat === catKey;
      const barPct = Math.min(Math.round((r._avg / maxAvg) * 100), 100);
      const shareTxt = `${r._share.toFixed(1)}%`;

      let subsHtml = "";
      if (isExpanded) {
        const subs = (r.subcategories || [])
          .map((s) => ({
            ...s,
            _sAvg: noInst ? (s.avg_no_installments ?? s.avg ?? 0) : (s.avg ?? 0),
            _sMedian: noInst ? (s.median_no_installments ?? s.median ?? null) : (s.median ?? null),
          }))
          .filter((s) => s._sAvg !== 0)
          .sort((a, b) => b._sAvg - a._sAvg);

        const chipsHtml = subs.length > 0
          ? `<div class="subcat-chips">${subs
              .map((s) => {
                const subKey = s.subcategory_id == null ? "none" : String(s.subcategory_id);
                const medTxt = s._sMedian != null ? ` · Med ${fmtShortCLP(s._sMedian)}` : "";
                return `<button type="button" class="subcat-chip avg-subcat-chip" data-cat-key="${catKey}" data-sub-key="${subKey}" title="Ver todos los movimientos de ${esc(s.name)}"><strong>${esc(s.name)}</strong>: ${fmtCLP(s._sAvg)}/mes${medTxt} <span class="subcat-chip-arrow">→</span></button>`;
              })
              .join("")}</div>`
          : `<p class="card-sub" style="margin:0;">Sin desglose de subcategorías.</p>`;
        const actionHtml = `<div class="budget-row-actions"><button type="button" class="btn btn-secondary btn-sm avg-cat-drill-btn" data-cat-key="${catKey}">Ver todos los movimientos →</button></div>`;
        subsHtml = `<div class="subcat-breakdown">${chipsHtml}${actionHtml}</div>`;
      }

      return `
        <div class="budget-row avg-cat-row" data-cat-key="${catKey}" role="button" tabindex="0" aria-expanded="${isExpanded ? "true" : "false"}">
          <div class="budget-row-top">
            <div class="cat-name-wrap" style="flex-wrap:wrap;gap:6px;">
              <span class="dot" style="background:${safeColor(r.color)}"></span>
              <span>${esc(r.name)}</span>
              <span style="color:#94a3b8;font-weight:500;font-size:11.5px">Mediana ${fmtCLP(r._median)} · Mín ${fmtCLP(r._min)} · Máx ${fmtCLP(r._max)}</span>
            </div>
            <div class="budget-numbers">
              <strong>${fmtCLP(r._avg)}</strong><span style="color:#94a3b8;font-size:11.5px">/mes</span>
              <span class="pill pill-info">${shareTxt}</span>
            </div>
          </div>
          <div class="progress-track">
            <div class="progress-fill" style="width:${barPct}%; background:${safeColor(r.color)}"></div>
          </div>
          ${subsHtml}
        </div>
      `;
    })
    .join("");

  container.querySelectorAll(".avg-cat-row").forEach((el) => {
    const toggleRow = () => {
      const key = el.dataset.catKey;
      state.dash.expandedAvgCat = state.dash.expandedAvgCat === key ? null : key;
      renderCategoryAverages(matrix);
      container.querySelector(`.avg-cat-row[data-cat-key="${typeof CSS !== "undefined" && CSS.escape ? CSS.escape(key) : key}"]`)?.focus?.();
    };
    el.addEventListener("click", toggleRow);
    el.addEventListener("keydown", (e) => {
      if (e.target !== el) return;
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        toggleRow();
      }
    });
  });

  const drillMonths = closedMonths.length > 0 ? [...closedMonths] : null;

  container.querySelectorAll(".avg-subcat-chip").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const catKey = btn.dataset.catKey;
      const subKey = btn.dataset.subKey;
      drillDownToTransactions({
        month: "all",
        months: drillMonths,
        txType: "gasto",
        categoryId: catKey,
        subcategoryId: catKey === "none" ? "" : subKey,
        onlyUncat: catKey === "none",
      });
    });
  });

  container.querySelectorAll(".avg-cat-drill-btn").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const catKey = btn.dataset.catKey;
      drillDownToTransactions({
        month: "all",
        months: drillMonths,
        txType: "gasto",
        categoryId: catKey,
        subcategoryId: "",
        onlyUncat: catKey === "none",
      });
    });
  });
}

export function renderCategoryMatrix(matrix, selectedMonth) {
  const wrap = document.getElementById("categoryMatrixContainer");
  const subEl = document.getElementById("categoryMatrixSub");
  if (!wrap) return;

  const isTotalView = (state.dash.matrixView || "total") === "total";
  document.getElementById("historyCategorySelect")?.classList.toggle("hidden", !isTotalView);
  if (!isTotalView) {
    document.getElementById("historySubcategorySelect")?.classList.add("hidden");
  }
  document.getElementById("matrixSubcatCategory")?.classList.toggle("hidden", isTotalView);

  if (isTotalView) {
    document.getElementById("matrixLegendChips")?.classList.add("hidden");
    renderHistoryChartFiltered();
    return;
  }

  const months = matrix?.months || [];
  const rows = matrix?.rows || [];
  if (months.length === 0 || rows.length === 0) {
    document.getElementById("matrixLegendChips")?.classList.add("hidden");
    wrap.className = "";
    wrap.innerHTML = `<p class="card-sub">No hay gastos registrados para comparar.</p>`;
    return;
  }

  renderMatrixLegendChips(matrix, selectedMonth);

  if (state.dash.matrixView === "lines") {
    renderMatrixLineChart(matrix, selectedMonth);
    return;
  }
  if (state.dash.matrixView === "stacked") {
    renderMatrixStackedChart(matrix, selectedMonth);
    return;
  }

  wrap.className = "table-scroll";
  const subCatKey = state.dash.matrixSubcatCategory || "all";
  const tableRows = subCatKey !== "all"
    ? rows.filter((r) => r.category_id != null && String(r.category_id) === subCatKey)
    : rows;
  if (subCatKey !== "all" && tableRows.length > 0) {
    state.dash.expandedMatrixCats.add(subCatKey);
  }
  const finalTableRows = tableRows.length > 0 ? tableRows : rows;
  if (subEl) {
    subEl.textContent = subCatKey !== "all" && tableRows.length > 0
      ? `Subcategorías de ${tableRows[0].name} (${months.length} meses) · Toca un monto para ver sus movimientos`
      : `${months.length} ${months.length === 1 ? "mes" : "meses"} comparados · Toca una categoría para desplegar subcategorías o un monto para ver sus movimientos`;
  }

  const fmtShortM = (ym) => {
    const [y, m] = ym.split("-");
    return `${MONTH_SHORT[Number(m)] || m} ${y.slice(2)}`;
  };

  const monthHeaders = months
    .map((m) => `<th class="num ${m === selectedMonth ? "col-active-month" : ""}">${fmtShortM(m)}</th>`)
    .join("");

  const totalAvgForShare = matrix.avg_total || 1;
  const bodyHtml = finalTableRows
    .map((r) => {
      const catKey = r.category_id == null ? "none" : String(r.category_id);
      const hasSubs = (r.subcategories || []).length > 0;
      const isExpanded = state.dash.expandedMatrixCats.has(catKey);
      const chevron = hasSubs ? (isExpanded ? "▾" : "▸") : "·";
      const sharePct = totalAvgForShare > 0 ? ((r.avg || 0) / totalAvgForShare) * 100 : 0;

      const monthCells = months
        .map((m) => {
          const val = r.by_month[m] || 0;
          const activeCls = m === selectedMonth ? "col-active-month" : "";
          if (val === 0) {
            return `<td class="num matrix-cell-zero ${activeCls}">—</td>`;
          }
          return `<td class="num ${activeCls}"><button type="button" class="matrix-cell-btn" data-month="${m}" data-cat-key="${catKey}" data-sub-key="">${fmtCLP(val)}</button></td>`;
        })
        .join("");

      let subRowsHtml = "";
      if (isExpanded && hasSubs) {
        subRowsHtml = r.subcategories
          .map((s) => {
            const subKey = s.subcategory_id == null ? "none" : String(s.subcategory_id);
            const sShare = totalAvgForShare > 0 ? ((s.avg || 0) / totalAvgForShare) * 100 : 0;
            const sCells = months
              .map((m) => {
                const sval = s.by_month[m] || 0;
                const activeCls = m === selectedMonth ? "col-active-month" : "";
                if (sval === 0) {
                  return `<td class="num matrix-cell-zero ${activeCls}">—</td>`;
                }
                return `<td class="num ${activeCls}"><button type="button" class="matrix-cell-btn" data-month="${m}" data-cat-key="${catKey}" data-sub-key="${subKey}">${fmtCLP(sval)}</button></td>`;
              })
              .join("");
            return `
              <tr class="matrix-sub-row">
                <td>${esc(s.name)}</td>
                ${sCells}
                <td class="num">${fmtCLP(s.avg)}</td>
                <td class="num matrix-cell-zero">${sShare.toFixed(1)}%</td>
              </tr>
            `;
          })
          .join("");
      }

      return `
        <tr class="matrix-cat-row" data-cat-key="${catKey}" role="button" tabindex="0" aria-expanded="${isExpanded ? "true" : "false"}">
          <td>
            <div class="cat-name-wrap">
              <span class="matrix-chevron">${chevron}</span>
              <span class="dot" style="background:${safeColor(r.color)}"></span>
              <span>${esc(r.name)}</span>
            </div>
          </td>
          ${monthCells}
          <td class="num"><strong>${fmtCLP(r.avg)}</strong></td>
          <td class="num"><span class="pill pill-info">${sharePct.toFixed(1)}%</span></td>
        </tr>
        ${subRowsHtml}
      `;
    })
    .join("");

  const totalCells = months
    .map((m) => `<td class="num ${m === selectedMonth ? "col-active-month" : ""}">${fmtCLP(matrix.month_totals[m] || 0)}</td>`)
    .join("");

  wrap.innerHTML = `
    <table class="matrix-table">
      <thead>
        <tr>
          <th>Categoría</th>
          ${monthHeaders}
          <th class="num">Prom.</th>
          <th class="num">% Total</th>
        </tr>
      </thead>
      <tbody>
        ${bodyHtml}
        <tr class="matrix-total-row">
          <td>Total Gasto Propio</td>
          ${totalCells}
          <td class="num">${fmtCLP(matrix.avg_total)}</td>
          <td class="num"><span class="pill pill-info">100%</span></td>
        </tr>
      </tbody>
    </table>
  `;

  wrap.querySelectorAll(".matrix-cat-row").forEach((tr) => {
    const toggleRow = () => {
      const key = tr.dataset.catKey;
      if (state.dash.expandedMatrixCats.has(key)) {
        state.dash.expandedMatrixCats.delete(key);
      } else {
        state.dash.expandedMatrixCats.add(key);
      }
      renderCategoryMatrix(matrix, selectedMonth);
      wrap.querySelector(`.matrix-cat-row[data-cat-key="${typeof CSS !== "undefined" && CSS.escape ? CSS.escape(key) : key}"]`)?.focus?.();
    };
    tr.addEventListener("click", toggleRow);
    tr.addEventListener("keydown", (e) => {
      if (e.target !== tr) return;
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        toggleRow();
      }
    });
  });

  wrap.querySelectorAll(".matrix-cell-btn").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const catKey = btn.dataset.catKey;
      const subKey = btn.dataset.subKey;
      drillDownToTransactions({
        month: btn.dataset.month,
        txType: "gasto",
        categoryId: catKey,
        subcategoryId: catKey === "none" ? "" : subKey,
        onlyUncat: catKey === "none",
      });
    });
  });
}
