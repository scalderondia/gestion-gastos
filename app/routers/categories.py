from __future__ import annotations

from collections import defaultdict

from fastapi import APIRouter, Depends, HTTPException, Query

from app.analytics import suggest_rules_from_manual
from app.auth import require_auth
from app.categorizer import apply_rules_to_existing, validate_regex_pattern
from app.db_runtime import DBIntegrityError, get_tenant_user_id, runtime_conn
from app.schemas import (
    CategoryCreate,
    CategoryPatch,
    MonthlyBudgetSet,
    RuleCreate,
    RulePatch,
    SubcategoryCreate,
)

router = APIRouter(tags=["categories", "rules", "budgets"], dependencies=[Depends(require_auth)])


@router.get("/api/categories")
def list_categories(tenant_id: str | None = Depends(get_tenant_user_id)):
    with runtime_conn(tenant_id) as conn:
        cats = conn.execute(
            "SELECT * FROM categories ORDER BY sort_order ASC, id ASC"
        ).fetchall()
        subs = conn.execute(
            "SELECT * FROM subcategories ORDER BY name ASC"
        ).fetchall()

    sub_by_cat: dict[int, list[dict]] = defaultdict(list)
    for s in subs:
        sub_by_cat[s["category_id"]].append(dict(s))

    result = []
    for c in cats:
        d = dict(c)
        d["subcategories"] = sub_by_cat.get(c["id"], [])
        result.append(d)
    return result


@router.post("/api/categories")
def create_category(
    payload: CategoryCreate,
    tenant_id: str | None = Depends(get_tenant_user_id),
):
    with runtime_conn(tenant_id) as conn:
        max_order = conn.execute("SELECT COALESCE(MAX(sort_order), 0) FROM categories").fetchone()[0]
        try:
            cat_id = conn.insert_returning_id(
                "INSERT INTO categories (name, color, monthly_budget, sort_order) VALUES (?, ?, ?, ?)",
                (payload.name.strip(), payload.color, payload.monthly_budget, max_order + 1),
            )
        except DBIntegrityError as exc:
            raise HTTPException(status_code=400, detail="Ya existe una categoría con ese nombre.") from exc
        row = conn.execute("SELECT * FROM categories WHERE id = ?", (cat_id,)).fetchone()
    d = dict(row)
    d["subcategories"] = []
    return d


