from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException

from app.auth import require_auth
from app.db_runtime import get_tenant_user_id, runtime_conn
from app.reconciliation import (
    confirm_reconciliation,
    create_manual_reconciliation,
    list_reconciliations,
    reconcile_transactions,
    reject_reconciliation,
    unlink_reconciliation,
)
from app.schemas import ReconciliationManualCreate, ReconciliationRunOut, ReconciliationRunRequest

router = APIRouter(tags=["reconciliations"], dependencies=[Depends(require_auth)])


@router.get("/api/reconciliations")
def get_reconciliations(
    status: Literal["suggested", "confirmed", "rejected", "all"] = "all",
    month: str | None = None,
    user_id: str | None = Depends(get_tenant_user_id),
) -> dict:
    with runtime_conn(user_id) as conn:
        items = list_reconciliations(conn, status=status, month=month)
        return {"items": items, "count": len(items)}


@router.post("/api/reconciliations/run", response_model=ReconciliationRunOut)
def run_reconciliations(
    payload: ReconciliationRunRequest | None = None,
    user_id: str | None = Depends(get_tenant_user_id),
) -> ReconciliationRunOut:
    month = payload.month if payload else None
    with runtime_conn(user_id) as conn:
        result = reconcile_transactions(conn, month=month)
        return ReconciliationRunOut(**result)


@router.post("/api/reconciliations/{rec_id}/confirm")
def confirm_reconciliation_endpoint(
    rec_id: int,
    user_id: str | None = Depends(get_tenant_user_id),
) -> dict:
    with runtime_conn(user_id) as conn:
        try:
            return confirm_reconciliation(conn, rec_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/api/reconciliations/{rec_id}/reject")
def reject_reconciliation_endpoint(
    rec_id: int,
    user_id: str | None = Depends(get_tenant_user_id),
) -> dict:
    with runtime_conn(user_id) as conn:
        try:
            return reject_reconciliation(conn, rec_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/api/reconciliations/manual")
def create_manual_reconciliation_endpoint(
    payload: ReconciliationManualCreate,
    user_id: str | None = Depends(get_tenant_user_id),
) -> dict:
    with runtime_conn(user_id) as conn:
        try:
            return create_manual_reconciliation(
                conn,
                source_tx_id=payload.source_tx_id,
                target_tx_id=payload.target_tx_id,
                kind=payload.kind,
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/api/reconciliations/{rec_id}")
def delete_reconciliation_endpoint(
    rec_id: int,
    suppress_auto: bool = True,
    user_id: str | None = Depends(get_tenant_user_id),
) -> dict:
    with runtime_conn(user_id) as conn:
        try:
            return unlink_reconciliation(conn, rec_id, suppress_auto=suppress_auto)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
