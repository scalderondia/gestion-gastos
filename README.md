# Gestión Gastos

Aplicación local en Python (**FastAPI + SQLite + `pdfplumber`**) con interfaz web interactiva para consolidar, analizar y proyectar finanzas personales. Actualmente soporta importación de cartolas PDF de **Tarjeta CMR** y **Cuenta Corriente Banco Falabella**, además de seguimiento de **Mercado Pago** y **Efectivo** (extensible a otros bancos).

## Privacidad y datos locales

- Todos los datos financieros se almacenan exclusivamente de forma local en `data/gastos.db`, con respaldos rotativos automáticos en `data/backups/`.
- La carpeta `data/` y los archivos `.pdf`, `.csv`, `.xlsx`, `.db` y `.env` están excluidos en `.gitignore` para evitar subir información personal al repositorio.
- Al iniciar por primera vez con una base de datos vacía, la aplicación crea categorías, presupuestos y gastos/ingresos fijos de ejemplo editables desde la interfaz.

## Instalación y ejecución (Windows)

Crear el entorno virtual e instalar dependencias (solo la primera vez):

```powershell
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt
```

Para iniciar la aplicación, ejecutar **`iniciar.bat`** o correr el servidor desde PowerShell:

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Luego abrir `http://127.0.0.1:8000` en el navegador.

## Funcionalidades principales

- **Carga incremental con autodetección de PDFs:** Importa cartolas de **Tarjeta CMR** o **Cuenta Corriente (Débito)** desde una misma zona; reconcilia compras pendientes (`*` / `COMPRA`) al confirmarse (incluyendo ajustes de preautorización) sin duplicar movimientos ni sobrescribir categorías asignadas, y genera respaldos automáticos rotativos en `data/backups/`.
- **Resumen mensual y cierre proyectado:** Saldo disponible (Débito + Mercado Pago + Efectivo), pendientes *Por Pagar* y *Por Cobrar* (auto-sembrados al cambiar de mes con arrastre histórico), presupuestos por categoría con *overrides* mensuales individuales, progreso diario (*pacing*) y control de cupo CMR.
- **Movimientos y notas rápidas:** Filtros por mes, cuenta, tipo, categoría y alcance de presupuesto, edición en línea de categoría/subcategoría, notas/etiquetas por movimiento y creación de reglas en un clic.
- **Histórico analítico:** Gráfico unificado multi-vista (*Total*, *Líneas*, *Apilado* y *Tabla*), promedios de meses cerrados por categoría y subcategoría (con/sin cuotas y modo *Valor Cuota* vs *Compra Total*).
- **Proyección de gastos y Patrimonio Neto:** Proyección de cuotas CMR mes a mes separando *Cuotas Propias* vs. *Terceros (por cobrar)*, estimación de intereses/CAE, presupuesto variable unificado (*Plan Ahorro* vs. *Histórico Real*), Patrimonio Neto y cobertura de Fondo de Emergencia.
- **Diccionario editable:** Reglas por texto (`contains`, `exact`, `regex`), rango de montos y prioridad, sugerencias automáticas a partir de movimientos manuales, edición directa y exportación CSV compatible con Excel.

## Pruebas

```powershell
.\.venv\Scripts\python.exe -m pytest -v
```

## PostgreSQL / Alembic / RLS (fundación, opt-in)

SQLite sigue siendo el backend por defecto. La capa PostgreSQL (`app/pg.py`) solo se activa con `DATABASE_URL`.

- `DATABASE_URL`: p. ej. `postgresql+psycopg://user:pass@localhost:5432/gastos` (nunca commitear `.env`).
- Pool / PgBouncer (opcionales): `PG_PGBOUNCER=1` (desactiva *prepared statements* en psycopg v3 con `prepare_threshold=None`), `PG_PREPARE_THRESHOLD` (`none`/`off`/`disabled` o entero; sobrescribe `PG_PGBOUNCER`), `PG_USE_NULL_POOL=1` (usa `NullPool`), `PG_POOL_SIZE` (5), `PG_MAX_OVERFLOW` (10), `PG_POOL_TIMEOUT` (30), `PG_POOL_RECYCLE` (300), `PG_POOL_PRE_PING` (1), `PG_CONNECT_TIMEOUT` (10).
- `GASTOS_DB_PATH`: ruta SQLite (sin cambios).
- Esquema PG gestionado por Alembic (no se ejecuta al iniciar la app):

```bash
docker run -d --name gastos-pg -e POSTGRES_PASSWORD=pw -e POSTGRES_DB=gastos -p 5432:5432 postgres:16
export DATABASE_URL=postgresql+psycopg://postgres:pw@localhost:5432/gastos
alembic upgrade head      # downgrade: alembic downgrade base
TEST_DATABASE_URL=$DATABASE_URL pytest -q tests/test_pg_foundation.py
```

- Multi-tenant: cada tabla tiene `user_id UUID`; RLS (`ENABLE` + `FORCE`) con política `tenant_isolation` sobre `app.current_user_id`. Use `pg_conn(user_id)`; sin usuario no se ven filas. La app debe conectarse con un rol no superusuario ni dueño (`gastos_app`, creado en la migración 0002; asigne login/contraseña y `GRANT gastos_app TO <login>`).
- Aviso: el esquema SQLite (`SCHEMA_SQL`) y el de Alembic coexisten y pueden divergir hasta retirar SQLite. Portar consultas a PG es trabajo futuro.

### Migración desde SQLite

Para migrar una base existente (`data/gastos.db`) hacia PostgreSQL de forma determinista y atómica:

```bash
# 1. Validación previa sin escribir en PostgreSQL (--dry-run)
python -m app.migrate_sqlite_to_pg --sqlite-path data/gastos.db --user-email usuario@ejemplo.com --dry-run

# 2. Migración completa (requiere DATABASE_URL o --database-url)
python -m app.migrate_sqlite_to_pg --sqlite-path data/gastos.db --database-url "$DATABASE_URL" --user-email usuario@ejemplo.com

# 3. Reemplazo atómico de un tenant existente (--replace)
python -m app.migrate_sqlite_to_pg --sqlite-path data/gastos.db --database-url "$DATABASE_URL" --user-email usuario@ejemplo.com --replace
```