@router.patch("/api/categories/{cat_id}")
def update_category(
    cat_id: int,
    payload: CategoryPatch,
    tenant_id: str | None = Depends(get_tenant_user_id),
):
    with runtime_conn(tenant_id) as conn:
        row = conn.execute("SELECT * FROM categories WHERE id = ?", (cat_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Categoría no encontrada.")
        name = payload.name.strip() if payload.name is not None else row["name"]
        if not name:
            raise HTTPException(status_code=400, detail="El nombre de la categoría no puede estar vacío.")
        color = payload.color if payload.color is not None else row["color"]
        budget = payload.monthly_budget if payload.monthly_budget is not None else row["monthly_budget"]
        try:
            conn.execute(
                "UPDATE categories SET name = ?, color = ?, monthly_budget = ? WHERE id = ?",
                (name, color, budget, cat_id),
            )
        except DBIntegrityError as exc:
            raise HTTPException(status_code=400, detail="Ya existe una categoría con ese nombre.") from exc
        updated = conn.execute("SELECT * FROM categories WHERE id = ?", (cat_id,)).fetchone()
    return dict(updated)


@router.delete("/api/categories/{cat_id}")
def delete_category(cat_id: int, tenant_id: str | None = Depends(get_tenant_user_id)):
    with runtime_conn(tenant_id) as conn:
        cur = conn.execute("DELETE FROM categories WHERE id = ?", (cat_id,))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Categoría no encontrada.")
    return {"deleted": True}


@router.post("/api/categories/{cat_id}/subcategories")
def create_subcategory(
    cat_id: int,
    payload: SubcategoryCreate,
    tenant_id: str | None = Depends(get_tenant_user_id),
):
    with runtime_conn(tenant_id) as conn:
        cat = conn.execute("SELECT id FROM categories WHERE id = ?", (cat_id,)).fetchone()
        if not cat:
            raise HTTPException(status_code=404, detail="Categoría no encontrada.")
        try:
            sub_id = conn.insert_returning_id(
                "INSERT INTO subcategories (category_id, name) VALUES (?, ?)",
                (cat_id, payload.name.strip()),
            )
        except DBIntegrityError as exc:
            raise HTTPException(status_code=400, detail="Esa subcategoría ya existe.") from exc
        row = conn.execute("SELECT * FROM subcategories WHERE id = ?", (sub_id,)).fetchone()
    return dict(row)


@router.delete("/api/subcategories/{sub_id}")
def delete_subcategory(sub_id: int, tenant_id: str | None = Depends(get_tenant_user_id)):
    with runtime_conn(tenant_id) as conn:
        cur = conn.execute("DELETE FROM subcategories WHERE id = ?", (sub_id,))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Subcategoría no encontrada.")
    return {"deleted": True}


# ---------------------------------------------------------------------------
# Rules (Dictionary)
# ---------------------------------------------------------------------------


@router.get("/api/rules")
def list_rules(tenant_id: str | None = Depends(get_tenant_user_id)):
    with runtime_conn(tenant_id) as conn:
        rows = conn.execute(
            """
            SELECT
                r.*,
                c.name AS category_name,
                c.color AS category_color,
                s.name AS subcategory_name
            FROM rules r
            LEFT JOIN categories c ON c.id = r.category_id
            LEFT JOIN subcategories s ON s.id = r.subcategory_id
            ORDER BY r.priority DESC, LENGTH(r.pattern) DESC, r.id DESC
            """
        ).fetchall()
    return [dict(r) for r in rows]


@router.post("/api/rules")
def create_rule(
    payload: RuleCreate,
    tenant_id: str | None = Depends(get_tenant_user_id),
):
    pattern = payload.pattern.strip()
    if not pattern:
        raise HTTPException(status_code=400, detail="El patrón no puede estar vacío.")
    if payload.match_type == "regex":
        try:
            validate_regex_pattern(pattern)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    with runtime_conn(tenant_id) as conn:
        rule_id = conn.insert_returning_id(
            """
            INSERT INTO rules (
                pattern, match_type, titular_filter, tx_type,
                category_id, subcategory_id, third_party_name, min_amount, max_amount, priority, exclude_from_summary
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                pattern,
                payload.match_type,
                payload.titular_filter,
                payload.tx_type,
                payload.category_id,
                payload.subcategory_id,
                payload.third_party_name,
                payload.min_amount,
                payload.max_amount,
                payload.priority,
                bool(payload.exclude_from_summary),
            ),
        )
        retro_updated = apply_rules_to_existing(conn, only_uncategorized=True) if payload.apply_now else 0
        row = conn.execute(
            """
            SELECT r.*, c.name AS category_name, c.color AS category_color, s.name AS subcategory_name
            FROM rules r
            LEFT JOIN categories c ON c.id = r.category_id
            LEFT JOIN subcategories s ON s.id = r.subcategory_id
            WHERE r.id = ?
            """,
            (rule_id,),
        ).fetchone()
    return {"rule": dict(row), "retro_updated": retro_updated}


@router.patch("/api/rules/{rule_id}")
def update_rule(
    rule_id: int,
    payload: RulePatch,
    tenant_id: str | None = Depends(get_tenant_user_id),
):
    with runtime_conn(tenant_id) as conn:
        row = conn.execute("SELECT * FROM rules WHERE id = ?", (rule_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Regla no encontrada.")
        pattern = payload.pattern.strip() if payload.pattern is not None else row["pattern"]
        if not pattern:
            raise HTTPException(status_code=400, detail="El patrón no puede estar vacío.")
        match_type = payload.match_type or row["match_type"]
        if match_type == "regex":
            try:
                validate_regex_pattern(pattern)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        titular_filter = payload.titular_filter or row["titular_filter"]
        tx_type = payload.tx_type or row["tx_type"]
        category_id = None if payload.clear_category else (
            payload.category_id if payload.category_id is not None else row["category_id"]
        )
        subcategory_id = None if (payload.clear_subcategory or payload.clear_category) else (
            payload.subcategory_id if payload.subcategory_id is not None else row["subcategory_id"]
        )
        if tx_type in ("pago_tarjeta", "pago_anticipado", "ahorro_inversion", "traspaso_propio", "terceros"):
            category_id = None
            subcategory_id = None
        third_party_name = (
            payload.third_party_name.strip() or None
            if payload.third_party_name is not None
            else row["third_party_name"]
        )
        if tx_type != "terceros":
            third_party_name = None
        if payload.clear_amount_range:
            min_amount = None
            max_amount = None
        else:
            min_amount = payload.min_amount if "min_amount" in payload.model_fields_set else row["min_amount"]
            max_amount = payload.max_amount if "max_amount" in payload.model_fields_set else row["max_amount"]
        priority = payload.priority if payload.priority is not None else row["priority"]
        exclude_from_summary = (
            bool(payload.exclude_from_summary)
            if payload.exclude_from_summary is not None
            else bool(row["exclude_from_summary"])
        )

        conn.execute(
            """
            UPDATE rules
            SET pattern = ?, match_type = ?, titular_filter = ?, tx_type = ?,
                category_id = ?, subcategory_id = ?, third_party_name = ?,
                min_amount = ?, max_amount = ?, priority = ?, exclude_from_summary = ?
            WHERE id = ?
            """,
            (
                pattern, match_type, titular_filter, tx_type,
                category_id, subcategory_id, third_party_name,
                min_amount, max_amount, priority, exclude_from_summary, rule_id,
            ),
        )
        updated = conn.execute(
            """
            SELECT r.*, c.name AS category_name, c.color AS category_color, s.name AS subcategory_name
            FROM rules r
            LEFT JOIN categories c ON c.id = r.category_id
            LEFT JOIN subcategories s ON s.id = r.subcategory_id
            WHERE r.id = ?
            """,
            (rule_id,),
        ).fetchone()
    return dict(updated)


@router.delete("/api/rules/{rule_id}")
def delete_rule(rule_id: int, tenant_id: str | None = Depends(get_tenant_user_id)):
    with runtime_conn(tenant_id) as conn:
        cur = conn.execute("DELETE FROM rules WHERE id = ?", (rule_id,))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Regla no encontrada.")
    return {"deleted": True}


@router.post("/api/rules/apply")
def apply_rules_endpoint(
    only_uncategorized: bool = Query(default=True),
    tenant_id: str | None = Depends(get_tenant_user_id),
):
    with runtime_conn(tenant_id) as conn:
        updated = apply_rules_to_existing(conn, only_uncategorized=only_uncategorized)
    return {"updated": updated}


@router.get("/api/rules/suggestions")
def get_rule_suggestions(
    min_count: int = Query(default=2, ge=2, le=20),
    tenant_id: str | None = Depends(get_tenant_user_id),
):
    with runtime_conn(tenant_id) as conn:
        return {"suggestions": suggest_rules_from_manual(conn, min_count=min_count)}


@router.put("/api/budgets/{month}/{category_id}")
def set_monthly_budget_override(
    month: str,
    category_id: int,
    payload: MonthlyBudgetSet,
    tenant_id: str | None = Depends(get_tenant_user_id),
):
    ym = month.strip()
    with runtime_conn(tenant_id) as conn:
        cat = conn.execute("SELECT id, name, monthly_budget FROM categories WHERE id = ?", (category_id,)).fetchone()
        if not cat:
            raise HTTPException(status_code=404, detail="Categoría no encontrada.")
        if payload.budget == int(cat["monthly_budget"]):
            conn.execute(
                "DELETE FROM monthly_category_budgets WHERE month = ? AND category_id = ?",
                (ym, category_id),
            )
            return {
                "month": ym,
                "category_id": category_id,
                "budget": payload.budget,
                "has_monthly_override": False,
            }
        conn.execute(
            f"""
            INSERT INTO monthly_category_budgets (month, category_id, budget, updated_at)
            VALUES (?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT({conn.upsert_conflict_cols('month, category_id')}) DO UPDATE SET budget = excluded.budget, updated_at = CURRENT_TIMESTAMP
            """,
            (ym, category_id, payload.budget),
        )
    return {
        "month": ym,
        "category_id": category_id,
        "budget": payload.budget,
        "has_monthly_override": True,
    }


@router.delete("/api/budgets/{month}/{category_id}")
def reset_monthly_budget_override(
    month: str,
    category_id: int,
    tenant_id: str | None = Depends(get_tenant_user_id),
):
    ym = month.strip()
    with runtime_conn(tenant_id) as conn:
        conn.execute(
            "DELETE FROM monthly_category_budgets WHERE month = ? AND category_id = ?",
            (ym, category_id),
        )
    return {"month": ym, "category_id": category_id, "reset": True}
