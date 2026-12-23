## Resumen
<!-- Qué cambia este PR y por qué -->

## Issue / Ticket relacionado
- Closes #

## Cómo se probó
- [ ] `.venv/bin/python -m pytest -q`
- [ ] `for f in app/static/js/*.js; do node --check "$f"; done`
- [ ] Verificación manual / UI (si aplica)

## Deuda técnica e invariantes
- [ ] No toca `data/gastos.db` ni rompe compatibilidad histórica (`credit_cmr` / `credit_card_id IS NULL`)
- [ ] Si hay cambios de esquema, usa migración incremental en `app/migrations.py`
- [ ] Deuda técnica nueva (si aplica): <!-- link al issue `type:tech-debt` o "Ninguna" -->
