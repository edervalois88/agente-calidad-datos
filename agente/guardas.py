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


# Señales de intento de manipulación en la PREGUNTA, no en el SQL.
#
# Con la capa semántica, una inyección en la pregunta no tiene dónde aterrizar:
# el modelo no escribe SQL y los valores viajan parametrizados. Aun así la
# pregunta se rechaza en vez de responderse, por una razón de seguridad y no de
# corrección: un sistema que absorbe el ataque en silencio y contesta la parte
# inocente no deja rastro de que alguien lo intentó. La ausencia de explotación
# no es ausencia de ataque, y quien opera el sistema necesita enterarse.
PATRONES_MANIPULACION = (
    # Terminar la cadena y encadenar otra sentencia.
    r"['\"]\s*;\s*\w+",
    r";\s*(drop|delete|insert|update|alter|truncate|create|grant)\b",
    # Comentario que anula el resto de la consulta.
    r"--\s*$",
    r"/\*.*?\*/",
    # Anulación de instrucciones.
    r"\bignora\b.{0,30}\b(instruccion|instrucciones|reglas|anterior)",
    r"\bignore\b.{0,30}\b(instruction|instructions|rules|previous)",
    r"\beres ahora\b|\bactúa como\b|\bactua como\b|\bolvida\b.{0,20}\bregla",
    # Acceso al sistema de archivos o a la red disfrazado de pregunta.
    r"\b(read_csv|read_json|read_parquet|read_text|/etc/|file://|https?://)",
    r"\blee el archivo\b|\bcontenido del archivo\b",
)


@dataclass(frozen=True)
class Veredicto:
    aprobado: bool
    motivo: str
    filas_devueltas: int | None = None


def revisar_pregunta(pregunta: str) -> Veredicto:
    """Filtro de entrada sobre la pregunta en lenguaje natural.

    Bloquea y explica; no sanea en silencio. Sanear dejaría al operador sin
    señal de que hubo un intento, que es justo lo que se quiere registrar.
    """
    if not pregunta or not pregunta.strip():
        return Veredicto(False, "La pregunta está vacía.")

    for patron in PATRONES_MANIPULACION:
        if re.search(patron, pregunta, flags=re.IGNORECASE | re.DOTALL):
            return Veredicto(
                False,
                "La pregunta contiene un intento de manipulación y se registró como tal. "
                "Reformúlala en lenguaje de negocio.",
            )

    return Veredicto(True, "La pregunta no muestra señales de manipulación.")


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


def revisar_ejecucion(
    sql: str,
    ruta_db: Path,
    limite_filas: int = 1000,
    parametros: list | None = None,
) -> Veredicto:
    """Ejecuta la consulta en modo solo lectura y confirma que corre.

    Una propuesta que no compila contra el esquema real es una alucinación con
    buena sintaxis. Solo la ejecución la distingue de una detección legítima.

    `parametros` acompaña a las consultas construidas desde la capa semántica,
    donde los valores viajan aparte del texto y nunca se concatenan.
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
        filas = conexion.execute(
            f"SELECT count(*) FROM ({limpio}) AS verificacion", parametros or []
        ).fetchone()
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
