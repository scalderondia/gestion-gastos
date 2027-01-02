from __future__ import annotations

import unicodedata

from fastapi import HTTPException

from app.projections import add_months, build_installment_projections
from app.utils import account_numbers_match, normalize_account_digits


def _read_settings(conn) -> dict[str, int | str]:
    int_keys = (
        "cmr_credit_limit",
        "initial_balance_mercado_pago",
        "initial_balance_cash",
        "investment_balance_fintual",
        "emergency_fund_target_months",
        "default_partner_income",
        "salary_rollover_day",
    )
    str_keys = ("investment_account_label",)
    all_keys = int_keys + str_keys
    rows = conn.execute(
        f"SELECT key, value FROM app_settings WHERE key IN ({','.join('?' for _ in all_keys)})",
        all_keys,
    ).fetchall()
    raw = {r["key"]: r["value"] for r in rows}
    m: dict[str, int] = {}
    for k in int_keys:
        if k in raw and raw[k] is not None and str(raw[k]).strip() != "":
            m[k] = int(raw[k])
    label = (raw.get("investment_account_label") or "").strip() or "Inversiones"
    return {
        "cmr_credit_limit": m.get("cmr_credit_limit", 0),
        "initial_balance_mercado_pago": m.get("initial_balance_mercado_pago", 0),
        "initial_balance_cash": m.get("initial_balance_cash", 0),
        "investment_balance_fintual": m.get("investment_balance_fintual", 0),
        "emergency_fund_target_months": m.get("emergency_fund_target_months", 6),
        "default_partner_income": m.get("default_partner_income", 0),
        "salary_rollover_day": m.get("salary_rollover_day", 24),
        "investment_account_label": label,
    }


