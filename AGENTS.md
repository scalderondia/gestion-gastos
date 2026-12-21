# AGENTS.md — `gestion-gastos`

Guía rápida del repositorio para agentes y subagentes. Léela primero antes de explorar archivos.

## Stack y Mapa de Archivos
- **Backend (FastAPI + SQLite):**
  - `app/main.py`: endpoints API, lifespan startup (`init_db()` + `migrate()`), lógica de resumen/tarjetas.
  - `app/db.py`: conexión SQLite (`GASTOS_DB_PATH`) y `SCHEMA_SQL` base.
  - `app/migrations.py`: migraciones incrementales no destructivas (`CURRENT_SCHEMA_VERSION = 6`).
  - `app/projections.py`: proyección de cuotas y cupo usado (soporta `credit_card_id` + histórico `credit_cmr`).
  - `app/analytics.py`: matriz de categorías (`category-matrix`) y patrimonio neto (`net-worth`).
  - `app/categorizer.py`, `app/seed_data.py`: categorización y datos iniciales.
- **Parsers:**
  - `app/pdf_parser.py`: cartolas de tarjeta de crédito (`pdfplumber`).
  - `app/debit_parser.py`: cartolas de débito.
- **Frontend (Vanilla HTML/CSS/JS, sin build step):**
  - `app/static/index.html`, `app/static/app.js`, `app/static/styles.css`.
- **Tests:**
  - `tests/test_parser_and_app.py`: suite principal y pruebas de migración/lifespan.
  - `tests/test_multi_credit_cards.py`: soporte multi-tarjeta, filtros y compatibilidad histórica.
- **Anclas clave (para buscar con `rg -n` en archivos grandes, sin leer completos):**
  - `app/main.py`: `lifespan`, `upload_pdf`, `upload_debit_pdf`, `list_transactions`, `update_transaction`, `analytics_summary`, `analytics_category_matrix`, `get_projections`, `get_net_worth`, `list_credit_cards`, `list_fixed_expenses`.
  - `app/static/app.js`: `applySnapshotToState`, `syncFilterControlsFromState`, `switchTab`, `loadDashboard`, `loadHistory`, `loadTransactions`, `renderTransactionsTable`, `loadProjections`, `loadRules`, `loadSettings`, `init`.

## Comandos de Verificación
```bash
.venv/bin/python -m pytest -q
node --check app/static/app.js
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
