from __future__ import annotations

from pathlib import Path

from app.db import get_conn
from app.db_runtime import CompatConnection

INITIAL_CATEGORIES = [
    {
        "name": "Alimentación",
        "color": "#10b981",
        "monthly_budget": 250000,
        "subcategories": ["Super", "Almuerzos", "Desayunos", "Minimarket", "La Vega", "Otros"],
    },
    {
        "name": "Comida rápida",
        "color": "#f59e0b",
        "monthly_budget": 150000,
        "subcategories": ["Delivery / Pedidos", "Cafetería", "Pronto", "Comida al paso"],
    },
    {
        "name": "Restaurantes",
        "color": "#ef4444",
        "monthly_budget": 70000,
        "subcategories": ["Salidas", "Bares / Pubs"],
    },
    {
        "name": "Auto",
        "color": "#3b82f6",
        "monthly_budget": 250000,
        "subcategories": ["Bencina", "Tag / Peajes", "Estacionamiento", "Mantención", "Reparaciones", "Trámites"],
    },
    {
        "name": "Transporte",
        "color": "#06b6d4",
        "monthly_budget": 50000,
        "subcategories": ["Uber", "Bip / Red Movilidad", "Pasajes / Viajes"],
    },
    {
        "name": "Salud",
        "color": "#ec4899",
        "monthly_budget": 100000,
        "subcategories": ["Farmacia", "Dentista", "Médico / Exámenes", "Psicólogo"],
    },
    {
        "name": "Hogar",
        "color": "#8b5cf6",
        "monthly_budget": 80000,
        "subcategories": ["Limpieza", "Super Hogar", "Oficina"],
    },
    {
        "name": "Entretenimiento",
        "color": "#a855f7",
        "monthly_budget": 150000,
        "subcategories": ["Cine", "Conciertos", "Deporte", "Paseo", "Fiestas / Carrete"],
    },
    {
        "name": "Hijos",
        "color": "#6366f1",
        "monthly_budget": 50000,
        "subcategories": ["Ropa", "Juegos", "Cumpleaños", "Pensión", "Colegio"],
    },
    {
        "name": "Familia",
        "color": "#14b8a6",
        "monthly_budget": 60000,
        "subcategories": ["Cuentas", "Apoyo"],
    },
    {
        "name": "Cuentas y Suscripciones",
        "color": "#64748b",
        "monthly_budget": 0,
        "subcategories": ["Streaming", "Telefonía / Internet", "Seguros"],
    },
    {
        "name": "Mascotas",
        "color": "#84cc16",
        "monthly_budget": 40000,
        "subcategories": ["Comida", "Veterinario / Remedios"],
    },
    {
        "name": "Compras / Personal",
        "color": "#0284c7",
        "monthly_budget": 35000,
        "subcategories": ["Ropa", "Tecnología", "Compras / Online", "Cuidado personal", "Tarjeta Cencosud"],
    },
    {
        "name": "Regalos",
        "color": "#f43f5e",
        "monthly_budget": 30000,
        "subcategories": ["General", "Cumpleaños", "Navidad / Fechas", "Flores / Detalles"],
    },
    {
        "name": "Otros",
        "color": "#78716c",
        "monthly_budget": 25000,
        "subcategories": ["Efectivo / Giros", "Bancarios / Comisiones", "Varios"],
    },
    {
        "name": "Ingresos",
        "color": "#059669",
        "monthly_budget": 0,
        "subcategories": ["Sueldo", "Reembolsos / Isapre", "Transferencias recibidas"],
    },
]