def _resolve_credit_card_id(
    conn,
    explicit_card_id: int | None = None,
    card_last4: str | None = None,
) -> int | None:
    if explicit_card_id is not None:
        row = conn.execute(
            "SELECT id FROM credit_cards WHERE id = ?",
            (explicit_card_id,),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Tarjeta de crédito no encontrada.")
        return row["id"]

    if card_last4:
        row = conn.execute(
            "SELECT id FROM credit_cards WHERE last4 = ? ORDER BY is_active DESC, id ASC LIMIT 1",
            (card_last4,),
        ).fetchone()
        if row:
            return row["id"]

    row = conn.execute(
        "SELECT id FROM credit_cards ORDER BY is_active DESC, id ASC LIMIT 1"
    ).fetchone()
    return row["id"] if row else None


def _resolve_bank_account_id(
    conn,
    explicit_account_id: int | None = None,
    account_number: str | None = None,
    bank_id: str | None = None,
) -> int | None:
    if explicit_account_id is not None:
        row = conn.execute(
            "SELECT id FROM bank_accounts WHERE id = ?",
            (explicit_account_id,),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Cuenta bancaria no encontrada.")
        return row["id"]

    clean_num = (account_number or "").strip()
    if clean_num:
        digits = normalize_account_digits(clean_num)
        row = conn.execute(
            "SELECT id FROM bank_accounts WHERE TRIM(COALESCE(account_number, '')) = ? ORDER BY is_active DESC, id ASC LIMIT 1",
            (clean_num,),
        ).fetchone()
        if row:
            return row["id"]
        if digits:
            candidates = conn.execute(
                """
                SELECT id, account_number
                FROM bank_accounts
                WHERE account_number IS NOT NULL AND TRIM(account_number) != ''
                ORDER BY is_active DESC, id ASC
                """
            ).fetchall()
            for cand in candidates:
                if normalize_account_digits(cand["account_number"]) == digits:
                    return cand["id"]
            for cand in candidates:
                if account_numbers_match(clean_num, cand["account_number"]):
                    return cand["id"]
        if len(digits) >= 4:
            last4 = digits[-4:]
            row = conn.execute(
                "SELECT id FROM bank_accounts WHERE last4 = ? ORDER BY is_active DESC, id ASC LIMIT 1",
                (last4,),
            ).fetchone()
            if row:
                return row["id"]

    if bank_id:
        bk_low = bank_id.strip().lower().replace("_", " ")
        bank_rows = conn.execute(
            "SELECT id, bank, name FROM bank_accounts WHERE is_active = TRUE ORDER BY id ASC"
        ).fetchall()
        matches = [
            r["id"]
            for r in bank_rows
            if bk_low in (r["bank"] or "").lower() or bk_low in (r["name"] or "").lower()
        ]
        if len(matches) == 1:
            return matches[0]

    row = conn.execute(
        "SELECT id FROM bank_accounts ORDER BY is_active DESC, id ASC LIMIT 1"
    ).fetchone()
    return row["id"] if row else None


def _get_fixed_excluded_links(conn) -> tuple[set[int], set[tuple[int, int]]]:
    """Retorna (category_ids, (category_id, subcategory_id)) de gastos fijos activos vinculados."""
    rows = conn.execute(
        """
        SELECT category_id, subcategory_id
        FROM fixed_expenses
        WHERE entry_type = 'expense'
          AND is_active = TRUE
          AND (category_id IS NOT NULL OR subcategory_id IS NOT NULL)
        """
    ).fetchall()
    excluded_cats: set[int] = set()
    excluded_pairs: set[tuple[int, int]] = set()
    for r in rows:
        cid = r["category_id"]
        sid = r["subcategory_id"]
        if cid is not None and sid is None:
            excluded_cats.add(int(cid))
        elif cid is not None and sid is not None:
            excluded_pairs.add((int(cid), int(sid)))
    return excluded_cats, excluded_pairs


def _is_excluded_by_fixed_expense(
    cat_id: int | None,
    sub_id: int | None,
    excluded_cats: set[int],
    excluded_pairs: set[tuple[int, int]],
) -> bool:
    if cat_id is None:
        return False
    cid = int(cat_id)
    if cid in excluded_cats:
        return True
    if sub_id is not None and (cid, int(sub_id)) in excluded_pairs:
        return True
    return False


def _import_third_party_for_month(conn, ym: str) -> dict:
    """Importa a pending_items (Por Cobrar) las cuotas de terceros vigentes en el mes indicado sin duplicar."""
    existing = conn.execute(
        "SELECT LOWER(TRIM(name)) AS n, amount FROM pending_items WHERE month = ? AND direction = 'receivable'",
        (ym,),
    ).fetchall()
    existing_names = {r["n"] for r in existing}
    existing_pairs = {(r["n"], int(r["amount"])) for r in existing}
    existing_amounts = [int(r["amount"]) for r in existing]

    # Buscar cuotas de terceros vigentes en el mes vía planes proyectados
    proj = build_installment_projections(conn, reference_cycle=add_months(ym, -1), months_ahead=1)
    target_bucket = next((b for b in proj["months"] if b["month"] == ym), None)
    third_items = [it for it in (target_bucket["items"] if target_bucket else []) if it["tx_type"] == "terceros"]

    # También incluir compras de terceros en 1 cuota del propio mes si existen
    one_shot = conn.execute(
        """
        SELECT description_clean, third_party_name, valor_cuota
        FROM transactions
        WHERE billing_cycle = ? AND tx_type = 'terceros' AND cuotas_pendientes = 0
          AND COALESCE(exclude_from_summary, FALSE) = FALSE AND valor_cuota > 0
        """,
        (ym,),
    ).fetchall()

    # Agrupar por persona asignada (manteniendo individuales los genéricos 'Avance por cobrar')
    grouped: dict[str, dict] = {}
    generic_items: list[tuple[str, int, str]] = []

    def _add_candidate(raw_tp: str | None, fallback_desc: str | None, amt: int) -> None:
        base_lbl = ((raw_tp or "").strip() or (fallback_desc or "").strip() or "Tercero")
        low = base_lbl.lower()
        if low in ("avance por cobrar", "por cobrar"):
            lbl = f"{base_lbl} ({amt:,})".replace(",", ".")
            generic_items.append((lbl, amt, "Importado desde cuotas terceros"))
        else:
            if low not in grouped:
                grouped[low] = {"name": base_lbl, "amount": 0, "count": 0}
            grouped[low]["amount"] += amt
            grouped[low]["count"] += 1

    for it in third_items:
        _add_candidate(it["third_party_name"], it["description"], int(it["valor_cuota"]))
    for os_r in one_shot:
        _add_candidate(os_r["third_party_name"], os_r["description_clean"], int(os_r["valor_cuota"]))

    candidates: list[tuple[str, int, str, bool]] = []
    for g in grouped.values():
        note = (
            f"Importado desde cuotas terceros ({g['count']} cuotas)"
            if g["count"] > 1
            else "Importado desde cuotas terceros"
        )
        candidates.append((g["name"], g["amount"], note, True))
    for lbl, amt, note in generic_items:
        candidates.append((lbl, amt, note, False))

    # Incluir cobros recurrentes configurados en Ingresos Fijos (ej. TNT premium), excluyendo Sueldo/Aguinaldo
    cal_month = str(int(ym.split("-")[1]))
    rec_incomes = conn.execute(
        """
        SELECT name, amount, active_months
        FROM fixed_expenses
        WHERE entry_type = 'income' AND is_active = TRUE AND amount > 0
        ORDER BY amount DESC, id ASC
        """
    ).fetchall()
    excluded_income_kw = ("sueldo", "remuneracion", "remuneración", "aguinaldo")
    for inc in rec_incomes:
        nm = (inc["name"] or "").strip()
        nm_low = nm.lower()
        if not nm or any(kw in nm_low for kw in excluded_income_kw):
            continue
        am = (inc["active_months"] or "").strip()
        if am and cal_month not in {p.strip() for p in am.split(",") if p.strip()}:
            continue
        candidates.append((nm, int(inc["amount"]), "Cobro recurrente mensual", True))

    inserted = 0
    for lbl, amt, note, is_named_group in candidates:
        norm = lbl.lower().strip()
        key = (norm, amt)
        if is_named_group:
            if norm in existing_names:
                continue
        else:
            if key in existing_pairs or amt in existing_amounts:
                continue
        conn.execute(
            "INSERT INTO pending_items (month, name, amount, direction, is_done, notes) VALUES (?, ?, ?, 'receivable', FALSE, ?)",
            (ym, lbl, amt, note),
        )
        existing_names.add(norm)
        existing_pairs.add(key)
        existing_amounts.append(amt)
        inserted += 1

    return {"month": ym, "inserted": inserted, "candidates": len(candidates)}


def _fold_ascii_lower(text: str) -> str:
    raw = unicodedata.normalize("NFKD", text or "")
    return "".join(ch for ch in raw if not unicodedata.combining(ch)).lower().strip()


def _fixed_expense_matches_tx(fx_name: str, fx_notes: str | None, fx_amount: int, tx_desc: str, tx_amount: int) -> bool:
    """Detecta si un gasto fijo ya figura pagado en un movimiento del mismo mes."""
    if fx_amount <= 0 or tx_amount <= 0:
        return False
    # Tolerancia de monto: exacta para montos chicos, hasta ±5% (UF/reajuste) para montos grandes
    if fx_amount >= 50000:
        if abs(tx_amount - fx_amount) > max(1000, int(fx_amount * 0.05)):
            return False
    elif abs(tx_amount - fx_amount) > max(200, int(fx_amount * 0.03)):
        return False

    name_f = _fold_ascii_lower(fx_name)
    notes_f = _fold_ascii_lower(fx_notes or "")
    desc_f = _fold_ascii_lower(tx_desc)

    alias_map = {
        "cae": ("tgr", "tesoreria"),
        "tesoreria": ("tgr", "tesoreria"),
        "arriendo": ("arriendo", "khipu"),
        "pension": ("pension",),
        "entel": ("entel",),
        "spotify": ("spotify",),
        "crunchy": ("crunchy",),
        "gemini": ("gemini", "google one"),
        "movistar": ("movistar",),
        "seguro": ("seguro", "bci seguros", "hdi", "sura", "mapfre", "consorcio"),
    }
    stop_words = {"de", "la", "el", "los", "las", "del", "casa", "auto", "depto", "mensual", "roll"}

    tokens: set[str] = set()
    for src in (name_f, notes_f):
        for w in src.replace("/", " ").replace("-", " ").split():
            if len(w) >= 3 and w not in stop_words:
                tokens.add(w)
            for key, aliases in alias_map.items():
                if key in w or key in src:
                    tokens.update(aliases)

    return any(tok in desc_f for tok in tokens)


def _import_fixed_expenses_for_month(conn, ym: str) -> dict:
    """Importa a pending_items (Por Pagar) los gastos fijos activos del mes, marcando como pagados los que ya aparecen en movimientos."""
    cal_month = str(int(ym.split("-")[1]))
    existing = conn.execute(
        "SELECT LOWER(TRIM(name)) AS n FROM pending_items WHERE month = ? AND direction = 'payable'",
        (ym,),
    ).fetchall()
    existing_names = {r["n"] for r in existing}

    fixed_rows = conn.execute(
        """
        SELECT id, name, amount, is_active, active_months, notes
        FROM fixed_expenses
        WHERE entry_type = 'expense' AND is_active = TRUE AND amount > 0
        ORDER BY amount DESC, id ASC
        """
    ).fetchall()

    month_txs = conn.execute(
        """
        SELECT description_clean, description_raw, valor_cuota, monto
        FROM transactions
        WHERE billing_cycle = ?
          AND COALESCE(exclude_from_summary, FALSE) = FALSE
          AND tx_type IN ('gasto', 'transferencia')
          AND valor_cuota > 0
        """,
        (ym,),
    ).fetchall()

    inserted = 0
    already_paid = 0
    candidates = 0
    for fx in fixed_rows:
        am = (fx["active_months"] or "").strip()
        if am and cal_month not in {p.strip() for p in am.split(",") if p.strip()}:
            continue
        candidates += 1
        norm_name = fx["name"].strip().lower()
        if norm_name in existing_names:
            continue

        is_paid = any(
            _fixed_expense_matches_tx(
                fx["name"],
                fx["notes"],
                int(fx["amount"]),
                f"{tx['description_clean']} {tx['description_raw']}",
                int(tx["valor_cuota"]),
            )
            for tx in month_txs
        )
        note = "Ya pagado en movimientos del mes" if is_paid else "Importado desde gastos fijos"
        conn.execute(
            "INSERT INTO pending_items (month, name, amount, direction, is_done, notes) VALUES (?, ?, ?, 'payable', ?, ?)",
            (ym, fx["name"].strip(), int(fx["amount"]), bool(is_paid), note),
        )
        existing_names.add(norm_name)
        inserted += 1
        if is_paid:
            already_paid += 1

    return {"month": ym, "inserted": inserted, "already_paid": already_paid, "candidates": candidates}


def ensure_month_pending_items_seeded(conn, ym: str) -> bool:
    """
    Al iniciar o cambiar de mes, crea automáticamente los Por Pagar (gastos fijos activos)
    y Por Cobrar (cuotas de terceros vigentes) una sola vez para el mes indicado.
    Si el mes ya fue sembrado o ya tiene ítems manuales, no vuelve a insertar nada.
    """
    setting_key = f"pending_auto_seeded:{ym}"
    already = conn.execute(
        "SELECT value FROM app_settings WHERE key = ?",
        (setting_key,),
    ).fetchone()
    if already is not None:
        return False

    has_existing = conn.execute(
        "SELECT 1 FROM pending_items WHERE month = ? LIMIT 1",
        (ym,),
    ).fetchone() is not None
    if has_existing:
        _upsert_setting(conn, setting_key, "1")
        return False

    _import_fixed_expenses_for_month(conn, ym)
    _import_third_party_for_month(conn, ym)
    _upsert_setting(conn, setting_key, "1")
    return True


SUPPORTED_CURRENCIES: tuple[str, ...] = ("CLP", "USD", "EUR", "PEN", "COP", "MXN", "ARS")


def _upsert_setting(conn, key: str, value: str) -> None:
    conflict_cols = conn.upsert_conflict_cols("key") if hasattr(conn, "upsert_conflict_cols") else "key"
    conn.execute(
        f"INSERT INTO app_settings (key, value) VALUES (?, ?) "
        f"ON CONFLICT({conflict_cols}) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def _read_workspace(conn) -> dict:
    keys = (
        "workspace_name",
        "workspace_type",
        "default_currency",
        "primary_bank",
        "onboarding_completed",
        "onboarding_skipped",
        "onboarding_completed_at",
    )
    rows = conn.execute(
        f"SELECT key, value FROM app_settings WHERE key IN ({','.join('?' for _ in keys)})",
        keys,
    ).fetchall()
    m = {r["key"]: r["value"] for r in rows}

    has_tx = conn.execute("SELECT 1 FROM transactions LIMIT 1").fetchone() is not None
    has_up = conn.execute("SELECT 1 FROM uploads LIMIT 1").fetchone() is not None
    has_existing_data = has_tx or has_up

    onboarding_completed = m.get("onboarding_completed", "0") == "1"
    onboarding_skipped = m.get("onboarding_skipped", "0") == "1"
    completed_at = (m.get("onboarding_completed_at") or "").strip() or None

    return {
        "workspace_name": (m.get("workspace_name") or "").strip() or "Mi Espacio",
        "workspace_type": m.get("workspace_type") or "personal",
        "default_currency": m.get("default_currency") or "CLP",
        "primary_bank": (m.get("primary_bank") or "").strip(),
        "onboarding_completed": onboarding_completed,
        "onboarding_skipped": onboarding_skipped,
        "onboarding_completed_at": completed_at,
        "has_existing_data": has_existing_data,
        "needs_onboarding": not onboarding_completed and not onboarding_skipped and not has_existing_data,
        "supported_currencies": list(SUPPORTED_CURRENCIES),
    }
