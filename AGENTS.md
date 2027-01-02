# AGENTS.md — `gestion-gastos`

Guía rápida del repositorio para agentes y subagentes. Léela primero antes de explorar archivos.

## Stack y Mapa de Archivos
- **Backend (FastAPI + SQLite):**
  - `app/main.py`: entrypoint FastAPI, lifespan startup (`init_db()` + `migrate()`), montaje de `/static` y registro de routers; `app/static_assets.py`: hashing SHA-256 e `<script type="importmap">` automático para `index.html`.
  - `app/schemas.py`: modelos Pydantic de request y alias `Literal` compartidos.
  - `app/helpers.py`: helpers compartidos entre routers (`_read_settings`, `_resolve_credit_card_id`, `_has_fixed_psicologo`, `ensure_month_pending_items_seeded`).
  - `app/routers/`: routers FastAPI (`settings.py`, `uploads.py`, `transactions.py`, `categories.py`, `analytics.py`, `projections.py`).
  - `app/db.py`: conexión SQLite (`GASTOS_DB_PATH`) y `SCHEMA_SQL` base.
  - `app/db_runtime.py`: adaptador dual SQLite/PG (`CompatConnection`, `CompatRow`, `runtime_conn`, `system_conn`, `get_tenant_user_id`).
  - `app/pg.py`: capa PostgreSQL opt-in (`DATABASE_URL`, `pg_conn(user_id)` con RLS). `alembic/`: esquema PG (0001 baseline, 0002 RLS, 0003 auth, 0004 R2, 0005 billing, 0006 purge grants, 0007 `user_id` defaults).
  - `app/storage.py`: cliente Cloudflare R2 opt-in (`boto3` S3v4, URLs firmadas, validación de PDFs y comprobantes).
  - `app/migrate_sqlite_to_pg.py`: migración determinista y atómica de SQLite → PostgreSQL (multi-tenant, validación pre-flight y paridad SHA-256).
  - `app/migrations.py`: migraciones incrementales no destructivas (`CURRENT_SCHEMA_VERSION = 8`).
  - `app/projections.py`: proyección de cuotas y cupo usado (soporta `credit_card_id` + histórico `credit_cmr`).
  - `app/analytics.py`: matriz de categorías (`category-matrix`) y patrimonio neto (`net-worth`).
  - `app/categorizer.py`, `app/seed_data.py`, `app/utils.py`: categorización, datos iniciales y helpers de parseo/hash.
- **Parsers:**
  - `app/parsers/`: arquitectura extensible multi-banco (`base.py`, `common.py`, `registry.py`, `falabella_cmr.py`, `falabella_debit.py`, `banco_chile.py`, `santander.py`, `bci.py`).
  - `app/pdf_parser.py` y `app/debit_parser.py`: shims de compatibilidad hacia `app/parsers/`.
- **Frontend (Vanilla HTML/CSS/JS, sin build step):**
  - `app/static/index.html`, `app/static/styles.css` y ES Modules nativos en `app/static/js/` (entrada `main.js`; `state.js`, `utils.js`, `navigation.js`, `selects.js`, `dashboard.js`, `history.js`, `matrix.js`, `transactions.js`, `projections.js`, `plans.js`, `rules.js`, `settings.js`). Cache-busting automático vía `importmap` y hash por contenido en `GET /` (sin bump manual de `?v=`).
- **Tests:**
  - `tests/test_parser_and_app.py`: suite principal y pruebas de migración/lifespan.
  - `tests/test_multi_credit_cards.py`: soporte multi-tarjeta, filtros y compatibilidad histórica.
