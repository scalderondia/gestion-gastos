"""Router FastAPI de solo lectura para integración base con la CLI `agy`."""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException

from app.ai_service import (
    AgyExecutionError,
    AgyTimeoutError,
    AgyUnavailableError,
    compute_data_fingerprint,
    generate_dashboard_brief,
    get_agy_status,
    query_with_cache,
    suggest_categories_for_uncategorized,
)
from app.auth import require_auth
from app.billing import require_pro_plan
from app.db_runtime import get_tenant_user_id, runtime_conn
from app.schemas import (
    AIQueryRequest,
    AIQueryResponse,
    AIStatusOut,
    AISuggestCategoriesRequest,
    AISuggestCategoriesResponse,
    DashboardBriefRequest,
    DashboardBriefResponse,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/ai", tags=["ai"], dependencies=[Depends(require_auth)])


@router.get("/status", response_model=AIStatusOut)
def ai_status(user_id: str | None = Depends(get_tenant_user_id)) -> dict:
    """Informa si `agy` está disponible, su configuración básica y stats de caché."""
    fp_hash: str | None = None
    try:
        with runtime_conn(user_id) as conn:
            fp_hash = compute_data_fingerprint(conn, user_id=user_id)["hash"]
    except Exception as exc:
        logger.warning("No se pudo calcular data_fingerprint en /api/ai/status: %s", exc)
        fp_hash = None
    return get_agy_status(data_fingerprint=fp_hash)


@router.post("/query", response_model=AIQueryResponse, dependencies=[Depends(require_pro_plan)])
def ai_query(
    payload: AIQueryRequest,
    user_id: str | None = Depends(get_tenant_user_id),
) -> dict:
    """Ejecuta una consulta de solo lectura sobre un paquete de contexto compacto."""
    with runtime_conn(user_id) as conn:
        try:
            return query_with_cache(
                conn,
                prompt=payload.prompt,
                section=payload.section,
                month=payload.month,
                account_type=payload.account_type,
                credit_card_id=payload.credit_card_id,
                user_id=user_id,
                use_cache=payload.use_cache,
                allow_fallback=payload.allow_fallback,
            )
        except AgyUnavailableError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except AgyTimeoutError as exc:
            raise HTTPException(status_code=504, detail=str(exc)) from exc
        except AgyExecutionError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/dashboard-brief", response_model=DashboardBriefResponse, dependencies=[Depends(require_pro_plan)])
def ai_dashboard_brief(
    payload: DashboardBriefRequest,
    user_id: str | None = Depends(get_tenant_user_id),
) -> dict:
    """Genera un briefing mensual ejecutivo con anomalías detectadas en Resumen."""
    with runtime_conn(user_id) as conn:
        try:
            return generate_dashboard_brief(
                conn,
                month=payload.month,
                account_type=payload.account_type,
                titular_adicional=payload.titular_adicional,
                credit_card_id=payload.credit_card_id,
                bank_account_id=payload.bank_account_id,
                user_id=user_id,
                force_refresh=payload.force_refresh,
            )
        except AgyTimeoutError as exc:
            raise HTTPException(status_code=504, detail=str(exc)) from exc
        except AgyExecutionError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/suggest-categories", response_model=AISuggestCategoriesResponse)
def ai_suggest_categories(
    payload: AISuggestCategoriesRequest,
    user_id: str | None = Depends(get_tenant_user_id),
) -> dict:
    """Sugiere categorías, subcategorías y reglas para movimientos sin categorizar (solo lectura)."""
    with runtime_conn(user_id) as conn:
        try:
            return suggest_categories_for_uncategorized(
                conn,
                transaction_ids=payload.transaction_ids,
                month=payload.month,
                account_type=payload.account_type,
                credit_card_id=payload.credit_card_id,
                bank_account_id=payload.bank_account_id,
                limit=payload.limit,
                user_id=user_id,
                force_refresh=payload.force_refresh,
            )
        except AgyTimeoutError as exc:
            raise HTTPException(status_code=504, detail=str(exc)) from exc
        except AgyExecutionError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
