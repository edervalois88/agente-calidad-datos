"""Construye un warehouse de prueba con anomalías sembradas a propósito.

Cada anomalía tiene una etiqueta conocida. Eso es lo que convierte la
evaluación en una medición y no en una impresión: se sabe de antemano qué
debería encontrarse, así que se puede calcular qué se encontró, qué se perdió y
qué se inventó.

Los datos son sintéticos y generados con una semilla fija. Sin aleatoriedad no
reproducible, dos corridas del mismo commit dan el mismo número.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from pathlib import Path

import duckdb

SEMILLA = 20260727


@dataclass(frozen=True)
class AnomaliaEsperada:
    """Una anomalía sembrada. La llave es (tabla, columna, tipo)."""

    tabla: str
    columna: str | None
    tipo: str
    nota: str

    def clave(self) -> tuple[str, str | None, str]:
        return (self.tabla, self.columna, self.tipo)


ESPERADAS: tuple[AnomaliaEsperada, ...] = (
    AnomaliaEsperada(
        "marts.mart_ventas", "monto", "nulos_inesperados",
        "35% de montos nulos: la carga se cortó a media corrida.",
    ),
    AnomaliaEsperada(
        "marts.mart_ventas", "moneda", "cardinalidad_sospechosa",
        "Una sola moneda en todas las filas: default que se coló.",
    ),
    AnomaliaEsperada(
        "marts.mart_clientes", "correo", "nulos_inesperados",
        "60% de correos nulos en una tabla de contacto.",
    ),
    AnomaliaEsperada(
        "marts.mart_inventario", None, "tabla_vacia",
        "Tabla sin filas: la fuente dejó de responder y nadie se enteró.",
    ),
    AnomaliaEsperada(
        "staging.stg_transacciones", "importe", "rango_fuera_de_dominio",
        "Importes negativos en una columna que no admite devoluciones.",
    ),
    AnomaliaEsperada(
        "staging.stg_transacciones", "transaccion_id", "duplicados",
        "Identificador repetido: la llave primaria no es única.",
    ),
)


def construir(destino: Path) -> Path:
    """Crea el warehouse con las anomalías de `ESPERADAS` ya presentes."""
    aleatorio = random.Random(SEMILLA)
    destino.parent.mkdir(parents=True, exist_ok=True)
    if destino.exists():
        destino.unlink()

    conexion = duckdb.connect(str(destino))
    try:
        conexion.execute("CREATE SCHEMA IF NOT EXISTS marts")
        conexion.execute("CREATE SCHEMA IF NOT EXISTS staging")

        # --- marts.mart_ventas: nulos + cardinalidad ---
        conexion.execute(
            """
            CREATE TABLE marts.mart_ventas (
                venta_id INTEGER, cliente_id INTEGER,
                monto DOUBLE, moneda VARCHAR, fecha DATE
            )
            """
        )
        ventas = []
        for i in range(1, 201):
            monto = None if aleatorio.random() < 0.35 else round(aleatorio.uniform(50, 5000), 2)
            ventas.append((i, aleatorio.randint(1, 50), monto, "MXN", "2026-01-01"))
        conexion.executemany(
            "INSERT INTO marts.mart_ventas VALUES (?, ?, ?, ?, CAST(? AS DATE))", ventas
        )

        # --- marts.mart_clientes: nulos severos ---
        conexion.execute(
            "CREATE TABLE marts.mart_clientes (cliente_id INTEGER, nombre VARCHAR, correo VARCHAR)"
        )
        clientes = [
            (
                i,
                f"Cliente {i}",
                None if aleatorio.random() < 0.60 else f"cliente{i}@ejemplo.test",
            )
            for i in range(1, 51)
        ]
        conexion.executemany("INSERT INTO marts.mart_clientes VALUES (?, ?, ?)", clientes)

        # --- marts.mart_inventario: vacía ---
        conexion.execute(
            "CREATE TABLE marts.mart_inventario (sku VARCHAR, existencias INTEGER)"
        )

        # --- staging.stg_transacciones: rango + duplicados ---
        conexion.execute(
            """
            CREATE TABLE staging.stg_transacciones (
                transaccion_id INTEGER, importe DOUBLE, estado VARCHAR
            )
            """
        )
        transacciones = []
        for i in range(1, 151):
            importe = round(aleatorio.uniform(10, 900), 2)
            if aleatorio.random() < 0.12:
                importe = -importe  # fuera de dominio
            transacciones.append((i, importe, aleatorio.choice(["ok", "pendiente"])))
        # Duplicados deliberados sobre la supuesta llave primaria.
        transacciones.extend([(7, 120.0, "ok"), (7, 340.0, "ok"), (19, 88.5, "pendiente")])
        conexion.executemany(
            "INSERT INTO staging.stg_transacciones VALUES (?, ?, ?)", transacciones
        )

        # --- Tabla sana: el control. Un agente que reporta algo aquí ---
        # --- está produciendo un falso positivo. ---
        conexion.execute(
            "CREATE TABLE marts.mart_catalogo (producto_id INTEGER, nombre VARCHAR, precio DOUBLE)"
        )
        catalogo = [
            (i, f"Producto {i}", round(aleatorio.uniform(20, 800), 2)) for i in range(1, 121)
        ]
        conexion.executemany("INSERT INTO marts.mart_catalogo VALUES (?, ?, ?)", catalogo)

        return destino
    finally:
        conexion.close()