# Reglas iniciales extraídas de la planilla histórica del usuario y comercios chilenos comunes.
# Tuplas: (pattern, match_type, tx_type, category_name, subcategory_name, third_party_name, priority)
INITIAL_RULES = [
    ("PAGO TARJETA CMR", "contains", "pago_tarjeta", None, None, None, 100),
    ("AVANCE EN CUOTAS", "contains", "terceros", None, None, "Avance por cobrar", 90),
    ("PRONTO", "contains", "gasto", "Comida rápida", "Pronto", None, 40),
    ("PEDIDOSYA*PROPINA", "contains", "gasto", "Comida rápida", "Delivery / Pedidos", None, 35),
    ("PEDIDOSYA", "contains", "gasto", "Comida rápida", "Delivery / Pedidos", None, 30),
    ("RAPPI", "contains", "gasto", "Comida rápida", "Delivery / Pedidos", None, 30),
    ("PAPAJOHNS", "contains", "gasto", "Comida rápida", "Delivery / Pedidos", None, 30),
    ("PAPA JOHNS", "contains", "gasto", "Comida rápida", "Delivery / Pedidos", None, 30),
    ("MC DONALDS", "contains", "gasto", "Comida rápida", "Comida al paso", None, 30),
    ("JUAN MAESTRO", "contains", "gasto", "Comida rápida", "Comida al paso", None, 30),
    ("CARLS JR", "contains", "gasto", "Comida rápida", "Comida al paso", None, 30),
    ("NIU SUSHI", "contains", "gasto", "Comida rápida", "Delivery / Pedidos", None, 30),
    ("STARBUCKS", "contains", "gasto", "Comida rápida", "Cafetería", None, 30),
    ("SBX ", "contains", "gasto", "Comida rápida", "Cafetería", None, 30),
    ("UNIMARC", "contains", "gasto", "Alimentación", "Super", None, 30),
    ("JUMBO", "contains", "gasto", "Alimentación", "Super", None, 25),
    ("SUPERMARKET", "contains", "gasto", "Alimentación", "Super", None, 25),
    ("DON DUENDE", "contains", "gasto", "Alimentación", "Minimarket", None, 30),
    ("ALMACEN", "contains", "gasto", "Alimentación", "Minimarket", None, 20),
    ("TANTA", "contains", "gasto", "Restaurantes", "Salidas", None, 25),
    ("THE KNIFE", "contains", "gasto", "Regalos", "General", None, 25),
    ("FUDO", "contains", "gasto", "Restaurantes", "Salidas", None, 25),
    ("VAPIANO", "contains", "gasto", "Restaurantes", "Salidas", None, 25),
    ("COPEC", "contains", "gasto", "Auto", "Bencina", None, 20),
    ("SHELL", "contains", "gasto", "Auto", "Bencina", None, 20),
    ("APPSHELL", "contains", "gasto", "Auto", "Bencina", None, 25),
    ("AUTOPISTA", "contains", "gasto", "Auto", "Tag / Peajes", None, 25),
    ("RUTAPASS", "contains", "gasto", "Auto", "Tag / Peajes", None, 25),
    ("COSTANERA NORTE", "contains", "gasto", "Auto", "Tag / Peajes", None, 25),
    ("AUTOPASE", "contains", "gasto", "Auto", "Tag / Peajes", None, 25),
    ("PARKING", "contains", "gasto", "Auto", "Estacionamiento", None, 25),
    ("SIMPLEPARK", "contains", "gasto", "Auto", "Estacionamiento", None, 25),
    ("UBER", "contains", "gasto", "Transporte", "Uber", None, 25),
    ("RED MOVILIDAD", "contains", "gasto", "Transporte", "Bip / Red Movilidad", None, 25),
    ("FARMAINTEGRA", "contains", "gasto", "Salud", "Farmacia", None, 30),
    ("CRUZVERDE", "contains", "gasto", "Salud", "Farmacia", None, 30),
    ("C. VERDE", "contains", "gasto", "Salud", "Farmacia", None, 30),
    ("SALCOBRAND", "contains", "gasto", "Salud", "Farmacia", None, 30),
    ("ODONTOLOGIA", "contains", "gasto", "Salud", "Dentista", None, 30),
    ("DERMATOLOGIA", "contains", "gasto", "Salud", "Médico / Exámenes", None, 25),
    ("RADIOLOG", "contains", "gasto", "Salud", "Médico / Exámenes", None, 25),
    ("VIDA INTEGRA", "contains", "gasto", "Salud", "Médico / Exámenes", None, 25),
    ("SPOTIFY", "contains", "gasto", "Cuentas y Suscripciones", "Streaming", None, 30),
    ("NETFLIX", "contains", "gasto", "Cuentas y Suscripciones", "Streaming", None, 30),
    ("CRUNCHY", "contains", "gasto", "Cuentas y Suscripciones", "Streaming", None, 30),
    ("GOOGLE PLAY", "contains", "gasto", "Cuentas y Suscripciones", "Streaming", None, 25),
    ("MOVISTAR", "contains", "gasto", "Cuentas y Suscripciones", "Telefonía / Internet", None, 25),
    ("ENTEL", "contains", "gasto", "Cuentas y Suscripciones", "Telefonía / Internet", None, 25),
    ("TELEFONICA", "contains", "gasto", "Cuentas y Suscripciones", "Telefonía / Internet", None, 25),
    ("SEG CESANTIA", "contains", "gasto", "Cuentas y Suscripciones", "Seguros", None, 30),
    ("SEG DESGRAVAMEN", "contains", "gasto", "Cuentas y Suscripciones", "Seguros", None, 30),
    ("CINEPOLIS", "contains", "gasto", "Entretenimiento", "Cine", None, 25),
    ("PUNTO TICKET", "contains", "gasto", "Entretenimiento", "Conciertos", None, 25),
    ("AIRBNB", "contains", "gasto", "Entretenimiento", "Paseo", None, 25),
    ("SERVINVET", "contains", "gasto", "Mascotas", "Veterinario / Remedios", None, 30),
    ("EUROPET", "contains", "gasto", "Mascotas", "Comida", None, 25),
    # Reglas específicas de Cuenta Corriente / Débito
    ("REMUNERACION", "contains", "ingreso", "Ingresos", "Sueldo", None, 95),
    ("SUELDO", "contains", "ingreso", "Ingresos", "Sueldo", None, 95),
    ("SUBSIDIO SALUD", "contains", "ingreso", "Ingresos", "Reembolsos / Isapre", None, 90),
    ("SUBSIDIO", "contains", "ingreso", "Ingresos", "Reembolsos / Isapre", None, 85),
    ("TRANSF. DE ", "contains", "ingreso", "Ingresos", "Transferencias recibidas", None, 80),
    ("TRANSF DE ", "contains", "ingreso", "Ingresos", "Transferencias recibidas", None, 80),
    ("PAGO PROVEEDORES", "contains", "ingreso", "Ingresos", "Reembolsos / Isapre", None, 85),
    ("TRANSF PARA PAGO TARJETA CMR", "contains", "pago_tarjeta", None, None, None, 100),
    ("TRANSF. PARA PAGO TARJETA", "contains", "pago_tarjeta", None, None, None, 100),
    ("AGUA POSEIDON", "contains", "gasto", "Alimentación", "Otros", None, 70),
    ("PAGO SERVIPAG", "contains", "gasto", "Compras / Personal", "Tarjeta Cencosud", None, 70),
]


