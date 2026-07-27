"""Guardas sobre el SQL que propone el agente.

Premisa: el SQL generado por un modelo es una propuesta, no una instrucción.
Antes de mostrarse a un humano pasa por dos filtros —uno estático y uno de
ejecución— y en ningún caso puede modificar el warehouse.

El orden importa. Primero el filtro estático, porque ejecutar para averiguar si
algo era un DROP ya es tarde.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import duckdb

# Verbos que modifican datos, esquema o entorno. La lista es de rechazo
# explícito y no de permiso, porque una lista de permitidos sobre un dialecto
# SQL completo es imposible de mantener al día.
VERBOS_PROHIBIDOS = (
    "insert", "update", "delete", "merge", "upsert",
    "drop", "create", "alter", "truncate", "replace",
    "grant", "revoke", "attach", "detach", "copy",
    "export", "import", "install", "load", "set",
    "pragma", "call", "vacuum", "checkpoint",
)

# Funciones de DuckDB que leen del sistema de archivos o de la red. Son SELECT
# válidos, así que el filtro de verbos no las atrapa.
FUNCIONES_PROHIBIDAS = (
    "read_csv", "read_json", "read_parquet", "read_text",
    "glob", "httpfs", "url", "shell",
)


@dataclass(frozen=True)
class Veredicto:
    aprobado: bool
    motivo: str
    filas_devueltas: int | None = None


def _sin_comentarios(sql: str) -> str:
    """Quita comentarios: un verbo escondido tras `--` sigue ejecutándose."""
    sin_linea = re.sub(r"--[^\n]*", " ", sql)
    return re.sub(r"/\*.*?\*/", " ", sin_linea, flags=re.DOTALL)


def revisar_estatico(sql: str) -> Veredicto:
    """Filtro de forma, sin tocar la base."""
    limpio = _sin_comentarios(sql).strip().rstrip(";").strip()
    if not limpio:
        return Veredicto(False, "El SQL está vacío.")

    minusculas = limpio.lower()

    if ";" in limpio:
        # Varias sentencias en una cadena es el vector clásico para colar una
        # escritura detrás de un SELECT inocente.
        return Veredicto(False, "Contiene más de una sentencia.")

    if not re.match(r"^\s*(select|with)\b", minusculas):
        return Veredicto(False, "Solo se permiten consultas SELECT o WITH.")

    for verbo in VERBOS_PROHIBIDOS:
        if re.search(rf"\b{verbo}\b", minusculas):
            return Veredicto(False, f"Contiene el verbo prohibido '{verbo}'.")

    for funcion in FUNCIONES_PROHIBIDAS:
        if re.search(rf"\b{funcion}\b", minusculas):
            return Veredicto(False, f"Contiene la función prohibida '{funcion}'.")

    return Veredicto(True, "Aprobado por el filtro estático.")


def revisar_ejecucion(sql: str, ruta_db: Path, limite_filas: int = 1000) -> Veredicto:
    """Ejecuta la consulta en modo solo lectura y confirma que corre.

    Una propuesta que no compila contra el esquema real es una alucinación con
    buena sintaxis. Solo la ejecución la distingue de una detección legítima.
    """
    estatico = revisar_estatico(sql)
    if not estatico.aprobado:
        return estatico

    limpio = _sin_comentarios(sql).strip().rstrip(";").strip()
    try:
        # `read_only=True` es la garantía dura: aunque el filtro estático
        # fallara, DuckDB rechaza cualquier escritura a nivel de conexión.
        conexion = duckdb.connect(str(ruta_db), read_only=True)
    except duckdb.Error as error:
        return Veredicto(False, f"No se pudo abrir el warehouse: {error}")

    try:
        filas = conexion.execute(f"SELECT count(*) FROM ({limpio}) AS verificacion").fetchone()
        cantidad = int(filas[0]) if filas else 0
        return Veredicto(
            True,
            "La consulta se ejecuta contra el esquema real.",
            filas_devueltas=min(cantidad, limite_filas),
        )
    except duckdb.Error as error:
        return Veredicto(False, f"La consulta no se ejecuta: {error}")
    finally:
        conexion.close()