- **Anclas clave (para buscar con `rg -n` en archivos grandes, sin leer completos):**
  - `app/main.py`: `lifespan`, `serve_index`, `health`.
  - `app/routers/uploads.py`: `upload_pdf`, `upload_debit_pdf`, `list_uploads`.
  - `app/routers/transactions.py`: `list_transactions`, `update_transaction`, `create_manual_transaction`, `export_transactions_csv`.
  - `app/routers/analytics.py`: `analytics_summary`, `analytics_category_matrix`, `get_net_worth`.
  - `app/routers/projections.py`: `get_projections`, `list_pending_items`.
  - `app/routers/settings.py`: `get_settings`, `list_credit_cards`, `list_fixed_expenses`.
  - `app/routers/categories.py`: `list_categories`, `list_rules`, `set_monthly_budget_override`.
  - `app/static/js/navigation.js`: `applySnapshotToState`, `syncFilterControlsFromState`, `switchTab`.
  - `app/static/js/dashboard.js`: `loadDashboard`; `history.js`: `loadHistory`; `transactions.js`: `loadTransactions`, `renderTransactionsTable`; `projections.js`: `loadProjections`; `rules.js`: `loadRules`; `settings.js`: `loadSettings`; `main.js`: `init`.

## Comandos de Verificación
```bash
.venv/bin/python -m pytest -q
for f in app/static/js/*.js; do node --check "$f" || exit 1; done
node --test tests/frontend/unit.test.js
```

## Invariantes Obligatorios
1. **Base de datos aislada:** Usar siempre `GASTOS_DB_PATH` temporal en tests; nunca tocar `data/gastos.db`.
2. **Migraciones no destructivas:**
   - Todo cambio de esquema va en `app/migrations.py` incrementando `CURRENT_SCHEMA_VERSION` y validando con `PRAGMA table_info(...)` antes de `ALTER TABLE`.
   - Nunca crear índices sobre columnas nuevas dentro de `SCHEMA_SQL` en `app/db.py` (hacerlo en `app/migrations.py` tras `ALTER TABLE`).
   - Probar siempre el upgrade desde versiones previas pasando por el `lifespan` completo (`with TestClient(app):`).
3. **Compatibilidad histórica:** Transacciones legadas (`credit_cmr` o débito con `credit_card_id IS NULL`) deben seguir funcionando en resúmenes, proyecciones y analítica.
4. **Frontend y persistencia:** Cualquier edición (ej. cupo de tarjeta, filtros) debe persistir en backend y reflejarse tras recargar; mantener diseño responsive mobile-first.
5. **Seguridad Git:** Nunca commitear `*.db`, `*.pdf`, `*.csv`, `.env` ni `.venv/`.

## Decisiones por Subsistema (`docs/decisions/`)
- Mantener `AGENTS.md` como mapa vivo (`<= 100` líneas, sin historial/changelog; reemplazar in-place).
- Los "porqués" y trampas estructurales se guardan bajo demanda en **1 archivo vivo por subsistema** (creados solo cuando aplique):
  - `docs/decisions/db-migrations.md` (`app/db.py`, `app/pg.py`, `app/migrations.py`, `alembic/`)
  - `docs/decisions/parsers.md` (`app/pdf_parser.py`, `app/debit_parser.py`, `app/utils.py`)
  - `docs/decisions/analytics-projections.md` (`app/analytics.py`, `app/projections.py`, `app/categorizer.py`)
  - `docs/decisions/api-routers.md` (`app/main.py`, `app/schemas.py`, `app/helpers.py`, `app/routers/*`)
  - `docs/decisions/frontend.md` (`app/static/index.html`, `app/static/styles.css`, `app/static/js/*`)

## Convención de Issues y PRs
- Usar `.github/ISSUE_TEMPLATE/issue.yml`: asignar un `type:*`, un `prio:*` y exactamente un `status:*` (`status:ready` o `status:blocked`).
- Declarar dependencias bloqueantes siempre con `#N` en `## Depende de` (`- #123`) o `Depende de #123` / `Blocked by: #123` para que `close-linked-issues.yml` desbloquee automáticamente al cerrar la última dependencia.
- En todo PR, incluir `Closes #<N>` para cerrar el issue, limpiar `status:ready`/`status:in-progress` y disparar el desbloqueo de dependientes.