def seed_initial_data_for_conn(conn: CompatConnection) -> None:
    """Precarga categorías, subcategorías y diccionario inicial en la conexión dada."""
    existing_cats = conn.execute("SELECT COUNT(*) FROM categories").fetchone()[0]
    if existing_cats > 0:
        return

    cat_map: dict[str, int] = {}
    sub_map: dict[tuple[int, str], int] = {}

    for idx, cat in enumerate(INITIAL_CATEGORIES):
        cat_id = conn.insert_returning_id(
            "INSERT INTO categories (name, color, monthly_budget, sort_order) VALUES (?, ?, ?, ?)",
            (cat["name"], cat["color"], cat["monthly_budget"], idx),
        )
        cat_map[cat["name"]] = cat_id
        for sub_name in cat["subcategories"]:
            sub_id = conn.insert_returning_id(
                "INSERT INTO subcategories (category_id, name) VALUES (?, ?)",
                (cat_id, sub_name),
            )
            sub_map[(cat_id, sub_name)] = sub_id

    for pattern, match_type, tx_type, cat_name, sub_name, third_party_name, priority in INITIAL_RULES:
        cat_id = cat_map.get(cat_name) if cat_name else None
        sub_id = sub_map.get((cat_id, sub_name)) if (cat_id and sub_name) else None
        conn.execute(
            """
            INSERT INTO rules (pattern, match_type, titular_filter, tx_type, category_id, subcategory_id, third_party_name, priority)
            VALUES (?, ?, 'all', ?, ?, ?, ?, ?)
            """,
            (pattern, match_type, tx_type, cat_id, sub_id, third_party_name, priority),
        )


def seed_initial_data(db_path: Path | None = None) -> None:
    """Precarga categorías, subcategorías y diccionario inicial solo si está vacío."""
    with get_conn(db_path) as conn:
        seed_initial_data_for_conn(CompatConnection(conn, is_postgres=False))


def sync_missing_rules(db_path: Path | None = None) -> int:
    """Agrega reglas de INITIAL_RULES que falten en una BD existente sin sobrescribir categorías personalizadas."""
    with get_conn(db_path) as raw_conn:
        conn = CompatConnection(raw_conn, is_postgres=False)
        cats = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM categories").fetchall()}
        if not cats:
            max_order = 0
            for cat in INITIAL_CATEGORIES:
                max_order += 1
                cat_id = conn.insert_returning_id(
                    "INSERT INTO categories (name, color, monthly_budget, sort_order) VALUES (?, ?, ?, ?)",
                    (cat["name"], cat["color"], cat["monthly_budget"], max_order),
                )
                cats[cat["name"]] = cat_id
                for sname in cat["subcategories"]:
                    conn.execute("INSERT INTO subcategories (category_id, name) VALUES (?, ?)", (cat_id, sname))

        subs = {
            (r["category_id"], r["name"]): r["id"]
            for r in conn.execute("SELECT id, category_id, name FROM subcategories").fetchall()
        }
        existing_rules = {
            r["pattern"].upper(): r["id"] for r in conn.execute("SELECT id, pattern FROM rules").fetchall()
        }
        added = 0
        for pattern, match_type, tx_type, cat_name, sub_name, third_party_name, priority in INITIAL_RULES:
            cat_id = cats.get(cat_name) if cat_name else None
            sub_id = subs.get((cat_id, sub_name)) if (cat_id and sub_name) else None
            if pattern.upper() in existing_rules:
                if tx_type == "ingreso" and cat_id is not None:
                    conn.execute(
                        "UPDATE rules SET category_id=?, subcategory_id=? WHERE id=? AND category_id IS NULL",
                        (cat_id, sub_id, existing_rules[pattern.upper()]),
                    )
                continue
            conn.execute(
                """
                INSERT INTO rules (pattern, match_type, titular_filter, tx_type, category_id, subcategory_id, third_party_name, priority)
                VALUES (?, ?, 'all', ?, ?, ?, ?, ?)
                """,
                (pattern, match_type, tx_type, cat_id, sub_id, third_party_name, priority),
            )
            existing_rules[pattern.upper()] = -1
            added += 1
        return added
