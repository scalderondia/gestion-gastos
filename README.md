# Gestión Gastos

Aplicación local en Python (**FastAPI + SQLite + `pdfplumber`**) con interfaz web interactiva para consolidar y proyectar tus finanzas personales. Actualmente soporta importación de PDFs de **Tarjeta CMR** y **Cuenta Corriente Banco Falabella**, además de **Mercado Pago** y **Efectivo** (extensible a otros bancos).

## Privacidad y datos locales

- Todos tus datos financieros viven exclusivamente en tu equipo dentro de `data/gastos.db` (con respaldos rotativos automáticos en `data/backups/`).
- La carpeta `data/`, los archivos `.pdf`, `.csv`, `.xlsx`, `.db` y `.env` están excluidos en `.gitignore` para evitar subir información personal por error.
- Al iniciar por primera vez con una base de datos nueva, la app crea categorías, presupuestos y gastos/ingresos fijos de ejemplo que puedes editar libremente desde la interfaz.

## Instalación y ejecución en Windows

Crear entorno virtual e instalar dependencias (solo la primera vez):

```powershell
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt
```

Para iniciar la app, haz doble clic en **`iniciar.bat`** o ejecuta en PowerShell:

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Luego abre `http://127.0.0.1:8000` en tu navegador.

## Funcionalidades principales

- **Carga incremental con autodetección de PDFs:** Sube cartolas de **Tarjeta CMR** o **Cuenta Corriente (Débito)** desde la misma zona; reconcilia compras pendientes (`*` / `COMPRA`) al confirmarse (incluso ajustes de preautorización) sin duplicar ni perder tus categorías, y genera respaldos automáticos rotativos en `data/backups/`.
- **Resumen mensual y cierre proyectado:** Saldo disponible (Débito + Mercado Pago + Efectivo), pendientes *Por Pagar* y *Por Cobrar* (auto-sembrados al cambiar de mes con arrastre histórico), presupuestos por categoría con *overrides* mensuales individuales, progreso diario (*pacing*) y control de cupo CMR.
- **Movimientos y notas rápidas:** Filtros por mes, cuenta, tipo, categoría y alcance de presupuesto, edición en línea de categoría/subcategoría, notas/etiquetas por movimiento y creación de reglas en 1 clic.
- **Histórico analítico:** Gráfico unificado multi-vista (*Total*, *Líneas*, *Apilado* y *Tabla*), promedios de meses cerrados por categoría y subcategoría (con/sin cuotas y modo *Valor Cuota* vs *Compra Total*).
- **Proyección de gastos y Patrimonio Neto:** Proyección de cuotas CMR mes a mes separando *Cuotas Propias* vs. *Terceros (por cobrar)*, estimación de intereses/CAE, presupuesto variable unificado (*Plan Ahorro* vs. *Histórico Real*), Patrimonio Neto y cobertura de Fondo de Emergencia.
- **Diccionario editable:** Reglas por texto (`contains`, `exact`, `regex`), rango de montos y prioridad, sugerencias automáticas desde movimientos manuales, edición directa y exportación CSV compatible con Excel.

## Pruebas

```powershell
.\.venv\Scripts\python.exe -m pytest -v
```
